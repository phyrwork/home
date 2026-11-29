"""Global analytical bounds versus replayed finite-domain optima."""

from dataclasses import replace
from decimal import Decimal, Overflow, ROUND_DOWN, localcontext
from fractions import Fraction
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import Efficiency, EnergyTargetRange, GridChargingWindow, Observation, Price
    from planners.heuristic.bounds import operating_lower_bound
    from planners.reference import ControlDomain, ReferencePlanner
finally:
    sys.path.pop(0)

from test_simulator import START, energy, power, request, span


@pytest.mark.parametrize("buy,sell,pv", [("-.4", ".3", "1"), (".4", "-.2", "0"), (".3", ".5", "3")])
@pytest.mark.parametrize("precision", [6, 28])
def test_bound_covers_signed_prices_and_partitioned_decimal_rows(buy, sell, pv, precision):
    req = request()
    params = req.simulator_params
    tariff, = params.forecast
    tariff = replace(tariff, import_price=Price(Decimal(buy)), export_price=Price(Decimal(sell)),
                     pv_generation=energy(pv))
    req = replace(req, simulator_params=replace(params, forecast=(tariff,),
                  grid_charging_windows=(GridChargingWindow(params.horizon, True),)))
    domain = ControlDomain((START, span(0, 17).end, span(0, 31).end, params.horizon.end),
                           (None, power("4"), power("-4")), (energy("10"),), (energy("1"),))
    with localcontext() as ctx:
        ctx.prec = precision
        bound = operating_lower_bound(req)
        assert bound is not None
        assert bound <= ReferencePlanner(domain).search(req).cost
        if buy == ".4" and sell == "-.2":
            assert bound == 0


def test_inventory_bound_nearly_certifies_profitable_repeated_cycles():
    req = request()
    params = req.simulator_params
    tariff, = params.forecast
    tariff = replace(tariff, import_price=Price(Decimal(".01")), export_price=Price(Decimal(".1")),
                     house_consumption=energy("0"))
    targets = EnergyTargetRange(energy("0"), energy(".25"), energy(".25"))
    one = Efficiency(Decimal(1))
    battery = replace(params.battery_parameters, battery_capacity=energy(".25"), minimum_energy=energy("0"),
                      maximum_charge_power=power("1"), maximum_discharge_power=power("1"),
                      charge_efficiency=one, discharge_efficiency=one, charge_targets=targets, discharge_targets=targets)
    req = replace(req, simulator_params=replace(params, battery_parameters=battery, forecast=(tariff,),
                  grid_charging_windows=(GridChargingWindow(params.horizon, True),)),
                  battery_policy=replace(req.battery_policy, cycle_cost=Price(Decimal(0))),
                  state=replace(req.state, battery_energy=Observation(energy(".25"), START)))
    expected = Fraction("-.05875")
    bound = operating_lower_bound(req)
    assert bound is not None and 0 < expected - bound < Fraction("1e-16")
    times = (START, *(span(0, end).end for end in (15, 30, 45)), START + (span(0, 45).end - START) * 7 / 6,
             params.horizon.end)
    domain = ControlDomain(times, (power("1"), power("-1")), (energy(".25"),), (energy("0"),))
    assert ReferencePlanner(domain).search(req).cost == expected

def test_certificate_declined_when_overflow_can_saturate_to_finite_cost() -> None:
    req = request()
    params = req.simulator_params
    horizon = span(0, 120)
    tariff, = params.forecast
    req = replace(req, simulator_params=replace(params, horizon=horizon, forecast=(
        replace(tariff, interval=horizon, house_consumption=energy("1000000")),)))
    req = replace(req, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=params.battery_parameters.minimum_energy)))
    domain = ControlDomain((horizon.start, horizon.end), (None,), (), ())
    with localcontext() as ctx:
        ctx.Emax = 3
        ctx.Emin = -50
        ctx.rounding = ROUND_DOWN
        ctx.traps[Overflow] = False
        assert ReferencePlanner(domain).search(req).cost < 1000
        assert operating_lower_bound(req) is None


def test_inventory_slack_covers_rounded_transfer_at_exact_endpoint():
    from datetime import timedelta
    from planners import Interval

    req = request()
    params = req.simulator_params
    horizon = Interval(START, START + timedelta(microseconds=1))
    initial = energy(".9999")
    targets = EnergyTargetRange(energy("0"), initial, energy("1"))
    one = Efficiency(Decimal(1))
    battery = replace(params.battery_parameters, battery_capacity=initial, minimum_energy=energy("0"),
                      maximum_discharge_power=power("4e9"), charge_efficiency=one, discharge_efficiency=one,
                      charge_targets=targets, discharge_targets=targets)
    tariff = replace(params.forecast[0], interval=horizon, house_consumption=energy("0"),
                     import_price=Price(Decimal(0)), export_price=Price(Decimal(1)))
    req = replace(req, simulator_params=replace(params, battery_parameters=battery, forecast=(tariff,), horizon=horizon),
                  battery_policy=replace(req.battery_policy, cycle_cost=Price(Decimal(0))),
                  state=replace(req.state, battery_energy=Observation(initial, START)))
    with localcontext() as ctx:
        ctx.prec = 3
        domain = ControlDomain((horizon.start, horizon.end), (power("-4e9"),), (), (energy("0"),))
        best = ReferencePlanner(domain).search(req)
        assert best.result.simulation[-1].end.battery_energy == 0
        assert best.cost == -1 and best.cost < -Fraction(initial)
        bound = operating_lower_bound(req)
        assert bound is not None and bound <= best.cost
