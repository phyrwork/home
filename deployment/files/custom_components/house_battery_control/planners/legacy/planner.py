"""First-decision policy of the existing full-SOC cycling strategy."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum

from ..errors import PlanningRequestError
from ..simulator import Simulator, _limit_time
from ..types import (
    Energy, Interval, Observation, PlanningRequest, PlanningResult, Power, Schedule, ScheduleInterval,
    SimulatedInterval,
    SimulatorParams, TariffClassification,
)


class CyclePhase(Enum):
    """Direction of the active full-SOC cycle leg."""

    DISCHARGING = "discharging"
    RECHARGING = "recharging"


@dataclass(frozen=True, slots=True)
class CycleProgress:
    """Active cycle leg retained across planning requests."""

    phase: CyclePhase
    """Leg currently selected by the strategy."""

    ends_at: datetime
    """UTC deadline for this leg."""

    def __post_init__(self) -> None:
        if self.ends_at.utcoffset() is None:
            raise ValueError("cycle deadline must be timezone-aware")
        object.__setattr__(self, "ends_at", self.ends_at.astimezone(timezone.utc))


@dataclass(frozen=True, slots=True)
class CycleMemory:
    """Continuation state carried by the existing strategy's planning result."""

    cycle: CycleProgress | None
    """Active cycle leg, or None outside a cycle."""

    last_cycle_observation_at: datetime | None
    """Device observation last used to enter cycle discharge."""


def cycle_candidates(
    progress: CycleProgress, now: datetime, duration: timedelta, above_floor: bool,
) -> Iterator[CycleProgress]:
    """Yield the active and successor phases in legacy evaluation order.

    A discharge that reaches its floor early may arm the recharge for its
    original start time. A missed phase is never restarted from the wall clock.
    """
    deadline = progress.ends_at
    if now < deadline and (progress.phase is CyclePhase.RECHARGING or above_floor):
        yield progress
    if now < deadline + duration:
        successor = CyclePhase.RECHARGING if progress.phase is CyclePhase.DISCHARGING else CyclePhase.DISCHARGING
        yield CycleProgress(successor, deadline + duration)


@dataclass(frozen=True, slots=True)
class FirstDecision:
    """Controls chosen at the observation time and their continuation state."""

    schedule: Schedule
    """Effective controls, including an adjacent cycle leg when one can be armed."""

    state: CycleMemory
    """Continuation state after this decision."""


def _reserve(request: PlanningRequest[CycleMemory], now: datetime) -> tuple[datetime, Energy]:
    """Reverse-plan household reserve through the next static refill boundary."""
    params = request.simulator_params
    battery = params.battery_parameters
    end = min(params.horizon.end, now + timedelta(hours=23, minutes=59))
    static = TariffClassification.STATIC_OFF_PEAK
    previous_static = False
    for row in params.forecast:
        if row.import_tariff is static and not previous_static and row.interval.start > now:
            end = min(end, row.interval.start)
            break
        previous_static = row.import_tariff is static
    rounded = end.replace(second=0, microsecond=0)
    if rounded > now:
        end = rounded
    floor = battery.minimum_energy + request.battery_policy.reserve_margin
    required = floor
    for row in reversed(params.forecast):
        left = max(now, row.interval.start)
        right = min(end, row.interval.end)
        if left >= right:
            continue
        micros = (right - left) // timedelta(microseconds=1)
        hours = Decimal(micros) / 3_600_000_000
        if row.import_tariff is static:
            required = max(floor, required - battery.maximum_charge_power * hours * battery.charge_efficiency)
        else:
            duration = (row.interval.end - row.interval.start) // timedelta(microseconds=1)
            deficit = max(Decimal(0), row.house_consumption - row.pv_generation) * micros / duration
            if deficit > battery.maximum_discharge_power * hours:
                raise PlanningRequestError("forecast demand exceeds battery power")
            required += deficit / battery.discharge_efficiency
        if required > battery.battery_capacity:
            raise PlanningRequestError("required household reserve exceeds battery capacity")
    target = battery.discharge_targets.at_least(Energy(max(required, battery.battery_capacity / 10)))
    if target is None:
        raise PlanningRequestError("no installable reserve target")
    return end, target


def _permission_end(params: SimulatorParams, start: datetime) -> datetime:
    """Return the end of confirmed contiguous permission from start."""
    end = start
    for window in params.grid_charging_windows:
        if window.confirmed and window.interval.start <= end < window.interval.end:
            end = window.interval.end
    return end


def first_decision(request: PlanningRequest[CycleMemory], cycle_phase_duration: timedelta) -> FirstDecision:
    """Choose the legacy strategy's immediate controls without advancing the simulation.

    Args:
        request: Observations, forecast, equipment limits and previous result.
        cycle_phase_duration: Configured length of each discharge or recharge leg.
    """
    previous = request.previous_result.state if request.previous_result else CycleMemory(None, None)
    return _decide(request, cycle_phase_duration, request.simulator_params.horizon.start,
                   request.state.battery_energy, previous)


def _decide(
    request: PlanningRequest[CycleMemory], cycle_phase_duration: timedelta, now: datetime,
    energy: Observation[Energy], previous: CycleMemory,
) -> FirstDecision:
    """Evaluate the strategy at an observed or projected battery state."""
    if cycle_phase_duration <= timedelta(0):
        raise ValueError("cycle_phase_duration must be positive")
    params = request.simulator_params
    battery = params.battery_parameters
    gate = previous.last_cycle_observation_at
    reserve_end, reserve = _reserve(request, now)
    full = battery.charge_targets.at_most(battery.battery_capacity)
    if full is None:
        raise PlanningRequestError("no installable charge target")

    cheap_end = phase_end = now
    classification = None
    for row in params.forecast:
        if row.interval.end <= now:
            continue
        margin = (row.export_price * battery.discharge_efficiency
                  - row.import_price / battery.charge_efficiency - request.battery_policy.cycle_cost)
        if not row.import_tariff.is_off_peak or margin <= 0:
            break
        if classification is None:
            classification = row.import_tariff
            phase_end = row.interval.end
        elif (classification is TariffClassification.STATIC_OFF_PEAK
              and row.import_tariff is classification and phase_end == row.interval.start):
            phase_end = row.interval.end
        cheap_end = min(params.horizon.end, row.interval.end)
        if cheap_end == params.horizon.end:
            break

    def control(start: datetime, end: datetime, phase: CyclePhase) -> ScheduleInterval:
        """Translate an effective leg into its installable power and target."""
        if phase is CyclePhase.DISCHARGING:
            return ScheduleInterval(Interval(start, end), Power(battery.maximum_discharge_power.copy_negate()), reserve)
        return ScheduleInterval(Interval(start, end), battery.maximum_charge_power, full)

    def cycle(phase: CyclePhase, start: datetime, observation: datetime | None) -> FirstDecision | None:
        """Retain the phase deadline and require room and permission for recharge."""
        end = start + cycle_phase_duration
        effective_start = max(start, now)
        if effective_start >= end or end > cheap_end:
            return None
        following_end = end + cycle_phase_duration
        legs = []
        if start > now:
            legs.append(ScheduleInterval(Interval(now, start), None))
        legs.append(control(effective_start, end, phase))
        if phase is CyclePhase.DISCHARGING:
            if following_end > cheap_end or _permission_end(params, end) < following_end:
                return None
            legs.append(control(end, following_end, CyclePhase.RECHARGING))
        else:
            if _permission_end(params, effective_start) < end:
                return None
            recharge_end = following_end + cycle_phase_duration
            if recharge_end <= cheap_end and _permission_end(params, following_end) >= recharge_end:
                legs.append(control(end, following_end, CyclePhase.DISCHARGING))
        return FirstDecision(tuple(legs), CycleMemory(CycleProgress(phase, end), observation))

    progress = previous.cycle
    if progress is not None and now < cheap_end:
        for candidate in cycle_candidates(progress, now, cycle_phase_duration, energy.value > reserve):
            entering_discharge = candidate != progress and candidate.phase is CyclePhase.DISCHARGING
            continued = cycle(candidate.phase, candidate.ends_at - cycle_phase_duration,
                              energy.at if entering_discharge else gate)
            if continued:
                return continued

    ordinary = CycleMemory(None, gate)
    charge_end = min(phase_end, cheap_end, _permission_end(params, now))
    if charge_end > now and energy.value < full:
        return FirstDecision((control(now, charge_end, CyclePhase.RECHARGING),), ordinary)
    if energy.value == battery.battery_capacity and (gate is None or energy.at > gate):
        started = cycle(CyclePhase.DISCHARGING, now.replace(second=0, microsecond=0), energy.at)
        if started:
            return started
    if energy.value > reserve + battery.battery_capacity * Decimal(".02"):
        return FirstDecision((control(now, reserve_end, CyclePhase.DISCHARGING),), ordinary)
    return FirstDecision((ScheduleInterval(Interval(now, reserve_end), None),), ordinary)


def _strategy_event(
    request: PlanningRequest[CycleMemory], row: SimulatedInterval, decision: FirstDecision, duration: timedelta,
) -> datetime:
    """Locate the next strategy threshold within a constant-rate physical transition.

    Within one forecast row and a fixed refill horizon, the rounded reserve
    moves monotonically. Search on the simulator's microsecond time grid.
    """
    start, end = row.start.at, row.end.at
    limit, initial = _reserve(request, start)
    # The legacy 23h59 lookahead is minute-floored. Its endpoint can jump
    # when this cap binds, independently of the current forecast segment.
    minute = start.replace(second=0, microsecond=0)
    if limit == minute + timedelta(hours=23, minutes=59):
        end = min(end, minute + timedelta(minutes=1))
    # At full charge the strategy may start discharge before permission
    # opens, provided its entire following recharge leg is authorized.
    if decision.state.cycle is None and row.start.battery_energy == request.simulator_params.battery_parameters.battery_capacity:
        for window in request.simulator_params.grid_charging_windows:
            if window.confirmed:
                earliest = window.interval.start - duration
                minute_start = earliest.replace(second=0, microsecond=0)
                if minute_start < earliest:
                    minute_start += timedelta(minutes=1)
                if start < minute_start < end:
                    end = minute_start

    tick = timedelta(microseconds=1)
    last = end - tick
    if last > start and _reserve(request, last)[1] != initial:
        left, right = start, last
        while right - left > tick:
            middle = left + ((right - left) // tick // 2) * tick
            if _reserve(request, middle)[1] == initial:
                left = middle
            else:
                right = middle
        end = right

    # Re-evaluate ordinary export when stored energy first reaches the
    # uncertainty margin, even though the inverter's physical floor is lower.
    power = decision.schedule[0].forced_battery_power
    if decision.state.cycle is None and power is not None and power < 0:
        battery = request.simulator_params.battery_parameters
        cutoff = initial + battery.battery_capacity * Decimal(".02")
        if row.end.battery_energy <= cutoff < row.start.battery_energy:
            end = min(end, _limit_time(start, row.end.at, row.start.battery_energy - cutoff,
                                       -power / battery.discharge_efficiency))
    return end


class LegacyPlanner:
    """Project successive legacy decisions through the supplied forecast."""

    def __init__(self, cycle_phase_duration: timedelta) -> None:
        """Bind the configured length of each cycle phase."""
        self._duration = cycle_phase_duration

    def plan(self, request: PlanningRequest[CycleMemory]) -> PlanningResult[CycleMemory]:
        """Return effective controls, simulated transitions and live continuation state."""
        params = request.simulator_params
        simulator = Simulator(params)
        state = request.initial_simulation_state
        decision = first_decision(request, self._duration)
        live_state = decision.state
        controls: list[ScheduleInterval] = []
        simulation: list[SimulatedInterval] = []
        while state.at < params.horizon.end:
            control = decision.schedule[0]
            row = next(simulator.transitions(state, control))
            end = _strategy_event(request, row, decision, self._duration)
            control = replace(control, interval=Interval(state.at, end))
            if end < row.end.at:
                row, = simulator.step(state, control)
            # Preserve a fresh command after release. Otherwise identical
            # adjacent settings describe a single installation.
            power = control.forced_battery_power
            target = control.target_energy
            merge = bool(controls and controls[-1].forced_battery_power == power
                         and controls[-1].target_energy == target)
            if merge and target is not None and power is not None:
                previous_energy = simulation[-1].start.battery_energy
                if power > 0:
                    merge = max(previous_energy, state.battery_energy) < target
                else:
                    merge = min(previous_energy, state.battery_energy) > target
            if merge:
                controls[-1] = replace(control, interval=Interval(controls[-1].interval.start, end))
            else:
                controls.append(control)
            simulation.append(row)
            state = row.end
            if state.at < params.horizon.end:
                decision = _decide(request, self._duration, state.at,
                                   Observation(state.battery_energy, state.at), decision.state)
        return PlanningResult(live_state, params.horizon.start, tuple(controls), tuple(simulation))
