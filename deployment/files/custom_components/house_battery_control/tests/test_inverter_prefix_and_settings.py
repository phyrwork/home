"""Verify retry-stable installation prefixes and exact installable settings."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from custom_components.house_battery_control.charge_authorization import ChargeAuthorization
from custom_components.house_battery_control.inverters.schedule import installation_schedule
from custom_components.house_battery_control.inverters.solis.controls import _quantize
from custom_components.house_battery_control.model import ObservedCapability
from custom_components.house_battery_control.planners.types import (
    Energy, EnergyTargetRange, Interval, PlanningResult, Power, ScheduleInterval,
    SimulatedInterval, SimulationState,
)

from test_solis import NOW
from test_solis_inverter import equipment, leg


def result(schedule, energies):
    start = schedule[0].interval.start
    points = [SimulationState(start + timedelta(minutes=m), Energy(Decimal(kwh)), None, None)
              for m, kwh in energies]
    zero = Energy(Decimal(0))
    simulation = tuple(SimulatedInterval(left, right, *(zero for _ in range(7)))
                       for left, right in zip(points, points[1:]))
    return PlanningResult(None, start, schedule, simulation)


def test_prefix_retries_preserve_the_original_command_and_horizon() -> None:
    plan = result((leg(0, 50, "-5.12", "8"),), [(0, 19), (50, 11)])
    auth = ChargeAuthorization(NOW)
    original = installation_schedule(plan, NOW, auth)
    assert original == (leg(0, 15, "-5.12", "8"),)
    assert installation_schedule(plan, NOW + timedelta(minutes=7), auth) == original
    assert installation_schedule(plan, NOW + timedelta(minutes=15), auth) == ()


def test_elapsed_horizon_during_london_fold() -> None:
    start = datetime(2026, 10, 25, 0, 55, tzinfo=UTC)
    control = ScheduleInterval(Interval(start, start + timedelta(hours=2)), Power(Decimal(-5)), Energy(Decimal(4)))
    plan = result((control,), [(0, 20), (120, 10)])
    local = start.astimezone(ZoneInfo("Europe/London"))
    output, = installation_schedule(plan, local, ChargeAuthorization(local))
    assert output.interval == Interval(start, start + timedelta(minutes=15))


def test_target_in_a_simulation_row_spanning_the_control_start() -> None:
    start = datetime(2026, 11, 29, 0, tzinfo=UTC)
    schedule = (
        ScheduleInterval(Interval(start, start + timedelta(minutes=5)), None),
        ScheduleInterval(Interval(start + timedelta(minutes=5), start + timedelta(minutes=14)),
                         Power(Decimal(5)), Energy(Decimal(10))),
    )
    plan = result(schedule, [(0, 12), (8, 8), (14, 11)])
    active, = installation_schedule(plan, start, ChargeAuthorization(start))
    assert active.interval == Interval(start + timedelta(minutes=5), start + timedelta(minutes=12))


def test_directional_settings_remain_exact_at_low_decimal_precision() -> None:
    adapter, _, states, config, _ = equipment()
    fine_step = "1e-29"
    for slot in config.slots:
        states[slot.discharge.target_soc_entity_id]["attributes"]["step"] = fine_step
    floor = Energy(Decimal("2.000000000000000000000000000002"))
    capability = ObservedCapability(Decimal(10), Decimal(10), Decimal(100), Decimal(fine_step), "%")
    with localcontext() as ctx:
        ctx.prec = 8
        grid = EnergyTargetRange(Energy(Decimal(2)), Energy(Decimal(20)), Energy(Decimal("2e-30")))
        assert grid.at_most(floor) == grid.at_least(floor) == floor
        native, = adapter.configuration((leg(0, 5, "-5.12", str(floor)),), adapter._state())
        desired = Decimal("10.00000000000000000000000000001")
        assert native.segment.target_soc == _quantize(desired, capability) == desired


def test_reported_power_and_installed_current_obey_register_and_slot_grids() -> None:
    adapter, _, states, config, _ = equipment()
    states[config.capability.battery_max_charge_current_entity_id]["state"] = "45"
    for slot in config.slots:
        states[slot.charge.current_entity_id]["attributes"]["step"] = "10"
    assert adapter.observe().maximum_charge_power == Decimal("2.048")
    native, = adapter.configuration((leg(0, 5, "2.048", "19"),), adapter._state())
    assert native.segment.current == 40


def test_future_device_timestamp_is_unavailable_for_planning() -> None:
    adapter, _, states, config, _ = equipment()
    states[config.telemetry.device_timestamp_entity_id]["state"] = str((NOW + timedelta(seconds=5)).timestamp())
    observed = adapter.observe()
    assert observed.battery_energy is None
    assert observed.maximum_charge_power is None
    assert observed.charge_targets is not None


def test_missing_soc_observation_preserves_independent_voltage_reading() -> None:
    adapter, _, states, config, _ = equipment()
    del states[config.telemetry.state_of_charge_entity_id]["last_updated"]
    observed = adapter.observe()
    assert observed.battery_energy is None
    assert observed.maximum_charge_power is not None


def test_future_voltage_observation_preserves_independent_soc_reading() -> None:
    adapter, _, states, config, _ = equipment()
    states[config.telemetry.battery_voltage_entity_id]["last_updated"] = NOW + timedelta(seconds=1)
    observed = adapter.observe()
    assert observed.battery_energy is not None
    assert observed.maximum_charge_power is None
