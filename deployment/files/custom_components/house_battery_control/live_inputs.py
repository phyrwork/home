"""Translate Home Assistant forecasts and inverter observations into planner inputs."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import planner as sources
from .charge_authorization import ChargeAuthorization, instant, settlement_start
from .config import Config
from .inverters import InverterObservation
from .planners import (
    BatteryParameters, BatteryPolicy, EVChargeLimit, EVParameters, Efficiency, Energy,
    ForecastInterval, GridChargingWindow, Interval, PlanningRequest, Power, Price,
    SimulatorParams, State, TariffClassification,
)


def _dispatch_intervals(
    attributes: Mapping[str, object], horizon: Interval,
) -> tuple[tuple[Interval, ...], tuple[Interval, ...]]:
    """Return expected home charger demand and smart-dispatch intervals respectively."""
    charging = []
    smart = []
    for field in ("planned_dispatches", "started_dispatches"):
        entries = attributes.get(field, ())
        if isinstance(entries, str):
            entries = json.loads(entries)
        if not isinstance(entries, Sequence):
            raise ValueError(f"invalid Octopus {field}")
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise ValueError(f"invalid Octopus {field} interval")
            start = instant(sources._parse_datetime(entry.get("start"), "dispatch start"))
            end = instant(sources._parse_datetime(entry.get("end"), "dispatch end"))
            if start >= end:
                raise ValueError("invalid dispatch duration")
            if field == "started_dispatches":
                end = min(end, settlement_start(horizon.start) + timedelta(minutes=30))
            left, right = max(start, horizon.start), min(end, horizon.end)
            if left < right:
                interval = Interval(left, right)
                charging.append(interval)
                source = entry.get("source")
                if source is None or str(source).lower() in ("smart", "smart-charge"):
                    smart.append(interval)
    return _merge(charging), _merge(smart)


def _merge(periods: Sequence[Interval]) -> tuple[Interval, ...]:
    merged: list[Interval] = []
    for period in sorted(periods, key=lambda item: item.start):
        if merged and period.start <= merged[-1].end:
            merged[-1] = Interval(merged[-1].start, max(merged[-1].end, period.end))
        else:
            merged.append(period)
    return tuple(merged)


async def planning_request(hass: HomeAssistant, config: Config, observation: InverterObservation,
                           authorization: ChargeAuthorization) -> PlanningRequest[None]:
    """Build a common, trusted forecast through the next twelve hours of published rates."""
    now = instant(authorization.now)
    battery = config.battery
    if (observation.battery_energy is None or observation.maximum_charge_power is None
            or observation.maximum_discharge_power is None or observation.charge_targets is None
            or observation.discharge_targets is None):
        raise ValueError("fresh inverter energy, power limits and installable targets are required")
    equipment = BatteryParameters(
        Energy(battery.capacity_kwh), Energy(battery.minimum_energy_kwh),
        observation.maximum_charge_power, observation.maximum_discharge_power,
        Efficiency(battery.charge_efficiency), Efficiency(battery.discharge_efficiency),
        observation.charge_targets, observation.discharge_targets,
    )
    imported = sources._state(hass, config.tariff.import_rates_entity_id)
    exported = sources._state(hass, config.tariff.export_rates_entity_id)
    imports = sources.parse_fused_import_rates(sources._attribute(imported, "rates"))
    exports = sources.parse_fused_export_rates(sources._attribute(exported, "rates"))
    if not imports or not exports:
        raise ValueError("empty tariff forecast")
    end = min(now + timedelta(hours=12), instant(imports[-1].end), instant(exports[-1].end))
    dispatch = sources._dispatch_source(imported)
    coverage = sources.evaluate_trusted_import_rates(
        import_rates=imports, start=now, end=end, now=now, dispatch_source=dispatch,
        import_source=sources._rate_source(imported, "rate_source_entity_id", "rate_source_last_retrieved"),
    )
    if coverage.coverage_status is not sources.CoverageStatus.COMPLETE:
        raise ValueError(", ".join(coverage.issues))
    export_status, issues = sources.export_coverage(
        exports, now, end, now,
        sources._rate_source(exported, "rate_source_entity_id", "rate_source_last_retrieved"),
    )
    if export_status is not sources.CoverageStatus.COMPLETE:
        raise ValueError(", ".join(issues))
    horizon = Interval(now, end)
    periods, smart = _dispatch_intervals(sources._state(hass, dispatch.source).attributes, horizon)
    zone = dt_util.get_time_zone(hass.config.time_zone)
    if zone is None:
        raise ValueError("unknown Home Assistant timezone")
    load = sources.forecast_load(now=now, horizon_end=end, timezone=zone)
    solar = await sources.solar_forecast(hass, config.solar.config_entry_id, now)
    boundaries = {now, end}
    for interval in (*imports, *exports, *periods, *smart, *(item.interval for item in (*load, *solar))):
        boundaries.update(t for t in (instant(interval.start), instant(interval.end)) if now < t < end)
    next_period = settlement_start(now) + timedelta(minutes=30)
    boundary = next_period
    while boundary < end:
        boundaries.add(boundary)
        boundary += timedelta(minutes=30)
    times = sorted(boundaries)
    rows = []
    windows = []
    for left, right in zip(times, times[1:]):
        interval = Interval(left, right)
        buy = next(rate for rate in imports if rate.start <= left < rate.end)
        sell = next(rate for rate in exports if rate.start <= left < rate.end)
        expected_smart = any(period.start <= left < period.end for period in smart)
        settlement = settlement_start(left)
        expected_cheap = settlement >= next_period and any(
            period.start < settlement + timedelta(minutes=30) and settlement < period.end for period in smart
        )
        static = ChargeAuthorization(now).authorized_until(left) is not None
        confirmed = authorization.authorized_until(left) is not None
        future_dispatch = left >= next_period and expected_smart
        tariff = TariffClassification.PEAK
        if static:
            tariff = TariffClassification.STATIC_OFF_PEAK
        elif confirmed or expected_cheap or buy.classification is sources.CheapClassification.BONUS_CHEAP:
            tariff = TariffClassification.DYNAMIC_OFF_PEAK
        if confirmed or future_dispatch:
            windows.append(GridChargingWindow(interval, confirmed))
        period = sources.TimeInterval(left, right)
        rows.append(ForecastInterval(
            interval, Energy(sources.prorated_energy(period, solar, required=False)),
            Energy(sources.prorated_energy(period, load, required=True)),
            Price(buy.event_minimum if not static and (expected_cheap or confirmed) else buy.import_price),
            Price(sell.export_price), tariff,
        ))
    params = SimulatorParams(
        horizon, equipment, tuple(rows), tuple(windows),
        EVParameters(Energy(Decimal(63)), Efficiency(Decimal(".95"))) if periods else None,
        Power(Decimal("7.4")), periods, EVChargeLimit.UNLIMITED,
    )
    return PlanningRequest(params, State(observation.battery_energy), None,
                           BatteryPolicy(Energy(battery.reserve_margin_kwh), Price(sources.BATTERY_CYCLE_COST_PER_KWH)))


def forecast_reserve(request: PlanningRequest[None]) -> Decimal | None:
    """Calculate the existing household reserve diagnostic over the available forecast."""
    params = request.simulator_params
    battery = params.battery_parameters
    intervals = []
    previous_static = False
    for row in params.forecast:
        static = row.import_tariff is TariffClassification.STATIC_OFF_PEAK
        if static and not previous_static and intervals:
            break
        previous_static = static
        intervals.append(sources.ReserveInputInterval(
            sources.TimeInterval(row.interval.start, row.interval.end), row.house_consumption, row.pv_generation,
            sources.CheapClassification.STANDARD_CHEAP if static else sources.CheapClassification.NOT_CHEAP,
        ))
    return sources.plan_reserve(
        intervals=intervals, capacity_kwh=battery.battery_capacity, minimum_energy_kwh=battery.minimum_energy,
        reserve_margin_kwh=request.battery_policy.reserve_margin, charge_efficiency=battery.charge_efficiency,
        discharge_efficiency=battery.discharge_efficiency, maximum_charge_power_kw=battery.maximum_charge_power,
        maximum_discharge_power_kw=battery.maximum_discharge_power,
    ).reserve_energy_kwh
