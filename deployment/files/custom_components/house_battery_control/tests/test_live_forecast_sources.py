"""Source contracts exercised by the live planner request builder."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.house_battery_control.charge_authorization import ChargeAuthorization
from custom_components.house_battery_control.controller import Controller
from custom_components.house_battery_control.live_inputs import planning_request
from custom_components.house_battery_control.planner import solar_forecast
from custom_components.house_battery_control.planners import Interval, TariffClassification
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
    ctrl = Controller(hass, settings)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(now)))
    request = await planning_request(hass, settings, ctrl.inverter.observe(), ChargeAuthorization(now))
    params = request.simulator_params
    assert params.ev_charging_intervals == (Interval(now, third),)
    manual = next(row for row in params.forecast if row.interval.start == first)
    assert (manual.import_price, manual.import_tariff) == (Decimal(".40"), TariffClassification.PEAK)
    smart = next(row for row in params.forecast if row.interval.start == second)
    assert (smart.import_price, smart.import_tariff) == (Decimal(".07"), TariffClassification.DYNAMIC_OFF_PEAK)
    assert [(window.interval, window.confirmed) for window in params.grid_charging_windows] == [
        (Interval(second, third), False),
    ]


@pytest.mark.parametrize(("hour", "minute", "expected"), [
    (22, 0, "2"), (23, 15, "1.347368421052631578947368421"), (23, 30, "2"),
])
async def test_margin_uses_firm_opening_and_observed_discharge_power(hass, freezer, monkeypatch, hour, minute, expected):
    now = datetime(2026, 11, 12, hour, minute, tzinfo=UTC)
    freezer.move_to(now)
    settings = populate(hass, now, dynamic=True)
    ctrl = Controller(hass, settings)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(now)))
    request = await planning_request(hass, settings, ctrl.inverter.observe(), ChargeAuthorization(now))
    assert request.battery_policy.reserve_margin == Decimal(expected)
