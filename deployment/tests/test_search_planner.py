"""End-to-end operating-cost, service and certificate checks for SearchPlanner."""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import Efficiency, GridChargingWindow, Price
    from planners.errors import PlanningRequestError
    from planners.reference import ControlDomain
    from planners.search import SearchPlanner
finally:
    sys.path.pop(0)

from test_search_refinement import operating_cost
from test_simulator import energy, power, request, span


def test_unrestricted_vs_finite_signed_export_and_reserve() -> None:
    req = request()
    params = req.simulator_params
    base, = params.forecast
    params = replace(params, battery_parameters=replace(params.battery_parameters,
                     discharge_efficiency=Efficiency(Decimal(1))),
                     forecast=(replace(base, house_consumption=energy("0"), export_price=Price(Decimal("-.1")),
                                       interval=span(0, 30)),
                               replace(base, house_consumption=energy("0"), export_price=Price(Decimal(".5")),
                                       interval=span(30, 60))))
    req = replace(req, simulator_params=params,
                  battery_policy=replace(req.battery_policy, reserve_margin=energy("3.03"),
                                         cycle_cost=Price(Decimal(".1"))))
    search = SearchPlanner(allow_uncertified=True).search(req)
    assert search.cost == operating_cost(req, search.result.schedule)
    assert search.cost == Fraction("-.36")  # 0.9 kWh available above rounded 4.1 kWh reserve.
    for leg in search.result.schedule:
        if leg.forced_battery_power is not None and leg.forced_battery_power < 0:
            assert leg.target_energy >= Decimal("4.03")
    assert search.lower_bound is None or search.lower_bound <= search.cost
    assert search.result.schedule[0].interval.start == params.horizon.start
    assert search.result.schedule[-1].interval.end == params.horizon.end

    # Restrict the controller to holding. Its certificate is exact in this domain.
    hold = ControlDomain((params.horizon.start, params.horizon.end), (power("0"),), (), ())
    finite = SearchPlanner(domain=hold)
    reference = finite.search(req)
    assert reference.domain != search.domain
    assert reference.cost == reference.lower_bound == 0 and reference.gap == 0
    assert reference.result == finite.plan(req)


def test_zero_terminal_reward_lets_value_of_morning_demand_emerge() -> None:
    req = request()
    half = span(0, 30)
    morning = span(30, 60)
    base, = req.simulator_params.forecast
    cheap = replace(base, interval=half, house_consumption=energy("0"), import_price=Price(Decimal(".07")),
                    export_price=Price(Decimal("0")))
    peak = replace(cheap, interval=morning, house_consumption=energy("2"), import_price=Price(Decimal(".40")))
    one = Efficiency(Decimal(1))
    battery = replace(req.simulator_params.battery_parameters, charge_efficiency=one, discharge_efficiency=one)
    params = replace(req.simulator_params, battery_parameters=battery, grid_charging_windows=(GridChargingWindow(half, True),))
    req = replace(req, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=battery.minimum_energy)),
                  battery_policy=replace(req.battery_policy, cycle_cost=Price(Decimal("0"))))
    planner = SearchPlanner(allow_uncertified=True)
    short = planner.search(replace(req, simulator_params=replace(params, horizon=half, forecast=(cheap,))))
    assert short.cost == 0
    assert short.result.simulation[-1].end.battery_energy == battery.minimum_energy
    long = planner.search(replace(req, simulator_params=replace(params, forecast=(cheap, peak))))
    assert long.cost == Fraction(".14")
    assert next(row for row in long.result.simulation if row.end.at == half.end).end.battery_energy == 3


def test_uncertified_result_requires_explicit_opt_in() -> None:
    req = request()
    # The tariff envelope grants a physically impossible free discharge with
    # insufficient starting inventory. It cannot certify this witness.
    req = replace(req, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=energy("1"))))
    planner = SearchPlanner()
    report = planner.search(req)
    assert report.gap is not None and report.gap > 0
    with pytest.raises(PlanningRequestError):
        planner.plan(req)
    assert SearchPlanner(allow_uncertified=True).plan(req) == report.result
    assert SearchPlanner(max_cost_gap=report.gap).plan(req) == report.result
    with pytest.raises(PlanningRequestError):
        SearchPlanner(max_cost_gap=report.gap / 2).plan(req)
