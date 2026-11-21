"""Simulator-backed operating-cost search with explicit certificate scope."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from typing import TypeVar

from .bounds import operating_lower_bound
from .certificate import certified_relaxation_bound
from .errors import PlanningRequestError
from .legacy import LegacyPlanner
from .operating_cost import OperatingCost
from .refinement import refine
from .reference import ControlDomain, ReferencePlanner
from .relaxation import relaxed_schedule
from .simulator import Simulator
from .types import (
    PlanningRequest, PlanningResult, Power, Schedule, ScheduleInterval, SimulationState,
)

T = TypeVar("T")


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
        cycle_phase_duration: timedelta = timedelta(minutes=10),
        allow_uncertified: bool = False,
        max_cost_gap: Fraction = Fraction(0),
        refinement_edges: int = 120,
    ) -> None:
        """Configure the search and its acceptance criterion.

        Args:
            domain: Finite command menu to search exhaustively, if supplied.
            cycle_phase_duration: Cycle phase used for the legacy candidate.
            allow_uncertified: Accept a replayed plan with any remaining gap.
            max_cost_gap: Largest certified operating-cost gap acceptable in GBP.
            refinement_edges: Simulator evaluations available for refinement.
        """
        if cycle_phase_duration <= timedelta(0):
            raise ValueError("cycle phase duration must be positive")
        if max_cost_gap < 0 or refinement_edges < 0:
            raise ValueError("cost gap and refinement budget must be nonnegative")
        self._max_cost_gap = max_cost_gap
        self._refinement_edges = refinement_edges
        self._reference = ReferencePlanner(domain) if domain is not None else None
        self._legacy = LegacyPlanner(cycle_phase_duration)
        self._allow_uncertified = allow_uncertified

    def plan(self, request: PlanningRequest[None]) -> PlanningResult[None]:
        """Return the chosen plan under the configured certificate requirement."""
        report = self.search(request)
        if not self._allow_uncertified and (report.gap is None or report.gap > self._max_cost_gap):
            raise PlanningRequestError("unrestricted minimum unproved; search() exposes the incumbent and certificate")
        return report.result

    def search(self, request: PlanningRequest[T]) -> SearchReport:
        """Return the cheapest verified witness found, with its certificate scope."""
        if self._reference is not None:
            outcome = self._reference.search(request)
            return SearchReport(outcome.result, outcome.cost, outcome.cost, "finite command domain",
                                None, 1, outcome.metrics.simulated_edges, outcome.metrics.reached_states)

        params = request.simulator_params
        horizon = params.horizon
        simulator = Simulator(params)
        initial = SimulationState(horizon.start, request.state.battery_energy.value,
                                  request.ev_state.battery_energy if request.ev_state else None, None)
        battery = params.battery_parameters
        reserve = Fraction(battery.minimum_energy) + Fraction(request.battery_policy.reserve_margin)
        score = OperatingCost(request)
        ideal, candidate = relaxed_schedule(request)
        candidates = [candidate, (ScheduleInterval(horizon, None),),
                      (ScheduleInterval(horizon, Power(Decimal(0))),)]
        try:
            legacy = self._legacy.plan(replace(request, previous_result=None))
        except PlanningRequestError:
            # The legacy reserve calculation can reject feasible requests.
            pass
        else:
            candidates.append(legacy.schedule)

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
        # Spend extra simulator evaluations where target and timing constraints
        # materially separate the current witness from the ideal solution.
        if lowest - ideal > Fraction(1, 10_000) and self._refinement_edges:
            alternative, reached_states, explored = refine(request, best.schedule, self._refinement_edges)
            edges += explored
            if alternative != best.schedule:
                consider(alternative)
        bounds = (operating_lower_bound(request), certified_relaxation_bound(request))
        bound = max((value for value in bounds if value is not None), default=None)
        if bound is not None and bound > lowest:
            raise ArithmeticError("operating-cost bound exceeds replayed incumbent")
        return SearchReport(best, lowest, bound, "unrestricted commands", ideal, count, edges, reached_states)
