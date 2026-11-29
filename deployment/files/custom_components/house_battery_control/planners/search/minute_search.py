"""Exact shortest-path search over the minute control domain."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from heapq import nsmallest

from .minute import Minute, minutes, simulated_interval
from .minute_target_bound import suffix_bounds
from .minute_integer import MinuteDomain
from .minute_bound import IntegerBound
from .._schedule import effective_schedule
from ..types import PlanningRequest, PlanningResult


@dataclass(frozen=True, slots=True)
class MinuteOutcome:
    """Minimum-cost schedule and search work for a single forecast."""

    result: PlanningResult[None]
    cost: Fraction
    lower_bound: Fraction
    simulated_edges: int
    reached_states: int
    complete_schedules: int


def _decision_seed(slices: tuple[Minute, ...], domain: MinuteDomain, initial: int,
                   bounds: tuple[IntegerBound, ...], radix: int,
                   discharge_floor: Fraction) -> tuple[int, int, int]:
    """Price a feasible path, reconsidering direction at forecast and storage events."""
    def conditions(step: Minute) -> tuple[Fraction, Fraction, Fraction, Fraction, bool, Fraction]:
        return step.buy, step.sell, step.charge, step.ev, step.net > 0, step.discharge

    boundary = len(slices)
    ends = [boundary] * boundary
    for i in reversed(range(boundary - 1)):
        if conditions(slices[i]) != conditions(slices[i + 1]):
            boundary = i + 1
        ends[i] = boundary

    energy = initial
    cost = path = edges = direction = 0
    reconsider = True
    for i, step in enumerate(slices):
        remaining = ends[i] - i
        stored = Fraction(energy, domain.energy_scale)
        discharge = step.discharge / step.discharge_efficiency
        charge = step.charge * step.charge_efficiency
        latest_start = any(rate > 0 and (remaining - 1) * rate < gap <= remaining * rate
                           for gap, rate in ((stored - discharge_floor, discharge),
                                             (step.maximum - stored, charge)))
        menu = tuple(enumerate(domain.successors(i, energy)))
        edges += len(menu)
        if reconsider or i == 0 or ends[i - 1] == i or latest_start:
            choice, (end, bill, command) = min(menu, key=lambda item:
                item[1][1] + bounds[i + 1](item[1][0]))
        else:
            # Continue the chosen direction at the greatest available transfer.
            choice, (end, bill, command) = max(menu, key=lambda item:
                direction * (item[1][0] - energy) if direction else -item[0])
        direction = (command > 0) - (command < 0)
        reconsider = end == energy and direction != 0 or (
            end <= discharge_floor * domain.energy_scale or end >= step.maximum * domain.energy_scale
        ) and end != energy
        energy = end
        path = path * radix + choice
        cost += bill
    return cost, path, edges


def solve(request: PlanningRequest[None], energy_step: Fraction | None = None) -> MinuteOutcome:
    """Search the minute graph, optionally retaining one exact state per stored-energy band.

    At a minute boundary, future EV and site conditions depend only on time.
    Two prefixes at the same time and stored energy therefore have the same
    available suffixes. Discard the more expensive prefix. An optimistic
    bound on remaining cost also excludes prefixes which cannot improve a
    known complete schedule, including when negative-cost edges remain.
    """
    slices = tuple(minutes(request))
    opening = Fraction(request.state.battery_energy.value)
    domain = MinuteDomain(request, slices)
    grid = domain._discharge_grid
    pivot = Fraction(grid.first, domain.energy_scale) if grid.last >= 0 else slices[0].maximum
    bounds = tuple(bound.scaled(domain.energy_scale, domain.cost_scale)
                   for bound in suffix_bounds(slices, opening, pivot))
    initial = int(opening * domain.energy_scale)

    # Store a path as the sequence of indices into the local action menus.
    # Its radix includes every installable target, so clipping the menu at a
    # particular energy cannot make two paths of equal length collide.
    battery = request.simulator_params.battery_parameters
    radix = 1 + sum(1 + (Fraction(r.maximum) - Fraction(r.minimum)) // Fraction(r.step)
                    for r in (battery.charge_targets, battery.discharge_targets))
    # A limited set of low-estimated-cost prefixes supplies a feasible upper
    # bound. The exact pass below starts again at the original observation
    # and can select any legal action, including those absent from this seed.
    best_cost, best_path, edges = _decision_seed(slices, domain, initial, bounds, radix, pivot)
    if best_cost > bounds[0](initial):
        starters = {initial: (0, 0)}
        for i in range(len(slices)):
            following = {}
            for energy, (cost, path) in starters.items():
                for choice, (end, incremental, _) in enumerate(domain.successors(i, energy)):
                    edges += 1
                    total = cost + incremental
                    old = following.get(end)
                    if old is None or total < old[0]:
                        following[end] = total, path * radix + choice
            eligible = nsmallest(16, following, key=lambda e: following[e][0] + bounds[i + 1](e))
            starters = {end: following[end] for end in eligible}
        best_cost, best_path = min((best_cost, best_path), *starters.values())

    width = energy_step * domain.energy_scale if energy_step is not None else None
    lower_bound = best_cost
    complete = reached = 1
    frontier = {initial: (0, 0)}
    for i in range(len(slices)):
        following: dict[int, tuple[int, int]] = {}
        remaining = bounds[i + 1]
        for energy, (cost, path) in frontier.items():
            if cost + bounds[i](energy) >= best_cost:
                continue
            for choice, (end, incremental, _) in enumerate(domain.successors(i, energy)):
                edges += 1
                total = cost + incremental
                if total + remaining(end) >= best_cost:
                    continue
                if i + 1 == len(slices):
                    best_cost = total
                    best_path = path * radix + choice
                    complete += 1
                    continue
                earlier = following.get(end)
                if earlier is None or total < earlier[0]:
                    following[end] = total, path * radix + choice
        if width is not None:
            representatives: dict[int, tuple[int, int]] = {}
            for energy, (cost, _) in following.items():
                estimate = cost + remaining(energy)
                bucket = energy * width.denominator // width.numerator
                incumbent = representatives.get(bucket)
                if incumbent is None:
                    representatives[bucket] = estimate, energy
                    continue
                if estimate < incumbent[0]:
                    representatives[bucket] = estimate, energy
                    estimate = incumbent[0]
                lower_bound = min(lower_bound, estimate)
            following = {energy: following[energy] for _, energy in representatives.values()}
        reached += len(following)
        frontier = following
        if not frontier:
            break

    choices = []
    for _ in slices:
        best_path, choice = divmod(best_path, radix)
        choices.append(choice)
    energy = initial
    schedule = []
    simulation = []
    verified_cost = 0
    for i, choice in enumerate(reversed(choices)):
        end, cost, command = tuple(domain.successors(i, energy))[choice]
        control = domain.control(i, command)
        schedule.append(control)
        simulation.append(simulated_interval(request, slices[i], Fraction(energy, domain.energy_scale), control))
        verified_cost += cost
        energy = end
    if verified_cost != best_cost:
        raise ArithmeticError("winning control sequence does not reproduce its minimum cost")
    result = PlanningResult(None, slices[0].interval.start, effective_schedule(schedule, simulation), tuple(simulation))
    return MinuteOutcome(result, Fraction(best_cost, domain.cost_scale),
                         Fraction(min(best_cost, lower_bound), domain.cost_scale), edges, reached, complete)
