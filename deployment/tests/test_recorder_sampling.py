"""Check random-window selection independently of planner cost."""

from datetime import timedelta
from types import SimpleNamespace

from recorder_comparison import BANDS, STEP, TAIL, november, random_windows


def test_seeded_windows_are_balanced_and_have_uninterrupted_tail() -> None:
    start = november(12)
    rows = {start + i * STEP: SimpleNamespace(opening=10) for i in range(440)}
    del rows[start + 180 * STEP]
    sampled = random_windows(rows, 71, 12)
    assert sampled == random_windows(rows, 71, 12)
    assert sampled != random_windows(rows, 72, 12)
    for lo, hi in BANDS:
        assert sum(lo <= (w.end - w.start) // STEP <= hi for w in sampled) == 4
    for w in sampled:
        assert w.start.minute in (0, 30)
        assert all(w.start + i * STEP in rows for i in range((w.end + TAIL - w.start) // STEP))
        assert w.end - w.start <= timedelta(days=3)


def test_evening_panel_counts_separated_pre_static_periods() -> None:
    from decimal import Decimal
    from recorder_comparison import evening_windows

    start = november(12, 12)
    rows = {start + i * STEP: SimpleNamespace(
        buy=Decimal(".066") if i in (0, 1, 3, 23, 48) else Decimal(".36294"), opening=10)
        for i in range(120)}
    assert [(w.start, w.label) for w in evening_windows(rows, 0)] == [
        (start + timedelta(days=1), "evening_1_cheap_periods"), (start, "evening_2_cheap_periods")]


def test_first_difference_uses_installed_controls() -> None:
    from recorder_comparison import first_difference

    a = november(12)
    b, c, d = a + STEP, a + 2 * STEP, a + 3 * STEP
    left = [(a, c, 5, 30), (c, d, None, None)]
    same = [(a, b, 5, 30), (b, c, 5, 30), (c, d, None, None)]
    assert first_difference(left, same) is None
    same[1] = (b, c, 5, 20)
    assert first_difference(left, same)["at"] == b
