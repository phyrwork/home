"""Bounded whole-command search for improvements to a feasible incumbent.

This search uses a restricted, adaptive graph. Beam selection and candidate
time/power thinning affect witness discovery only; they establish no bound.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import TypeVar

from .operating_cost import OperatingCost
from .simulator import Simulator
from .types import (
    Energy, Interval, PlanningRequest, Power, Schedule, ScheduleInterval, SimulationState,
)

T = TypeVar("T")

_TICK = timedelta(microseconds=1)
_HOUR = 3_600_000_000
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class _Label:
    """A feasible whole-command prefix and exact cost of its simulator rows."""

    state: SimulationState
    cost: Fraction
    prefix: Schedule


def _thin(points: set[datetime], count: int) -> set[datetime]:
    """Spread the available slots across the horizon in chronological order."""
    ordered = sorted(points)
    if len(ordered) <= count:
        return points
    if count == 0:
        return set()
    return {ordered[((2 * i + 1) * len(ordered)) // (2 * count)] for i in range(count)}


def _boundaries(request: PlanningRequest[T], seed: Schedule, size: int) -> list[datetime]:
    """Include external changes and latest starts that can reach useful energies."""
    params = request.simulator_params
    battery = params.battery_parameters
    start, end = params.horizon.start, params.horizon.end
    external = {at for row in (*params.forecast, *params.grid_charging_windows)
                for at in (row.interval.start, row.interval.end) if start < at < end}
    external.update(at for iv in params.ev_charging_intervals for at in (iv.start, iv.end) if start < at < end)
    # The seed and external-boundary selections need not occupy the whole
    # budget. Reserve space for genuine interior switches in flat conditions.
    base = _thin(external | {leg.interval.start for leg in seed[1:]}, size // 2)
    knots = sorted({start, end, *base})
    stops = set()
    energy = request.state.battery_energy.value
    charge_rate = battery.maximum_charge_power * battery.charge_efficiency
    discharge_rate = battery.maximum_discharge_power / battery.discharge_efficiency
    reserve = Energy(battery.minimum_energy + request.battery_policy.reserve_margin)
    floor = battery.discharge_targets.at_least(reserve)
    ceiling = battery.charge_targets.at_most(battery.battery_capacity)
    for left, right in zip(knots, knots[1:]):
        ticks = (right - left) // _TICK
        # Time the final charge/discharge burst backwards from the boundary.
        # Include an unequal split at the round-trip balance point even when
        # empty/full is farther away than this slab can reach.
        durations = [Decimal(ticks) / 2, ticks * charge_rate / (charge_rate + discharge_rate)]
        if ceiling is not None:
            durations.append((ceiling - energy) * _HOUR / charge_rate)
        if floor is not None:
            durations.append((energy - floor) * _HOUR / discharge_rate)
        for duration in durations:
            if 0 < duration < ticks:
                cut = right - int(duration.to_integral_value()) * _TICK
                if left < cut < right:
                    stops.add(cut)
    interior = base | _thin(stops - base, size - len(base))
    return sorted({start, end, *interior})


def refine(request: PlanningRequest[T], seed_schedule: Schedule, edge_budget: int) -> tuple[Schedule, int, int]:
    """Seek a lower-cost feasible schedule within a bounded adaptive command DAG.

    Args:
        request: Equipment, observations, forecasts and reserve policy.
        seed_schedule: Already feasible, full-horizon incumbent.
        edge_budget: Maximum simulator command edges, including incumbent replay.

    Returns:
        Best replayable schedule, distinct reached states and simulated edges.
        A tied candidate replaces the incumbent only if it uses fewer commands.
    """
    if edge_budget < 0:
        raise ValueError("edge_budget must be nonnegative")
    if edge_budget <= len(seed_schedule):
        return seed_schedule, 0, 0
    params = request.simulator_params
    battery = params.battery_parameters
    sim = Simulator(params)
    starts = [f.interval.start for f in params.forecast]
    price = OperatingCost(request)
    reserve = Fraction(battery.minimum_energy) + Fraction(request.battery_policy.reserve_margin)
    floor = battery.discharge_targets.at_least(Energy(battery.minimum_energy + request.battery_policy.reserve_margin))
    if floor is not None and Fraction(floor) < reserve:
        floor = battery.discharge_targets.at_least(Energy(floor + battery.discharge_targets.step))
    ceiling = battery.charge_targets.at_most(battery.battery_capacity)
    initial = SimulationState(params.horizon.start, request.state.battery_energy.value,
                              request.ev_state.battery_energy if request.ev_state else None, None)
    root = _Label(initial, Fraction(0), ())
    reached = {initial}
    edges = 0

    def extend(label: _Label, leg: ScheduleInterval) -> _Label:
        """Price a fresh command, preserving all release/expiry boundaries."""
        nonlocal edges
        rows = sim.step(label.state, leg)
        cost = label.cost + price(rows)
        edges += 1
        reached.add(rows[-1].end)
        return _Label(rows[-1].end, cost, (*label.prefix, leg))

    best = root
    for command in seed_schedule:
        best = extend(best, command)
    # Reserve one entire label expansion per layer. Additional budget buys
    # alternative powers, target energies, longer edges and frontier width.
    remaining = edge_budget - edges
    times = _boundaries(request, seed_schedule, min(48, remaining // 20))
    labels: list[dict[SimulationState, _Label]] = [{initial: root}, *({} for _ in times[1:])]
    seed_starts = [leg.interval.start for leg in seed_schedule]
    for i, start in enumerate(times[:-1]):
        quota = (edge_budget - edges) // (len(times) - i - 1)
        cutoff = edges + quota
        frontier = list(labels[i].values())
        if not frontier:
            continue
        # Preserve energy diversity as a heuristic. No SOC-order dominance is assumed.
        frontier.sort(key=lambda label: label.cost)
        if len(frontier) > 1:
            high = max(frontier, key=lambda label: label.state.battery_energy)
            low = min(frontier, key=lambda label: label.state.battery_energy)
            frontier = list(dict.fromkeys([frontier[0], high, low, *frontier]))
        width = min(len(frontier), max(1, quota // 8))
        seed = seed_schedule[bisect_right(seed_starts, start) - 1]
        forecast = params.forecast[bisect_right(starts, start) - 1]
        deficit = (forecast.house_consumption - forecast.pv_generation) * _HOUR / (
            (forecast.interval.end - forecast.interval.start) // _TICK)
        for index, label in enumerate(frontier[:width]):
            stop = edges + (cutoff - edges) // (width - index)
            stored = label.state.battery_energy
            targets: list[tuple[Power | None, Energy | None]] = [
                (seed.forced_battery_power, seed.target_energy), (None, None), (Power(_ZERO), None),
            ]
            if floor is not None and floor < stored:
                targets.append((Power(-battery.maximum_discharge_power), floor))
            if ceiling is not None and ceiling > stored:
                targets.append((battery.maximum_charge_power, ceiling))
            net = deficit
            if (params.ev_parameters is not None and label.state.ev_battery_energy is not None
                    and label.state.ev_battery_energy < params.ev_parameters.battery_capacity
                    and any(iv.start <= start < iv.end for iv in params.ev_charging_intervals)):
                net += params.ev_charging_power
            if floor is not None and floor < stored and 0 < net < battery.maximum_discharge_power:
                targets.append((Power(-net), floor))
            if ceiling is not None and ceiling > stored and 0 < -net < battery.maximum_charge_power:
                targets.append((Power(-net), ceiling))
            # Include nearest installable barriers on both sides of the label;
            # reaching one mid-command can release to unforced load following.
            if floor is not None:
                near = battery.discharge_targets.at_most(Energy(stored - battery.discharge_targets.step))
                if near is not None and floor <= near < stored:
                    targets.append((Power(-battery.maximum_discharge_power), near))
            if ceiling is not None:
                near = battery.charge_targets.at_least(Energy(stored + battery.charge_targets.step))
                if near is not None and stored < near <= ceiling:
                    targets.append((battery.maximum_charge_power, near))
            ends = dict.fromkeys([i + 1, len(times) - 1])
            for end_index in ends:
                for power, target in dict.fromkeys(targets):
                    if edges == stop:
                        break
                    command = ScheduleInterval(Interval(start, times[end_index]), power, target)
                    child = extend(label, command)
                    previous = labels[end_index].get(child.state)
                    if previous is None or (child.cost, len(child.prefix)) < (previous.cost, len(previous.prefix)):
                        labels[end_index][child.state] = child
                    if end_index == len(times) - 1 and (child.cost, len(child.prefix)) < (best.cost, len(best.prefix)):
                        best = child
    return best.prefix, len(reached), edges
