"""Event-driven planner and inverter coordination for the live integration."""

import asyncio
import logging
import time
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_point_in_utc_time, async_track_state_change_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .charge_authorization import ChargeAuthorization, ChargeGuard, settlement_start
from .config import DOMAIN, Config
from .inverters import InverterObservation
from .inverters.schedule import installation_schedule
from .inverters.solis import SolisInverter
from .inverters.solis.controls import SolisAdapter
from .live_inputs import LivePlanningRequest, forecast_reserve, planning_request
from .model import ControllerHealth, StrategyAction
from .planners import Energy, Interval, PlanningResult, RelaxationPlanner, Schedule
from .planners.operating_cost import OperatingCost
from .snapshot import PublishedInterval, Snapshot, published_schedule

_LOGGER = logging.getLogger(__name__)
PLANNING_INTERVAL = timedelta(minutes=1)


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
        self._confirmed_at: datetime | None = None
        self._last_controls_read_at: datetime | None = None
        self._accepted: Schedule = ()
        self._guard = ChargeGuard(self._now())
        self._smart_dispatches_eligible = False
        self._worker: asyncio.Task[None] | None = None
        self._search: asyncio.Task[None] | None = None
        self._result: PlanningResult[None] | None = None
        self._solar_forecast_error: str | None = None
        self._published: tuple[PublishedInterval, ...] | None = None
        self._peak_import: float | None = None
        self._margin: Decimal | None = None
        self._reserve: Decimal | None = None
        self._eligible = 0.0
        self._wake_at: datetime | None = None
        self._generation = 0
        self._validate = False
        self._withdraw: str | None = None
        self._pending = False
        self._dirty = False
        self._stopping = False
        self._source_listeners: list[CALLBACK_TYPE] = []
        self._timer: CALLBACK_TYPE | None = None
        self._dispatch_id: str | None = None
        self._unsubscribe_dispatch: CALLBACK_TYPE | None = None
        self._solar_coordinator: DataUpdateCoordinator | None = None
        self._unsubscribe_solar: CALLBACK_TYPE | None = None

    @staticmethod
    def _now() -> datetime:
        return dt_util.utcnow()

    @staticmethod
    def _monotonic() -> float:
        return time.monotonic()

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
        await self.inverter.install(())
        self.trigger()
        if self._worker is not None:
            await asyncio.shield(self._worker)

        if self._search is not None:
            await asyncio.shield(self._search)
        if self._worker is not None:
            await asyncio.shield(self._worker)

    @callback
    def _changed(self, event: Event) -> None:
        qualified = self._guard.qualified
        self._observe_authorization(self._now())
        entity = event.data["entity_id"]
        guard = self.config.charge_guard
        if entity not in (guard.ev_power_entity_id, guard.intelligent_state_entity_id,
                          guard.dispatches_retrieved_entity_id):
            state = event.data.get("new_state")
            if state is None or state.state in ("unknown", "unavailable"):
                self._withdraw = f"required entity is unavailable: {entity}"
                self._generation += 1
            if entity in (self.config.tariff.import_rates_entity_id, self.config.tariff.export_rates_entity_id,
                          self._dispatch_id):
                self._validate = True
        elif qualified == self._guard.qualified and self._monotonic() < self._eligible:
            self._dirty = True
            return
        self._dirty = True
        self._queue()

    def _observe_authorization(self, now: datetime) -> ChargeAuthorization:
        authorization = self._guard.observe(self.hass, self.config.charge_guard, now)
        if authorization.smart_dispatches_eligible != self._smart_dispatches_eligible:
            self._smart_dispatches_eligible = authorization.smart_dispatches_eligible
            self._generation += 1
            self._eligible = 0.0
            self._dirty = True
        return authorization

    @callback
    def trigger(self) -> None:
        """Revalidate forecast inputs and request the next eligible search."""
        self._validate = self._dirty = True
        self._queue()

    def _queue(self) -> None:
        if self._stopping:
            return
        self._pending = True
        if self._worker is None or self._worker.done():
            self._worker = self.hass.async_create_task(self._run(), f"{DOMAIN} coordination", eager_start=False)

    @callback
    def _inverter_report(self, verified_at: datetime | None, issue: str | None,
                         controls_reported_at: datetime | None) -> None:
        """Publish native readback separately from acceptance of a planner result."""
        if self._stopping:
            return
        self._confirmed_at = verified_at
        self._last_controls_read_at = controls_reported_at or self._last_controls_read_at
        self._inverter_issue = issue
        if self.data is None:
            return
        problem = self._planning_issue or issue
        now = self._now()
        self.async_set_updated_data(replace(
            self.data, health=ControllerHealth.DEGRADED if problem else ControllerHealth.HEALTHY,
            last_error=problem, schedule_confirmed_at=verified_at,
            last_controls_read_at=self._last_controls_read_at, last_healthy_at=self.data.last_healthy_at if problem else now,
            degraded_since=(self.data.degraded_since or now) if problem else None,
            actuation_message=issue or "native slot configuration read back",
        ))

    def _subscribe_solar(self) -> None:
        entry = self.hass.config_entries.async_get_entry(self.config.solar.config_entry_id)
        coordinator = getattr(entry, "runtime_data", None)
        if coordinator is self._solar_coordinator:
            return
        if self._unsubscribe_solar:
            self._unsubscribe_solar()
        self._solar_coordinator = coordinator
        self._unsubscribe_solar = coordinator.async_add_listener(self.trigger) if coordinator else None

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
        while self._pending and not self._stopping:
            self._pending = False
            now = self._now()
            auth = self._observe_authorization(now)
            validate, self._validate = self._validate, False
            observed = None
            due = self._dirty and self._monotonic() >= self._eligible and (
                self._search is None or self._search.done())
            if due:
                self._dirty = False
            try:
                observed = self.inverter.observe()
                if self._withdraw:
                    issue, self._withdraw = self._withdraw, None
                    self._pending = self._dirty = True
                    raise ValueError(issue)
                if (observed.battery_energy is None or observed.maximum_charge_power is None
                        or observed.maximum_discharge_power is None or observed.charge_targets is None
                        or observed.discharge_targets is None):
                    raise ValueError("fresh inverter energy, power limits and installable targets are required")
                if validate or due:
                    self._subscribe_solar()
                    self._subscribe_dispatch()
                    generation = self._generation
                    request = await planning_request(self.hass, self.config, observed, auth)
                    if due and generation == self._generation and not self._withdraw:
                        self._search = self.hass.async_create_task(
                            self._optimise(request, generation), f"{DOMAIN} planning", eager_start=False)
            except Exception as exc:
                self._invalidate(exc)
            try:
                await self._apply(observed)
            finally:
                self._schedule_wake()

    def _invalidate(self, exc: Exception) -> None:
        self._generation += 1
        self._result = None
        self._solar_forecast_error = None
        self._published = None
        self._peak_import = None
        self._margin = None
        self._reserve = None
        issue = str(exc) or type(exc).__name__
        if issue != self._planning_issue:
            _LOGGER.warning("Withdrawing battery schedule: %s", issue)
        self._planning_issue = issue

    def _search_started(self, started: float) -> None:
        self._eligible = started + PLANNING_INTERVAL.total_seconds()
        if not self._stopping:
            self._schedule_wake()

    async def _optimise(self, request: LivePlanningRequest, generation: int) -> None:
        loop = asyncio.get_running_loop()

        def search() -> PlanningResult[None]:
            loop.call_soon_threadsafe(self._search_started, self._monotonic())
            return self.planner.plan(request)

        try:
            result = await self.hass.async_add_executor_job(search)
            now = self._now()
            self._observe_authorization(now)
            if generation == self._generation and settlement_start(result.generated_at) == settlement_start(now):
                params = request.simulator_params
                self._published = published_schedule(result.schedule, params.forecast, params.grid_charging_windows)
                self._result = result
                self._solar_forecast_error = request.solar_forecast_error
                self._peak_import = float(OperatingCost(request).peak_import(result.simulation))
                self._margin = request.margin_energy_at(request.simulator_params.horizon.start)
                self._reserve = forecast_reserve(request)
                self._planning_issue = None
            else:
                self._dirty = True
        except Exception as exc:
            if generation == self._generation:
                self._invalidate(exc)
        finally:
            self._queue()

    async def _apply(self, observed: InverterObservation | None) -> None:
        now = self._now()
        auth = self._guard.observe(self.hass, self.config.charge_guard, now)
        if self._result and self._result.generated_at > now:
            self._invalidate(ValueError("planning clock moved before the cached forecast"))
            self._dirty = True
        schedule = (_renewal_prefix(installation_schedule(self._result, now, auth), self._accepted, now)
                    if self._result else ())
        issue, reserve = self._planning_issue, self._reserve
        if self._result is None and issue is None:
            return
        if schedule != self._accepted:
            self._confirmed_at = None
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
        reason = "relaxation planner schedule accepted"
        if self._solar_forecast_error:
            reason = f"{reason} using 0 PV ({self._solar_forecast_error})"
        self.async_set_updated_data(Snapshot(
            now, ControllerHealth.DEGRADED if issue else ControllerHealth.HEALTHY,
            action, issue or reason, None,
            battery_energy_kwh=sample.value if sample else None,
            state_of_charge_percent=sample.value * 100 / battery.capacity_kwh if sample else None,
            reserve_margin_kwh=self._margin, forecast_peak_import_kwh=self._peak_import,
            usage_profile_fit_date=self.hass.data.get("house_battery_control_profile_fit_date"),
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
            last_controls_read_at=self._last_controls_read_at,
            schedule_confirmed_at=self._confirmed_at,
            actuation_message=self._inverter_issue or (
                "native slot configuration read back" if self._confirmed_at else "schedule accepted for reconciliation"
            ),
            charge_authorization=self._guard.diagnostics(now), installed_schedule=schedule,
            full_schedule=self._published,
            plan_generated_at=self._result.generated_at if self._result else None,
        ))

    def _schedule_wake(self) -> None:
        now = self._now()
        deadlines = [now.replace(second=0, microsecond=0) + timedelta(minutes=1)]
        remaining = self._eligible - self._monotonic()
        if remaining > 0:
            deadlines.append(now + timedelta(seconds=remaining))
        if self._published:
            deadlines.extend(leg.interval.end for leg in self._published if leg.interval.end > now)
        deadlines.extend(leg.interval.end for leg in self._accepted if leg.interval.end > now)
        wake = min(deadlines)
        if self._timer and self._wake_at is not None and now < self._wake_at <= wake:
            return
        if self._timer:
            self._timer()
        self._wake_at = wake
        self._timer = async_track_point_in_utc_time(self.hass, self._wake, wake)

    @callback
    def _wake(self, now: datetime) -> None:
        self._timer = None
        self._dirty = True
        self._queue()

    async def async_stop(self) -> None:
        """Stop accepting work and await verified release of all native slots."""
        self._stopping = True
        for remove in self._source_listeners:
            remove()
        self._source_listeners.clear()
        if self._unsubscribe_solar:
            self._unsubscribe_solar()
            self._unsubscribe_solar = None
            self._solar_coordinator = None
        if self._unsubscribe_dispatch:
            self._unsubscribe_dispatch()
            self._unsubscribe_dispatch = None
        if self._timer:
            self._timer()
            self._timer = None
        if self._worker and not self._worker.done():
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        if self._search and not self._search.done():
            self._search.cancel()
            await asyncio.gather(self._search, return_exceptions=True)
        await self.inverter.close()
        await self.async_shutdown()


def _renewal_prefix(desired: Schedule, previous: Schedule, now: datetime) -> Schedule:
    """Renew equivalent active and prearmed instructions only near their existing expiry."""
    prefix = []
    for leg in desired:
        for old in previous:
            same_start = old.interval.start == leg.interval.start or max(old.interval.start, leg.interval.start) <= now
            if (same_start and old.forced_battery_power == leg.forced_battery_power
                    and old.target_energy == leg.target_energy
                    and now + timedelta(minutes=2) < old.interval.end < leg.interval.end):
                leg = replace(leg, interval=Interval(leg.interval.start, old.interval.end))
                break
        prefix.append(leg)
    return tuple(prefix)
