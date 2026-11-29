"""Minimum-cost control schedules for explicitly defined search domains."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from .minute_search import solve
from ..reference import ControlDomain, ReferencePlanner
from ..types import Energy, PlanningRequest, PlanningResult


@dataclass(frozen=True, slots=True)
class SearchReport:
    """Feasible schedule, operating cost and bounds for the declared domain."""

    result: PlanningResult[None]
    """Winning schedule and its simulated energy flows."""
    cost: Fraction
    """Import charges minus export receipts plus battery wear, in GBP."""
    domain: str
    """Command and timing domain used to evaluate the cost bounds."""
    candidate_count: int
    """Number of improving complete schedules including the initial incumbent."""
    simulated_edges: int
    """Number of command transitions evaluated."""
    reached_states: int
    """Number of distinct time and energy labels retained by the search."""

    lower_bound: Fraction
    """Proved lower bound on the minimum operating cost in the declared domain."""

    @property
    def gap(self) -> Fraction:
        """Maximum possible saving over the returned schedule within this domain."""
        return self.cost - self.lower_bound


class StateSpacePlanner:
    """Optimise one forecast with unforced, maximum charge and maximum discharge controls."""

    def __init__(self, *, domain: ControlDomain | None = None, energy_step: Energy | None = None) -> None:
        """Configure the search.

        Args:
            domain: Optional finite control domain for the reference search.
            energy_step: Width in kWh of stored-energy bands measured from zero. None preserves every distinct stored energy.
        """
        if energy_step is not None:
            if not isinstance(energy_step, Decimal):
                raise TypeError("energy_step must be a Decimal")
            if not energy_step.is_finite() or energy_step <= 0:
                raise ValueError("energy_step must be finite and greater than zero")
            if domain is not None:
                raise ValueError("Stored-energy buckets require the minute control domain")
        self._energy_step = Fraction(energy_step) if energy_step is not None else None
        self._reference = ReferencePlanner(domain) if domain is not None else None

    def plan(self, request: PlanningRequest[None]) -> PlanningResult[None]:
        """Return the schedule selected by the configured search."""
        return self.search(request).result

    def search(self, request: PlanningRequest[None]) -> SearchReport:
        """Return the selected schedule and its operating-cost guarantee."""
        if self._reference is not None:
            outcome = self._reference.search(request)
            return SearchReport(outcome.result, outcome.cost, "finite command domain", 1,
                                outcome.metrics.simulated_edges, outcome.metrics.reached_states, outcome.cost)
        found = solve(request, self._energy_step)
        return SearchReport(found.result, found.cost, "minute command domain", found.complete_schedules,
                            found.simulated_edges, found.reached_states, found.lower_bound)
