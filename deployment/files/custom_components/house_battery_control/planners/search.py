"""Simulator-backed operating-cost search with explicit certificate scope."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction

from .bounds import operating_lower_bound
from .certificate import certified_relaxation_bound
from .errors import PlanningRequestError
from .operating_cost import OperatingCost
from .refinement import refine
from .reference import ControlDomain, ReferencePlanner
from .relaxation import relaxed_schedule
from .simulator import Simulator
from .types import (
    Energy, PlanningRequest, PlanningResult, Power, Schedule, ScheduleInterval,
)


@dataclass(frozen=True, slots=True)
class SearchReport:
    """A replayed incumbent and the evidence available for its operating cost."""

    result: PlanningResult[None]
    """Schedule and physical trajectory from the actual simulator."""
    cost: Fraction
    """Import charges less receipts plus wear. Terminal reward is zero."""
    lower_bound: Fraction | None
    """Proved bound for the declared search domain, if available."""
    domain: str
    """Scope of the bound and any optimality claim."""
    ideal_cost: Fraction | None
    """Optimum of the ideal time-sharing relaxation, for diagnosis."""
    candidate_count: int
    """Complete candidates scored in unrestricted search, or the winning finite-domain plan."""
    simulated_edges: int
    """Number of simulator command edges evaluated during witness scoring or graph search."""

    reached_states: int
    """Distinct states reached by the command graph search."""

    @property
    def gap(self) -> Fraction | None:
        """Maximum possible suboptimality when a scoped bound is available."""
        return None if self.lower_bound is None else self.cost - self.lower_bound


class SearchPlanner:
    """Minimise operating cost over a finite command domain or search unrestricted controls.

    With a domain, all command segmentations are considered. Without one,
    search a continuous-energy relaxation, construct installable controls,
    and compare replayed incumbents. Uncertified results require opt-in.
    """

    def __init__(
        self,
        *,
        domain: ControlDomain | None = None,
        allow_uncertified: bool = False,
        max_cost_gap: Fraction = Fraction(0),
        refinement_edges: int = 120,
        local_search_intervals: int = 8,
    ) -> None:
        """Configure the search and its acceptance criterion.

        Args:
            domain: Finite command menu to search exhaustively, if supplied.
            allow_uncertified: Accept a replayed plan with any remaining gap.
            max_cost_gap: Largest certified operating-cost gap acceptable in GBP.
            refinement_edges: Simulator evaluations available for graph refinement.
            local_search_intervals: Leading command intervals to revisit using complete replays.
        """
        if max_cost_gap < 0 or refinement_edges < 0 or local_search_intervals < 0:
            raise ValueError("cost gap and refinement budget must be nonnegative")
        self._max_cost_gap = max_cost_gap
        self._refinement_edges = refinement_edges
        self._local_search_intervals = local_search_intervals
        self._reference = ReferencePlanner(domain) if domain is not None else None
        self._allow_uncertified = allow_uncertified

    def plan(self, request: PlanningRequest[None]) -> PlanningResult[None]:
        """Return the chosen plan under the configured certificate requirement."""
        report = self.search(request)
        if not self._allow_uncertified and (report.gap is None or report.gap > self._max_cost_gap):
            raise PlanningRequestError("unrestricted minimum unproved; search() exposes the incumbent and certificate")
        return report.result

    def search(self, request: PlanningRequest[None]) -> SearchReport:
        """Return the cheapest verified witness found, with its certificate scope."""
        if self._reference is not None:
            outcome = self._reference.search(request)
            return SearchReport(outcome.result, outcome.cost, outcome.cost, "finite command domain",
                                None, 1, outcome.metrics.simulated_edges, outcome.metrics.reached_states)

        params = request.simulator_params
        horizon = params.horizon
        simulator = Simulator(params)
        initial = request.initial_simulation_state
        battery = params.battery_parameters
        reserve = Fraction(battery.minimum_energy) + Fraction(request.battery_policy.reserve_margin)
        score = OperatingCost(request)
        ideal, candidate = relaxed_schedule(request)
        candidates = [candidate, (ScheduleInterval(horizon, None),),
                      (ScheduleInterval(horizon, Power(Decimal(0))),)]
        best: PlanningResult[None] | None = None
        lowest: Fraction | None = None
        count = edges = 0

        def consider(schedule: Schedule) -> None:
            nonlocal best, lowest, count, edges
            if any(leg.target_energy is not None and leg.forced_battery_power is not None
                   and leg.forced_battery_power < 0 and Fraction(leg.target_energy) < reserve
                   for leg in schedule):
                return
            rows = []
            state = initial
            for leg in schedule:
                segment = simulator.step(state, leg)
                rows.extend(segment)
                state = segment[-1].end
            cost = score(rows)
            count += 1
            edges += len(schedule)
            if (lowest is None or cost < lowest
                    or (cost == lowest and best is not None and len(schedule) < len(best.schedule))):
                lowest = cost
                best = PlanningResult(None, horizon.start, schedule, tuple(rows))

        for schedule in dict.fromkeys(candidates):
            consider(schedule)
        assert lowest is not None and best is not None
        reached_states = 0
        bounds = (operating_lower_bound(request), certified_relaxation_bound(request))
        bound = max((value for value in bounds if value is not None), default=None)

        def meets_cost_gap(cost: Fraction) -> bool:
            return bound is not None and cost - bound <= self._max_cost_gap

        if self._refinement_edges and not meets_cost_gap(lowest):
            alternative, reached_states, explored = refine(request, best.schedule, self._refinement_edges)
            edges += explored
            if alternative != best.schedule:
                consider(alternative)
        if self._local_search_intervals and not meets_cost_gap(lowest):
            ceiling = battery.charge_targets.at_most(battery.battery_capacity)
            floor = battery.discharge_targets.at_least(Energy(battery.minimum_energy + request.battery_policy.reserve_margin))
            settings: list[tuple[Power | None, Energy | None]] = [(None, None), (Power(Decimal(0)), None)]
            if ceiling is not None:
                settings.append((battery.maximum_charge_power, ceiling))
            if floor is not None and Fraction(floor) >= reserve:
                settings.append((Power(battery.maximum_discharge_power.copy_negate()), floor))
            for index in range(min(self._local_search_intervals, len(best.schedule))):
                base = best.schedule
                leg = base[index]
                for power, target in settings:
                    if (power, target) != (leg.forced_battery_power, leg.target_energy):
                        changed = replace(leg, forced_battery_power=power, target_energy=target)
                        consider((*base[:index], changed, *base[index + 1:]))
                        if meets_cost_gap(lowest):
                            break
                if meets_cost_gap(lowest):
                    break
        if bound is not None and bound > lowest:
            raise ArithmeticError("operating-cost bound exceeds replayed incumbent")
        return SearchReport(best, lowest, bound, "unrestricted commands", ideal, count, edges, reached_states)
