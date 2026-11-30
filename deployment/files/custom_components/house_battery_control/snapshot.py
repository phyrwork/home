"""Published house battery controller state."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .planners.types import ForecastInterval, GridChargingWindow, Interval, Schedule, ScheduleInterval, TariffClassification
from .model import ControllerHealth, CycleState, StrategyAction


@dataclass(frozen=True, slots=True)
class PublishedInterval(ScheduleInterval):
    """A planned interval annotated with the source of grid-charging permission."""

    charging_basis: str | None = None
    """Dashboard label from the forecast used for this plan."""


def published_schedule(schedule: Schedule, forecast: tuple[ForecastInterval, ...],
                       windows: tuple[GridChargingWindow, ...]) -> tuple[PublishedInterval, ...]:
    """Split charge instructions only where their published basis changes."""
    published = []
    for leg in schedule:
        start, end = leg.interval.start, leg.interval.end
        power, target = leg.forced_battery_power, leg.target_energy
        if power is None or power <= 0:
            published.append(PublishedInterval(leg.interval, power, target))
            continue
        boundaries = {start, end}
        for row in (*forecast, *windows):
            boundaries.update(t for t in (row.interval.start, row.interval.end) if start < t < end)
        times = sorted(boundaries)
        segments: list[PublishedInterval] = []
        for left, right in zip(times, times[1:]):
            tariff = next((r.import_tariff for r in forecast if r.interval.start <= left < r.interval.end), None)
            window = next((w for w in windows if w.interval.start <= left < w.interval.end), None)
            basis = None
            if tariff is TariffClassification.STATIC_OFF_PEAK:
                basis = "static off-peak"
            elif tariff is TariffClassification.DYNAMIC_OFF_PEAK and window is not None:
                basis = "validated dynamic off-peak" if window.confirmed else "scheduled dynamic off-peak"
            if segments and segments[-1].charging_basis == basis:
                left = segments.pop().interval.start
            segments.append(PublishedInterval(Interval(left, right), power, target, basis))
        published.extend(segments)
    return tuple(published)


@dataclass(frozen=True, slots=True)
class Snapshot:
    heartbeat_at: datetime
    health: ControllerHealth
    action: StrategyAction
    reason: str
    cycle_state: CycleState | None
    cycle_deadline: datetime | None = None
    charge_lease_deadline: datetime | None = None
    reserve_soc_percent: Decimal | None = None
    battery_energy_kwh: Decimal | None = None
    usage_profile_fit_date: str | None = None
    forecast_peak_import_kwh: float | None = None
    reserve_margin_kwh: Decimal | None = None
    reserve_target_energy_kwh: Decimal | None = None
    reserve_balance_kwh: Decimal | None = None
    control_reserve_soc_percent: Decimal | None = None
    control_reserve_energy_kwh: Decimal | None = None
    control_reserve_balance_kwh: Decimal | None = None
    state_of_charge_percent: Decimal | None = None
    battery_power_kw: Decimal | None = None
    current_cheap_window: str | None = None
    next_cheap_window: str | None = None
    last_healthy_at: datetime | None = None
    last_error: str | None = None
    actuation_message: str | None = None
    degraded_since: datetime | None = None
    telemetry_timestamp: datetime | None = None
    telemetry_stale: bool = True
    last_controls_read_at: datetime | None = None
    schedule_confirmed_at: datetime | None = None
    pending_operation: str | None = None
    attempt: int | None = None
    next_retry_at: datetime | None = None
    charge_authorization: dict[str, object] | None = None
    installed_schedule: Schedule | None = None
    full_schedule: tuple[PublishedInterval, ...] | None = None
    plan_generated_at: datetime | None = None
