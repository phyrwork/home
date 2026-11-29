"""Shutdown, stop fairness and schedule ownership for the schedule-level Solis adapter."""

import pytest

from custom_components.house_battery_control.inverters.solis.controls import WriteOutcome, WriteResult
from test_solis_inverter import equipment, leg, until


@pytest.mark.asyncio
async def test_close_releases_armed_slot_before_returning():
    inverter, _, states, config, _ = equipment()
    entity = config.slots[0].charge.enable_entity_id
    await inverter.install((leg(0, 10, "5.12", "19"),))
    await until(lambda: states[entity]["state"] == "on")
    await inverter.close()
    assert states[entity]["state"] == "off"
    assert inverter._worker is None
    with pytest.raises(RuntimeError, match="closing"):
        await inverter.install(())


@pytest.mark.asyncio
async def test_failed_stop_does_not_starve_other_enabled_slots(monkeypatch):
    inverter, _, states, config, _ = equipment()
    first, second = config.slots[0].charge.enable_entity_id, config.slots[1].discharge.enable_entity_id
    states[first]["state"] = states[second]["state"] = "on"
    stop = inverter.writer.stop

    async def fail_first(key, *, deadline, force=False):
        if config.direction(key).enable_entity_id == first:
            return WriteResult(first, WriteOutcome.SERVICE_ERROR)
        return await stop(key, deadline=deadline, force=force)

    monkeypatch.setattr(inverter.writer, "stop", fail_first)
    assert not await inverter._reconcile()
    assert await inverter._reconcile()
    assert states[first]["state"] == "on"
    assert states[second]["state"] == "off"


@pytest.mark.asyncio
async def test_failed_close_keeps_the_retry_worker_until_release_is_verified():
    inverter, _, states, config, _ = equipment()
    entity = config.slots[0].charge.enable_entity_id
    states[entity]["state"] = "unknown"
    await inverter.install(())
    with pytest.raises(TimeoutError):
        await inverter.close(timeout=0.01)
    assert not inverter._worker.done()
    states[entity]["state"] = "off"
    await inverter.close(timeout=1)


@pytest.mark.asyncio
async def test_install_rejects_mutable_schedule_before_accepting_it():
    inverter, *_ = equipment()
    with pytest.raises(TypeError, match="immutable tuple"):
        await inverter.install([leg(0, 10, "5.12", "19")])
    assert inverter._worker is None


@pytest.mark.asyncio
async def test_withdrawn_ambiguous_enable_forces_off_even_when_cached_state_is_off(monkeypatch):
    inverter, hass, states, config, _ = equipment()
    charge = config.slots[0].charge
    states[charge.time_entity_id]["state"] = "13:00-13:10"
    states[charge.target_soc_entity_id]["state"] = "95"
    call = hass.async_call

    async def unreported_enable(domain, service, data, *, blocking):
        if service == "turn_on":
            hass.calls.append((domain, service, dict(data)))
            raise RuntimeError("reply lost")
        return await call(domain, service, data, blocking=blocking)

    monkeypatch.setattr(hass, "async_call", unreported_enable)
    await inverter.install((leg(0, 10, "5.12", "19"),))
    await until(lambda: bool(inverter._uncertain_enables))
    assert states[charge.enable_entity_id]["state"] == "off"
    states[charge.enable_entity_id]["last_reported"] = "subsequent poll"
    await inverter.close(timeout=1)
    assert [c[1] for c in hass.calls if c[0] == "switch"] == ["turn_on", "turn_off"]


@pytest.mark.asyncio
async def test_close_before_first_install_releases_inherited_enable():
    inverter, hass, states, config, _ = equipment()
    charge = config.slots[0].charge
    states[charge.time_entity_id]["state"] = "13:00-13:15"
    states[charge.enable_entity_id]["state"] = "on"
    await inverter.close()
    await inverter.close()
    assert states[charge.enable_entity_id]["state"] == "off"
    assert [c[1] for c in hass.calls] == ["turn_off"]
