"""Verify the source and observation times reported by the Solis reconciler."""

from datetime import timedelta

import pytest

from test_solis_inverter import equipment


async def test_cached_controls_keep_their_original_source_time():
    inverter, _, states, config, clock = equipment()
    reports = []
    inverter.report = lambda verified_at, issue, source_at: reports.append((verified_at, issue, source_at))
    source_at = clock[0]

    assert not await inverter._reconcile()
    clock[0] += timedelta(seconds=5)
    assert not await inverter._reconcile()
    assert reports == [(source_at, None, source_at)]

    states[config.slots[0].charge.target_soc_entity_id]["state"] = "unavailable"
    assert not await inverter._reconcile()
    verified_at, issue, read_at = reports[-1]
    assert issue and verified_at is None and read_at is None


async def test_withdrawal_stops_a_known_enabled_slot_before_refreshing_an_unrelated_write():
    inverter, hass, states, config, _ = equipment()
    enabled = config.slots[0].charge.enable_entity_id
    states[enabled]["state"] = "on"
    pending = config.slots[1].discharge.target_soc_entity_id
    writer = inverter.writer
    writer._unconfirmed[pending] = writer._read_token(pending)

    assert await inverter._reconcile()
    assert hass.calls == [("switch", "turn_off", {"entity_id": enabled})]
    assert states[enabled]["state"] == "off"

    assert not await inverter._reconcile()
    assert hass.calls[-1] == ("homeassistant", "update_entity", {"entity_id": [pending]})


async def test_future_native_slot_respects_authorisation_with_fast_and_slow_clocks():
    from test_solis_inverter import leg

    inverter, _, states, config, clock = equipment()
    clock_entity = states[config.persistent.inverter_time_entity_id]
    control = leg(5, 15, "5.12", "19")
    for skew, expected_start, expected_end in (
        (timedelta(seconds=40), 6, 15), (timedelta(seconds=-40), 5, 14),
    ):
        clock_entity["state"] = (clock[0] + skew).isoformat()
        native, = inverter.configuration((control,), inverter._state())
        assert native.segment.start == clock[0] + timedelta(minutes=expected_start)
        assert native.segment.end == clock[0] + timedelta(minutes=expected_end)
        assert control.interval.start <= native.segment.start - skew < native.segment.end - skew <= control.interval.end


@pytest.mark.parametrize("sign", [-1, 1])
async def test_clock_poll_jitter_reuses_a_prearmed_slot_and_preserves_real_expiry(sign):
    from test_solis_inverter import leg, until

    inverter, hass, states, config, clock = equipment()
    opening = clock[0]
    clock_entity = states[config.persistent.inverter_time_entity_id]
    clock_entity["state"] = (opening + timedelta(seconds=sign * 39)).isoformat()
    charge = config.slots[0].charge
    control = leg(5, 15, "5.12", "19")
    try:
        await inverter.install((control,))
        await until(lambda: states[charge.enable_entity_id]["state"] == "on")
        writes = len(hass.calls)
        for seconds, skew in ((30, 38), (60, 39), (301, 39), (400, 38)):
            clock[0] = opening + timedelta(seconds=seconds)
            clock_entity["state"] = (clock[0] + timedelta(seconds=sign * skew)).isoformat()
            clock_entity["last_updated"] = clock[0]
            await inverter.install((control,))
            assert not await inverter._reconcile()
            assert len(hass.calls) == writes
        clock[0] = control.interval.end
        assert await inverter._reconcile()
        assert states[charge.enable_entity_id]["state"] == "off"
    finally:
        await inverter.close()

async def test_replacement_gets_new_confirmation_even_if_native_configuration_matches():
    from test_solis_inverter import leg, until

    inverter, hass, _, _, clock = equipment()
    reports = []
    inverter.report = lambda at, issue, source: reports.append((at, issue, source))
    try:
        await inverter.install((leg(0, 10, "5.12", "19"),))
        await until(lambda: len(reports) == 1)
        writes = len(hass.calls)
        clock[0] += timedelta(seconds=5)
        await inverter.install((leg(0, 10, "5.12", "19.1"),))
        await until(lambda: len(reports) == 2)
        assert not await inverter._reconcile()
        assert len(hass.calls) == writes and len(reports) == 2
        assert reports[-1] == (clock[0], None, reports[0][2])
    finally:
        await inverter.close()


@pytest.mark.parametrize("replacement_start", [1, 5])
async def test_discharge_margin_survives_replan_and_releases_on_soc_rise(replacement_start):
    from test_solis_inverter import leg, until

    inverter, hass, states, config, clock = equipment()
    slot = config.slots[1].discharge
    soc = states[config.telemetry.state_of_charge_entity_id]
    stamp = states[config.telemetry.device_timestamp_entity_id]
    # 4.5 kWh on a 20 kWh battery rounds up to a native 23% floor.
    try:
        await inverter.install((leg(0, 10, "-5.12", "4.5"),))
        await until(lambda: states[slot.enable_entity_id]["state"] == "on")
        assert float(states[slot.target_soc_entity_id]["state"]) == 23
        soc["state"] = "25"
        assert await inverter._reconcile()
        assert states[slot.enable_entity_id]["state"] == "off"
        writes = len(hass.calls)
        clock[0] += timedelta(minutes=1)
        await inverter.install((leg(replacement_start, 12, "-5.12", "4.5"),))
        assert not await inverter._reconcile()
        assert len(hass.calls) == writes
        soc["state"] = "26"
        stamp["state"] = str(clock[0].timestamp())
        while await inverter._reconcile():
            pass
        assert states[slot.enable_entity_id]["state"] == "on"
    finally:
        await inverter.close()
