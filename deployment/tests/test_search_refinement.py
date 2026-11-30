"""Replay bounded witness refinement independently of its scoring and labels."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import (GridChargingWindow, Interval, PlanningRequest, Price, Schedule, ScheduleInterval,
                          SimulationState, Simulator)
    from planners.heuristic.refinement import _boundaries, refine
finally:
    sys.path.pop(0)

from test_simulator import constant_margin, energy, power, request


def operating_cost(req: PlanningRequest, schedule: Schedule) -> Fraction:
    """Replay an entire witness and price every tariff segment."""
    params = req.simulator_params
    sim = Simulator(params)
    state = SimulationState(params.horizon.start, req.state.battery_energy.value, None, None)
    total = Fraction(0)
    for leg in schedule:
        assert leg.interval.start == state.at
        for row in sim.step(state, leg):
            rate = next(f for f in params.forecast if f.interval.start <= row.start.at < f.interval.end)
            total += Fraction(row.grid_import) * Fraction(rate.import_price)
            total -= Fraction(row.grid_export) * Fraction(rate.export_price)
            total += Fraction(row.battery_discharge) / Fraction(params.battery_parameters.discharge_efficiency) * Fraction(req.battery_policy.cycle_cost)
            state = row.end
    assert state.at == params.horizon.end
    return total


def test_refinement_respects_equipment_power_settings() -> None:
    req = request()
    p = req.simulator_params
    forecast = replace(p.forecast[0], house_consumption=energy("0"), pv_generation=energy("1"),
                       import_price=Price(Decimal(".5")), export_price=Price(Decimal("-.2")))
    req = replace(req, simulator_params=replace(p, forecast=(forecast,),
                                               grid_charging_windows=(GridChargingWindow(p.horizon, True),)))
    seed = (ScheduleInterval(p.horizon, None),)
    chosen, visited, edges = refine(req, seed, 80)
    assert visited > 1 and 0 < edges <= 80
    assert operating_cost(req, chosen) <= operating_cost(req, seed)
    assert all(leg.forced_battery_power in p.battery_parameters.installable_powers for leg in chosen)
    assert (chosen, visited, edges) == refine(req, seed, 80)


@pytest.mark.parametrize("budget", [0, 1, 2, 9, 33])
def test_feasible_seed_preserved_and_reserve_barrier_enforced(budget: int) -> None:
    req = request()
    req = replace(req, reserve_margin=constant_margin(req.simulator_params.horizon, "3.03"))
    seed = (ScheduleInterval(req.simulator_params.horizon, None),)
    result, _, edges = refine(req, seed, budget)
    assert edges <= budget
    assert operating_cost(req, result) <= operating_cost(req, seed)
    for leg in result:
        if leg.forced_battery_power is not None and leg.forced_battery_power < 0:
            assert leg.target_energy >= energy("4.03")
    if budget <= 1:
        assert result == seed


def test_under_target_barrier_interior_switch_can_improve_flat_price_cell() -> None:
    req = request()
    p = req.simulator_params
    # A full battery starts above the reserve barrier. It can sell, recharge
    # and sell again within this single forecast interval.
    forecast = replace(p.forecast[0], house_consumption=energy("0"), import_price=Price(Decimal("-.3")),
                       export_price=Price(Decimal(".2")))
    b = replace(p.battery_parameters, maximum_discharge_power=power("20"),
                maximum_charge_power=power("20"))
    req = replace(req, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=energy("10"))),
                  battery_policy=replace(req.battery_policy, cycle_cost=Price(Decimal("0"))),
                  simulator_params=replace(p, battery_parameters=b, forecast=(forecast,),
                                           grid_charging_windows=(GridChargingWindow(p.horizon, True),)))
    seed = (ScheduleInterval(p.horizon, power("-20"), energy("1")),)
    chosen, _, edges = refine(req, seed, 256)
    assert 1 < len(chosen) and edges <= 256
    assert operating_cost(req, chosen) < operating_cost(req, seed)

def test_rounded_switch_time_does_not_create_a_recurring_one_tick_prefix() -> None:
    req = request()
    horizon = req.simulator_params.horizon
    tick = timedelta(microseconds=1)
    # At 3.2 kW stored, filling the battery takes one tick less than the horizon.
    stored = energy("6.8") + Decimal("3.2") / 3_600_000_000
    req = replace(req, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=stored)))
    hold = ScheduleInterval(horizon, None)
    assert horizon.start + tick not in _boundaries(req, (hold,), 8)
    # Genuine scheduled boundaries still survive, even at that same instant.
    split = (replace(hold, interval=Interval(horizon.start, horizon.start + tick)),
             replace(hold, interval=Interval(horizon.start + tick, horizon.end)))
    assert horizon.start + tick in _boundaries(req, split, 8)
