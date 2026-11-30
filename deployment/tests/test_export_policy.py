"""Verify the offline experimental export and reserve policies."""

from dataclasses import replace
from decimal import Decimal

from test_simulator import START, energy, power, span
from planner_experiments.planner import ExperimentalPlanner
from custom_components.house_battery_control.planners import (BatteryParameters, BatteryPolicy, Efficiency, EnergyTargetRange, ForecastInterval, Observation, PlanningRequest, Price, SimulatorParams, State, TariffClassification)


def request(charge: str = "4", discharge: str = "4") -> PlanningRequest[None]:
    horizon = span(0, 60)
    price = Price(Decimal("0.1"))
    targets = EnergyTargetRange(energy("1"), energy("10"), energy(".1"))
    params = SimulatorParams(
        horizon=horizon,
        battery_parameters=BatteryParameters(
            energy("10"), energy("1"), power(charge), power(discharge),
            Efficiency(Decimal(".8")), Efficiency(Decimal(".9")), targets, targets,
        ),
        forecast=(ForecastInterval(horizon, energy("0"), energy("2"), price, price, TariffClassification.PEAK),),
        grid_charging_windows=(), ev_parameters=None, ev_charging_power=power("7.4"), ev_charging_intervals=(),
    )
    return PlanningRequest(simulator_params=params, state=State(Observation(energy("5"), START)),
                           ev_state=None, battery_policy=BatteryPolicy(price))


def test_surplus_hours_integrates_crossing_and_margin_reset() -> None:
    from fractions import Fraction
    from custom_components.house_battery_control.planners import ReserveMarginInterval, Simulator, ScheduleInterval
    from planner_experiments.reserve import HouseholdReserve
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


def test_reserve_credits_only_delivered_charge_within_confirmed_window():
    from decimal import Decimal
    from test_simulator import constant_margin, power, span
    from custom_components.house_battery_control.planners import EVChargeLimit, EVParameters, Efficiency, GridChargingWindow, ScheduleInterval, Simulator, TariffClassification
    from planner_experiments.reserve import HouseholdReserve

    req = request()
    params = req.simulator_params
    row = params.forecast[0]
    forecast = tuple(replace(row, interval=span(a, b), house_consumption=energy(load),
                             import_tariff=TariffClassification.DYNAMIC_OFF_PEAK if a == 15 else row.import_tariff)
                     for a, b, load in [(0, 15, ".9"), (15, 45, "0"), (45, 60, "1.8")])
    params = replace(params, forecast=forecast, ev_parameters=EVParameters(energy("10"), Efficiency(Decimal(1))),
                     ev_charge_limit=EVChargeLimit.UNLIMITED, ev_charging_intervals=(span(15, 45),))
    opening = ScheduleInterval(span(0, 15), power("-4"), energy("1"))
    for confirmed_until, charge_target, expected in [(15, "10", "4.5"), (30, "10", "3.7"),
                                                     (45, "10", "2.9"), (45, "3.8", "4.5")]:
        windows = tuple(GridChargingWindow(span(a, b), firm) for a, b, firm in
                        [(15, confirmed_until, True), (confirmed_until, 45, False)] if a < b)
        scenario = replace(req, simulator_params=replace(params, grid_charging_windows=windows),
                           reserve_margin=constant_margin(params.horizon, ".5"))
        simulator = Simulator(scenario.simulator_params)
        schedule = (opening, ScheduleInterval(span(15, 45), power("4"), energy(charge_target)),
                    ScheduleInterval(span(45, 60), None))
        state = scenario.initial_simulation_state
        rows = []
        for leg in schedule:
            rows.extend(simulator.step(state, leg))
            state = rows[-1].end
        assert HouseholdReserve(scenario, confirmed_refills_only=True).protect(schedule, rows)[0].target_energy == energy(expected)
        peak = replace(scenario, simulator_params=replace(scenario.simulator_params, forecast=tuple(
            replace(item, import_tariff=row.import_tariff) for item in forecast)))
        assert HouseholdReserve(peak, confirmed_refills_only=True).protect(schedule, rows)[0].target_energy == energy("4.5")


def test_provisional_refill_can_be_planned_and_then_withdrawn_without_peak_import():
    from decimal import Decimal
    from test_simulator import span
    from custom_components.house_battery_control.planners import EVChargeLimit, EVParameters, Efficiency, GridChargingWindow, Simulator, TariffClassification

    req = request()
    params = req.simulator_params
    tariff = TariffClassification
    horizon = span(0, 120)
    refill = span(30, 60)
    forecast = tuple(replace(params.forecast[0], interval=period, house_consumption=energy(load),
                             import_tariff=kind, import_price=Decimal(buy), export_price=Decimal(sell))
                     for period, load, kind, buy, sell in [
                         (span(0, 30), "0", tariff.PEAK, ".4", ".30"),
                         (refill, "0", tariff.DYNAMIC_OFF_PEAK, ".03", "0"),
                         (span(60, 120), "3", tariff.PEAK, ".40", "0")])
    params = replace(params, horizon=horizon, forecast=forecast, ev_parameters=EVParameters(
        energy("10"), Efficiency(Decimal(1))), ev_charge_limit=EVChargeLimit.UNLIMITED, ev_charging_intervals=(refill,))
    for confirmed, floor in [(True, "2.8"), (False, "4.4")]:
        scenario = replace(req, battery_policy=replace(req.battery_policy, cycle_cost=Decimal(".005")),
                           simulator_params=replace(params, grid_charging_windows=(GridChargingWindow(refill, confirmed),)))
        plan = ExperimentalPlanner(confirmed_refills_only=True).plan(scenario)
        assert plan.schedule[0].target_energy == energy(floor)
        assert any(row.battery_charge > 0 for row in plan.simulation)
        if not confirmed:
            cancelled = Simulator(replace(params, grid_charging_windows=(), ev_charging_intervals=()))
            state = scenario.initial_simulation_state
            for command in plan.schedule:
                rows = cancelled.step(state, command)
                assert all(row.grid_import == 0 for row in rows)
                state = rows[-1].end


def test_equal_cost_export_moves_earlier_only_for_the_same_inventory_and_export(monkeypatch):
    from decimal import Decimal
    from test_simulator import power, span
    from custom_components.house_battery_control.planners import Efficiency, Price, ScheduleInterval

    req = request()
    params = req.simulator_params
    battery = replace(params.battery_parameters, discharge_efficiency=Efficiency(Decimal(1)))
    rows = tuple(replace(params.forecast[0], interval=span(a, b), house_consumption=energy("0"),
                         export_price=Price(Decimal(".12"))) for a, b in [(0, 15), (15, 60)])
    req = replace(req, simulator_params=replace(params, forecast=rows, battery_parameters=battery),
                  state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=energy("2"))))
    idle = lambda period: ScheduleInterval(period, None)
    discharge = lambda period: ScheduleInterval(period, power("-4"), energy("1"))
    late = (idle(rows[0].interval), discharge(rows[1].interval))
    early = (discharge(rows[0].interval), idle(rows[1].interval))
    monkeypatch.setattr("planner_experiments.planner.relaxed_schedule", lambda _: (None, late))
    monkeypatch.setattr(ExperimentalPlanner, "_alternatives", lambda *args: iter((early,)))
    for firm in (False, True):
        def solve(prefer, scenario=req):
            return ExperimentalPlanner(prefer_earlier_export=prefer, confirmed_refills_only=firm,
                                     refinement_edges=0, local_search_intervals=0).search(scenario)
        usual, preferred = solve(False), solve(True)
        assert usual.cost == preferred.cost
        assert usual.result.schedule[0].forced_battery_power is None
        assert preferred.result.schedule[0].forced_battery_power == power("-4")
        cheaper_later = replace(rows[1], export_price=Price(Decimal(".12000001")))
        changed = replace(req, simulator_params=replace(req.simulator_params, forecast=(rows[0], cheaper_later)))
        assert solve(True, changed).result.schedule[0].forced_battery_power is None
        zero_profit = replace(req, battery_policy=replace(req.battery_policy, cycle_cost=Price(Decimal(".12"))))
        assert solve(True, zero_profit).result.schedule[0].forced_battery_power is None


def test_crossing_export_trajectories_do_not_break_a_tie():
    from custom_components.house_battery_control.planners import ScheduleInterval, Simulator
    from planner_experiments.planner import _advances_export
    from test_simulator import span

    req = request()
    simulator = Simulator(req.simulator_params)
    state = req.initial_simulation_state
    rows = []
    for start in (0, 15, 30, 45):
        leg = ScheduleInterval(span(start, start + 15), None)
        segment = simulator.step(state, leg)
        rows.append(segment[0])
        state = segment[-1].end

    def trajectory(amounts):
        return tuple(replace(row, battery_discharge=energy(amount), grid_export=energy(amount))
                     for row, amount in zip(rows, amounts, strict=True))

    ends = trajectory(("1", "0", "0", "1"))
    middle = trajectory(("0", "1", "1", "0"))
    assert not _advances_export(ends, middle)
    assert not _advances_export(middle, ends)
    assert _advances_export(trajectory(("1", "1", "0", "0")), middle)
