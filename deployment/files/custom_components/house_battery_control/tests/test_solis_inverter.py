"""Exercise schedule replacement through the real Solis entity writer."""

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest

from custom_components.house_battery_control.planners.types import Energy, Interval, Power, ScheduleInterval
from custom_components.house_battery_control.inverters.solis.controls import SolisAdapter
from custom_components.house_battery_control.inverters.solis import SolisInverter
from test_solis import FakeHA, LONDON, NOW, fixture


def equipment():
    config, states = fixture()
    hass = FakeHA(states)
    clock = [NOW]
    inverter = SolisInverter(SolisAdapter(hass, config, timezone=LONDON), Energy(Decimal(20)),
                             Decimal(10), now=lambda: clock[0])
    return inverter, hass, states, config, clock


def leg(start, end, power, target):
    return ScheduleInterval(Interval(NOW + timedelta(minutes=start), NOW + timedelta(minutes=end)),
                            Power(Decimal(power)), Energy(Decimal(target)))


async def until(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(.001)


def test_observe_and_directional_configuration():
    inverter, _, states, config, _ = equipment()
    observation = inverter.observe()
    assert observation.battery_energy.value == 11
    assert observation.battery_energy.at == NOW
    assert observation.maximum_charge_power == observation.maximum_discharge_power == Decimal("5.12")
    assert observation.discharge_targets.minimum == 2
    schedule = (leg(0, 5, "-5.12", "8.03"), leg(5, 15, "5.12", "18.99"))
    first, following = inverter.configuration(schedule, inverter._state())
    assert first.segment.target_soc == 41
    assert following.segment.target_soc == 94
    assert first.time_text == "13:00-13:05" and following.time_text == "13:05-13:15"
    states[config.telemetry.device_timestamp_entity_id]["state"] = "unavailable"
    assert inverter.observe().maximum_charge_power is None


@pytest.mark.asyncio
async def test_prearm_release_and_replacement():
    inverter, hass, states, config, clock = equipment()
    first, following = leg(0, 5, "-5.12", "8"), leg(5, 15, "5.12", "19")
    discharge = config.slots[1].discharge.enable_entity_id
    charge = config.slots[0].charge.enable_entity_id
    try:
        await inverter.install((first, following))
        await until(lambda: states[discharge]["state"] == states[charge]["state"] == "on")
        count = len(hass.calls)
        await inverter.install((first, following))
        assert not await inverter._reconcile()
        assert len(hass.calls) == count
        await inverter.install((first,))
        await until(lambda: states[charge]["state"] == "off")
        assert states[discharge]["state"] == "on"
        states[config.telemetry.state_of_charge_entity_id]["state"] = "40"
        await inverter._reconcile()
        assert states[discharge]["state"] == "off"
        states[config.telemetry.state_of_charge_entity_id]["state"] = "42"
        assert not await inverter._reconcile()
        clock[0] += timedelta(minutes=1)
        states[config.telemetry.device_timestamp_entity_id]["state"] = str(clock[0].timestamp())
        states[config.telemetry.state_of_charge_entity_id]["state"] = "43"
        await inverter.install((leg(1, 6, "-5.12", "8"),))
        await until(lambda: states[discharge]["state"] == "on")
        clock[0] += timedelta(minutes=6)
        await inverter._reconcile()
        assert states[discharge]["state"] == "off"
    finally:
        await inverter.close()


@pytest.mark.asyncio
async def test_horizon_and_overlap_are_checked_before_acceptance():
    inverter, *_ = equipment()
    with pytest.raises(ValueError, match="horizon"):
        await inverter.install((leg(0, 16, "5.12", "19"),))
    with pytest.raises(ValueError, match="ordered"):
        await inverter.install((leg(0, 8, "5.12", "19"), leg(7, 15, "-5.12", "8")))


def test_missing_voltage_preserves_energy_and_targets():
    inverter, _, states, config, _ = equipment()
    states[config.telemetry.battery_voltage_entity_id]["state"] = "unknown"
    observation = inverter.observe()
    assert observation.battery_energy.value == 11
    assert observation.maximum_charge_power is None
    assert observation.charge_targets.maximum == 20


def test_authorised_prefix_uses_predicted_completion_and_preserves_successor():
    from custom_components.house_battery_control.charge_authorization import ChargeAuthorization, QualifiedHalfHour
    from custom_components.house_battery_control.inverters.schedule import installation_schedule
    from custom_components.house_battery_control.planners.types import PlanningResult, SimulatedInterval, SimulationState

    first, second = leg(0, 10, "-5.12", "8"), leg(10, 30, "5.12", "19")
    samples = [SimulationState(NOW + timedelta(minutes=m), Energy(Decimal(e)), None, None)
               for m, e in [(0, 9), (6, 8), (10, 8), (30, 9)]]
    rows = tuple(SimulatedInterval(a, b, *(Energy(Decimal(0)) for _ in range(7))) for a, b in zip(samples, samples[1:]))
    result = PlanningResult(None, NOW, (first, second), rows)
    qualified = QualifiedHalfHour(NOW, NOW + timedelta(minutes=13), NOW, NOW, NOW)
    prefix = installation_schedule(result, NOW, ChargeAuthorization(NOW, qualified))
    assert prefix == (leg(0, 6, "-5.12", "8"), leg(10, 13, "5.12", "19"))
    assert installation_schedule(result, NOW, ChargeAuthorization(NOW)) == prefix[:1]
    assert installation_schedule(result, NOW, ChargeAuthorization(NOW, qualified),
                                 timedelta(minutes=12))[1].interval.end == NOW + timedelta(minutes=12)


@pytest.mark.asyncio
async def test_inverter_clock_handover_without_controller():
    from custom_components.house_battery_control.inverters.solis.controls import read_state

    async def installed_directions(prearm):
        inverter, _, states, config, _ = equipment()
        schedule = (leg(0, 5, "-5.12", "8"), leg(5, 15, "5.12", "19"))
        await inverter.install(schedule if prearm else schedule[:1])
        try:
            await until(lambda: states[config.slots[1].discharge.enable_entity_id]["state"] == "on")
            snapshot = read_state(states, config, now=NOW)
        finally:
            await inverter.close()
        directions = [d for s in snapshot.slots for d in (s.charge, s.discharge) if d.enabled]
        return [[d.key.direction.value for d in directions
                 if any(start <= 13 * 60 + m < end for start, end in d.schedule.ranges())]
                for m in (4, 5, 14, 15)]

    assert await installed_directions(True) == [["discharge"], ["charge"], ["charge"], []]
    assert await installed_directions(False) == [["discharge"], [], [], []]


@pytest.mark.asyncio
async def test_replace_while_enable_is_in_flight():
    inverter, hass, states, config, _ = equipment()
    charge = config.slots[0].charge
    states[charge.time_entity_id]["state"] = "13:00-13:10"
    states[charge.target_soc_entity_id]["state"] = "95"
    hass.behavior = "block"
    try:
        await inverter.install((leg(0, 10, "5.12", "19"),))
        await until(lambda: states[charge.enable_entity_id]["state"] == "on")
        await inverter.install(())
        hass.behavior = "success"
        hass.block.set()
        await until(lambda: states[charge.enable_entity_id]["state"] == "off")
        assert [call[1] for call in hass.calls] == ["turn_on", "turn_off"]
    finally:
        await inverter.close()


@pytest.mark.asyncio
async def test_restart_reconciles_a_previously_armed_slot():
    inverter, hass, states, config, _ = equipment()
    entity = config.slots[0].charge.enable_entity_id
    await inverter.install((leg(0, 10, "5.12", "19"),))
    await until(lambda: states[entity]["state"] == "on")
    inverter._worker.cancel()
    await asyncio.gather(inverter._worker, return_exceptions=True)
    restarted = SolisInverter(SolisAdapter(hass, config, timezone=LONDON), Energy(Decimal(20)),
                              Decimal(10), now=lambda: NOW)
    try:
        await restarted.install(())
        await until(lambda: states[entity]["state"] == "off")
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_failed_enable_then_withdrawal_requires_fresh_readback():
    inverter, hass, states, config, _ = equipment()
    charge = config.slots[0].charge
    states[charge.time_entity_id]["state"] = "13:00-13:10"
    states[charge.target_soc_entity_id]["state"] = "95"
    hass.behavior = "error"
    try:
        await inverter.install((leg(0, 10, "5.12", "19"),))
        await until(lambda: bool(inverter.writer._pending_entities()))
        await inverter.install(())
        hass.behavior = "success"
        assert states[charge.enable_entity_id]["state"] == "on"
        states[charge.enable_entity_id]["last_reported"] = NOW + timedelta(seconds=3)
        await until(lambda: states[charge.enable_entity_id]["state"] == "off")
        assert [c[1] for c in hass.calls if c[0] == "switch"] == ["turn_on", "turn_off"]
    finally:
        await inverter.close()


@pytest.mark.asyncio
async def test_real_relaxation_plan_through_inverter_interface():
    from custom_components.house_battery_control.charge_authorization import ChargeAuthorization
    from custom_components.house_battery_control.inverters import Inverter
    from custom_components.house_battery_control.inverters.schedule import installation_schedule
    from custom_components.house_battery_control.planners import (
        BatteryParameters, BatteryPolicy, Efficiency, ForecastInterval, PlanningRequest, Price,
        RelaxationPlanner, SimulatorParams, State, TariffClassification,
    )

    adapter, _, states, config, _ = equipment()
    device: Inverter = adapter
    observation = device.observe()
    horizon = Interval(NOW, NOW + timedelta(minutes=30))
    forecast = ForecastInterval(horizon, Energy(Decimal(0)), Energy(Decimal(0)), Price(Decimal(".40")),
                                Price(Decimal(".12")), TariffClassification.PEAK)
    battery = BatteryParameters(adapter.capacity, Energy(Decimal(2)), observation.maximum_charge_power,
                                observation.maximum_discharge_power, Efficiency(Decimal(".95")),
                                Efficiency(Decimal(".95")), observation.charge_targets, observation.discharge_targets)
    params = SimulatorParams(horizon, battery, (forecast,), (), None, Power(Decimal("7.4")), ())
    request = PlanningRequest(params, State(observation.battery_energy), None,
                              BatteryPolicy(Price(Decimal(".0165"))))
    plan = RelaxationPlanner().plan(request)
    prefix = installation_schedule(plan, NOW, ChargeAuthorization(NOW))
    assert prefix[0].forced_battery_power == -observation.maximum_discharge_power
    assert prefix[0].interval.end == NOW + timedelta(minutes=15)
    try:
        await device.install(prefix)
        discharge = config.slots[1].discharge
        await until(lambda: states[discharge.enable_entity_id]["state"] == "on")
        assert states[discharge.time_entity_id]["state"] == "13:00-13:15"
    finally:
        await adapter.close()


@pytest.mark.asyncio
async def test_subminute_end_rounds_down_and_stale_sample_blocks_new_start():
    inverter, hass, states, config, _ = equipment()
    item = leg(0, 5.5, "-5.12", "8")
    native, = inverter.configuration((item,), inverter._state())
    assert native.time_text == "13:00-13:05"
    states[config.telemetry.device_timestamp_entity_id]["state"] = str((NOW - timedelta(hours=1)).timestamp())
    try:
        await inverter.install((item,))
        assert not await inverter._reconcile()
        assert not hass.calls
    finally:
        await inverter.close()
