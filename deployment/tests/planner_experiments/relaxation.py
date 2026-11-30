"""Continuous-energy Bellman relaxation and a replayable candidate schedule.

The rational optimum describes an ideal time-sharing model. It is a diagnostic,
not a certified lower bound for rounded simulator arithmetic.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from fractions import Fraction
from itertools import pairwise
from typing import TypeVar

from custom_components.house_battery_control.planners.relaxation import _Mode, _Slab, _Point, _modes, _between, _schedule
from custom_components.house_battery_control.planners.simulator import Simulator
from custom_components.house_battery_control.planners.types import (
    Interval, PlanningRequest, Schedule, ScheduleInterval, SimulationState,
)

T = TypeVar("T")
_ZERO = Fraction(0)
_TICK = timedelta(microseconds=1)
_TICKS_PER_HOUR = 3_600_000_000


def _slabs(request: PlanningRequest[T], initial: SimulationState) -> list[_Slab]:
    """Use the simulator's control-independent EV and permission transition times."""
    params = request.simulator_params
    battery = params.battery_parameters
    efficiency_in = Fraction(battery.charge_efficiency)
    efficiency_out = Fraction(battery.discharge_efficiency)
    wear = Fraction(request.battery_policy.cycle_cost)
    max_charge = Fraction(battery.maximum_charge_power)
    min_power = -Fraction(battery.maximum_discharge_power)
    unforced = ScheduleInterval(Interval(initial.at, params.horizon.end), None)
    slabs = []
    simulator = Simulator(params)
    for row in simulator.transitions(replace(initial, battery_energy=battery.minimum_energy), unforced):
        at, end = row.start.at, row.end.at
        forecast = next(f for f in params.forecast if f.interval.start <= at < f.interval.end)
        forecast_ticks = (forecast.interval.end - forecast.interval.start) // _TICK
        net_house = (Fraction(forecast.house_consumption) - Fraction(forecast.pv_generation)) * _TICKS_PER_HOUR / forecast_ticks
        eligible, _ = simulator.grid_charging_permission(row.start)
        ticks = (end - at) // _TICK
        ev_energy = simulator.ev_consumption(row.start, end)
        # Completion can clip the last microsecond's transfer. Isolate that
        # tick so that a grid sign crossing costs the right import/export rate.
        ev_power = Fraction(params.ev_charging_power)
        pieces = [(ticks, ev_energy)]
        if 0 < ev_energy < ev_power * ticks / _TICKS_PER_HOUR and ticks > 1:
            full_energy = ev_power * (ticks - 1) / _TICKS_PER_HOUR
            pieces = [(ticks - 1, full_energy), (1, ev_energy - full_energy)]
        for n_ticks, ev_load in pieces:
            hours = Fraction(n_ticks, _TICKS_PER_HOUR)
            net = net_house + ev_load / hours
            interval = Interval(at, at + n_ticks * _TICK)
            modes = _modes(hours, net, min_power, max_charge if eligible else _ZERO,
                           efficiency_in, efficiency_out, Fraction(forecast.import_price),
                           Fraction(forecast.export_price), wear)
            slabs.append(_Slab(interval, modes, max(min_power, min(_ZERO, -net))))
            at = interval.end
    return slabs


def _advance(frontier: list[_Point], modes: tuple[_Mode, ...],
             minimum: Fraction, maximum: Fraction, *, early_export: bool = False) -> list[_Point]:
    """Min-plus convolve convex frontiers by merging their marginal-cost slopes."""
    x = frontier[0].energy + modes[0].energy
    y = frontier[0].cost + modes[0].cost
    origin = frontier[0].energy
    # Collinear runs from earlier predecessor maps need just one slope here.
    segments: list[tuple[Fraction, Fraction, bool]] = []
    for left, right in pairwise(frontier):
        width = right.energy - left.energy
        slope = (right.cost - left.cost) / width
        if segments and segments[-1][0] == slope:
            segments[-1] = (slope, segments[-1][1] + width, True)
        else:
            segments.append((slope, width, True))
    for low, high in pairwise(modes):
        width = high.energy - low.energy
        segments.append(((high.cost - low.cost) / width, width, False))
    vertices = []
    start = _Point(x, y, origin)
    if minimum <= x <= maximum:
        vertices.append(start)
    for slope, width, earlier in sorted(segments, key=lambda item: (item[0], early_export and item[2])):
        x += width
        y += slope * width
        if earlier:
            origin += width
        end = _Point(x, y, origin)
        if start.energy < minimum < end.energy:
            vertices.append(_between(start, end, minimum))
        if minimum <= x <= maximum:
            vertices.append(end)
        if start.energy < maximum < end.energy and minimum != maximum:
            vertices.append(_between(start, end, maximum))
        if x >= maximum:
            break
        start = end
    return vertices


def _trace(slabs: list[_Slab], initial: Fraction, floor: Fraction,
           ceiling: Fraction, *, early_export: bool = False) -> tuple[Fraction, list[Fraction]]:
    """Recover optimal boundary energy changes from the predecessor maps."""
    frontier = [_Point(initial, _ZERO, initial)]
    history = []
    for slab in slabs:
        frontier = _advance(frontier, slab.modes, floor, ceiling, early_export=early_export)
        history.append(frontier)
    end = min(frontier, key=lambda p: p.cost)
    cost, energy = end.cost, end.energy
    changes = []
    for vertices in reversed(history):
        index = next(i for i, point in enumerate(vertices) if point.energy >= energy)
        right = vertices[index]
        origin = right.origin if right.energy == energy else _between(vertices[index - 1], right, energy).origin
        changes.append(energy - origin)
        energy = origin
    changes.reverse()
    return cost, changes


def relaxed_schedule(request: PlanningRequest[T], *, initial: SimulationState | None = None, max_commands: int = 512, early_export: bool = False) -> tuple[Fraction, Schedule]:
    """Compute an ideal-model lower diagnostic and an installable schedule.

    The diagnostic relaxes forced targets, reserve policy, discrete timing,
    saturation order and Decimal house-energy rounding. Compare the replayed
    candidate against other feasible schedules using their simulator costs.

    Args:
        request: Forecast, initial state, battery constraints and wear price.
        initial: Simulated start of a continuation inside the request horizon.
        early_export: Prefer lower predecessor energy on equal marginal costs.
        max_commands: Maximum number of commands in this candidate. If the
            reconstruction exhausts its budget, use unforced operation for
            the remaining horizon. The ideal diagnostic is unchanged.
    """
    if type(max_commands) is not int or max_commands < 1:
        raise ValueError("max_commands must be a positive integer")
    params = request.simulator_params
    battery = params.battery_parameters
    initial = initial or request.initial_simulation_state
    slabs = _slabs(request, initial)
    stored = Fraction(initial.battery_energy)
    minimum = min(stored, Fraction(battery.minimum_energy))
    cost, changes = _trace(slabs, stored, minimum, Fraction(battery.battery_capacity), early_export=early_export)
    return cost, _schedule(request, slabs, changes, initial, max_commands)
