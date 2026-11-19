"""Expected failures at the battery-planner interface."""


class PlanningError(Exception):
    """Expected failure to produce a planning result.

    A failure supplies no replacement schedule and does not instruct the
    executor to clear existing controls. Unexpected implementation errors
    should propagate without being wrapped in this exception.
    """


class InfeasiblePlanError(PlanningError):
    """No schedule can satisfy the request's hard requirements.

    Positive cost, denied charging, and failure to find a solution within a
    search budget do not by themselves establish infeasibility.
    """


class PlanningRequestError(PlanningError):
    """The planner cannot support an otherwise valid planning request.

    This describes a planner limitation, not proof of infeasibility.
    Malformed value objects retain their TypeError or ValueError validation.
    """
