"""Verify the heuristic planner's public acceptance criterion."""

from dataclasses import replace

import pytest

from test_simulator import energy, request
from planners import HeuristicPlanner, PlanningRequestError


def test_uncertified_result_requires_explicit_opt_in() -> None:
    req = request()
    req = replace(req, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=energy("1"))))
    planner = HeuristicPlanner()
    report = planner.search(req)
    assert report.gap is not None and report.gap > 0
    with pytest.raises(PlanningRequestError):
        planner.plan(req)
    assert HeuristicPlanner(allow_uncertified=True).plan(req) == report.result
    assert HeuristicPlanner(max_cost_gap=report.gap).plan(req) == report.result
    with pytest.raises(PlanningRequestError):
        HeuristicPlanner(max_cost_gap=report.gap / 2).plan(req)
