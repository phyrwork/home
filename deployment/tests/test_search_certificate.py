"""Challenge the guarded rational lower bound against simulator replays."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import product
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import (EVParameters, EVState, Efficiency, GridChargingWindow, Interval, Price,
                          ScheduleInterval, SimulationState, Simulator)
    from planners.certificate import certified_relaxation_bound
finally:
    sys.path.pop(0)

from test_simulator import START, energy, power, request, span


@pytest.mark.parametrize("below_floor,ev_enabled", [(False, True), (True, False)])
def test_bound_covers_segmented_signed_replays(below_floor: bool, ev_enabled: bool) -> None:
    req = request()
    params = req.simulator_params
    one, = params.forecast
    endpoints = (START, START + timedelta(microseconds=6), span(0, 30).end,
                 span(0, 30).end + timedelta(microseconds=1), params.horizon.end)
    forecast = tuple(replace(one, interval=interval, house_consumption=energy(".25"), pv_generation=energy(".26"),
                             import_price=Price(Decimal(buy)), export_price=Price(Decimal(sell)))
                     for interval, buy, sell in ((span(0, 30), "-.31", ".25"), (span(30, 60), ".42", "-.11")))
    params = replace(params, forecast=forecast, grid_charging_windows=(GridChargingWindow(params.horizon, not ev_enabled),))
    if ev_enabled:
        # The final EV tick is partially occupied; either side of the grid
        # zero crossing can have a negative tariff.
        params = replace(params, ev_parameters=EVParameters(energy("3.7000000001"), Efficiency(Decimal(1))),
                         ev_charging_intervals=(params.horizon,))
    stored = energy(".5") if below_floor else req.state.battery_energy.value
    req = replace(req, simulator_params=params, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=stored)),
                  ev_state=EVState(energy("0")) if ev_enabled else None)
    simulator = Simulator(params)
    bound = certified_relaxation_bound(req)
    assert bound is not None
    for modes in product(((None, None), (power("0"), None), (power("3"), energy("9")), (power("-4"), energy("1"))), repeat=4):
        state = SimulationState(START, stored, req.ev_state.battery_energy if ev_enabled else None, None)
        cost = Fraction(0)
        for end, mode in zip(endpoints[1:], modes):
            for row in simulator.step(state, ScheduleInterval(Interval(state.at, end), *mode)):
                rate = forecast[0 if row.start.at < endpoints[2] else 1]
                cost += Fraction(row.grid_import) * Fraction(rate.import_price) - Fraction(row.grid_export) * Fraction(rate.export_price)
                cost += Fraction(row.battery_discharge) * Fraction(req.battery_policy.cycle_cost) / Fraction(params.battery_parameters.discharge_efficiency)
                state = row.end
        assert cost >= bound


def test_analytic_price_and_guarded_context() -> None:
    req = request()
    params = req.simulator_params
    row, = params.forecast
    req = replace(req, simulator_params=replace(params, forecast=(replace(
        row, house_consumption=energy("0"), import_price=Price(Decimal("-1")), export_price=Price(Decimal("0"))),),
        grid_charging_windows=(GridChargingWindow(params.horizon, True),)))
    # Four AC kWh reach storage without clipping. Pure charging earns £4.
    optimum = Fraction(-4)
    bound = certified_relaxation_bound(req)
    assert bound is not None and 0 <= optimum - bound < Fraction(1, 10**6)
    with localcontext() as context:
        context.prec = 10
        assert certified_relaxation_bound(req) is None


def test_slab_eligibility_matches_exact_ev_transfer_when_metered_energy_underflows() -> None:
    from planners.relaxation import _slabs

    req = request()
    params = req.simulator_params
    params = replace(params, ev_parameters=EVParameters(energy("1e-80"), Efficiency(Decimal(1))),
                     ev_charging_intervals=(params.horizon,),
                     grid_charging_windows=(GridChargingWindow(params.horizon, False),))
    req = replace(req, simulator_params=params, ev_state=EVState(energy("0")))
    initial = SimulationState(START, req.state.battery_energy.value, energy("0"), None)
    with localcontext() as ctx:
        ctx.prec, ctx.Emin, ctx.Emax = 28, -24, 50
        first = next(Simulator(params).transitions(initial, ScheduleInterval(params.horizon, power("0"))))
        assert first.ev_consumption == 0 and first.end.ev_energy_remainder > 0
        assert _slabs(req, initial)[0].modes[-1].power == params.battery_parameters.maximum_charge_power
