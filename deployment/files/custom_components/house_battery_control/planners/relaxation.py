"""Continuous-energy Bellman relaxation and a replayable candidate schedule.

The rational optimum describes an ideal time-sharing model. It is a diagnostic,
not a certified lower bound for rounded simulator arithmetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from math import ceil
from typing import NamedTuple, TypeVar

from .simulator import Simulator
from .types import (
    Energy, Interval, PlanningRequest, Power, Schedule, ScheduleInterval, SimulationState,
)

T = TypeVar("T")
_ZERO = Fraction(0)
_TICK = timedelta(microseconds=1)
_TICKS_PER_HOUR = 3_600_000_000


class _Mode(NamedTuple):
    """Constant AC power, stored-energy change and operating cost for a full slab."""

    power: Fraction
    energy: Fraction
    cost: Fraction


@dataclass(frozen=True, slots=True)
class _Slab:
    """Economic conditions between consecutive external changes."""

    interval: Interval
    modes: tuple[_Mode, ...]
    natural: Fraction


class _Point(NamedTuple):
    """A frontier vertex with the originating energy on the preceding frontier."""

    energy: Fraction
    cost: Fraction
    origin: Fraction


def _modes(hours: Fraction, net: Fraction, lower: Fraction, upper: Fraction,
           efficiency_in: Fraction, efficiency_out: Fraction, buy: Fraction,
           sell: Fraction, wear: Fraction) -> tuple[_Mode, ...]:
    """Construct the lower convex hull of single-mode energy/cost pairs."""
    hull: list[_Mode] = []
    for power in sorted({lower, _ZERO, upper, max(lower, min(upper, -net))}):
        stored = power * hours * efficiency_in if power >= 0 else power * hours / efficiency_out
        grid = (net + power) * hours
        cost = grid * (buy if grid >= 0 else sell) - min(_ZERO, stored) * wear
        point = _Mode(power, stored, cost)
        while len(hull) >= 2:
            a, b = hull[-2:]
            if (b.cost - a.cost) * (point.energy - b.energy) < (point.cost - b.cost) * (b.energy - a.energy):
                break
            hull.pop()
        hull.append(point)
    return tuple(hull)


def _slabs(request: PlanningRequest[T], initial: SimulationState) -> list[_Slab]:
    """Use the simulator's control-independent EV and permission transition times."""
    params = request.simulator_params
    battery = params.battery_parameters
    efficiency_in = Fraction(battery.charge_efficiency)
    efficiency_out = Fraction(battery.discharge_efficiency)
    wear = Fraction(request.battery_policy.cycle_cost)
    max_charge = Fraction(battery.maximum_charge_power)
    min_power = -Fraction(battery.maximum_discharge_power)
    hold = ScheduleInterval(params.horizon, Power(Decimal(0)))
    slabs = []
    for row in Simulator(params).transitions(initial, hold):
        at, end = row.start.at, row.end.at
        forecast = next(f for f in params.forecast if f.interval.start <= at < f.interval.end)
        forecast_ticks = (forecast.interval.end - forecast.interval.start) // _TICK
        net_house = (Fraction(forecast.house_consumption) - Fraction(forecast.pv_generation)) * _TICKS_PER_HOUR / forecast_ticks
        window = next((w for w in params.grid_charging_windows if w.interval.start <= at < w.interval.end), None)
        expires = row.start.qualified_grid_charging_until
        eligible = expires is not None and at < expires
        if window is not None:
            # Metered Decimal AC energy can round to zero while exact EV
            # transfer remains positive. Use the same activity predicate as
            # the simulator when deciding whether the guard grants permission.
            ev_active = (
                params.ev_parameters is not None and row.start.ev_battery_energy is not None
                and Fraction(row.start.ev_battery_energy) + row.start.ev_energy_remainder
                < Fraction(params.ev_parameters.battery_capacity)
                and any(i.start <= at < i.end for i in params.ev_charging_intervals)
            )
            eligible |= window.confirmed or (ev_active and params.ev_charging_power > Decimal(".05"))

        ticks = (end - at) // _TICK
        ev_energy = _ZERO
        if row.start.ev_battery_energy is not None:
            assert params.ev_parameters is not None and row.end.ev_battery_energy is not None
            ev_start = Fraction(row.start.ev_battery_energy) + row.start.ev_energy_remainder
            ev_end = Fraction(row.end.ev_battery_energy) + row.end.ev_energy_remainder
            ev_energy = (ev_end - ev_start) / Fraction(params.ev_parameters.charge_efficiency)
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


def _between(left: _Point, right: _Point, energy: Fraction) -> _Point:
    """Interpolate a frontier including its predecessor map."""
    weight = (energy - left.energy) / (right.energy - left.energy)
    return _Point(energy, left.cost + weight * (right.cost - left.cost),
                  left.origin + weight * (right.origin - left.origin))


def _advance(frontier: list[_Point], modes: tuple[_Mode, ...],
             minimum: Fraction, maximum: Fraction) -> list[_Point]:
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
    for slope, width, earlier in sorted(segments, key=lambda item: item[0]):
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
           ceiling: Fraction) -> tuple[Fraction, list[Fraction]]:
    """Recover optimal boundary energy changes from the predecessor maps."""
    frontier = [_Point(initial, _ZERO, initial)]
    history = []
    for slab in slabs:
        frontier = _advance(frontier, slab.modes, floor, ceiling)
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


def _pulses(slab: _Slab, desired: Fraction) -> list[tuple[Fraction, int]]:
    """Realise a convex combination as at most two integer-duration mode budgets."""
    ticks = (slab.interval.end - slab.interval.start) // _TICK
    modes = slab.modes
    for left, right in pairwise(modes):
        if desired <= right.energy:
            right_ticks = round(ticks * (desired - left.energy) / (right.energy - left.energy))
            return [(left.power, ticks - right_ticks), (right.power, right_ticks)]
    return [(modes[-1].power, ticks)]


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _schedule(request: PlanningRequest[T], slabs: list[_Slab], changes: list[Fraction],
              initial: SimulationState, max_commands: int) -> Schedule:
    """Sequence dwell times in legal commands, alternating at reachable barriers."""
    simulator = Simulator(request.simulator_params)
    battery = request.simulator_params.battery_parameters
    full = battery.charge_targets.at_most(battery.battery_capacity)
    reserve = Energy(battery.minimum_energy + request.battery_policy.reserve_margin)
    floor = battery.discharge_targets.at_least(reserve)
    state = initial
    controls = []
    for slab, change in zip(slabs, changes, strict=True):
        pending = _pulses(slab, change)
        while state.at < slab.interval.end:
            # Use discharge first when possible. If the floor binds switch
            # to charging, then use the remaining discharge time in this slab.
            for index, (mode, ticks) in enumerate(pending):
                if not ticks:
                    continue
                stored = Fraction(state.battery_energy)
                target = None
                power: Power | None = Power(min(battery.maximum_charge_power, max(
                    battery.maximum_discharge_power.copy_negate(), _decimal(mode)
                )))
                if mode and power == 0:
                    continue
                if mode < 0:
                    if mode == slab.natural:
                        power = None
                        lower = battery.minimum_energy
                    elif floor is not None:
                        lower = target = floor
                    else:
                        continue
                    available = stored - Fraction(lower)
                    rate = -mode / Fraction(battery.discharge_efficiency)
                elif mode > 0:
                    if full is None:
                        continue
                    target = full
                    available = Fraction(full) - stored
                    rate = mode * Fraction(battery.charge_efficiency)
                else:
                    available, rate = _ZERO, _ZERO
                if rate:
                    if available <= 0:
                        continue
                    ticks = min(ticks, ceil(available * _TICKS_PER_HOUR / rate))
                end = state.at + ticks * _TICK
                pending[index] = (mode, pending[index][1] - ticks)
                control = ScheduleInterval(Interval(state.at, end), power, target)
                break
            else:
                # The relaxed solution asks for a direction that the target
                # range cannot deliver. Preserve feasibility at this barrier.
                control = ScheduleInterval(Interval(state.at, slab.interval.end), Power(Decimal(0)))
            # An ideal solution can require billions of alternations for tiny
            # capacity and high throughput. Reserve the final command for a
            # complete, replayable tail, even if later slabs remain.
            horizon_end = request.simulator_params.horizon.end
            if len(controls) + 1 == max_commands and control.interval.end < horizon_end:
                controls.append(ScheduleInterval(Interval(state.at, horizon_end), None))
                return tuple(controls)
            controls.append(control)
            state = simulator.step(state, control)[-1].end
    return tuple(controls)


def relaxed_schedule(request: PlanningRequest[T], *, max_commands: int = 512) -> tuple[Fraction, Schedule]:
    """Compute an ideal-model lower diagnostic and an installable schedule.

    The diagnostic relaxes forced targets, reserve policy, discrete timing,
    saturation order and Decimal house-energy rounding. Compare the replayed
    candidate against other feasible schedules using their simulator costs.

    Args:
        request: Forecast, initial state, battery constraints and wear price.
        max_commands: Maximum number of commands in this candidate. If the
            reconstruction exhausts its budget, use unforced operation for
            the remaining horizon. The ideal diagnostic is unchanged.
    """
    if type(max_commands) is not int or max_commands < 1:
        raise ValueError("max_commands must be a positive integer")
    params = request.simulator_params
    battery = params.battery_parameters
    initial = SimulationState(params.horizon.start, request.state.battery_energy.value,
                              request.ev_state.battery_energy if request.ev_state else None, None)
    slabs = _slabs(request, initial)
    stored = Fraction(initial.battery_energy)
    minimum = min(stored, Fraction(battery.minimum_energy))
    cost, changes = _trace(slabs, stored, minimum, Fraction(battery.battery_capacity))
    return cost, _schedule(request, slabs, changes, initial, max_commands)
