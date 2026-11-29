"""Published house battery controller state."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .planners.types import Schedule
from .model import ControllerHealth, CycleState, StrategyAction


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
    full_schedule: Schedule | None = None
    plan_generated_at: datetime | None = None
