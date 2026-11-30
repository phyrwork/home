"""Fixed historical controls for meter reconstruction, dispatch revisions and planner replay."""

from bisect import bisect_right
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from recorder_comparison import FIXED, SCHEMES, STEP, TAIL
from recorder_history import History, decimal, load_history
from recorder_replay import finite_energy, run
from planner_backtest import EV, HOUSE_CAPACITY, RESERVE

CHARGER = "sensor.ev_charger_energy_meter_power"
METER = "sensor.ev_charger_energy_meter_energy"
ENERGY = "sensor.house_battery_energy"


def at(day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    """Return a recorder timestamp in November 2026."""
    return datetime(2026, 11, day, hour, minute, second, tzinfo=UTC)


@pytest.fixture(scope="module")
def history() -> History:
    """Load the pinned historical snapshot once."""
    return load_history()


def reading(history: History, entity: str, when: datetime) -> Decimal:
    """Read the latest published sample at or before the requested time."""
    values = history.samples(entity)
    index = bisect_right(values, when, key=lambda item: item[0]) - 1
    assert index >= 0
    return Decimal(values[index][1])


def announced(history: History, publication: datetime, target: datetime) -> bool:
    """Return whether the known plan includes the given target time."""
    return any(slot.start <= target < slot.end for slot in history.plans(publication))


def test_dispatch_publication_and_withdrawal(history: History) -> None:
    """A future slot appears only on publication and can be shortened while active."""
    future = at(13, 20)
    assert not announced(history, at(13, 18, 23, 37), future)
    assert announced(history, at(13, 18, 23, 38), future)
    assert not announced(history, at(13, 18, 24), at(13, 19, 15))
    assert announced(history, at(13, 21, 21, 47), at(13, 21, 25))
    assert not announced(history, at(13, 21, 21, 48), at(13, 21, 25))
    for start, micros in [(at(13, 18, 23, 37), 302779), (at(13, 21, 21, 47), 334205)]:
        assert start.replace(microsecond=micros) in history.revisions(start, start + timedelta(seconds=1))


def test_repeated_mid_slot_stops_are_ambiguous(history: History) -> None:
    """Three observed restarts invalidate a full-at-every-stop reconstruction."""
    samples = [(when, Decimal(value)) for when, value in history.samples(CHARGER)
               if at(13, 14) <= when < at(13, 14, 22)]
    stops = [when for (_, before), (when, after) in zip(samples, samples[1:])
             if before >= 1000 and after < 50]
    assert [when.minute for when in stops] == [1, 8, 14, 20]
    assert all(announced(history, when, when) for when in stops)
    for stop, next_stop in zip(stops, stops[1:]):
        assert any(stop < when < next_stop and value >= 1000 for when, value in samples)
    assert all(finite_energy(history, stop) < EV.battery_capacity for stop in stops)
    assert not any(value == "on" for _, value in history.samples("binary_sensor.car_plugged_in"))


@pytest.mark.parametrize("day", [12, 13, 15, 19])
def test_charger_meter_balance(history: History, day: int) -> None:
    """Check independently integrated left-held AC power and replay bins against the meter."""
    start, end = at(day), at(day + 1)
    points = [(start, reading(history, CHARGER, start))]
    points.extend((when, decimal(raw)) for when, raw in history.samples(CHARGER) if start < when < end)
    points.append((end, reading(history, CHARGER, end)))
    integrated = sum(value * Decimal(str((until - when).total_seconds())) / 3_600_000
                     for (when, value), (until, _) in zip(points, points[1:]) if value is not None)
    # Bound energy in periods of missing power by the independent cumulative meter.
    meter = [(when, value) for when, raw in history.samples(METER) if (value := decimal(raw)) is not None]
    unknown_upper_bound = Decimal(0)
    for (when, value), (until, _) in zip(points, points[1:]):
        if value is None:
            before = meter[bisect_right(meter, when, key=lambda sample: sample[0]) - 1][1]
            after = meter[bisect_right(meter, until, key=lambda sample: sample[0])][1]
            assert after >= before
            unknown_upper_bound += after - before
    metered = reading(history, METER, end) - reading(history, METER, start)
    # Meter updates lag transitions; these four days agree within one percent.
    assert metered > 0
    tolerance = metered / 100
    assert unknown_upper_bound <= Decimal(".12")
    assert integrated - tolerance <= metered <= integrated + unknown_upper_bound + tolerance
    binned = sum(history.rows[start + i * STEP].ev for i in range(48))
    assert abs(binned - metered) <= metered / 100


@pytest.mark.parametrize("case", FIXED)
def test_fixed_legacy_replay(history: History, case: str) -> None:
    """Verify opening telemetry, meter energy, continuous lookahead and terminal accounting."""
    start, end = FIXED[case]
    physical = [history.rows[start + i * STEP] for i in range((end - start) // STEP)]
    assert all(start + i * STEP in history.rows for i in range((end - start + TAIL) // STEP))
    if case == "continuous_72h":
        assert end - start == timedelta(days=3)
    if case == "unusual_19":
        assert history.rows[at(19, 5, 30)].opening == Decimal("3.21536")
    result = run(history, start, end, "legacy")
    assert result.opening_energy == reading(history, ENERGY, start)
    assert min(result.opening_energy, RESERVE) <= result.minimum_energy <= result.closing_energy <= HOUSE_CAPACITY
    assert abs(result.ev_consumption - sum(row.ev for row in physical)) < Decimal("1e-8")
    assert result.net == result.imports - result.revenue + result.wear


def test_paired_replay_uses_same_physical_ev(history: History, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check common settlement inputs despite an in-progress dynamic-slot revision."""
    start, end = at(13, 18), at(13, 22)
    monkeypatch.setattr("recorder_replay.LOOKAHEAD", STEP)
    results = [run(history, start, end, scheme) for scheme in SCHEMES]
    assert results[0].certificates is None
    for result in results[1:]:
        certificates = result.certificates
        assert certificates is not None
        assert certificates.exact + certificates.missing_bound <= result.decisions
        if certificates.missing_bound < result.decisions:
            assert certificates.worst_gap_gbp is not None and certificates.worst_gap_gbp >= 0
    expected = sum(history.rows[start + i * STEP].ev for i in range((end - start) // STEP))
    assert expected > 0
    assert all(abs(result.ev_consumption - expected) < Decimal("1e-8") for result in results)
    assert all(result.opening_energy == history.rows[start].opening for result in results)
    assert all(result.net == result.imports - result.revenue + result.wear for result in results)


@pytest.mark.parametrize(("day", "starts", "ends"), [
    (12, [(17, 16), (21, 35)], [(21, 0), (22, 0)]),
    (13, [(12, 30), (18, 23), (19, 30)], [(16, 0), (19, 0), (21, 30)]),
    (15, [(21, 15), (22, 30)], [(22, 0), (23, 0)]),
])
def test_discontinuous_dynamic_sessions(history: History, day: int,
                                        starts: list[tuple[int, int]],
                                        ends: list[tuple[int, int]]) -> None:
    """Distinguish actual dispatch transitions from future intervals in each publication."""
    samples = history.samples(history.dispatch_entity)
    changes = [(when, value) for (_, previous), (when, value) in zip(samples, samples[1:])
               if at(day, 12) <= when < at(day, 23, 30) and value != previous]
    assert [(when.hour, when.minute) for when, value in changes if value == "on"] == starts
    assert [(when.hour, when.minute) for when, value in changes if value == "off"] == ends


def test_meter_residual_cannot_represent_house_demand(history: History) -> None:
    """The signed meter balance would assign negative consumption to the house."""
    row = history.rows[at(12, 17, 30)]
    assert row.metered_load_residual < Decimal("-3")
    assert row.load >= 0


def test_finite_ev_estimate_uses_only_completed_meter_intervals(history: History) -> None:
    """A revision halfway through a settlement period cannot see its final consumption."""
    from dataclasses import replace
    from recorder_replay import finite_energy

    current = at(13, 12, 30)
    altered = replace(history, rows={**history.rows,
                                     current: replace(history.rows[current], ev=Decimal(3))})
    assert finite_energy(history, current) == finite_energy(altered, current + STEP / 2)
    assert finite_energy(history, current + STEP) != finite_energy(altered, current + STEP)


def test_solar_forecast_uses_revision_known_at_decision(history: History) -> None:
    """Both halves of the hour inherit the most recently published hourly total."""
    target = at(13, 10, 30)
    assert history.forecast_pv(at(13, 10), target) == Decimal("1.977") / 2
    assert history.forecast_pv(at(13, 10, 23), target) == Decimal("1.953") / 2


def test_replay_confirms_only_until_recorded_expiry(history: History) -> None:
    from dataclasses import replace
    from recorder_replay import planning_inputs

    now, expiry = at(13, 12, 4), at(13, 12, 9)
    scenario = replace(history, permissions=[(now, expiry)])
    params, _ = planning_inputs(scenario, now, "infinite_ev")
    window = params.grid_charging_windows[0]
    assert window.confirmed
    assert (window.interval.start, window.interval.end) == (now, expiry)
