"""Control execution at sub-second schedule boundaries in the recorder replay."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from recorder_replay import Interval, ScheduleInterval, applied_controls


def test_subsecond_command_executes_without_chattering_and_external_events_still_interrupt() -> None:
    """A 256 ms first leg cannot cause thousands of replans in one meter bin."""
    now = datetime(2026, 11, 13, 3, 30, tzinfo=UTC)
    split = now + timedelta(microseconds=256476)
    end = now + timedelta(minutes=30)
    initial = ScheduleInterval(Interval(now, split), Decimal(-5), Decimal(5))
    following = ScheduleInterval(Interval(split, end), None)
    for external, wake in ((end, now + timedelta(minutes=1)), (split, split),
                           (now + timedelta(seconds=5), now + timedelta(seconds=5))):
        applied = list(applied_controls((initial, following), now, external))
        assert applied[0] == initial
        assert applied[-1].interval.end == wake
        if wake > split:
            assert applied[1] == ScheduleInterval(Interval(split, wake), None)
