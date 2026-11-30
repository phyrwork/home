"""Small diagnostic surface for house-battery control."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import PERCENTAGE, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .config import DOMAIN
from .controller import Controller
from .planners.types import ScheduleInterval


async def async_setup_platform(
    hass: HomeAssistant,
    config: Mapping[str, Any],
    async_add_entities: AddEntitiesCallback,
    discovery_info: Mapping[str, Any] | None = None,
) -> None:
    controller = hass.data.get(DOMAIN)
    if isinstance(controller, Controller):
        async_add_entities(
            (
                HeartbeatSensor(controller),
                HealthSensor(controller),
                ActionSensor(controller),
                ReserveSensor(controller),
                BatteryEnergySensor(controller),
                ReserveTargetSensor(controller),
                ReserveUsableSensor(controller),
                ReserveForecastSensor(controller),
                ReserveBalanceSensor(controller),
            )
        )


class _SnapshotSensor(CoordinatorEntity[Controller], SensorEntity):
    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data is not None

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        if data is None:
            return None
        return {
            "telemetry_timestamp": None if data.telemetry_timestamp is None else data.telemetry_timestamp.isoformat(),
            "telemetry_age_seconds": None if data.telemetry_timestamp is None else max(0, (data.heartbeat_at - data.telemetry_timestamp).total_seconds()),
            "telemetry_stale": data.telemetry_stale,
            "schedule_confirmed_at": None if data.schedule_confirmed_at is None else data.schedule_confirmed_at.isoformat(),
        }


class HeartbeatSensor(_SnapshotSensor):
    _attr_name = "House Battery Control Heartbeat"
    _attr_unique_id = f"{DOMAIN}_heartbeat"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        return None if self.coordinator.data is None else self.coordinator.data.heartbeat_at

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        if data is None:
            return None
        return {
            **super().extra_state_attributes,
            "last_healthy_at": None if data.last_healthy_at is None else data.last_healthy_at.isoformat(),
            "last_error": data.last_error,
            "degraded_since": None if data.degraded_since is None else data.degraded_since.isoformat(),
            "last_controls_read_at": None if data.last_controls_read_at is None else data.last_controls_read_at.isoformat(),
        }


class HealthSensor(_SnapshotSensor):
    _attr_name = "House Battery Control Health"
    _attr_unique_id = f"{DOMAIN}_health"
    _attr_icon = "mdi:heart-pulse"

    @property
    def native_value(self):
        return None if self.coordinator.data is None else self.coordinator.data.health.value


def _interval(leg: ScheduleInterval) -> dict[str, str | float | None]:
    """Serialize a planner or inverter interval for Home Assistant."""
    return {
        "start": leg.interval.start.isoformat(),
        "end": leg.interval.end.isoformat(),
        "forced_battery_power_kw": _float(leg.forced_battery_power),
        "target_energy_kwh": _float(leg.target_energy),
    }


class ActionSensor(_SnapshotSensor):
    _attr_name = "House Battery Control Action"
    _attr_unique_id = f"{DOMAIN}_action"
    _attr_icon = "mdi:home-battery"

    @property
    def native_value(self):
        return None if self.coordinator.data is None else self.coordinator.data.action.value

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        if data is None:
            return None
        plan = data.full_schedule
        now = data.heartbeat_at
        full = [dict(_interval(leg), charging_basis=leg.charging_basis) for leg in plan] if plan is not None else None
        current = following = None
        for index, leg in enumerate(plan or ()):
            if leg.interval.start <= now < leg.interval.end:
                current = full[index]
            elif leg.interval.start > now:
                following = full[index]
                break
        return {
            **super().extra_state_attributes,
            "reason": data.reason,
            "usage_profile_fit_date": data.usage_profile_fit_date,
            "forecast_peak_import_kwh": data.forecast_peak_import_kwh,
            "reserve_margin_kwh": _float(data.reserve_margin_kwh),
            "plan_generated_at": data.plan_generated_at.isoformat() if data.plan_generated_at else None,
            "full_schedule": full,
            "current_interval": current,
            "next_interval": following,
            "installed_schedule": ([_interval(leg) for leg in data.installed_schedule]
                                   if data.installed_schedule is not None else None),
            "cycle_state": data.cycle_state.value if data.cycle_state else None,
            "cycle_deadline": None if data.cycle_deadline is None else data.cycle_deadline.isoformat(),
            "charge_lease_deadline": None if data.charge_lease_deadline is None else data.charge_lease_deadline.isoformat(),
            **(data.charge_authorization or {}),
            "state_of_charge_percent": _float(data.state_of_charge_percent),
            "battery_power_kw": _float(data.battery_power_kw),
            "current_cheap_window": data.current_cheap_window,
            "next_cheap_window": data.next_cheap_window,
            "actuation": data.actuation_message,
            "last_error": data.last_error,
            "pending_operation": data.pending_operation,
            "attempt": data.attempt,
            "next_retry_at": None if data.next_retry_at is None else data.next_retry_at.isoformat(),
        }


class ReserveSensor(_SnapshotSensor):
    _attr_name = "House Battery Control Reserve"
    _attr_unique_id = f"{DOMAIN}_reserve"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:battery-heart"

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.reserve_soc_percent is not None

    @property
    def native_value(self):
        return _float(self.coordinator.data.reserve_soc_percent) if self.coordinator.data is not None else None


class _ReserveEnergySensor(_SnapshotSensor):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 2

    def _value(self) -> object:
        raise NotImplementedError

    @property
    def available(self) -> bool:
        return super().available and self._value() is not None

    @property
    def native_value(self):
        return _float(self._value())


class BatteryEnergySensor(_ReserveEnergySensor):
    _attr_name = "House Battery Energy"
    _attr_unique_id = f"{DOMAIN}_energy"

    def _value(self) -> object:
        data = self.coordinator.data
        return None if data is None else data.battery_energy_kwh


class ReserveTargetSensor(_ReserveEnergySensor):
    _attr_name = "House Battery Reserve Target"
    _attr_unique_id = f"{DOMAIN}_reserve_target"

    def _value(self) -> object:
        data = self.coordinator.data
        return None if data is None else data.reserve_target_energy_kwh

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        if data is None:
            return None
        return {
            **super().extra_state_attributes,
            "control_reserve_soc_percent": _float(data.control_reserve_soc_percent),
            "control_reserve_energy_kwh": _float(data.control_reserve_energy_kwh),
        }


class ReserveUsableSensor(_ReserveEnergySensor):
    _attr_name = "House Battery Reserve (Usable)"
    _attr_unique_id = f"{DOMAIN}_reserve_usable"

    def _value(self) -> object:
        data = self.coordinator.data
        if data is None or data.reserve_target_energy_kwh is None:
            return None
        return max(
            Decimal(0),
            data.reserve_target_energy_kwh
            - self.coordinator.config.battery.minimum_energy_kwh,
        )


class ReserveForecastSensor(_ReserveEnergySensor):
    _attr_name = "House Battery Reserve (Forecast)"
    _attr_unique_id = f"{DOMAIN}_reserve_forecast"

    def _value(self) -> object:
        data = self.coordinator.data
        if data is None or data.reserve_target_energy_kwh is None:
            return None
        return max(
            Decimal(0),
            data.reserve_target_energy_kwh
            - self.coordinator.config.battery.minimum_energy_kwh
            - self.coordinator.config.battery.reserve_margin_kwh,
        )


class ReserveBalanceSensor(_ReserveEnergySensor):
    _attr_name = "House Battery Reserve Balance"
    _attr_unique_id = f"{DOMAIN}_reserve_balance"

    def _value(self) -> object:
        data = self.coordinator.data
        return None if data is None else data.reserve_balance_kwh

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        if data is None:
            return None
        return {
            **super().extra_state_attributes,
            "control_reserve_soc_percent": _float(data.control_reserve_soc_percent),
            "control_reserve_energy_kwh": _float(data.control_reserve_energy_kwh),
            "control_reserve_balance_kwh": _float(data.control_reserve_balance_kwh),
        }


def _float(value: object) -> float | None:
    return None if value is None else float(value)


__all__ = [
    "ActionSensor",
    "BatteryEnergySensor",
    "HealthSensor",
    "HeartbeatSensor",
    "ReserveBalanceSensor",
    "ReserveForecastSensor",
    "ReserveSensor",
    "ReserveTargetSensor",
    "ReserveUsableSensor",
    "async_setup_platform",
]
