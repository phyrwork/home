"""Compare finite-domain labels against exhaustive segmentation and command words."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import combinations, product
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import (EVParameters, EVState, Efficiency, GridChargingWindow, Interval, Price,
                          ScheduleInterval, SimulationState, Simulator)
    from planners.errors import InfeasiblePlanError, PlanningRequestError
    from planners.reference import ControlDomain, ReferencePlanner
finally:
    sys.path.pop(0)

from test_simulator import constant_margin, START, energy, power, request, span


def test_segmented_schedule_oracle_with_signed_prices_and_wear():
    req = request()
    times = (START, *(span(0, minutes).end for minutes in (15, 30, 60)))
    params = req.simulator_params
    base, = params.forecast
    forecast = tuple(replace(base, interval=Interval(a, b), house_consumption=energy(load),
                             import_price=Price(Decimal(buy)), export_price=Price(Decimal(sell)))
                     for a, b, (load, buy, sell) in zip(times, times[1:], [
                         (".1", "-.22", ".01"), ("1", ".85", "-.1"), (".25", ".25", ".8")]))
    params = replace(params, forecast=forecast, grid_charging_windows=(GridChargingWindow(params.horizon, True),))
    req = replace(req, simulator_params=params)
    domain = ControlDomain(times, (None, power("4"), power("-4")),
                           (energy("5.2"), energy("10")), (energy("1"),))
    result = ReferencePlanner(domain).search(req)
    modes = [(None, None), (power("4"), energy("5.2")),
             (power("4"), energy("10")), (power("-4"), energy("1"))]
    cost_values = []
    sim = Simulator(params)
    for size in range(len(times) - 1):
        for boundaries in combinations(times[1:-1], size):
            for commands in product(modes, repeat=size + 1):
                state = SimulationState(START, req.state.battery_energy.value, None, None)
                cost = Fraction(0)
                for end, mode in zip((*boundaries, times[-1]), commands):
                    rows = sim.step(state, ScheduleInterval(Interval(state.at, end), *mode))
                    for row in rows:
                        tariff = next(f for f in forecast if f.interval.start <= row.start.at < f.interval.end)
                        cost += Fraction(row.grid_import) * Fraction(tariff.import_price)
                        cost -= Fraction(row.grid_export) * Fraction(tariff.export_price)
                        cost += (Fraction(row.battery_discharge) * Fraction(req.battery_policy.cycle_cost)
                                 / Fraction(params.battery_parameters.discharge_efficiency))
                    state = rows[-1].end
                cost_values.append(cost)
    assert len(cost_values) == 100
    assert min(cost_values) == result.cost
    assert result.metrics.dominated_edges > 0
    assert result == ReferencePlanner(domain).search(req)


def test_nonnegative_suffix_bound():
    req = request()
    params = req.simulator_params
    tariff, = params.forecast
    req = replace(req, simulator_params=replace(params, forecast=(replace(
        tariff, house_consumption=energy("0"), export_price=Price(Decimal(0))),)))
    times = (START, span(0, 30).end, params.horizon.end)
    domain = ControlDomain(times, (None,), (), ())
    outcome = ReferencePlanner(domain).search(req)
    assert outcome.cost == 0
    assert outcome.metrics.bound_pruned_states > 0


def test_reserve_only_filters_forced_discharge():
    req = request()
    req = replace(req, reserve_margin=constant_margin(req.simulator_params.horizon, "4"))
    times = (START, req.simulator_params.horizon.end)
    forced = ControlDomain(times, (power("-4"),), (), (energy("1"),))
    with pytest.raises(InfeasiblePlanError):
        ReferencePlanner(forced).search(req)
    plan = ReferencePlanner(replace(forced, powers=(None, power("-4")))).plan(req)
    assert plan.simulation[-1].end.battery_energy < energy("5")
    assert plan.schedule[0].forced_battery_power is None


def test_rejects_noninstallable_targets_and_partial_domain():
    req = request()
    domain = ControlDomain((START, req.simulator_params.horizon.end), (power("1"),), (energy("5.05"),), ())
    with pytest.raises(PlanningRequestError, match="target"):
        ReferencePlanner(domain).search(req)
    with pytest.raises(PlanningRequestError, match="horizon"):
        ReferencePlanner(replace(domain, times=(START, span(0, 15).end))).search(req)


def test_split_hold_cannot_create_ev_qualification_in_optimizer():
    req = request()
    params = req.simulator_params
    horizon = params.horizon
    half = span(0, 30).end
    tariff, = params.forecast
    forecast = tuple(replace(tariff, interval=interval, house_consumption=energy("0"),
                             import_price=Price(Decimal(price)), export_price=Price(Decimal(0)))
                     for interval, price in ((span(0, 30), "1"), (span(30, 60), "-1")))
    params = replace(params, ev_parameters=EVParameters(energy("3.7"), Efficiency(Decimal(1))),
                     ev_charging_intervals=(horizon,), forecast=forecast,
                     grid_charging_windows=(GridChargingWindow(horizon, False),))
    req = replace(req, simulator_params=params, ev_state=EVState(energy("0")))
    domain = ControlDomain((START, START + timedelta(microseconds=6), half, horizon.end),
                           (None, power("4")), (energy("10"),), ())
    result = ReferencePlanner(domain).search(req)
    assert sum(r.battery_charge for r in result.result.simulation if r.start.at >= half) == 0
    assert result.cost == ReferencePlanner(replace(domain, times=(START, half, horizon.end))).search(req).cost


def test_reference_menu_rejects_uninstallable_power_settings():
    req = request()
    times = (START, req.simulator_params.horizon.end)
    with pytest.raises(ValueError, match="forced zero"):
        ControlDomain(times, (power("0"),), (), ())
    with pytest.raises(PlanningRequestError, match="equipment setting"):
        ControlDomain(times, (power("2"),), (energy("10"),), ()).commands(req)


def test_physical_score_prices_import_and_export_separately_within_a_minute():
    from planners.operating_cost import OperatingCost

    req = request()
    horizon = span(0, 1)
    split = START + timedelta(seconds=30)
    base, = req.simulator_params.forecast
    base = replace(base, import_price=Price(Decimal(".40")), export_price=Price(Decimal(".10")))
    rows = (replace(base, interval=Interval(START, split), pv_generation=energy(".1"), house_consumption=energy("0")),
            replace(base, interval=Interval(split, horizon.end), pv_generation=energy("0"), house_consumption=energy(".1")))
    params = replace(req.simulator_params, horizon=horizon, forecast=rows)
    req = replace(req, simulator_params=params, state=replace(req.state, battery_energy=replace(
        req.state.battery_energy, value=params.battery_parameters.minimum_energy)))
    reference = ReferencePlanner(ControlDomain((START, horizon.end), (None,), (), ())).search(req)
    replay = Simulator(params).step(req.initial_simulation_state, ScheduleInterval(horizon, None))
    assert OperatingCost(req)(replay) == reference.cost == Fraction(3, 100)


def test_frozen_forecast_optimum_includes_legacy_witness():
    from planners.legacy import LegacyPlanner
    from planners.operating_cost import OperatingCost

    req = request()
    horizon = span(0, 2)
    base, = req.simulator_params.forecast
    req = replace(req, simulator_params=replace(req.simulator_params, horizon=horizon, forecast=(
        replace(base, interval=horizon, house_consumption=energy(".02")),)))
    legacy = LegacyPlanner(timedelta(minutes=10)).plan(req)
    times = tuple(sorted({leg.interval.start for leg in legacy.schedule} | {req.simulator_params.horizon.end}))
    battery = req.simulator_params.battery_parameters
    charge = {leg.target_energy for leg in legacy.schedule if (leg.forced_battery_power or 0) > 0}
    discharge = {leg.target_energy for leg in legacy.schedule if (leg.forced_battery_power or 0) < 0}
    domain = ControlDomain(times, (None, battery.maximum_charge_power, power("-4")),
                           tuple(sorted(charge | {energy("10")})), tuple(sorted(discharge | {energy("1")})))
    optimum = ReferencePlanner(domain).search(req)
    state = req.initial_simulation_state
    simulator = Simulator(req.simulator_params)
    score = OperatingCost(req)
    legacy_cost = Fraction(0)
    for leg in legacy.schedule:
        transitions = simulator.step(state, leg)
        legacy_cost += score(transitions)
        state = transitions[-1].end
    assert optimum.cost <= legacy_cost
