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


def test_full_ev_allows_export_in_validated_dynamic_window():
    from decimal import Decimal
    from test_simulator import power, span
    from planners import EVParameters, EVState, Efficiency, GridChargingWindow, Price, TariffClassification

    req = request()
    params = req.simulator_params
    tariff = TariffClassification
    forecast = tuple(replace(params.forecast[0], interval=span(a, b), house_consumption=energy(load),
                             import_tariff=kind, import_price=Price(Decimal(buy)), export_price=Price(Decimal(sell)))
                     for a, b, load, kind, buy, sell in [(0, 15, "0", tariff.DYNAMIC_OFF_PEAK, ".07", ".12"),
                                                         (15, 45, "0", tariff.STATIC_OFF_PEAK, ".07", "0"),
                                                         (45, 60, "1", tariff.PEAK, ".4", "0")])
    params = replace(params, forecast=forecast, ev_parameters=EVParameters(energy("10"), Efficiency(Decimal(1))),
                     ev_charging_intervals=(span(0, 15),), grid_charging_windows=tuple(
                         GridChargingWindow(row.interval, True) for row in forecast[:2]))
    for stored, demand, exported in [("10", "0", "1"), ("1", "1.85", "0")]:
        scenario = replace(req, simulator_params=params, ev_state=EVState(energy(stored)),
                           battery_policy=replace(req.battery_policy, cycle_cost=Price(Decimal(".07"))))
        result = RelaxationPlanner().plan(scenario)
        rows = [row for row in result.simulation if row.end.at <= forecast[0].interval.end]
        if stored == "10":
            assert result.schedule[0].forced_battery_power == power("-4")
        assert abs(sum(row.ev_consumption for row in rows) - Decimal(demand)) < Decimal("1e-24")
        assert sum(row.grid_export for row in rows) == Decimal(exported)
