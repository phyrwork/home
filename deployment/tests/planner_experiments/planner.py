"""Simulator-backed operating-cost search with explicit certificate scope."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from fractions import Fraction

from .reserve import HouseholdReserve
from custom_components.house_battery_control.planners.heuristic.bounds import operating_lower_bound
from custom_components.house_battery_control.planners.heuristic.certificate import certified_relaxation_bound
from custom_components.house_battery_control.planners.operating_cost import OperatingCost
from custom_components.house_battery_control.planners.heuristic.refinement import refine
from custom_components.house_battery_control.planners.reference import ControlDomain, ReferencePlanner
from .relaxation import relaxed_schedule
from custom_components.house_battery_control.planners.simulator import Simulator
from custom_components.house_battery_control.planners._schedule import physical_schedule
from custom_components.house_battery_control.planners.types import (
    Energy, Interval, PlanningRequest, PlanningResult, Power, Schedule, ScheduleInterval, SimulatedInterval,
)


from custom_components.house_battery_control.planners.heuristic.planner import SearchReport


def opening_continuation(request: PlanningRequest[None], simulation: tuple[SimulatedInterval, ...],
                         power: Power | None, target: Energy | None) -> Schedule:
    """Protect and simulate the first forecast interval, then solve the remaining relaxation."""
    params = request.simulator_params
    horizon = params.horizon
    end = min(horizon.end, next(r.interval.end for r in params.forecast if r.interval.end > horizon.start))
    opening = ScheduleInterval(Interval(horizon.start, end), power, target)
    protected = HouseholdReserve(request).protect((opening,), list(simulation))
    state = request.initial_simulation_state
    simulator = Simulator(params)
    for leg in protected:
        state = simulator.step(state, leg)[-1].end
    tail = relaxed_schedule(request, initial=state)[1] if end < horizon.end else ()
    return (*protected, *tail)


def discharge_continuation(request: PlanningRequest[None], simulation: tuple[SimulatedInterval, ...]) -> Iterator[Schedule]:
    """Yield a protected discharge opening when the inverter has an installable floor."""
    battery = request.simulator_params.battery_parameters
    floor = battery.discharge_targets.at_least(battery.minimum_energy)
    if floor is not None:
        yield opening_continuation(request, simulation, Power(battery.maximum_discharge_power.copy_negate()), floor)


def _advances_export(candidate: tuple[SimulatedInterval, ...], incumbent: tuple[SimulatedInterval, ...]) -> bool:
    """Compare cumulative battery export at every point where either simulated rate changes."""
    if candidate[-1].end.battery_energy != incumbent[-1].end.battery_energy or candidate == incumbent:
        return False
    tick = timedelta(microseconds=1)
    left = right = 0
    at = candidate[0].start.at
    lead = Fraction(0)
    earlier = False
    while left < len(candidate):
        new, old = candidate[left], incumbent[right]
        end = min(new.end.at, old.end.at)
        elapsed = (end - at) // tick
        for row, sign in ((new, 1), (old, -1)):
            exported = min(row.battery_discharge, row.grid_export)
            if exported:
                lead += sign * Fraction(exported) * elapsed / ((row.end.at - row.start.at) // tick)
        if lead < 0:
            return False
        earlier |= lead > 0
        left += new.end.at == end
        right += old.end.at == end
        at = end
    return earlier and lead == 0


class ExperimentalPlanner:
    """Minimise operating cost over a finite command domain or search unrestricted controls.

    With a domain, all command segmentations are considered. Without one,
    search a continuous-energy relaxation, construct installable controls,
    and compare replayed incumbents.
    """

    def __init__(
        self,
        *,
        domain: ControlDomain | None = None,
        early_discharge_premium: Fraction | None = None,
        prefer_earlier_export: bool = False,
        confirmed_refills_only: bool = False,
        max_cost_gap: Fraction = Fraction(0),
        refinement_edges: int = 120,
        local_search_intervals: int = 8,
    ) -> None:
        """Configure the search and its acceptance criterion.

        Args:
            early_discharge_premium: Maximum GBP per plan above the cheapest witness for
                reducing surplus energy-hours. Zero breaks cost ties. None disables the preference.
            prefer_earlier_export: Break exact cost ties by advancing the same battery export.
            confirmed_refills_only: Require established charging permission for reserve refill credit.
            domain: Finite command menu to search exhaustively, if supplied.
            max_cost_gap: Stop refining once the remaining gap is within this amount in GBP.
            refinement_edges: Simulator evaluations available for graph refinement.
            local_search_intervals: Leading command intervals to revisit using complete replays.
        """
        if max_cost_gap < 0 or refinement_edges < 0 or local_search_intervals < 0:
            raise ValueError("cost gap and refinement budget must be nonnegative")
        if early_discharge_premium is not None and (early_discharge_premium < 0 or domain is not None):
            raise ValueError("early discharge requires unrestricted search and a nonnegative premium")
        if (prefer_earlier_export or confirmed_refills_only) and (domain is not None or early_discharge_premium is not None):
            raise ValueError("export and reserve policies require unrestricted search without a discharge premium")
        self._prefer_earlier_export = prefer_earlier_export
        self._confirmed_refills_only = confirmed_refills_only
        self._premium = early_discharge_premium
        self._max_cost_gap = max_cost_gap
        self._refinement_edges = refinement_edges
        self._local_search_intervals = local_search_intervals
        self._reference = ReferencePlanner(domain) if domain is not None else None

    def _alternatives(self, request: PlanningRequest[None], simulation: tuple[SimulatedInterval, ...]) -> Iterator[Schedule]:
        if self._premium is not None:
            yield from discharge_continuation(request, simulation)

    def plan(self, request: PlanningRequest[None]) -> PlanningResult[None]:
        """Return the selected feasible schedule under the configured cost allowance."""
        return self.search(request).result

    def search(self, request: PlanningRequest[None]) -> SearchReport:
        """Return the selected replayed witness and the scope of its operating-cost bound."""
        if self._reference is not None:
            outcome = self._reference.search(request)
            return SearchReport(outcome.result, outcome.cost, outcome.cost, "finite command domain",
                                None, 1, outcome.metrics.simulated_edges, outcome.metrics.reached_states)

        params = request.simulator_params
        horizon = params.horizon
        simulator = Simulator(params)
        initial = request.initial_simulation_state
        battery = params.battery_parameters
        protection = HouseholdReserve(request, confirmed_refills_only=self._confirmed_refills_only)
        score = OperatingCost(request)
        ideal, candidate = relaxed_schedule(request)
        candidates = [candidate, (ScheduleInterval(horizon, None),)]
        if any(row.end_margin < row.start_margin for row in request.reserve_margin):
            floor = battery.discharge_targets.at_least(battery.minimum_energy)
            if floor is not None:
                candidates.append(tuple(replace(leg, target_energy=floor)
                                        if leg.forced_battery_power is not None and leg.forced_battery_power < 0
                                        else leg for leg in candidate))
        best_simulation: tuple[SimulatedInterval, ...] = ()
        best_controls: Schedule = ()
        winning_schedule: Schedule = ()
        lowest: Fraction | None = None
        count = edges = 0
        tied: dict[Schedule, tuple[SimulatedInterval, ...]] = {}
        eligible: dict[Schedule, tuple[Fraction, tuple[SimulatedInterval, ...]]] = {}

        def replay(schedule: Schedule) -> list[SimulatedInterval]:
            rows = []
            state = initial
            for leg in schedule:
                segment = simulator.step(state, leg)
                rows.extend(segment)
                state = segment[-1].end
            return rows

        def consider(schedule: Schedule) -> None:
            nonlocal winning_schedule, best_simulation, best_controls, lowest, count, edges
            rows = replay(schedule)
            protected = protection.protect(schedule, rows)
            if protected != schedule:
                rows = replay(protected)
            cost = score(rows)
            if self._premium is not None and (lowest is None or cost <= lowest + self._premium):
                eligible[protected] = (cost, tuple(rows))
            if self._prefer_earlier_export and (lowest is None or cost <= lowest):
                if lowest is None or cost < lowest:
                    tied.clear()
                tied[protected] = tuple(rows)
            count += 1
            edges += len(schedule)
            if (lowest is None or cost < lowest
                    or (cost == lowest and len(schedule) < len(best_controls))):
                winning_schedule = protected
                best_controls = schedule
                lowest = cost
                best_simulation = tuple(rows)

        for schedule in dict.fromkeys(candidates):
            consider(schedule)
        assert lowest is not None
        reached_states = 0
        bounds = (operating_lower_bound(request), certified_relaxation_bound(request))
        bound = max((value for value in bounds if value is not None), default=None)

        def meets_cost_gap(cost: Fraction) -> bool:
            return bound is not None and cost - bound <= self._max_cost_gap

        if self._refinement_edges and not meets_cost_gap(lowest):
            alternative, reached_states, explored = refine(request, best_controls, self._refinement_edges)
            edges += explored
            if alternative != best_controls:
                consider(alternative)
        if self._local_search_intervals and not meets_cost_gap(lowest):
            ceiling = battery.charge_targets.at_most(battery.battery_capacity)
            for index in range(min(self._local_search_intervals, len(best_controls))):
                base = best_controls
                leg = base[index]
                floor = battery.discharge_targets.at_least(Fraction(battery.minimum_energy) + request.margin_at(leg.interval.start))
                settings: list[tuple[Power | None, Energy | None]] = [(None, None)]
                if ceiling is not None:
                    settings.append((battery.maximum_charge_power, ceiling))
                if floor is not None:
                    settings.append((Power(battery.maximum_discharge_power.copy_negate()), floor))
                for power, target in settings:
                    if (power, target) != (leg.forced_battery_power, leg.target_energy):
                        changed = replace(leg, forced_battery_power=power, target_energy=target)
                        consider((*base[:index], changed, *base[index + 1:]))
                        if meets_cost_gap(lowest):
                            break
                if meets_cost_gap(lowest):
                    break
        for alternative in self._alternatives(request, best_simulation):
            consider(alternative)
        if self._premium is not None:
            shortlist = [(schedule, cost, rows) for schedule, (cost, rows) in eligible.items()
                         if cost <= lowest + self._premium]
            winning_schedule, lowest, best_simulation = min(shortlist, key=lambda item: (
                protection.surplus_hours(list(item[2])), item[1], len(item[0])))
        if self._prefer_earlier_export and len(tied) > 1:
            for schedule, trajectory in tied.items():
                if _advances_export(trajectory, best_simulation):
                    winning_schedule, best_simulation = schedule, trajectory
        if bound is not None and bound > lowest:
            raise ArithmeticError("operating-cost bound exceeds replayed incumbent")
        best = PlanningResult(None, horizon.start, physical_schedule(winning_schedule, best_simulation, simulator), best_simulation)
        return SearchReport(best, lowest, bound, "unrestricted commands", ideal, count, edges, reached_states)
