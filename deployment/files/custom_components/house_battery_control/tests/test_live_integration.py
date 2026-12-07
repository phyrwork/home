"""Exercise live planning through HA states, services and native Solis readback."""

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from decimal import Decimal

from homeassistant.core import ServiceCall
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.house_battery_control import DOMAIN, async_setup
from custom_components.house_battery_control.controller import Controller
from custom_components.house_battery_control.live_inputs import planning_request
from custom_components.house_battery_control.model import ControllerHealth
from custom_components.house_battery_control.planner import _solar_intervals
from custom_components.house_battery_control.planners import TariffClassification
from test_setup import config
from test_solis import fixture

START = datetime(2026, 11, 12, 5, 0, tzinfo=UTC)
DISPATCH = "binary_sensor.test_intelligent_dispatching"


def populate(hass, now, *, dynamic=False, half_hours=8):
    settings = config()
    solis, states = fixture()
    states[solis.telemetry.device_timestamp_entity_id]["state"] = str(now.timestamp())
    states[solis.persistent.inverter_time_entity_id]["state"] = now.isoformat()
    states[solis.telemetry.state_of_charge_entity_id]["state"] = "10"
    for entity, row in states.items():
        hass.states.async_set(entity, row["state"], row["attributes"], timestamp=now.timestamp())
    import_rates = []
    export_rates = []
    for index in range(half_hours):
        left = now + timedelta(minutes=30 * index)
        cheap = index == 0 or dynamic and index == 2
        common = dict(start=left.isoformat(), end=(left + timedelta(minutes=30)).isoformat(),
                      start_fold=0, end_fold=0, unit="GBP/kWh", source_day="current",
                      source_revision_at=now.isoformat())
        import_rates.append(dict(common, value_inc_vat=".07" if cheap else ".40",
                                 classification=("BONUS_CHEAP" if dynamic else "STANDARD_CHEAP") if cheap else "NOT_CHEAP",
                                 source="event.import_test", source_event="event.import_test", tariff="IMPORT",
                                 event_min_rate=".07", event_unique_price_count=2, is_intelligent_adjusted=dynamic and cheap,
                                 retrieval_source_entity_id=settings.tariff.import_rates_entity_id,
                                 dispatch_source_entity_id=DISPATCH))
        export_rates.append(dict(common, value_inc_vat=".12", retrieved_at=now.isoformat(),
                                 source="event.export_test", source_event="event.export_test", tariff="EXPORT",
                                 retrieval_source_entity_id=settings.tariff.export_rates_entity_id))
    for entity, rates in ((settings.tariff.import_rates_entity_id, import_rates),
                          (settings.tariff.export_rates_entity_id, export_rates)):
        hass.states.async_set(entity, "available", dict(rates=rates, rate_source_entity_id=entity,
                              rate_source_last_retrieved=now.isoformat(), dispatch_source_entity_id=DISPATCH,
                              dispatch_source_last_retrieved=now.isoformat()))
    dispatches = [dict(start=now.isoformat(), end=(now + timedelta(minutes=10)).isoformat()),
                  dict(start=(now + timedelta(hours=1)).isoformat(), end=(now + timedelta(minutes=80)).isoformat())]
    hass.states.async_set(DISPATCH, "on" if dynamic else "off", {"planned_dispatches": dispatches if dynamic else []})
    if dynamic:
        guard = settings.charge_guard
        hass.states.async_set(guard.intelligent_state_entity_id, "SMART_CONTROL_IN_PROGRESS")
        hass.states.async_set(guard.dispatches_retrieved_entity_id, now.isoformat())
    return settings


async def until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(.005)


def solar(now):
    return _solar_intervals({now + timedelta(hours=i): 0 for i in range(5)}, now)


def bind_clock(monkeypatch, start):
    now = start
    timers = {}
    def schedule(hass, callback, at):
        timers[callback] = at
        return lambda: timers.pop(callback, None)
    def advance(seconds):
        nonlocal now
        now = start + timedelta(seconds=seconds)
        for callback, at in tuple(timers.items()):
            if at <= now:
                timers.pop(callback)
                callback(now)
    monkeypatch.setattr(Controller, "_now", staticmethod(lambda: now))
    monkeypatch.setattr(Controller, "_monotonic", staticmethod(lambda: (now - start).total_seconds()))
    monkeypatch.setattr("custom_components.house_battery_control.controller.async_track_point_in_utc_time", schedule)
    return advance


def register_solis_services(hass, now):
    writes = []

    async def apply(call: ServiceCall):
        entity = call.data["entity_id"]
        value = {"turn_on": "on", "turn_off": "off"}.get(call.service, call.data.get("value"))
        hass.states.async_set(entity, str(value), hass.states.get(entity).attributes, context=call.context, timestamp=now().timestamp())
        writes.append((entity, value))

    for domain, method in (("switch", "turn_on"), ("switch", "turn_off"),
                           ("number", "set_value"), ("text", "set_value")):
        hass.services.async_register(domain, method, apply)
    return writes


async def test_live_setup_installs_withdraws_and_recovers(hass, monkeypatch):
    advance = bind_clock(monkeypatch, START)
    hass.config.time_zone = "Europe/London"
    settings = populate(hass, START)
    writes = register_solis_services(hass, lambda: START)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(START)))
    with patch("custom_components.house_battery_control.async_load_platform", AsyncMock()):
        await async_setup(hass, {DOMAIN: settings})
    ctrl = hass.data[DOMAIN]
    enabled = settings.solis.slots[0].charge.enable_entity_id
    try:
        assert ctrl.data.last_error is None
        assert ctrl.data.reserve_target_energy_kwh is not None
        assert ctrl.inverter._schedule, ctrl.data
        await until(lambda: hass.states.is_state(enabled, "on"))
        await until(lambda: ctrl.data.schedule_confirmed_at is not None)
        direction = settings.solis.slots[0].charge
        assert hass.states.is_state(direction.time_entity_id, "05:00-05:15")
        assert 10 < float(hass.states.get(direction.target_soc_entity_id).state) <= 100
        import_id = settings.tariff.import_rates_entity_id
        attributes = hass.states.get(import_id).attributes
        hass.states.async_set(import_id, "unavailable")
        await until(lambda: hass.states.is_state(enabled, "off"))
        assert ctrl.data.health == ControllerHealth.DEGRADED
        hass.states.async_set(import_id, "available", attributes)
        advance(60)
        await until(lambda: hass.states.is_state(enabled, "on"))
        assert ctrl.data.health == ControllerHealth.HEALTHY
    finally:
        await ctrl.async_stop()
    assert hass.states.is_state(enabled, "off") and writes[-1] == (enabled, "off")


async def test_live_planning_uses_zero_pv_until_solar_forecast_recovers(hass, monkeypatch):
    advance = bind_clock(monkeypatch, START)
    hass.config.time_zone = "Europe/London"
    settings = populate(hass, START)
    entry = MockConfigEntry(domain="forecast_solar", entry_id=settings.solar.config_entry_id)
    entry.add_to_hass(hass)
    coordinator = DataUpdateCoordinator(hass, Mock(), config_entry=entry, name="forecast_solar")
    entry.runtime_data = coordinator
    coordinator.data = SimpleNamespace(wh_period={
        START: 0, START + timedelta(hours=1): 0, START + timedelta(hours=2): 2000,
    })
    coordinator.last_update_success = False

    register_solis_services(hass, Controller._now)
    ctrl = Controller(hass, settings)
    plan = Mock(wraps=ctrl.planner.plan)
    monkeypatch.setattr(ctrl.planner, "plan", plan)
    enabled = settings.solis.slots[0].charge.enable_entity_id
    try:
        await ctrl.async_start()
        await until(lambda: ctrl.data.schedule_confirmed_at is not None)
        assert hass.states.is_state(enabled, "on")
        assert ctrl.data.health is ControllerHealth.HEALTHY
        assert "using 0 PV" in ctrl.data.reason
        assert all(row.pv_generation == 0 for row in plan.call_args.args[0].simulator_params.forecast)

        coordinator.async_set_updated_data(coordinator.data)
        advance(60)
        await until(lambda: ctrl.data.plan_generated_at == START + timedelta(minutes=1))
        assert ctrl.data.health is ControllerHealth.HEALTHY
        assert "using 0 PV" not in ctrl.data.reason
        assert sum(row.pv_generation for row in plan.call_args.args[0].simulator_params.forecast) == Decimal(2)
    finally:
        await ctrl.async_stop()


async def test_unlimited_dispatch_is_forecast_but_current_slot_needs_evidence(hass, freezer, monkeypatch):
    now = START.replace(hour=17, minute=0)
    freezer.move_to(now)
    settings = populate(hass, now, dynamic=True)
    ctrl = Controller(hass, settings)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(now)))
    req = await planning_request(hass, settings, ctrl.inverter.observe(),
                                 ctrl._guard.observe(hass, settings.charge_guard, now))
    params = req.simulator_params
    assert params.ev_charging_power == Decimal("7.4")
    assert len(params.ev_charging_intervals) == 2
    assert all(window.interval.start >= now + timedelta(hours=1) and not window.confirmed
               for window in params.grid_charging_windows)
    assert params.grid_charging_windows
    assert params.forecast[0].import_tariff is TariffClassification.DYNAMIC_OFF_PEAK
    for entity, value in ((settings.charge_guard.ev_power_entity_id, "7400"),
                          (settings.charge_guard.intelligent_state_entity_id, "SMART_CONTROL_IN_PROGRESS"),
                          (settings.charge_guard.dispatches_retrieved_entity_id, now.isoformat())):
        hass.states.async_set(entity, value)
    auth = ctrl._guard.observe(hass, settings.charge_guard, now)
    req = await planning_request(hass, settings, ctrl.inverter.observe(), auth)
    assert req.simulator_params.grid_charging_windows[0].confirmed


async def test_tariff_withdrawn_during_search_never_installs_the_obsolete_result(hass, monkeypatch):
    bind_clock(monkeypatch, START)
    settings = populate(hass, START)
    controller = Controller(hass, settings)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(START)))
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    plan = controller.planner.plan

    def delayed(request):
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(5):
            raise TimeoutError("test failed to deliver the tariff change")
        return plan(request)

    monkeypatch.setattr(controller.planner, "plan", delayed)
    install = AsyncMock(wraps=controller.inverter.install)
    monkeypatch.setattr(controller.inverter, "install", install)
    start = asyncio.create_task(controller.async_start())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        hass.states.async_set(settings.tariff.export_rates_entity_id, "unavailable")
        await until(lambda: controller.data is not None and controller.data.health is ControllerHealth.DEGRADED)
        install.assert_awaited_once_with(())
        release.set()
        await start
        assert controller.data.health is ControllerHealth.DEGRADED
        install.assert_awaited_once_with(())
    finally:
        release.set()
        await controller.async_stop()


def test_replanning_retains_an_active_lease_until_renewal_but_shortens_it_immediately():
    from dataclasses import replace
    from custom_components.house_battery_control.controller import _renewal_prefix
    from custom_components.house_battery_control.planners import Energy, Interval, Power, ScheduleInterval

    previous = ScheduleInterval(Interval(START, START + timedelta(minutes=15)), Power(Decimal(5)), Energy(Decimal(10)))
    now = START + timedelta(minutes=1)
    new = replace(previous, interval=Interval(now, now + timedelta(minutes=15)))
    active, = _renewal_prefix((new,), (previous,), now)
    assert active.interval.end == previous.interval.end
    assert _renewal_prefix((new,), (previous,), START + timedelta(minutes=13)) == (new,)
    shortened = replace(new, interval=Interval(now, now + timedelta(minutes=3)))
    assert _renewal_prefix((shortened,), (previous,), now) == (shortened,)
    assert _renewal_prefix((), (previous,), now) == ()


async def test_midday_pv_preserves_export_and_shifts_charging_on_full_lookahead(hass, freezer, monkeypatch):
    now = START.replace(hour=11)
    freezer.move_to(now)
    settings = populate(hass, now, dynamic=True, half_hours=28)
    # Give the battery enough opening energy to shift charging with the higher house forecast.
    soc = settings.solis.telemetry.state_of_charge_entity_id
    hass.states.async_set(soc, "20", hass.states.get(soc).attributes, timestamp=now.timestamp())
    ctrl = Controller(hass, settings)
    guard = settings.charge_guard
    for entity, value in ((guard.ev_power_entity_id, "7400"), (guard.intelligent_state_entity_id, "SMART_CONTROL_IN_PROGRESS"),
                          (guard.dispatches_retrieved_entity_id, now.isoformat())):
        hass.states.async_set(entity, value)
    amounts = []
    for sunny_wh in (0, 8000):
        pv = _solar_intervals({
            now + timedelta(minutes=30*i): sunny_wh if i == 1 else 0 for i in range(25)
        }, now)
        monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast", AsyncMock(return_value=pv))
        auth = ctrl._guard.observe(hass, guard, now)
        req = await planning_request(hass, settings, ctrl.inverter.observe(), auth)
        assert req.simulator_params.horizon.end == now + timedelta(hours=14)
        assert sum(row.pv_generation for row in req.simulator_params.forecast) == Decimal(sunny_wh) / 1000
        result = await hass.async_add_executor_job(ctrl.planner.plan, req)
        early = [row for row in result.simulation if row.start.at < now + timedelta(minutes=30)]
        later = [row for row in result.simulation if now + timedelta(hours=1) <= row.start.at < now + timedelta(minutes=90)]
        amounts.append((sum(row.battery_charge for row in early), sum(row.grid_export for row in early),
                        sum(row.battery_charge for row in later)))
    dark, sunny = amounts
    assert dark[0] > sunny[0]
    assert sunny[1] > 0 and sunny[2] > 0


async def test_sustained_events_limit_search_starts_and_native_writes(hass, monkeypatch):
    advance = bind_clock(monkeypatch, START)
    settings = populate(hass, START)
    controller = Controller(hass, settings)
    writes = register_solis_services(hass, controller._now)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(START)))
    starts = []
    samples = []
    plan = controller.planner.plan

    def record(request):
        starts.append((controller._now() - START).total_seconds())
        samples.append(request.state.battery_energy.at)
        return plan(request)

    monkeypatch.setattr(controller.planner, "plan", record)
    try:
        await controller.async_start()
        await until(lambda: controller.data.schedule_confirmed_at is not None)
        assert len(writes) == 3
        for second in range(1, 180):
            advance(second)
            now = controller._now()
            hass.states.async_set(settings.charge_guard.ev_power_entity_id, str(second))
            hass.states.async_set(settings.solis.telemetry.device_timestamp_entity_id,
                                  str(now.timestamp()), timestamp=now.timestamp())
            await hass.async_block_till_done()
        advance(180)
        await hass.async_block_till_done()
        assert starts == [0, 60, 120, 180]
        assert samples[-1] == START + timedelta(seconds=179)
        assert len(writes) == 3
    finally:
        await controller.async_stop()
    assert len(writes) == 4


async def test_cached_handover_prearms_next_slot_inside_throttle(hass, monkeypatch):
    from custom_components.house_battery_control.planners import (
        Interval, PlanningResult, Power, ScheduleInterval, Simulator,
    )

    hass.config.time_zone = "Europe/London"
    start = START + timedelta(seconds=40)
    advance = bind_clock(monkeypatch, start)
    settings = populate(hass, START)
    soc = settings.solis.telemetry.state_of_charge_entity_id
    hass.states.async_set(soc, "60", hass.states.get(soc).attributes, timestamp=start.timestamp())
    controller = Controller(hass, settings)
    register_solis_services(hass, controller._now)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(START)))
    starts = []

    def schedule(request):
        starts.append(controller._now())
        params = request.simulator_params
        battery = params.battery_parameters
        first = start + timedelta(seconds=20)
        second = first + timedelta(minutes=1)
        legs = (ScheduleInterval(Interval(start, first), battery.maximum_charge_power, battery.charge_targets.maximum),
                ScheduleInterval(Interval(first, second), None),
                ScheduleInterval(Interval(second, params.horizon.end), Power(-battery.maximum_discharge_power),
                                 battery.discharge_targets.minimum))
        simulator = Simulator(params)
        state = request.initial_simulation_state
        rows = []
        for leg in legs:
            rows.extend(simulator.step(state, leg))
            state = rows[-1].end
        return PlanningResult(None, start, legs, tuple(rows))

    monkeypatch.setattr(controller.planner, "plan", schedule)
    try:
        await controller.async_start()
        discharge = settings.solis.slots[1].discharge
        assert hass.states.is_state(discharge.enable_entity_id, "off")
        advance(20)
        await until(lambda: hass.states.is_state(discharge.enable_entity_id, "on"))
        assert hass.states.is_state(discharge.time_entity_id, "05:02-05:15")
        assert starts == [start]
    finally:
        await controller.async_stop()


async def test_active_slot_withdrawn_while_replan_is_busy(hass, monkeypatch):
    advance = bind_clock(monkeypatch, START)
    settings = populate(hass, START)
    controller = Controller(hass, settings)
    writes = register_solis_services(hass, controller._now)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(START)))
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    plan = controller.planner.plan
    starts = []

    def delayed(request):
        starts.append(controller._now())
        if len(starts) == 2:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError("test did not release planner")
        return plan(request)

    monkeypatch.setattr(controller.planner, "plan", delayed)
    enabled = settings.solis.slots[0].charge.enable_entity_id
    try:
        await controller.async_start()
        await until(lambda: hass.states.is_state(enabled, "on"))
        advance(60)
        await asyncio.wait_for(entered.wait(), 5)
        advance(61)
        entity = settings.tariff.import_rates_entity_id
        attributes = hass.states.get(entity).attributes
        hass.states.async_set(entity, "unavailable")
        await until(lambda: hass.states.is_state(enabled, "off"))
        assert writes[-1] == (enabled, "off")
        hass.states.async_set(entity, "available", attributes)
        await asyncio.sleep(0)
        release.set()
        await hass.async_block_till_done()
        assert hass.states.is_state(enabled, "off")
        assert len(starts) == 2
        advance(120)
        await until(lambda: hass.states.is_state(enabled, "on"))
        assert starts == [START, START + timedelta(minutes=1), START + timedelta(minutes=2)]
    finally:
        release.set()
        await controller.async_stop()
