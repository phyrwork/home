"""Interface shared by Home Assistant-independent battery planners."""

from typing import Protocol

from .types import PlanningRequest, PlanningResult, PlanningStateT


class Planner(Protocol[PlanningStateT]):
    """Produce battery schedules from explicit planning inputs.

    Implementations perform no I/O and do not read the wall clock.
    For the same request and configuration, results are deterministic.
    Strategy-specific configuration is supplied when constructing a planner;
    continuation state must be supplied explicitly through planning inputs.
    """

    def plan(self, request: PlanningRequest[PlanningStateT]) -> PlanningResult[PlanningStateT]:
        """Calculate a schedule and its simulated outcome.

        Args:
            request: State, forecasts, constraints and battery policy.

        Returns:
            A schedule and simulation covering the requested horizon. Each
            command uses one of the battery's installable powers: unforced,
            maximum charge to an installable ceiling, or maximum discharge
            to an installable floor. Adjacent commands must differ in power or
            target energy.

        Raises:
            PlanningError: An expected failure prevents producing a result.
                Unexpected implementation errors propagate unchanged.
        """
        ...
