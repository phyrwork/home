"""Translate Home Assistant forecasts and inverter observations into planner inputs."""

import json
import logging
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import planner as sources
from .charge_authorization import ChargeAuthorization, instant, settlement_start
from .config import Config
from .inverters import InverterObservation
from .planners import (
    BatteryParameters, BatteryPolicy, EVChargeLimit, EVParameters, Efficiency, Energy,
    ForecastInterval, GridChargingWindow, Interval, PlanningRequest, Power, Price, ReserveMarginInterval,
    SimulatorParams, State, TariffClassification,
)



# Verified fit for 29 November 2026. Also covers startup without Recorder history.
_INITIAL_PROFILE = (
    tuple(map(Decimal, "0.4357 0.4405 0.4548 0.4595 0.4479 0.5109 0.3708 0.5511 0.5742 0.5733 0.5578 0.5843 0.4746 0.5423 0.4723 0.4199 0.4374 0.4879 0.8863 0.8634 0.5882 0.5751 0.4522 0.5453".split())),
    tuple(map(Decimal, "0.4273 0.4074 0.4051 0.4065 0.4289 0.5236 0.3935 0.4542 0.6012 0.5590 0.5066 0.5563 0.6135 0.5474 0.5027 0.3864 0.4498 0.4873 0.5412 0.6098 0.5486 0.4716 0.4339 0.4209".split())),
)
_PROFILE_CACHE = "house_battery_control_usage_profile"
_LOGGER = logging.getLogger(__name__)


def _fit_profile(hass: HomeAssistant, config: Config, day: date, zone: tzinfo):
    """Fit complete local days from hourly Recorder counters and house-branch power."""
    inverter = "sensor.garage_inverter_telemetry_garage_inverter_"
    tariff = config.tariff

    def supplier(entity, suffix, counter):
        return entity.removesuffix(suffix).replace("sensor.octopus_energy_", "octopus_energy:", 1) + counter

    counters = (
        supplier(tariff.import_rates_entity_id, "_fused_day_rates", "_previous_accumulative_consumption"),
        supplier(tariff.export_rates_entity_id, "_fused_export_day_rates", "_export_previous_accumulative_consumption"),
        "sensor.ev_charger_energy_meter_energy", "sensor.roof_pv_total_energy",
        inverter + "total_energy_charged", inverter + "total_energy_discharged",
    )
    branch, battery = inverter + "power_grid_total_power", inverter + "battery_power"
    start = datetime.combine(day - timedelta(days=43), time.min, zone).astimezone(UTC)
    end = datetime.combine(day - timedelta(days=1), time.min, zone).astimezone(UTC)
    stats = statistics_during_period(hass, start - timedelta(hours=1), end,
                                     {*counters, branch, battery}, "hour",
                                     {"energy": "kWh", "power": "W"}, {"mean", "sum"})
    series = {}
    for key in (*counters, branch, battery):
        field = "sum" if key in counters else "mean"
        series[key] = {int(row["start"]): row[field] for row in stats.get(key, ()) if row.get(field) is not None}
    days = defaultdict(list)
    eff_in = float(config.battery.charge_efficiency)
    eff_out = float(config.battery.discharge_efficiency)
    for stamp in range(int(start.timestamp()), int(end.timestamp()), 3600):
        if any(stamp not in series[key] for key in series) or any(stamp - 3600 not in series[key] for key in counters):
            continue
        imp, exp, ev, pv, charged, discharged = (series[k][stamp] - series[k][stamp - 3600] for k in counters)
        dc = series[battery][stamp] / 1000
        demand = imp - exp - ev + pv + eff_out * discharged - charged / eff_in
        shape = max(0., pv - series[branch][stamp] / 1000 - (dc / eff_in if dc > 0 else dc * eff_out))
        local = datetime.fromtimestamp(stamp, zone)
        days[local.date()].append((local.hour, demand, shape))
    totals = [[0.] * 24 for _ in range(2)]
    counts = [0, 0]
    for local_day, rows in days.items():
        if len(rows) != 24 or len({h for h, _, _ in rows}) != 24:
            continue
        daily = sum(value for _, value, _ in rows)
        weight = sum(shape for _, _, shape in rows)
        if min(daily, weight) <= 0:
            continue
        kind = int(local_day.weekday() >= 5)
        counts[kind] += 1
        for hour, _, shape in rows:
            totals[kind][hour] += daily * shape / weight
    if not all(counts):
        raise ValueError("insufficient complete weekday and weekend history")
    profiles = tuple(tuple(Decimal(str(round(v / count, 4))) for v in hours)
                     for hours, count in zip(totals, counts))
    _LOGGER.info("Usage profile fitted from %s weekdays and %s weekend days", *counts)
    return profiles


async def _usage_profile(hass: HomeAssistant, config: Config, now: datetime, zone: tzinfo):
    """Refresh once per local day on the Recorder executor, retaining a usable fit on failure."""
    day = now.astimezone(zone).date()
    retry, profile = hass.data.get(_PROFILE_CACHE, (now, _INITIAL_PROFILE))
    if now >= retry:
        try:
            profile = await get_instance(hass).async_add_executor_job(_fit_profile, hass, config, day, zone)
            hass.data["house_battery_control_profile_fit_date"] = day.isoformat()
            retry = datetime.combine(day + timedelta(days=1), time.min, zone).astimezone(UTC)
        except Exception:
            _LOGGER.warning("Usage profile refresh unavailable; retaining last fit and retrying in one hour", exc_info=True)
            retry = now + timedelta(hours=1)
        hass.data[_PROFILE_CACHE] = retry, profile
    return profile


def _reserve_margin(params: SimulatorParams, configured: Decimal,
                    discharge_power_limit: Power) -> tuple[ReserveMarginInterval, ...]:
    """Build a flat margin and linear taper before each forecast static opening."""
    horizon = params.horizon
    rate = discharge_power_limit / params.battery_parameters.discharge_efficiency
    ticks = int((configured * 3_600_000_000 / rate).to_integral_value())
    full = Energy(configured)
    cursor = horizon.start
    rows = []
    previous_static = False
    for row in params.forecast:
        opening = row.interval.start
        static = row.import_tariff is TariffClassification.STATIC_OFF_PEAK
        if static and not previous_static and opening > cursor and ticks:
            start = max(cursor, opening - timedelta(microseconds=ticks))
            if cursor < start:
                rows.append(ReserveMarginInterval(Interval(cursor, start), full, full))
            initial = Energy(min(configured, sources._hours(start, opening) * rate))
            rows.append(ReserveMarginInterval(Interval(start, opening), initial, Energy(Decimal(0))))
            cursor = opening
        previous_static = static
    rows.append(ReserveMarginInterval(Interval(cursor, horizon.end), full, full))
    return tuple(rows)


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


def _base_peak_price(buy: sources.AdjustedRateInterval,
                     imports: Sequence[sources.AdjustedRateInterval]) -> Decimal:
    """Recover the commissioned two-rate tariff's peak price from unadjusted rows."""
    candidates = [
        row for row in imports if row.tariff == buy.tariff and not row.is_intelligent_adjusted
        and row.classification is sources.CheapClassification.NOT_CHEAP
        and ChargeAuthorization(buy.start).authorized_until(row.start) is None
    ]
    prices = {row.import_price for row in candidates if row.source_event == buy.source_event}
    if not prices:
        prices = {row.import_price for row in candidates}
    if len(prices) != 1:
        raise ValueError("cannot recover an unambiguous base peak import price from fused rates")
    return prices.pop()


@dataclass(frozen=True, slots=True, kw_only=True)
class LivePlanningRequest(PlanningRequest[None]):
    solar_forecast_error: str | None = None


async def planning_request(hass: HomeAssistant, config: Config, observation: InverterObservation,
                           authorization: ChargeAuthorization) -> LivePlanningRequest:
    """Build a common, trusted forecast through the next twenty-four hours of published rates."""
    now = instant(authorization.now)
    battery = config.battery
    if (observation.battery_energy is None or observation.maximum_charge_power is None
            or observation.maximum_discharge_power is None or observation.charge_targets is None
            or observation.discharge_targets is None):
        raise ValueError("fresh inverter energy, power limits and installable targets are required")
    charge_power = observation.maximum_charge_power
    discharge_power = observation.maximum_discharge_power
    if battery.planning_charge_power_kw is not None:
        charge_power = min(charge_power, Power(battery.planning_charge_power_kw))
    if battery.planning_discharge_power_kw is not None:
        discharge_power = min(discharge_power, Power(battery.planning_discharge_power_kw))
    equipment = BatteryParameters(
        Energy(battery.capacity_kwh), Energy(battery.minimum_energy_kwh),
        charge_power, discharge_power,
        Efficiency(battery.charge_efficiency), Efficiency(battery.discharge_efficiency),
        observation.charge_targets, observation.discharge_targets,
    )
    imported = sources._state(hass, config.tariff.import_rates_entity_id)
    exported = sources._state(hass, config.tariff.export_rates_entity_id)
    imports = sources.parse_fused_import_rates(sources._attribute(imported, "rates"))
    exports = sources.parse_fused_export_rates(sources._attribute(exported, "rates"))
    if not imports or not exports:
        raise ValueError("empty tariff forecast")
    end = min(now + timedelta(hours=24), instant(imports[-1].end), instant(exports[-1].end))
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
    periods, smart = (), ()
    if authorization.smart_dispatches_eligible:
        periods, smart = _dispatch_intervals(sources._state(hass, dispatch.source).attributes, horizon)
    zone = dt_util.get_time_zone(hass.config.time_zone)
    if zone is None:
        raise ValueError("unknown Home Assistant timezone")
    load = sources.forecast_load(now=now, horizon_end=end, timezone=zone,
                                 profiles=await _usage_profile(hass, config, now, zone))
    solar_forecast_error = None
    try:
        solar = await sources.solar_forecast(hass, config.solar.config_entry_id, now)
    except ValueError as exc:
        solar_forecast_error = str(exc)
        solar = ()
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
        scheduled_smart = any(
            period.start < settlement + timedelta(minutes=30) and settlement < period.end for period in smart
        )
        expected_cheap = scheduled_smart and (settlement >= next_period or buy.is_intelligent_adjusted)
        static = ChargeAuthorization(now).authorized_until(left) is not None
        confirmed = authorization.authorized_until(left) is not None
        future_dispatch = left >= next_period and expected_smart
        tariff = TariffClassification.PEAK
        price = buy.import_price
        if static:
            tariff = TariffClassification.STATIC_OFF_PEAK
        elif confirmed or expected_cheap:
            tariff = TariffClassification.DYNAMIC_OFF_PEAK
            price = buy.event_minimum
        elif buy.is_intelligent_adjusted:
            price = _base_peak_price(buy, imports)
        if confirmed or future_dispatch:
            windows.append(GridChargingWindow(interval, confirmed))
        period = sources.TimeInterval(left, right)
        rows.append(ForecastInterval(
            interval, Energy(sources.prorated_energy(period, solar, required=False)),
            Energy(sources.prorated_energy(period, load, required=True)),
            Price(price), Price(sell.export_price), tariff,
        ))
    params = SimulatorParams(
        horizon, equipment, tuple(rows), tuple(windows),
        EVParameters(Energy(Decimal(63)), Efficiency(Decimal(".95"))) if periods else None,
        Power(Decimal("7.4")), periods, EVChargeLimit.UNLIMITED,
    )
    return LivePlanningRequest(params, State(observation.battery_energy), None,
                               BatteryPolicy(Price(sources.BATTERY_CYCLE_COST_PER_KWH)),
                               reserve_margin=_reserve_margin(
                                   params, battery.reserve_margin_kwh, observation.maximum_discharge_power,
                               ),
                               solar_forecast_error=solar_forecast_error)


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
        reserve_margin_kwh=request.margin_energy_at(request.simulator_params.horizon.start), charge_efficiency=battery.charge_efficiency,
        discharge_efficiency=battery.discharge_efficiency, maximum_charge_power_kw=battery.maximum_charge_power,
        maximum_discharge_power_kw=battery.maximum_discharge_power,
    ).reserve_energy_kwh
