"""Focused diagnostic sensor tests for the event-driven controller."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from pathlib import Path

import yaml
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant

from custom_components.house_battery_control import config as integration_config
from custom_components.house_battery_control.config import DOMAIN
from custom_components.house_battery_control.model import ControllerHealth
from custom_components.house_battery_control.controller import Controller, Snapshot
from custom_components.house_battery_control.sensor import (
    ActionSensor,
    HealthSensor,
    HeartbeatSensor,
    BatteryEnergySensor,
    ReserveBalanceSensor,
    ReserveForecastSensor,
    ReserveSensor,
    ReserveTargetSensor,
    ReserveUsableSensor,
    async_setup_platform,
)
from custom_components.house_battery_control.model import CycleState, StrategyAction


NOW = datetime(2026, 8, 22, 10, tzinfo=UTC)


def controller(hass: HomeAssistant, value: Snapshot | None = None) -> Controller:
    source = yaml.safe_load((Path(__file__).parents[3] / "house_battery_control.yaml").read_text())
    result = Controller(hass, integration_config.from_mapping(source))
    if value is not None:
        result.async_set_updated_data(value)
    return result


def snapshot() -> Snapshot:
    return Snapshot(
        heartbeat_at=NOW,
        health=ControllerHealth.HEALTHY,
        action=StrategyAction.IDLE,
        reason="dynamic control is disabled",
        cycle_state=CycleState.IDLE,
        charge_lease_deadline=NOW + timedelta(minutes=15),
        reserve_soc_percent=Decimal("10"),
        battery_energy_kwh=Decimal("17.68448"),
        reserve_target_energy_kwh=Decimal("12.345678"),
        reserve_balance_kwh=Decimal("5.338802"),
        control_reserve_soc_percent=Decimal("17"),
        control_reserve_energy_kwh=Decimal("5.466112"),
        control_reserve_balance_kwh=Decimal("12.218368"),
        state_of_charge_percent=Decimal("55"),
        battery_power_kw=Decimal("-0.2"),
        last_healthy_at=NOW,
        degraded_since=NOW - timedelta(minutes=2),
        telemetry_timestamp=NOW - timedelta(minutes=1),
        pending_operation="stop slot 2 discharge",
        attempt=3,
        next_retry_at=NOW + timedelta(seconds=60),
    )


async def test_platform_exposes_only_small_diagnostic_surface(hass: HomeAssistant) -> None:
    instance = controller(hass, snapshot())
    hass.data[DOMAIN] = instance
    add_entities = MagicMock()

    await async_setup_platform(hass, {}, add_entities)

    entities = add_entities.call_args.args[0]
    assert [type(entity) for entity in entities] == [
        HeartbeatSensor,
        HealthSensor,
        ActionSensor,
        ReserveSensor,
        BatteryEnergySensor,
        ReserveTargetSensor,
        ReserveUsableSensor,
        ReserveForecastSensor,
        ReserveBalanceSensor,
    ]


def test_sensors_report_disabled_snapshot(hass: HomeAssistant) -> None:
    instance = controller(hass, snapshot())
    assert HeartbeatSensor(instance).native_value == NOW
    assert HealthSensor(instance).native_value == "healthy"
    action = ActionSensor(instance)
    assert action.native_value == "IDLE"
    assert action.extra_state_attributes["reason"] == "dynamic control is disabled"
    assert action.extra_state_attributes["battery_power_kw"] == -0.2
    assert action.extra_state_attributes["pending_operation"] == "stop slot 2 discharge"
    assert action.extra_state_attributes["charge_lease_deadline"] == (
        NOW + timedelta(minutes=15)
    ).isoformat()
    assert action.extra_state_attributes["attempt"] == 3
    assert action.extra_state_attributes["next_retry_at"] == (NOW + timedelta(seconds=60)).isoformat()
    heartbeat = HeartbeatSensor(instance)
    assert heartbeat.extra_state_attributes["degraded_since"] == (NOW - timedelta(minutes=2)).isoformat()
    assert heartbeat.extra_state_attributes["telemetry_timestamp"] == (NOW - timedelta(minutes=1)).isoformat()
    assert ReserveSensor(instance).native_value == 10.0

    energy = BatteryEnergySensor(instance)
    reserve_target = ReserveTargetSensor(instance)
    reserve_usable = ReserveUsableSensor(instance)
    reserve_forecast = ReserveForecastSensor(instance)
    reserve_balance = ReserveBalanceSensor(instance)
    assert energy.native_value == 17.68448
    assert reserve_target.native_value == 12.345678
    assert reserve_usable.native_value == 9.130318
    assert reserve_forecast.native_value == 7.130318
    assert reserve_balance.native_value == 5.338802
    assert reserve_target.extra_state_attributes.items() >= {
        "control_reserve_soc_percent": 17.0,
        "control_reserve_energy_kwh": 5.466112,
    }.items()
    assert reserve_balance.extra_state_attributes.items() >= {
        "control_reserve_soc_percent": 17.0,
        "control_reserve_energy_kwh": 5.466112,
        "control_reserve_balance_kwh": 12.218368,
    }.items()
    assert [
        sensor.unique_id
        for sensor in (
            energy,
            reserve_target,
            reserve_usable,
            reserve_forecast,
            reserve_balance,
        )
    ] == [
        "house_battery_control_energy",
        "house_battery_control_reserve_target",
        "house_battery_control_reserve_usable",
        "house_battery_control_reserve_forecast",
        "house_battery_control_reserve_balance",
    ]
    assert [
        sensor.name
        for sensor in (
            energy,
            reserve_target,
            reserve_usable,
            reserve_forecast,
            reserve_balance,
        )
    ] == [
        "House Battery Energy",
        "House Battery Reserve Target",
        "House Battery Reserve (Usable)",
        "House Battery Reserve (Forecast)",
        "House Battery Reserve Balance",
    ]
    for sensor in (
        energy,
        reserve_target,
        reserve_usable,
        reserve_forecast,
        reserve_balance,
    ):
        assert sensor.device_class is SensorDeviceClass.ENERGY
        assert sensor.native_unit_of_measurement is UnitOfEnergy.KILO_WATT_HOUR
        assert sensor.state_class is None
        assert sensor.suggested_display_precision == 2


def test_sensors_are_unavailable_without_data(hass: HomeAssistant) -> None:
    instance = controller(hass)
    sensors = (
        HeartbeatSensor(instance),
        HealthSensor(instance),
        ActionSensor(instance),
        ReserveSensor(instance),
        BatteryEnergySensor(instance),
        ReserveTargetSensor(instance),
        ReserveUsableSensor(instance),
        ReserveForecastSensor(instance),
        ReserveBalanceSensor(instance),
    )
    assert all(not sensor.available for sensor in sensors)
    assert all(sensor.native_value is None for sensor in sensors)


def test_reserve_usable_is_unavailable_without_target_and_clamps_at_floor(
    hass: HomeAssistant,
) -> None:
    instance = controller(hass, replace(snapshot(), reserve_target_energy_kwh=None))
    sensor = ReserveUsableSensor(instance)
    assert not sensor.available
    assert sensor.native_value is None

    instance.async_set_updated_data(
        replace(snapshot(), reserve_target_energy_kwh=Decimal("3.215359"))
    )
    assert sensor.available
    assert sensor.native_value == 0.0

    instance.async_set_updated_data(
        replace(snapshot(), reserve_target_energy_kwh=Decimal("3.21536"))
    )
    assert sensor.native_value == 0.0


def test_reserve_forecast_is_unavailable_without_target_and_clamps_at_margin(
    hass: HomeAssistant,
) -> None:
    instance = controller(hass, replace(snapshot(), reserve_target_energy_kwh=None))
    sensor = ReserveForecastSensor(instance)
    assert not sensor.available
    assert sensor.native_value is None

    instance.async_set_updated_data(
        replace(snapshot(), reserve_target_energy_kwh=Decimal("5.21536"))
    )
    assert sensor.available
    assert sensor.native_value == 0.0

    instance.async_set_updated_data(
        replace(snapshot(), reserve_target_energy_kwh=Decimal("5.215359"))
    )
    assert sensor.native_value == 0.0


def test_schedule_attributes_advance_at_boundary_without_replan(hass: HomeAssistant) -> None:
    from custom_components.house_battery_control.planners.types import Energy, Interval, Power
    from custom_components.house_battery_control.snapshot import PublishedInterval

    boundary = NOW + timedelta(hours=2)
    idle = PublishedInterval(Interval(NOW, boundary), None)
    charge = PublishedInterval(Interval(boundary, boundary + timedelta(hours=1)), Power(Decimal(5)), Energy(Decimal(30)), "scheduled dynamic off-peak")
    data = replace(snapshot(), full_schedule=(idle, charge), installed_schedule=(), plan_generated_at=NOW)
    instance = controller(hass, data)
    action = ActionSensor(instance)
    attrs = action.extra_state_attributes
    assert attrs["full_schedule"] == [attrs["current_interval"], attrs["next_interval"]]
    assert attrs["installed_schedule"] == []
    assert attrs["next_interval"] == {
        "start": boundary.isoformat(), "end": charge.interval.end.isoformat(),
        "forced_battery_power_kw": 5.0, "target_energy_kwh": 30.0, "charging_basis": "scheduled dynamic off-peak",
    }
    instance.async_set_updated_data(replace(data, heartbeat_at=boundary))
    assert action.extra_state_attributes["current_interval"] == attrs["next_interval"]
    assert action.extra_state_attributes["next_interval"] is None
    assert action.extra_state_attributes["plan_generated_at"] == NOW.isoformat()


def test_continuous_charge_splits_only_when_basis_changes() -> None:
    from custom_components.house_battery_control.planners.types import (
        Energy, ForecastInterval, GridChargingWindow, Interval, Power, Price, ScheduleInterval, TariffClassification,
    )
    from custom_components.house_battery_control.snapshot import published_schedule

    times = [NOW + timedelta(minutes=10*i) for i in range(6)]
    periods = [Interval(a, b) for a, b in zip(times, times[1:])]
    zero, price = Energy(Decimal(0)), Price(Decimal("0.1"))
    forecast = tuple(ForecastInterval(p, zero, zero, price, price, TariffClassification.DYNAMIC_OFF_PEAK
                                      if i < 4 else TariffClassification.STATIC_OFF_PEAK)
                     for i, p in enumerate(periods))
    windows = tuple(GridChargingWindow(p, i >= 3) for i, p in enumerate(periods) if i != 0)
    leg = ScheduleInterval(Interval(times[0], times[-1]), Power(Decimal(5)), Energy(Decimal(30)))
    rows = published_schedule((leg,), forecast, windows)
    assert [(r.interval.start, r.interval.end, r.charging_basis) for r in rows] == [
        (times[0], times[1], None),
        (times[1], times[3], "scheduled dynamic off-peak"),
        (times[3], times[4], "validated dynamic off-peak"),
        (times[4], times[5], "static off-peak"),
    ]
