"""Event-driven planner and inverter coordination for the live integration."""

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timedelta

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_point_in_utc_time, async_track_state_change_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .charge_authorization import ChargeGuard, settlement_start
from .config import DOMAIN, Config
from .inverters.schedule import installation_schedule
from .inverters.solis import SolisInverter
from .inverters.solis.controls import SolisAdapter
from .live_inputs import forecast_reserve, planning_request
from .model import ControllerHealth, StrategyAction
from .planners import Energy, Interval, RelaxationPlanner, Schedule
from .snapshot import Snapshot

_LOGGER = logging.getLogger(__name__)


class Controller(DataUpdateCoordinator[Snapshot]):
    """Run one planner job at a time and replace the inverter's authorised prefix."""

    def __init__(self, hass: HomeAssistant, config: Config) -> None:
        super().__init__(hass, _LOGGER, config_entry=None, name=DOMAIN)
        self.config = config
        zone = dt_util.get_time_zone(hass.config.time_zone)
        if zone is None:
            raise ValueError("unknown Home Assistant timezone")
        writer = SolisAdapter(hass, config.solis, timezone=zone)
        self.inverter = SolisInverter(writer, Energy(config.battery.capacity_kwh),
                                      config.battery.minimum_soc_percent, now=self._now, report=self._inverter_report)
        self.planner = RelaxationPlanner()
        self._planning_issue: str | None = None
        self._inverter_issue: str | None = None
        self._accepted: Schedule = ()
        self._guard = ChargeGuard(self._now())
        self._worker: asyncio.Task[None] | None = None
        self._dirty = False
        self._stopping = False
        self._source_listeners: list[CALLBACK_TYPE] = []
        self._timer: CALLBACK_TYPE | None = None
        self._dispatch_id: str | None = None
        self._unsubscribe_dispatch: CALLBACK_TYPE | None = None

    @staticmethod
    def _now() -> datetime:
        return dt_util.utcnow()

    async def async_start(self) -> None:
        """Subscribe to source changes and submit the initial schedule."""
        if self._source_listeners or self._stopping:
            return
        config = self.config
        telemetry = config.solis.telemetry
        ids = [config.tariff.import_rates_entity_id, config.tariff.export_rates_entity_id,
               config.charge_guard.ev_power_entity_id, config.charge_guard.intelligent_state_entity_id,
               config.charge_guard.dispatches_retrieved_entity_id, telemetry.device_timestamp_entity_id,
               telemetry.state_of_charge_entity_id, telemetry.battery_voltage_entity_id,
               config.solis.capability.battery_max_charge_current_entity_id,
               config.solis.capability.battery_max_discharge_current_entity_id]
        self._source_listeners.append(async_track_state_change_event(self.hass, ids, self._changed))
        entry = self.hass.config_entries.async_get_entry(config.solar.config_entry_id)
        coordinator = getattr(entry, "runtime_data", None)
        if coordinator is not None:
            self._source_listeners.append(coordinator.async_add_listener(self.trigger))
        self.trigger()
        if self._worker is not None:
            await asyncio.shield(self._worker)

    @callback
    def _changed(self, event: Event) -> None:
        self._guard.observe(self.hass, self.config.charge_guard, self._now())
        self.trigger()

    @callback
    def trigger(self) -> None:
        if self._stopping:
            return
        self._dirty = True
        if self._worker is None or self._worker.done():
            self._worker = self.hass.async_create_task(self._run(), f"{DOMAIN} planning", eager_start=False)

    @callback
    def _inverter_report(self, verified_at: datetime | None, issue: str | None) -> None:
        """Publish native readback separately from acceptance of a planner result."""
        if self._stopping or self.data is None:
            return
        self._inverter_issue = issue
        problem = self._planning_issue or issue
        now = self._now()
        self.async_set_updated_data(replace(
            self.data, health=ControllerHealth.DEGRADED if problem else ControllerHealth.HEALTHY,
            last_error=problem, schedule_confirmed_at=verified_at,
            last_controls_read_at=now, last_healthy_at=self.data.last_healthy_at if problem else now,
            degraded_since=(self.data.degraded_since or now) if problem else None,
            actuation_message=issue or "native slot configuration read back",
        ))

    def _subscribe_dispatch(self) -> None:
        source = self.hass.states.get(self.config.tariff.import_rates_entity_id)
        entity_id = source.attributes.get("dispatch_source_entity_id") if source else None
        if entity_id == self._dispatch_id:
            return
        if self._unsubscribe_dispatch:
            self._unsubscribe_dispatch()
        self._dispatch_id = entity_id
        self._unsubscribe_dispatch = (async_track_state_change_event(self.hass, [entity_id], self._changed)
                                      if entity_id else None)

    async def _run(self) -> None:
        while self._dirty and not self._stopping:
            self._dirty = False
            started = self._now()
            schedule: Schedule = ()
            issue = None
            observed = None
            reserve = None
            next_change = None
            try:
                self._subscribe_dispatch()
                auth = self._guard.observe(self.hass, self.config.charge_guard, started)
                observed = self.inverter.observe()
                request = await planning_request(self.hass, self.config, observed, auth)
                if self._dirty:
                    continue
                reserve = forecast_reserve(request)
                result = await self.hass.async_add_executor_job(self.planner.plan, request)
                now = self._now()
                if self._dirty or settlement_start(started) != settlement_start(now):
                    self._dirty = True
                    continue
                auth = self._guard.observe(self.hass, self.config.charge_guard, now)
                schedule = _renewal_prefix(installation_schedule(result, now, auth), self._accepted, now)
                next_change = next((leg.interval.end for leg in result.schedule if leg.interval.end > now), None)
            except Exception as exc:
                issue = str(exc) or type(exc).__name__
                if not self.data or self.data.last_error != issue:
                    _LOGGER.warning("Withdrawing battery schedule: %s", issue)
            self._planning_issue = issue
            await self.inverter.install(schedule)
            self._accepted = schedule
            now = self._now()
            current = next((leg for leg in schedule if leg.interval.start <= now < leg.interval.end), None)
            power = current.forced_battery_power if current else None
            action = StrategyAction.IDLE
            if power:
                action = StrategyAction.CHEAP_CHARGE if power > 0 else StrategyAction.RESERVE_DISCHARGE
            sample = observed.battery_energy if observed else None
            battery = self.config.battery
            floor = current.target_energy if current and power is not None and power < 0 else None
            previous = self.data
            issue = issue or self._inverter_issue
            self.async_set_updated_data(Snapshot(
                now, ControllerHealth.DEGRADED if issue else ControllerHealth.HEALTHY,
                action, issue or "relaxation planner schedule accepted", None,
                battery_energy_kwh=sample.value if sample else None,
                state_of_charge_percent=sample.value * 100 / battery.capacity_kwh if sample else None,
                reserve_target_energy_kwh=reserve,
                reserve_soc_percent=reserve * 100 / battery.capacity_kwh if reserve is not None else None,
                reserve_balance_kwh=sample.value - reserve if sample and reserve is not None else None,
                control_reserve_energy_kwh=floor,
                control_reserve_balance_kwh=sample.value - floor if sample and floor is not None else None,
                control_reserve_soc_percent=floor * 100 / battery.capacity_kwh if floor is not None else None,
                telemetry_timestamp=sample.at if sample else None,
                telemetry_stale=sample is None or observed.maximum_charge_power is None,
                last_error=issue, last_healthy_at=(previous.last_healthy_at if previous else None) if issue else now,
                degraded_since=((previous.degraded_since if previous else None) or now) if issue else None,
                actuation_message="schedule accepted for reconciliation",
                charge_authorization=self._guard.diagnostics(now), accepted_schedule=schedule,
            ))
            wake = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
            if next_change and now < next_change < wake:
                wake = next_change
            if self._timer:
                self._timer()
            self._timer = async_track_point_in_utc_time(self.hass, self._wake, wake)

    @callback
    def _wake(self, now: datetime) -> None:
        self._timer = None
        self.trigger()

    async def async_stop(self) -> None:
        """Stop accepting work and await verified release of all native slots."""
        self._stopping = True
        for remove in self._source_listeners:
            remove()
        self._source_listeners.clear()
        if self._unsubscribe_dispatch:
            self._unsubscribe_dispatch()
            self._unsubscribe_dispatch = None
        if self._timer:
            self._timer()
            self._timer = None
        if self._worker and not self._worker.done():
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        await self.inverter.close()
        await self.async_shutdown()


def _renewal_prefix(desired: Schedule, previous: Schedule, now: datetime) -> Schedule:
    """Keep an equivalent active slot's expiry until its two-minute renewal window."""
    if not desired or not previous:
        return desired
    leg, old = desired[0], previous[0]
    if (old.interval.start <= now < old.interval.end and leg.interval.start <= now
            and now + timedelta(minutes=2) < old.interval.end <= leg.interval.end
            and leg.forced_battery_power == old.forced_battery_power and leg.target_energy == old.target_energy):
        return (replace(leg, interval=Interval(leg.interval.start, old.interval.end)), *desired[1:])
    return desired
