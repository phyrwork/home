"""Check chronological settlement using the sanitised fixture."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from continuous_evaluation import physical_trace
from recorder_history import FIXTURE, load_history


def test_charger_start_is_observed_in_order() -> None:
    history = load_history(FIXTURE.with_name("continuous.json.gz"))
    start = datetime(2026, 11, 12, 17, tzinfo=UTC)
    rows = physical_trace(history, start, start + timedelta(minutes=30))[start]
    first_draw = next(row.interval.start for row in rows
                      if row.house_consumption * 3600 / Decimal(str(
                          (row.interval.end - row.interval.start).total_seconds()))
                      - history.rows[start].load * 2 > Decimal("1.5"))
    assert first_draw.replace(microsecond=0) == start + timedelta(minutes=15, seconds=8)
    assert all(a.interval.end == b.interval.start for a, b in zip(rows, rows[1:]))
    assert abs(sum(r.pv_generation for r in rows) - history.rows[start].pv) < Decimal("1e-20")


def test_sliding_savings_measure_the_increment_on_the_existing_trajectory(tmp_path, capsys) -> None:
    from continuous_scores import compare

    start = datetime(2026, 11, 12, 16, tzinfo=UTC)
    paths = [tmp_path / name for name in ("legacy.csv", "candidate.csv")]
    for path, costs in zip(paths, ((0, 1, 2), (0, 2, 1)), strict=True):
        with path.open("w") as stream:
            stream.write("at,import_gbp,export_gbp,wear_gbp,battery_kwh\n")
            for day, cost in enumerate(costs):
                stream.write(f"{(start + timedelta(days=day)).isoformat()},{cost},0,0,5\n")
    compare(*paths)
    report = capsys.readouterr().out
    assert "24h -100.00p" in report
    assert "48h +100.00p" in report
    assert "24h best ending 2026-11-14 16:00:00+00:00 +200.00p" in report


def test_short_telemetry_gap_preserves_measured_charger_power() -> None:
    history = load_history(FIXTURE.with_name("continuous.json.gz"))
    start = datetime(2026, 11, 15, 21, tzinfo=UTC)
    rows = physical_trace(history, start, start + timedelta(minutes=30))[start]
    missing = start + timedelta(minutes=21, seconds=55, microseconds=500000)
    row, = (r for r in rows if r.interval.start <= missing < r.interval.end)
    hours = Decimal((row.interval.end - row.interval.start) // timedelta(microseconds=1)) / 3_600_000_000
    assert Decimal("7.3") < row.house_consumption / hours - history.rows[start].load * 2 < Decimal("7.5")
