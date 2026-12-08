"""Source contracts exercised by the live planner request builder."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.house_battery_control.charge_authorization import ChargeAuthorization
from custom_components.house_battery_control.controller import Controller
from custom_components.house_battery_control.inverters.schedule import installation_schedule
from custom_components.house_battery_control.live_inputs import planning_request
from custom_components.house_battery_control.planner import solar_forecast
from custom_components.house_battery_control.planners import Interval, Power, TariffClassification
from test_live_integration import DISPATCH, populate, solar


async def test_raw_solar_energy_belongs_to_preceding_period_and_ends_at_sunset(hass):
    dawn = datetime(2026, 11, 12, 7, 18, tzinfo=UTC)
    hour = dawn.replace(hour=8, minute=0)
    sunset = dawn.replace(hour=16, minute=8)
    tomorrow = (dawn + timedelta(days=1)).replace(hour=0, minute=0)
    entry = MockConfigEntry(domain="forecast_solar")
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(last_update_success=True, data=SimpleNamespace(
        wh_period={dawn: 0, hour: 220, sunset: 300, tomorrow: 0,
                   dawn + timedelta(days=1): 0, hour + timedelta(days=1): 500},
    ))
    rows = await solar_forecast(hass, entry.entry_id, dawn)
    assert [(row.interval.start, row.interval.end, row.energy_kwh) for row in rows] == [
        (dawn, hour, Decimal(".220")), (hour, sunset, Decimal(".300")), (sunset, tomorrow, Decimal(0)),
        (tomorrow, dawn + timedelta(days=1), Decimal(0)),
        (dawn + timedelta(days=1), hour + timedelta(days=1), Decimal(".500")),
    ]
    entry.runtime_data.data.wh_period[dawn] = 10
    with pytest.raises(ValueError, match="without a period start"):
        await solar_forecast(hass, entry.entry_id, dawn - timedelta(minutes=1))
    assert await solar_forecast(hass, entry.entry_id, dawn) == rows
    with pytest.raises(ValueError, match="forecast expired"):
        await solar_forecast(hass, entry.entry_id, hour + timedelta(days=1))
    entry.runtime_data.last_update_success = False
    with pytest.raises(ValueError, match="Forecast.Solar update failed"):
        await solar_forecast(hass, entry.entry_id, dawn)


@pytest.mark.parametrize("source", ["BOOST", "TEST", "bump-charge"])
async def test_manual_charger_draw_does_not_predict_a_smart_discount(hass, freezer, monkeypatch, source):
    now = datetime(2026, 11, 12, 17, 0, tzinfo=UTC)
    freezer.move_to(now)
    settings = populate(hass, now)
    first = now + timedelta(minutes=30)
    second = now + timedelta(hours=1)
    third = now + timedelta(minutes=90)
    hass.states.async_set(DISPATCH, "off", {"planned_dispatches": [
        {"start": first, "end": second, "source": source},
        {"start": second, "end": third, "source": "SMART"},
    ], "started_dispatches": [{"start": now, "end": second}]})
    guard = settings.charge_guard
    hass.states.async_set(guard.intelligent_state_entity_id, "SMART_CONTROL_IN_PROGRESS")
    hass.states.async_set(guard.dispatches_retrieved_entity_id, now.isoformat())
    ctrl = Controller(hass, settings)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(now)))
    request = await planning_request(hass, settings, ctrl.inverter.observe(), ctrl._guard.observe(hass, guard, now))
    params = request.simulator_params
    assert params.ev_charging_intervals == (Interval(now, third),)
    manual = next(row for row in params.forecast if row.interval.start == first)
    assert (manual.import_price, manual.import_tariff) == (Decimal(".40"), TariffClassification.PEAK)
    smart = next(row for row in params.forecast if row.interval.start == second)
    assert (smart.import_price, smart.import_tariff) == (Decimal(".07"), TariffClassification.DYNAMIC_OFF_PEAK)
    assert [(window.interval, window.confirmed) for window in params.grid_charging_windows] == [
        (Interval(second, third), False),
    ]


async def test_stale_slots_do_not_block_discharge_when_smart_control_is_unavailable(
    hass, freezer, monkeypatch,
):
    now = datetime(2026, 11, 12, 20, 0, tzinfo=UTC)
    freezer.move_to(now)
    settings = populate(hass, now, dynamic=True, half_hours=10)
    guard = settings.charge_guard
    overnight = now.replace(hour=23, minute=30)
    tariff = settings.tariff.import_rates_entity_id
    rates = dict(hass.states.get(tariff).attributes)
    rates["rates"] = [
        {**row, "classification": "STANDARD_CHEAP", "value_inc_vat": ".07"}
        if datetime.fromisoformat(row["start"]) >= overnight else row for row in rates["rates"]
    ]
    hass.states.async_set(tariff, "available", rates)
    hass.states.async_set(guard.ev_power_entity_id, "3")
    soc = settings.solis.telemetry.state_of_charge_entity_id
    hass.states.async_set(soc, "50", hass.states.get(soc).attributes, timestamp=now.timestamp())
    ctrl = Controller(hass, settings)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(now)))

    with_smart = ctrl._guard.observe(hass, guard, now)
    request = await planning_request(hass, settings, ctrl.inverter.observe(), with_smart)
    assert request.simulator_params.ev_charging_intervals
    assert any(not window.confirmed for window in request.simulator_params.grid_charging_windows)
    planned = installation_schedule(ctrl.planner.plan(request), now, with_smart)
    assert all(leg.interval.start > now for leg in planned)

    # The dispatch list and fused discounts survive the change in Octopus state.
    hass.states.async_set(guard.intelligent_state_entity_id, "SMART_CONTROL_NOT_AVAILABLE")
    without_smart = ctrl._guard.observe(hass, guard, now)
    request = await planning_request(hass, settings, ctrl.inverter.observe(), without_smart)
    params = request.simulator_params
    assert params.ev_charging_intervals == ()
    assert all(window.confirmed and window.interval.start >= overnight
               for window in params.grid_charging_windows)
    assert params.grid_charging_windows
    for at in (now, now + timedelta(hours=1)):
        row = next(row for row in params.forecast if row.interval.start == at)
        assert (row.import_price, row.import_tariff) == (Decimal(".40"), TariffClassification.PEAK)
    installed = installation_schedule(ctrl.planner.plan(request), now, without_smart)
    assert installed[0].interval.start == now
    assert installed[0].forced_battery_power < 0


@pytest.mark.parametrize(("hour", "minute", "expected"), [
    (22, 0, "2"), (23, 15, "1.347368421052631578947368421"), (23, 30, "2"),
])
async def test_margin_uses_firm_opening_and_observed_discharge_power(hass, freezer, monkeypatch, hour, minute, expected):
    now = datetime(2026, 11, 12, hour, minute, tzinfo=UTC)
    freezer.move_to(now)
    settings = populate(hass, now, dynamic=True, half_hours=16)
    settings = replace(settings, battery=replace(
        settings.battery, planning_charge_power_kw=Decimal("4.5"), planning_discharge_power_kw=Decimal("3.9"),
    ))
    ctrl = Controller(hass, settings)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(now)))
    observed = ctrl.inverter.observe()
    request = await planning_request(hass, settings, observed, ChargeAuthorization(now))
    battery = request.simulator_params.battery_parameters
    assert battery.maximum_charge_power == Decimal("4.5")
    assert battery.maximum_discharge_power == Decimal("3.9")
    assert request.margin_energy_at(request.simulator_params.horizon.start) == Decimal(expected)

    lower_limit = Power(Decimal("3"))
    observed = replace(observed, maximum_charge_power=lower_limit, maximum_discharge_power=lower_limit)
    request = await planning_request(hass, settings, observed, ChargeAuthorization(now))
    battery = request.simulator_params.battery_parameters
    assert battery.maximum_charge_power == lower_limit
    assert battery.maximum_discharge_power == lower_limit


def test_morning_plan_projects_household_floor_and_evening_margin(monkeypatch):
    """Replay the recorded 07:58 totals, with 0.095 kWh of load in the final five minutes."""
    from custom_components.house_battery_control.live_inputs import _reserve_margin
    from custom_components.house_battery_control.planners import (
        BatteryParameters, BatteryPolicy, Efficiency, Energy, EnergyTargetRange, ForecastInterval,
        Observation, PlanningRequest, Price, RelaxationPlanner, ScheduleInterval, Simulator,
        SimulatorParams, State,
    )

    at = lambda h, m: datetime(2026, 11, 30, h, m, tzinfo=UTC)
    morning, stop, late, opening, end = at(7, 58), at(9, 30), at(23, 25), at(23, 30), at(23, 59)
    horizon = Interval(morning, end)
    floor, capacity = Energy(Decimal("3.21536")), Energy(Decimal("32.1536"))
    grid = EnergyTargetRange(floor, capacity, Energy(Decimal(".321536")))
    power, eff = Power(Decimal("5.27")), Efficiency(Decimal(".95"))
    battery = BatteryParameters(capacity, floor, power, power, eff, eff, grid, grid)
    needed = Decimal("6.75820826506223")
    periods = [(morning, stop, Decimal(".4")), (stop, late, needed * eff - Decimal(".495")),
               (late, opening, Decimal(".095")), (opening, end, Decimal(0))]
    forecast = tuple(ForecastInterval(Interval(a, b), Energy(Decimal(0)), Energy(load), Price(Decimal(".27")),
                                      Price(Decimal(".12")), TariffClassification.STATIC_OFF_PEAK if a == opening
                                      else TariffClassification.PEAK) for a, b, load in periods)
    params = SimulatorParams(horizon, battery, forecast, (), None, Power(Decimal("7.4")), ())
    request = PlanningRequest(params, State(Observation(Energy(Decimal("20.578304")), morning)), None,
                              BatteryPolicy(Price(Decimal(".0165"))),
                              reserve_margin=_reserve_margin(params, Decimal(2), power))
    assert request.margin_energy_at(morning) == 2
    assert abs(request.margin_energy_at(late) - Decimal("0.4622807")) < Decimal(".000001")
    assert request.margin_energy_at(opening) == 2
    candidate = tuple(ScheduleInterval(Interval(a, b), Power(-power), floor) if a in (morning, late)
                      else ScheduleInterval(Interval(a, b), None) for a, b, _ in periods)
    monkeypatch.setattr("custom_components.house_battery_control.planners.heuristic.planner.relaxed_schedule",
                        lambda _: (None, candidate))
    result = RelaxationPlanner(refinement_edges=0, local_search_intervals=0).plan(request)
    assert result.schedule[0].target_energy == Decimal("12.218368")
    evening = next(leg for leg in result.schedule if leg.interval.start <= late < leg.interval.end)
    assert evening.target_energy == Decimal("3.858432")
    state = request.initial_simulation_state
    simulator = Simulator(params)
    replay = []
    for leg in result.schedule:
        replay.extend(simulator.step(state, leg))
        state = replay[-1].end
    assert tuple(replay) == result.simulation
    assert sum(row.grid_import for row in replay if row.start.at < opening) == 0

    monkeypatch.undo()
    actual = RelaxationPlanner().plan(request)
    assert sum(row.grid_import for row in actual.simulation if row.start.at < opening) == 0
    assert actual.schedule[0].forced_battery_power == -power
    assert actual.schedule[0].target_energy == Decimal("12.218368")
