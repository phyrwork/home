"""End-to-end operating-cost, service and certificate checks for StateSpacePlanner."""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import Efficiency, GridChargingWindow, Price
    from planners.reference import ControlDomain
    from planners.search import StateSpacePlanner
finally:
    sys.path.pop(0)

from test_simulator import constant_margin, energy, power, request, span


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
                  reserve_margin=constant_margin(params.horizon, "3.03"), battery_policy=replace(req.battery_policy,
                                         cycle_cost=Price(Decimal(".1"))))
    search = StateSpacePlanner().search(req)
    assert search.cost == search.lower_bound
    assert search.cost == Fraction("-.36")  # 0.9 kWh available above rounded 4.1 kWh reserve.
    for leg in search.result.schedule:
        if leg.forced_battery_power is not None and leg.forced_battery_power < 0:
            assert leg.target_energy >= Decimal("4.03")
    assert search.lower_bound is None or search.lower_bound <= search.cost
    assert search.result.schedule[0].interval.start == params.horizon.start
    assert search.result.schedule[-1].interval.end == params.horizon.end

    unforced = ControlDomain((params.horizon.start, params.horizon.end), (None,), (), ())
    finite = StateSpacePlanner(domain=unforced)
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
    planner = StateSpacePlanner()
    short = planner.search(replace(req, simulator_params=replace(params, horizon=half, forecast=(cheap,))))
    assert short.cost == 0
    assert short.result.simulation[-1].end.battery_energy == battery.minimum_energy
    long = planner.search(replace(req, simulator_params=replace(params, forecast=(cheap, peak))))
    assert long.cost == Fraction(".14")
    assert next(row for row in long.result.simulation if row.end.at == half.end).end.battery_energy == 3


def test_minute_optimum_is_certified_with_no_opt_in() -> None:
    req = request()
    planner = StateSpacePlanner()
    report = planner.search(req)
    assert report.gap == 0
    assert report.lower_bound == report.cost
    assert planner.plan(req) == report.result


def test_replanning_uses_only_current_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Search plans independently on both the first request and a loopback request."""
    from planners.legacy import LegacyPlanner

    def unexpected_legacy_call(*args: object) -> None:
        pytest.fail("Independent search invoked the legacy planner")

    monkeypatch.setattr(LegacyPlanner, "plan", unexpected_legacy_call)
    planner = StateSpacePlanner()
    req = request()
    first = planner.plan(req)
    assert first.state is None
    assert planner.plan(replace(req, previous_result=first)) == first


@pytest.mark.parametrize("unlimited", [False, True])
def test_relaxation_matches_simulator_ev_demand_and_permission(unlimited: bool) -> None:
    """Both the relaxed supply envelope and EV load follow the simulated settlement guard."""
    from datetime import timedelta
    from planners import EVChargeLimit, EVParameters, EVState, ScheduleInterval, SimulationState, Simulator
    from planners.relaxation import _slabs

    req = request()
    params = req.simulator_params
    tariff = replace(params.forecast[0], house_consumption=energy("0"),
                     import_price=Price(Decimal(1)), export_price=Price(Decimal(1)))
    mode = EVChargeLimit.UNLIMITED if unlimited else EVChargeLimit.BATTERY_CAPACITY
    limit = EVParameters(energy("1"), Efficiency(Decimal(1)))
    params = replace(params, ev_charge_limit=mode, ev_parameters=limit, ev_charging_power=power("4"),
                     ev_charging_intervals=(params.horizon,), forecast=(tariff,),
                     grid_charging_windows=(GridChargingWindow(params.horizon, False),))
    ev = None if unlimited else EVState(energy("0"))
    req = replace(req, simulator_params=params, ev_state=ev)
    initial = SimulationState(params.horizon.start, req.state.battery_energy.value,
                              ev.battery_energy if ev else None, None)
    slabs = _slabs(req, initial)
    split = params.horizon.start + timedelta(minutes=30)
    for slab in slabs:
        assert (max(m.power for m in slab.modes) > 0) == (unlimited or slab.interval.start < split)
    # With equal import/export prices, each mode's grid cost differs from the
    # EV demand only by its signed AC flow and discharge wear.
    expected_demand = Fraction(0)
    for slab in slabs:
        hours = Fraction((slab.interval.end - slab.interval.start) // timedelta(microseconds=1), 3_600_000_000)
        mode_at_right = slab.modes[-1]
        expected_demand += mode_at_right.cost - mode_at_right.power * hours
    physical = Simulator(params).step(initial, ScheduleInterval(params.horizon, None))
    assert expected_demand == sum(Fraction(row.ev_consumption) for row in physical) == (4 if unlimited else 1)


def test_rescaling_tariffs_and_wear_preserves_optimum() -> None:
    """The same strictly cheaper installation wins even at very small prices."""
    req = request()
    params = req.simulator_params
    base = params.forecast[0]
    cheap = replace(base, interval=span(0, 30), house_consumption=energy("0"),
                    import_price=Price(Decimal(-1)), export_price=Price(Decimal(4)))
    later = replace(base, interval=span(30, 60), house_consumption=energy("1"))
    req = replace(req, state=replace(req.state, battery_energy=replace(req.state.battery_energy, value=energy("1"))),
                  reserve_margin=constant_margin(req.simulator_params.horizon, "2"),
                  simulator_params=replace(params, forecast=(cheap, later),
                                           grid_charging_windows=(GridChargingWindow(cheap.interval, True),)))
    planner = StateSpacePlanner()
    result = planner.search(req)
    assert result.gap == 0

    factor = Decimal(".000001")
    scaled = replace(req, battery_policy=replace(req.battery_policy, cycle_cost=Price(req.battery_policy.cycle_cost * factor)),
                     simulator_params=replace(req.simulator_params, forecast=tuple(
                         replace(row, import_price=Price(row.import_price * factor), export_price=Price(row.export_price * factor))
                         for row in req.simulator_params.forecast)))
    cheaper = planner.search(scaled)
    assert cheaper.result.schedule == result.result.schedule
    assert cheaper.cost == result.cost * Fraction(factor)
