"""Verify the heuristic planner's public planning result."""

from dataclasses import replace

from test_simulator import energy, request
from planners import RelaxationPlanner


def test_plan_returns_feasible_result_with_open_cost_gap() -> None:
    req = request()
    req = replace(req, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=energy("1"))))
    planner = RelaxationPlanner()
    report = planner.search(req)
    assert report.gap is not None and report.gap > 0
    assert planner.plan(req) == report.result
