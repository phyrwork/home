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


def test_charge_candidate_spanning_end_of_off_peak_emits_unforced_at_expiry(monkeypatch) -> None:
    from test_simulator import power, span
    from planners import GridChargingWindow, Price, ScheduleInterval, Simulator, TariffClassification
    from decimal import Decimal

    req = request()
    params = req.simulator_params
    cheap = replace(params.forecast[0], interval=span(0, 30), import_price=Price(Decimal("-0.15")),
                    import_tariff=TariffClassification.STATIC_OFF_PEAK)
    peak = replace(params.forecast[0], interval=span(30, 60))
    params = replace(params, forecast=(cheap, peak), grid_charging_windows=(GridChargingWindow(cheap.interval, True),))
    req = replace(req, simulator_params=params)
    candidate = ScheduleInterval(params.horizon, power("4"), energy("10"))
    monkeypatch.setattr("planners.heuristic.planner.relaxed_schedule", lambda _: (None, (candidate,)))
    result = RelaxationPlanner(refinement_edges=0, local_search_intervals=0).plan(req)
    assert result.schedule == (replace(candidate, interval=cheap.interval), ScheduleInterval(peak.interval, None))
    simulator = Simulator(params)
    state = req.initial_simulation_state
    replay = []
    for leg in result.schedule:
        rows = simulator.step(state, leg)
        replay.extend(rows)
        state = rows[-1].end
    assert tuple(replay) == result.simulation == simulator.step(req.initial_simulation_state, candidate)


def test_cost_objective_can_choose_peak_import_over_lossy_off_peak_charge() -> None:
    from decimal import Decimal
    from test_simulator import span
    from planners import GridChargingWindow, Price, TariffClassification
    from planners.operating_cost import OperatingCost

    req = request()
    req = replace(req, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=energy("1"))))
    row = req.simulator_params.forecast[0]
    early = replace(row, interval=span(0, 30), house_consumption=energy("0"),
                    import_tariff=TariffClassification.STATIC_OFF_PEAK, export_price=Price(Decimal(0)))
    later = replace(row, interval=span(30, 60), house_consumption=energy("1"),
                    import_price=Price(Decimal(".27")), export_price=Price(Decimal(0)))
    for price, should_import in [(".01", False), (".26", True)]:
        params = replace(req.simulator_params, forecast=(replace(early, import_price=Price(Decimal(price))), later),
                         grid_charging_windows=(GridChargingWindow(early.interval, True),))
        scenario = replace(req, simulator_params=params)
        rows = RelaxationPlanner().plan(scenario).simulation
        assert abs(OperatingCost(scenario).peak_import(rows) - int(should_import)) < Decimal("1e-24")


def test_surplus_hours_integrates_crossing_and_margin_reset() -> None:
    from fractions import Fraction
    from planners import ReserveMarginInterval, Simulator, ScheduleInterval
    from planners.heuristic.reserve import HouseholdReserve
    from test_simulator import span

    req = request()
    params = req.simulator_params
    params = replace(params, forecast=(replace(params.forecast[0], house_consumption=energy("0")),))
    req = replace(req, simulator_params=params, reserve_margin=(
        ReserveMarginInterval(span(0, 30), energy("0"), energy("8")),
        ReserveMarginInterval(span(30, 60), energy("2"), energy("2")),
    ))
    rows = Simulator(params).step(req.initial_simulation_state, ScheduleInterval(params.horizon, None))
    # First 15 minutes form a triangle with a 4 kWh peak, then 30 minutes at 2 kWh.
    assert HouseholdReserve(req).surplus_hours(list(rows)) == Fraction(3, 2)
