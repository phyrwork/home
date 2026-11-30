"""Offline scenarios for the household energy simulator."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys

import pytest

# Import the independent package without initializing its HA integration.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import (
        BatteryParameters, BatteryPolicy, ReserveMarginInterval, Simulator, SimulatorParams, Efficiency, Energy, EVChargeLimit, EVParameters,
        EVState, ForecastInterval, GridChargingWindow, Interval, PlanningRequest, Power, Price,
        ScheduleInterval, SimulatedInterval, SimulationState, State, Observation, EnergyTargetRange, TariffClassification, PlanningResult,
    )
finally:
    sys.path.pop(0)

START = datetime(2026, 11, 19, 16, tzinfo=timezone.utc)


def span(start: int, end: int) -> Interval:
    return Interval(START + timedelta(minutes=start), START + timedelta(minutes=end))


def energy(value: str) -> Energy:
    return Energy(Decimal(value))


def power(value: str) -> Power:
    return Power(Decimal(value))


def constant_margin(horizon: Interval, value: str) -> tuple[ReserveMarginInterval, ...]:
    return (ReserveMarginInterval(horizon, energy(value), energy(value)),)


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


def run(req: PlanningRequest[None], forced: Power | None) -> tuple[SimulatedInterval, ...]:
    state = SimulationState(START, req.state.battery_energy.value, req.ev_state.battery_energy if req.ev_state else None, None)
    target = None
    if forced:
        battery = req.simulator_params.battery_parameters
        target = battery.charge_targets.maximum if forced > 0 else battery.discharge_targets.minimum
    control = ScheduleInterval(req.simulator_params.horizon, forced, target)
    step = Simulator(req.simulator_params).step
    output = step(state, control)
    assert step(state, control) == output
    assert output[0].start == state and output[-1].end.at == req.simulator_params.horizon.end
    assert all(left.end == right.start for left, right in zip(output, output[1:]))
    for row in output:
        assert abs(row.grid_import + row.pv_generation + row.battery_discharge
                   - row.grid_export - row.battery_charge - row.ev_consumption - row.house_consumption) < Decimal('1e-24')
        assert abs(row.end.battery_energy - row.start.battery_energy
                   - row.battery_charge * req.simulator_params.battery_parameters.charge_efficiency
                   + row.battery_discharge / req.simulator_params.battery_parameters.discharge_efficiency) < Decimal('1e-24')
    return output


def test_unforced_load_following_then_floor() -> None:
    req = request()
    req = replace(req, state=replace(req.state, battery_energy=Observation(energy("2"), START)))
    supplying, importing = run(req, None)
    assert supplying.battery_discharge == Decimal(".9")
    assert supplying.end.at == span(0, 27).end
    assert importing.end.battery_energy == 1 and importing.grid_import == Decimal("1.1")


def test_surplus_pv_is_exported_and_forecast_boundary_is_preserved() -> None:
    req = request()
    first = replace(req.simulator_params.forecast[0], interval=span(0, 30), pv_generation=energy("3"), house_consumption=energy("1"))
    second = replace(first, interval=span(30, 60), pv_generation=energy("0"))
    sunny, dark = run(replace(
        req,
        simulator_params=replace(
            req.simulator_params,
            forecast=(first, second),
        ),
    ), None)
    assert sunny.grid_export == 2 and sunny.battery_charge == 0
    assert dark.battery_discharge == 1 and dark.grid_import == 0


def test_forced_charge_clamps_to_power_and_stops_at_full() -> None:
    req = request()
    req = replace(
        req,
        state=replace(req.state, battery_energy=Observation(energy("8.4"), START)),
        simulator_params=replace(
            req.simulator_params,
            grid_charging_windows=(GridChargingWindow(req.simulator_params.horizon, True),),
        ),
    )
    charging, full = run(req, power("4"))
    assert charging.end.at == span(0, 30).end
    assert charging.battery_charge == 2 and charging.end.battery_energy == 10
    assert full.battery_charge == 0 and full.battery_discharge == 1 and full.grid_import == 0


def test_forced_export_and_disconnected_dynamic_window() -> None:
    req = request()
    req = replace(
        req,
        simulator_params=replace(
            req.simulator_params,
            grid_charging_windows=(GridChargingWindow(req.simulator_params.horizon, False),),
            ev_charging_intervals=(req.simulator_params.horizon,),
        ),
    )
    blocked, = run(req, power("4"))
    assert blocked.ev_consumption == blocked.battery_charge == 0
    assert blocked.battery_discharge == 2
    exporting, depleted = run(req, power("-4"))
    assert exporting.battery_discharge == Decimal("3.6")
    assert exporting.grid_export == Decimal("1.8")
    assert depleted.end.battery_energy == 1


def test_ev_finishes_but_permission_survives_until_settlement_boundary() -> None:
    req = request(charge="2")
    req = replace(
        req,
        ev_state=EVState(energy("61.668")),
        simulator_params=replace(
            req.simulator_params,
            ev_parameters=EVParameters(energy("63"), Efficiency(Decimal(".9"))),
            ev_charging_intervals=(req.simulator_params.horizon,),
            grid_charging_windows=(GridChargingWindow(req.simulator_params.horizon, False),),
        ),
    )
    charging_ev, qualified, expired = run(req, power("2"))
    assert charging_ev.end.at == span(0, 12).end
    assert charging_ev.ev_consumption == Decimal("1.48") and charging_ev.end.ev_battery_energy == 63
    assert charging_ev.end.qualified_grid_charging_until == span(0, 30).end
    assert qualified.ev_consumption == 0 and qualified.battery_charge == Decimal(".6")
    assert qualified.end.qualified_grid_charging_until is None
    assert expired.battery_charge == 0 and expired.battery_discharge == 1
    resumed = Simulator(req.simulator_params).step(charging_ev.end, ScheduleInterval(span(12, 60), power("2"), energy("10")))
    assert resumed == (qualified, expired)
    from planners._schedule import physical_schedule

    command = ScheduleInterval(span(0, 60), power("2"), energy("10"))
    assert physical_schedule((command,), (charging_ev, qualified, expired), Simulator(req.simulator_params)) == (
        replace(command, interval=span(0, 30)), ScheduleInterval(span(30, 60), None),
    )


def test_ev_can_charge_without_house_battery_window() -> None:
    req = request()
    req = replace(
        req,
        ev_state=EVState(energy("0")),
        simulator_params=replace(
            req.simulator_params,
            ev_parameters=EVParameters(energy("63"), Efficiency(Decimal("1"))),
            ev_charging_intervals=(span(10, 40),),
        ),
    )
    before, during, after = run(req, None)
    assert before.ev_consumption == after.ev_consumption == 0
    assert during.ev_consumption == Decimal("3.7") and during.end.qualified_grid_charging_until is None


def test_invalid_step_boundaries_and_below_floor_recovery() -> None:
    req = request(charge="2")
    state = SimulationState(START, energy(".5"), None, None)
    step = Simulator(req.simulator_params).step
    for interval in (span(1, 60), span(0, 61)):
        with pytest.raises(ValueError):
            step(state, ScheduleInterval(interval, None))
    req = replace(
        req,
        state=replace(req.state, battery_energy=Observation(energy(".5"), START)),
        simulator_params=replace(
            req.simulator_params,
            grid_charging_windows=(GridChargingWindow(req.simulator_params.horizon, True),),
        ),
    )
    row, = run(req, power("2"))
    assert row.end.battery_energy == Decimal("2.1")


@pytest.mark.parametrize(("solar", "reserve"), [
    ("0", "2.052631578947368421052631579"),
    ("0.5", "1.526315789473684210526315790"),
])
def test_legacy_reverse_reserve_covers_forward_load(solar: str, reserve: str) -> None:
    """Spend the starting energies calculated in the legacy reverse-reserve test."""
    req = request()
    req = replace(
        req,
        state=replace(req.state, battery_energy=Observation(energy(reserve), START)),
        simulator_params=replace(
            req.simulator_params,
            battery_parameters=replace(req.simulator_params.battery_parameters, discharge_efficiency=Efficiency(Decimal(".95"))),
            forecast=(replace(req.simulator_params.forecast[0], house_consumption=energy("1"), pv_generation=energy(solar)),),
        ),
    )
    row, = run(req, None)
    assert abs(row.end.battery_energy - 1) < Decimal("1e-24")
    assert row.grid_import == 0 and row.battery_discharge == 1 - Decimal(solar)


def test_existing_iog_idle_projection_checkpoints() -> None:
    """Project idle charger draw across recorded dispatches and the static handover."""
    import yaml

    fixture = (Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"
               / "tests/scenarios/projections/iog_ev_finished_2026_09_22.yaml")
    data = yaml.safe_load(fixture.read_text())
    dispatches = tuple(Interval(datetime.fromisoformat(d["start"]), datetime.fromisoformat(d["end"]))
                       for d in data["observed"]["planned_dispatches"])
    static_start = datetime.fromisoformat("2026-09-22T23:30:00+01:00")
    horizon = Interval(dispatches[1].start, static_start + timedelta(minutes=5))
    req = request(charge="1")
    # Represent the projected standby watts as site load. EV SOC was not observed.
    standby_kw = Decimal(str(data["projection"]["ev_power_w"])) / 1000
    duration_hours = Decimal((horizon.end - horizon.start).total_seconds()) / 3600
    req = replace(
        req,
        state=State(Observation(energy("4.9"), horizon.start)),
        simulator_params=replace(
            req.simulator_params,
            horizon=horizon,
            forecast=(replace(req.simulator_params.forecast[0], interval=horizon,
                                    house_consumption=Energy(standby_kw * duration_hours)),),
            grid_charging_windows=(GridChargingWindow(Interval(horizon.start, static_start), False),
                                         GridChargingWindow(Interval(static_start, horizon.end), True)),
            ev_charging_intervals=dispatches,
        ),
    )
    state = SimulationState(horizon.start, req.state.battery_energy.value, None, None)
    rows = Simulator(req.simulator_params).step(state, ScheduleInterval(horizon, power("1"), energy("10")))
    for checkpoint in data["steps"]:
        at = datetime.fromisoformat(checkpoint["at"])
        row = next(row for row in rows if row.start.at <= at < row.end.at)
        assert (row.battery_charge > 0) == checkpoint["charge_allowed"]


@pytest.mark.parametrize(("start", "end", "hours"), [
    ("2026-09-22T23:30:00+01:00", "2026-09-23T05:30:00+01:00", 6),
    ("2026-03-28T23:30:00+00:00", "2026-03-29T05:30:00+01:00", 5),
    ("2026-10-24T23:30:00+01:00", "2026-10-25T05:30:00+00:00", 7),
])
def test_legacy_overnight_windows_deliver_elapsed_hours(start: str, end: str, hours: int) -> None:
    """Reuse the charge guard's ordinary, spring-forward and fall-back windows."""
    window = Interval(datetime.fromisoformat(start), datetime.fromisoformat(end))
    horizon = Interval(window.start - timedelta(minutes=1), window.end + timedelta(minutes=1))
    req = request(charge="1")
    req = replace(
        req,
        state=State(Observation(energy("1"), horizon.start)),
        simulator_params=replace(
            req.simulator_params,
            horizon=horizon,
            forecast=(replace(req.simulator_params.forecast[0], interval=horizon, house_consumption=energy("0")),),
            grid_charging_windows=(GridChargingWindow(window, True),),
        ),
    )
    step = Simulator(req.simulator_params).step
    state = SimulationState(horizon.start, req.state.battery_energy.value, None, None)
    before, active, after = step(state, ScheduleInterval(horizon, power("1"), energy("10")))
    assert active.interval == window
    assert active.grid_import == active.battery_charge == hours
    assert before.battery_charge == after.battery_charge == 0


@pytest.mark.parametrize(("kw", "qualified"), [(".0028", False), (".050", False), (".050001", True)])
def test_legacy_guard_power_threshold(kw: str, qualified: bool) -> None:
    """Exercise the physical power predicate used by the smart-charge guard."""
    req = request(charge="1")
    req = replace(
        req,
        ev_state=EVState(energy("0")),
        simulator_params=replace(
            req.simulator_params,
            ev_parameters=EVParameters(energy("63"), Efficiency(Decimal("1"))),
            ev_charging_power=power(kw),
            ev_charging_intervals=(req.simulator_params.horizon,),
            grid_charging_windows=(GridChargingWindow(req.simulator_params.horizon, False),),
        ),
    )
    rows = run(req, power("1"))
    assert all((row.battery_charge > 0) == qualified for row in rows)
    assert sum(row.battery_charge for row in rows) == int(qualified)
    if qualified:
        assert [row.interval for row in rows] == [span(0, 30), span(30, 60)]


def test_legacy_middle_half_hour_prorates_forecast_energy() -> None:
    req = request()
    middle = span(15, 45)
    state = SimulationState(middle.start, energy("1"), None, None)
    row, = Simulator(req.simulator_params).step(state, ScheduleInterval(middle, None))
    assert row.house_consumption == row.grid_import == 1


def test_legacy_power_limited_house_demand_imports_remainder() -> None:
    """The legacy reserve example asks a 5 kW battery to supply a 6 kW load."""
    req = request()
    req = replace(
        req,
        state=replace(req.state, battery_energy=Observation(energy("10"), START)),
        simulator_params=replace(
            req.simulator_params,
            battery_parameters=replace(req.simulator_params.battery_parameters, maximum_discharge_power=power("5")),
            forecast=(replace(req.simulator_params.forecast[0], house_consumption=energy("6")),),
        ),
    )
    row, = run(req, None)
    assert row.battery_discharge == 5 and row.grid_import == 1


@pytest.mark.parametrize("forced", [None, power("-4")])
def test_legacy_below_floor_observation_cannot_discharge(forced: Power | None) -> None:
    req = request()
    req = replace(req, state=replace(req.state, battery_energy=Observation(energy(".5"), START)))
    row, = run(req, forced)
    assert row.battery_discharge == 0 and row.grid_import == 2
    assert row.end.battery_energy == Decimal(".5")


def test_legacy_dynamic_reserve_does_not_raise_unforced_floor() -> None:
    req = request()
    req = replace(req, state=replace(req.state, battery_energy=Observation(energy("2"), START)),
                  reserve_margin=constant_margin(req.simulator_params.horizon, "2"))
    supplying, depleted = run(req, None)
    assert supplying.battery_discharge == Decimal(".9")
    assert supplying.end.battery_energy == depleted.end.battery_energy == req.simulator_params.battery_parameters.minimum_energy


def test_shared_ev_equipment_accepts_different_branch_states() -> None:
    base = request()
    params = replace(
        base.simulator_params,
        ev_parameters=EVParameters(energy("63"), Efficiency(Decimal("1"))),
        ev_charging_intervals=(span(0, 60),),
    )
    simulator = Simulator(params)
    control = ScheduleInterval(span(0, 60), None)
    full = SimulationState(START, energy("5"), energy("63"), None)
    assert sum(row.ev_consumption for row in simulator.step(full, control)) == 0
    partial = replace(full, ev_battery_energy=energy("62"))
    assert sum(row.ev_consumption for row in simulator.step(partial, control)) == 1

    with pytest.raises(ValueError, match="supplied together"):
        replace(base, simulator_params=params)
    with pytest.raises(ValueError, match="exceeds battery capacity"):
        replace(base, simulator_params=params, ev_state=EVState(energy("64")))


@pytest.mark.parametrize(("forced", "target"), [("2", "5.8"), ("-3.6", "3")])
def test_target_releases_to_house_demand(forced: str, target: str) -> None:
    req = request(charge="2", discharge="3.6")
    params = replace(req.simulator_params, grid_charging_windows=(GridChargingWindow(span(0, 60), True),))
    # A later forecast boundary must not re-arm charging after ordinary drawdown.
    forecast = replace(params.forecast[0], interval=span(0, 45), house_consumption=energy("1.5"))
    params = replace(params, forecast=(forecast, replace(forecast, interval=span(45, 60), house_consumption=energy(".5"))))
    state = SimulationState(START, energy("5"), None, None)
    control = ScheduleInterval(params.horizon, power(forced), energy(target))
    active, released, remaining = Simulator(params).step(state, control)
    assert active.end.at == span(0, 30).end
    assert active.end.battery_energy == energy(target)
    for row in (released, remaining):
        assert row.battery_discharge == row.house_consumption
        assert row.battery_charge == row.grid_export == 0


def test_target_range_rounding_and_infeasible_limits() -> None:
    targets = EnergyTargetRange(energy("1.05"), energy("2"), energy(".2"))
    assert targets.at_least(energy("1.3")) == energy("1.45")
    assert targets.at_most(energy("1.3")) == energy("1.25")
    assert targets.at_most(energy("3")) == energy("1.85")
    assert targets.at_least(energy("1.85")) == energy("1.85")
    assert targets.at_least(energy("1.9")) is None
    assert targets.at_most(energy("1")) is None


def test_control_requires_installable_directional_target() -> None:
    req = request()
    for forced, target in ((power("1"), None), (None, energy("2"))):
        with pytest.raises(ValueError, match="target_energy"):
            ScheduleInterval(span(0, 60), forced, target)
    for target in (None, energy("2")):
        with pytest.raises(ValueError, match="forced zero"):
            ScheduleInterval(span(0, 60), power("0"), target)
    for setting in ("1", "-1", "5", "-5"):
        with pytest.raises(ValueError, match="equipment maximum"):
            Simulator(req.simulator_params).step(
                req.initial_simulation_state, ScheduleInterval(span(0, 60), power(setting), energy("5"))
            )
    with pytest.raises(ValueError, match="installable"):
        Simulator(req.simulator_params).step(
            SimulationState(START, energy("5"), None, None),
            ScheduleInterval(span(0, 60), power("-4"), energy("2.05")),
        )


def test_previous_result_carries_strategy_state_and_controls() -> None:
    req = request()
    result = PlanningResult(state=START, generated_at=START,
                            schedule=(ScheduleInterval(span(0, 60), None),), simulation=run(req, None))
    resumed = PlanningRequest(simulator_params=req.simulator_params, state=req.state, ev_state=None,
                              battery_policy=req.battery_policy, previous_result=result)
    assert resumed.previous_result == result
    static, dynamic = TariffClassification.STATIC_OFF_PEAK, TariffClassification.DYNAMIC_OFF_PEAK
    assert static.is_off_peak and dynamic.is_off_peak
    assert dynamic.is_dynamic and not static.is_dynamic
    assert not TariffClassification.PEAK.is_off_peak

def test_independently_timed_battery_observations() -> None:
    req = request()
    earlier = START - timedelta(minutes=5)
    local_time = earlier.astimezone(timezone(timedelta(hours=1)))
    state = State(Observation(energy("5"), local_time))
    assert replace(req, state=state).state.battery_energy.at == earlier
    assert state.battery_energy.at.tzinfo is timezone.utc
    future = START + timedelta(seconds=1)
    with pytest.raises(ValueError, match="after planning time"):
        replace(req, state=replace(state, battery_energy=Observation(energy("5"), future)))
    with pytest.raises(ValueError, match="timezone-aware"):
        Observation(None, START.replace(tzinfo=None))


def test_projection_finds_moving_reserve_inside_forecast() -> None:
    from planners import LegacyPlanner

    base = request()
    battery = replace(base.simulator_params.battery_parameters, discharge_efficiency=Efficiency(Decimal(1)),
                      discharge_targets=EnergyTargetRange(energy("1"), energy("10"), energy("1")))
    # Initial reserve is 2.5, rounded to 3. At 20 minutes it falls to 2;
    # the battery then has 2.6, enough to clear the 0.2 export margin.
    forecast = replace(base.simulator_params.forecast[0], house_consumption=energy("1.5"))
    req = replace(base, state=State(Observation(energy("3.1"), START)),
                  simulator_params=replace(base.simulator_params, battery_parameters=battery, forecast=(forecast,)))
    result = LegacyPlanner(timedelta(minutes=10)).plan(req)
    idle, exporting, released = result.schedule
    assert idle.interval == span(0, 20) and idle.forced_battery_power is None
    assert exporting.interval == span(20, 26) and exporting.target_energy == 2
    assert released.interval == span(26, 60) and released.forced_battery_power is None
    assert result.simulation[-1].end.at == req.simulator_params.horizon.end


def test_projection_cycles_from_simulated_full_and_retains_first_state() -> None:
    from planners import LegacyPlanner

    base = request()
    params = base.simulator_params
    window = GridChargingWindow(params.horizon, True)
    forecast = replace(params.forecast[0], import_tariff=TariffClassification.STATIC_OFF_PEAK,
                       house_consumption=energy("0"), import_price=Price(Decimal("0")))
    req = replace(base, state=State(Observation(energy("9.2"), START)),
                  simulator_params=replace(params, forecast=(forecast,), grid_charging_windows=(window,)),
                  battery_policy=replace(base.battery_policy, cycle_cost=Price(Decimal(0))))
    planner = LegacyPlanner(timedelta(minutes=10))
    result = planner.plan(req)
    assert result == planner.plan(req)
    assert result.state.cycle is None and result.state.last_cycle_observation_at is None
    assert result.schedule[0].interval == span(0, 15)
    assert result.schedule[1].interval == span(15, 25)
    assert result.schedule[1].forced_battery_power == -4
    assert result.schedule[2].forced_battery_power == 4
    simulator = Simulator(req.simulator_params)
    state = result.simulation[0].start
    for control in result.schedule:
        state = simulator.step(state, control)[-1].end
    assert state == result.simulation[-1].end


def test_projection_starts_cycle_when_its_future_recharge_becomes_authorized() -> None:
    from planners import LegacyPlanner

    base = request()
    params = base.simulator_params
    forecast = replace(params.forecast[0], house_consumption=energy("0"), import_price=Price(Decimal(0)),
                       import_tariff=TariffClassification.DYNAMIC_OFF_PEAK)
    req = replace(base, state=State(Observation(energy("10"), START)),
                  reserve_margin=constant_margin(params.horizon, "8.9"), battery_policy=BatteryPolicy(Price(Decimal(0))),
                  simulator_params=replace(params, forecast=(forecast,),
                                           grid_charging_windows=(GridChargingWindow(span(30, 60), True),)))
    result = LegacyPlanner(timedelta(minutes=10)).plan(req)
    assert result.schedule[0].interval == span(0, 20)
    assert result.schedule[0].forced_battery_power is None
    assert result.schedule[1].forced_battery_power == -4
    assert result.schedule[1].target_energy == Decimal("9.9")
    assert result.state.cycle is None


@pytest.mark.parametrize(("capacity", "offset_us", "house_charge"), [
    ("3.699999997", -1, "0"), ("3.7", 0, "0"), ("3.700000001", 1, "2"),
])
def test_ev_completion_is_independent_of_house_control_partitions(
    capacity: str, offset_us: int, house_charge: str,
) -> None:
    params = request().simulator_params
    simulator = Simulator(replace(
        params, ev_parameters=EVParameters(energy(capacity), Efficiency(Decimal(1))),
        ev_charging_intervals=(params.horizon,),
        grid_charging_windows=(GridChargingWindow(params.horizon, False),),
    ))
    half = span(0, 30).end
    finish = half + timedelta(microseconds=offset_us)
    results = []
    for cuts in ([], [START + timedelta(microseconds=6), START + timedelta(seconds=19)]):
        state = SimulationState(START, energy("5"), energy("0"), None)
        trace = []
        for end in [*cuts, half]:
            trace.extend(simulator.step(state, ScheduleInterval(Interval(state.at, end), None)))
            state = trace[-1].end
        results.append(state)
        trace.extend(simulator.step(state, ScheduleInterval(span(30, 60), power("4"), energy("10"))))
        last_ev = next(row for row in reversed(trace) if row.ev_consumption > 0)
        assert last_ev.end.at == finish
        assert last_ev.end.ev_battery_energy == energy(capacity)
        assert sum(row.battery_charge for row in trace) == Decimal(house_charge)
    assert results[0] == results[1]


def test_high_precision_capacity_survives_hold_and_tiny_discharge() -> None:
    """An input above the context precision remains within capacity at every boundary."""
    base = request(discharge="1e-30")
    capacity = energy("10.000000000000000000000000009")
    params = base.simulator_params
    forecast = tuple(replace(params.forecast[0], interval=interval, house_consumption=energy("0")) for interval in (span(0, 30), span(30, 60)))
    params = replace(params, forecast=forecast, battery_parameters=replace(params.battery_parameters,
                                                                           battery_capacity=capacity))
    simulator = Simulator(params)
    initial = SimulationState(START, capacity, None, None)
    held = simulator.step(initial, ScheduleInterval(params.horizon, None))
    assert all(row.end.battery_energy == capacity and row.battery_charge == row.battery_discharge == 0
               for row in held)
    discharged = simulator.step(initial, ScheduleInterval(params.horizon, power("-1e-30"), energy("1")))
    assert all(row.end.battery_energy <= row.start.battery_energy <= capacity for row in discharged)

    from planners.search import StateSpacePlanner
    req = replace(base, simulator_params=params, state=replace(base.state, battery_energy=Observation(capacity, START)))
    result = StateSpacePlanner().plan(req)
    assert result.simulation[-1].end.at == params.horizon.end


def test_unforced_saturation_preserves_high_precision_floor() -> None:
    """House demand may discharge down to the exact physical floor."""
    req = request()
    floor = energy("1.000000000000000000000000009")
    params = req.simulator_params
    params = replace(params, battery_parameters=replace(params.battery_parameters, minimum_energy=floor))
    initial = SimulationState(START, energy("2"), None, None)
    rows = Simulator(params).step(initial, ScheduleInterval(params.horizon, None))
    assert rows[-1].end.battery_energy == floor
    assert all(row.end.battery_energy >= floor for row in rows)


def test_planning_result_requires_state_continuity_at_command_boundaries() -> None:
    req = request()
    sim = Simulator(req.simulator_params)
    first = ScheduleInterval(span(0, 30), None)
    second = ScheduleInterval(span(30, 60), None)
    before = sim.step(req.initial_simulation_state, first)
    after = sim.step(replace(before[-1].end, battery_energy=energy("10")), second)
    with pytest.raises(ValueError, match="preceding end state"):
        PlanningResult(None, START, (first, second), before + after)


@pytest.mark.parametrize(("limit", "soc", "minutes", "total"), [
    (EVChargeLimit.BATTERY_CAPACITY, "1", [10, 35], "1"),
    (EVChargeLimit.BATTERY_CAPACITY, "2", [], "0"),
    (EVChargeLimit.UNLIMITED, None, [10, 50], "2"),
    (EVChargeLimit.UNLIMITED, "2", [10, 50], "2"),
])
def test_ev_charge_limit_applies_to_forecast_and_transitions(
    limit: EVChargeLimit, soc: str | None, minutes: list[int], total: str,
) -> None:
    """The finite and unlimited forecasts agree with actual simulated charger demand."""
    req = request()
    vehicle = EVParameters(energy("2"), Efficiency(Decimal(1)))
    params = replace(req.simulator_params, ev_parameters=vehicle, ev_charge_limit=limit,
                     ev_charging_power=power("4"), ev_charging_intervals=(span(0, 10), span(30, 50)))
    initial = EVState(energy(soc)) if soc is not None else None
    simulator = Simulator(params)
    start = replace(req, simulator_params=params, ev_state=initial).initial_simulation_state
    assert simulator.ev_consumption(start, params.horizon.end) == Decimal(total)
    expected = simulator.expected_ev_charging(initial)
    assert [i.end for i in expected] == [START + timedelta(minutes=n) for n in minutes]
    rows = run(replace(req, simulator_params=params, ev_state=initial), None)
    assert abs(sum(r.ev_consumption for r in rows) - Decimal(total)) < Decimal("1e-24")
    assert [r.interval for r in rows if r.ev_consumption] == list(expected)
    assert rows[-1].end.ev_battery_energy == (None if initial is None else vehicle.battery_capacity)
    assert params.ev_parameters == vehicle


@pytest.mark.parametrize(("forced", "goal", "legs"), [
    (None, None, 1),
    (power("4"), energy("10"), 1),
    (power("4"), energy("5.1"), 3),
])
def test_emitted_schedule_coalesces_only_equivalent_commands(forced, goal, legs) -> None:
    req = request()
    params = replace(req.simulator_params, grid_charging_windows=(GridChargingWindow(span(0, 60), True),))
    simulator = Simulator(params)
    controls = tuple(ScheduleInterval(period, forced, goal) for period in (span(0, 30), span(30, 60)))
    state = req.initial_simulation_state
    simulation = []
    for control in controls:
        rows = simulator.step(state, control)
        simulation.extend(rows)
        state = rows[-1].end
    from planners._schedule import effective_schedule

    with pytest.raises(ValueError, match="different controls"):
        PlanningResult(None, START, controls, tuple(simulation))
    result = PlanningResult(None, START, effective_schedule(controls, simulation), tuple(simulation))
    assert len(result.schedule) == legs
    if legs == 1:
        assert result.schedule == (ScheduleInterval(span(0, 60), forced, goal),)
    else:
        assert [leg.forced_battery_power for leg in result.schedule] == [forced, None, forced]
        assert result.schedule[2].interval.start == controls[1].interval.start
    replay = req.initial_simulation_state
    for leg in result.schedule:
        replay = simulator.step(replay, leg)[-1].end
    assert replay == simulation[-1].end

def test_schedule_coalescing_preserves_control_data_and_gaps() -> None:
    from planners._schedule import coalesce

    def charge(a: int, b: int, target: str) -> ScheduleInterval:
        return ScheduleInterval(span(a, b), power("4"), energy(target))

    commands = (charge(0, 10, "6"), charge(10, 20, "6"), charge(20, 30, "7"), charge(40, 50, "7"))
    assert coalesce(commands) == (charge(0, 20, "6"), *commands[2:])


@pytest.mark.parametrize(("target", "resumes"), [("10", True), ("5.1", False)])
def test_permission_return_only_resumes_an_unfinished_charge(target: str, resumes: bool) -> None:
    from planners._schedule import physical_schedule

    req = request()
    windows = tuple(GridChargingWindow(period, True) for period in (span(0, 15), span(45, 60)))
    simulator = Simulator(replace(req.simulator_params, grid_charging_windows=windows))
    command = ScheduleInterval(span(0, 60), power("4"), energy(target))
    initial = req.initial_simulation_state
    simulated = simulator.step(initial, command)
    schedule = physical_schedule((command,), simulated, simulator)
    expected = [replace(command, interval=span(0, 15)), ScheduleInterval(span(15, 45 if resumes else 60), None)]
    if resumes:
        expected.append(replace(command, interval=span(45, 60)))
    assert schedule == tuple(expected)
    state = initial
    for leg in schedule:
        state = simulator.step(state, leg)[-1].end
    assert state == simulated[-1].end


def test_margin_curve_interpolation_coverage_and_reset() -> None:
    from fractions import Fraction

    req = request()
    full = ReserveMarginInterval(span(0, 30), energy("2"), energy("2"))
    taper = ReserveMarginInterval(span(30, 50), energy("2"), energy("0"))
    reset = ReserveMarginInterval(span(50, 60), energy("2"), energy("2"))
    planned = replace(req, reserve_margin=(full, taper, reset))
    assert planned.margin_at(span(0, 45).end) == Fraction(1, 2)
    assert planned.margin_at(reset.interval.start) == 2
    assert planned.margin_at(reset.interval.end) == 2
    with pytest.raises(ValueError, match="cover"):
        replace(req, reserve_margin=(taper, reset))
    with pytest.raises(ValueError, match="contiguous"):
        replace(req, reserve_margin=(full, reset))
    with pytest.raises(ValueError, match="non-negative"):
        replace(taper, end_margin=energy("-1"))
