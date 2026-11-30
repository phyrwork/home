"""Schedule-level adapter for the commissioned Solis time-of-use controls."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from ..inverter import InverterObservation
from ..schedule import INSTALLATION_HORIZON
from ...model import LogicalIntent, SlotDirection, SlotIntent, SlotOwner
from ...planners.numeric import exact_decimal
from ...planners.types import Energy, EnergyTargetRange, Observation, Power, Schedule, ScheduleInterval
from .controls import (
    MAXIMUM_TELEMETRY_AGE, SlotKey, SolisAdapter, SolisState, _NativeIntent, _direction_matches, _encode_schedule,
    WriteOutcome, _local_minute, read_state, split_intent,
)

from .targets import common_settings, common_soc_range

_LOGGER = logging.getLogger(__name__)
_MINUTE = timedelta(minutes=1)
_DISCHARGE_RESTART_MARGIN_SOC = Decimal(2)


class SolisInverter:
    """Own one desired schedule and serialise its installation through the Solis writer."""

    def __init__(self, writer: SolisAdapter, capacity: Energy, reserve_soc: Decimal, *,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC),
                 horizon: timedelta = INSTALLATION_HORIZON,
                 report: Callable[[datetime | None, str | None, datetime | None], None] | None = None) -> None:
        """Bind the commissioned equipment, installation horizon and clock."""
        if capacity <= 0 or not 0 <= reserve_soc <= 100 or horizon <= timedelta():
            raise ValueError("invalid Solis equipment or installation horizon")
        self.writer = writer
        self.capacity = capacity
        self.reserve_soc = reserve_soc
        self.now = now
        self.horizon = horizon
        self.report = report
        self._last_report: tuple[bool, str | None, datetime | None] | None = None
        self._schedule: Schedule = ()
        self._completed: set[ScheduleInterval] = set()
        self._wake = asyncio.Event()
        self._worker: asyncio.Task[None] | None = None
        self._closing = False
        self._last_stop: SlotKey | None = None
        self._uncertain_enables: set[SlotKey] = set()

    def _state(self) -> SolisState:
        return read_state(self.writer.hass, self.writer.config, now=self.now().astimezone(UTC))

    def _limits(self, state: SolisState, owner: SlotOwner) -> tuple[Decimal | None, EnergyTargetRange | None]:
        directions = [state.direction(k) for k in self.writer.config.allocation(owner)]
        currents = [d.current for d in directions if d.current is not None]
        limit = state.charge_limit if owner is SlotOwner.CHEAP_CHARGING else state.discharge_limit
        current = None
        if limit is not None and len(currents) == len(directions):
            try:
                _, current, _ = common_settings(Decimal(0), limit.current_value, currents)
            except ValueError:
                current = None
            if current == 0:
                current = None
        targets = [d.target_soc for d in directions if d.target_soc is not None]
        if len(targets) != len(directions):
            return current, None
        try:
            first, last, step = common_soc_range(self.reserve_soc, targets)
        except ValueError:
            return current, None
        return current, EnergyTargetRange(*(Energy(exact_decimal(Fraction(self.capacity) * Fraction(v) / 100)) for v in (first, last, step)))

    def observe(self) -> InverterObservation:
        """Read timestamped stored energy and the shared native slot ranges."""
        state = self._state()
        charge, ceilings = self._limits(state, SlotOwner.CHEAP_CHARGING)
        discharge, floors = self._limits(state, SlotOwner.RESERVE_EXPORT)
        energy = (Observation(Energy(exact_decimal(Fraction(self.capacity) * Fraction(state.sampled_soc) / 100)), state.sample_time)
                  if state.sample_time is not None and state.sample_time <= state.observed_at
                  and state.sampled_soc is not None else None)
        voltage = state.sampled_voltage if self._fresh(state) else None
        return InverterObservation(energy, Power(exact_decimal(Fraction(charge) * Fraction(voltage) / 1000)) if charge and voltage else None,
                                   Power(exact_decimal(Fraction(discharge) * Fraction(voltage) / 1000)) if discharge and voltage else None,
                                   ceilings, floors)

    @staticmethod
    def _fresh(state: SolisState) -> bool:
        return state.sample_time is not None and timedelta() <= state.observed_at - state.sample_time <= MAXIMUM_TELEMETRY_AGE

    async def install(self, schedule: Schedule) -> None:
        """Accept the current interval and at most one successor for reconciliation."""
        if self._closing:
            raise RuntimeError("Solis inverter is closing")
        if not isinstance(schedule, tuple) or any(not isinstance(leg, ScheduleInterval) for leg in schedule):
            raise TypeError("schedule must be an immutable tuple of control intervals")
        now = self.now()
        if now.utcoffset() is None:
            raise ValueError("installation clock must be timezone-aware")
        now = now.astimezone(UTC)
        if len(schedule) > 2 or any(a.interval.end > b.interval.start for a, b in zip(schedule, schedule[1:])):
            raise ValueError("expected an ordered prefix of at most two intervals")
        for leg in schedule:
            if leg.interval.end > now + self.horizon:
                raise ValueError("schedule exceeds installation horizon")
            if leg.target_energy is not None and leg.target_energy > self.capacity:
                raise ValueError("target outside battery capacity")
        if schedule != self._schedule:
            self._last_report = None
            self._completed.intersection_update(schedule)
            self._schedule = schedule
            self._wake.set()
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    async def close(self, *, timeout: float = 80.0) -> None:
        """Retire the schedule and confirm all slots off before releasing the writer.

        Args:
            timeout: Maximum seconds to wait for verified shutdown.

        Raises:
            TimeoutError: Release remains unconfirmed. The worker continues
                retrying and the owner can await close again.
        """
        if self._closing and self._worker is None:
            return
        self._closing = True
        if self._worker is None:
            self._worker = asyncio.create_task(self._run())
        self._schedule = ()
        self._completed.clear()
        self._wake.set()
        await asyncio.wait_for(asyncio.shield(self._worker), timeout)
        self._worker = None

    def _segment(self, leg: ScheduleInterval, state: SolisState) -> SlotIntent | None:
        power, target = leg.forced_battery_power, leg.target_energy
        if power is None or target is None or leg.interval.end <= state.observed_at:
            return None
        if state.persistent is None:
            raise ValueError("inverter clock unavailable")
        native_now = state.persistent.inverter_time.astimezone(UTC)
        offset = native_now - state.observed_at
        owner = SlotOwner.CHEAP_CHARGING if power > 0 else SlotOwner.RESERVE_EXPORT
        zone = self.writer.timezone
        native_start = leg.interval.start + offset
        minute = native_start.replace(second=0, microsecond=0)
        if minute < native_start:
            minute += _MINUTE
        if leg.interval.start <= state.observed_at:
            current_minute = native_now.replace(second=0, microsecond=0)
            slots = (state.direction(key) for key in self.writer.config.allocation(owner))
            prearmed = minute > current_minute and any(
                slot.enabled and slot.schedule and slot.schedule.start_minute == _local_minute(minute, zone)
                for slot in slots
            )
            if not prearmed:
                minute = current_minute
        end = (leg.interval.end + offset).replace(second=0, microsecond=0)
        if end <= max(minute, native_now):
            return None
        local_start, local_end = minute.astimezone(zone), end.astimezone(zone)
        if (local_start.utcoffset() != local_end.utcoffset()
                or any(t.replace(fold=0).utcoffset() != t.replace(fold=1).utcoffset()
                       for t in (local_start, local_end))):
            raise ValueError("Solis wall clock cannot encode a clock change")
        direction = SlotDirection.CHARGE if power > 0 else SlotDirection.DISCHARGE
        current, grid = self._limits(state, owner)
        if current is None or grid is None:
            raise ValueError("Solis slot limits unavailable")
        energy = grid.at_most(target) if power > 0 else grid.at_least(target)
        if energy is None:
            raise ValueError("no installable directional target")
        soc = exact_decimal(Fraction(energy) * 100 / Fraction(self.capacity))
        return SlotIntent(owner, direction, minute, end, current, soc, end)

    def _segments(self, schedule: Schedule, state: SolisState) -> tuple[list[tuple[ScheduleInterval, SlotIntent]], str | None]:
        segments = []
        issue = None
        for leg in schedule:
            try:
                segment = self._segment(leg, state)
            except ValueError as error:
                issue = f"Cannot configure Solis interval {leg.interval}: {error}"
                _LOGGER.warning("%s", issue)
                continue
            if segment is not None:
                segments.append((leg, segment))
        return segments, issue

    def configuration(self, schedule: Schedule, state: SolisState) -> tuple[_NativeIntent, ...]:
        """Prepare the earliest representable segments, retaining matching enabled slots."""
        segments, _ = self._segments(schedule, state)
        return self._allocate([segment for _, segment in segments], state)

    def _allocate(self, segments: list[SlotIntent], state: SolisState) -> tuple[_NativeIntent, ...]:
        config, zone = self.writer.config, self.writer.timezone
        menus = []
        remaining = {owner: len(config.allocation(owner)) for owner in (SlotOwner.CHEAP_CHARGING, SlotOwner.RESERVE_EXPORT)}
        if state.persistent is None:
            return ()
        minute = _local_minute(state.persistent.inverter_time, zone)
        for segment in segments:
            # Near its floor a timed discharge slot can prevent normal self-use.
            # Recheck even for prearmed slots and freshly replaced intervals.
            if (segment.direction is SlotDirection.DISCHARGE and self._fresh(state)
                    and state.sampled_soc is not None
                    and state.sampled_soc <= segment.target_soc + _DISCHARGE_RESTART_MARGIN_SOC):
                continue
            split = split_intent(LogicalIntent((segment,)), timezone=zone, midnight_end=config.midnight_end)
            for part in split.segments:
                if (config.midnight_end == "23:59" and part.start.astimezone(zone).strftime("%H:%M") == "23:59"
                        and part.end.astimezone(zone).date() != part.start.astimezone(zone).date()):
                    continue
                if not remaining[part.owner]:
                    continue
                remaining[part.owner] -= 1
                text, native = _encode_schedule(part, timezone=zone, midnight_end=config.midnight_end)
                menus.append([_NativeIntent(key, part, text, native) for key in config.allocation(part.owner)])
        assigned = {}
        used = set()
        for index, choices in enumerate(menus):
            for item in choices:
                if item.key not in used and _direction_matches(state.direction(item.key), item, now_minute=minute):
                    assigned[index] = item
                    used.add(item.key)
                    break
        for index, choices in enumerate(menus):
            if index in assigned:
                continue
            available = [item for item in choices if item.key not in used]
            if available:
                item = min(available, key=lambda item: state.direction(item.key).enabled is True)
                assigned[index] = item
                used.add(item.key)
        return tuple(assigned[index] for index in sorted(assigned))

    def _report(self, verified_at: datetime | None, issue: str | None, source_at: datetime | None) -> None:
        """Publish a changed reconciliation outcome or a new HA control observation."""
        evidence = (verified_at is not None, issue, source_at)
        if self.report and evidence != self._last_report:
            self._last_report = evidence
            self.report(verified_at, issue, source_at)

    async def _reconcile(self) -> bool:
        """Perform one verified write and return whether to read back immediately."""
        writer = self.writer
        deadline = asyncio.get_running_loop().time() + 80
        state = self._state()
        issues = writer.control_issues(state)
        controls_reported_at = None if issues else state.controls_reported_at
        problem = next((issue.message for issue in issues), None)
        commissioned = writer.prerequisites_match(state, self.reserve_soc)
        if not commissioned:
            problem = problem or "commissioned Solis settings unavailable or changed"
        if not self._fresh(state) or state.sampled_soc is None or state.sampled_voltage is None:
            problem = problem or "fresh Solis telemetry unavailable"
        segments, conversion_issue = self._segments(tuple(leg for leg in self._schedule if leg not in self._completed), state)
        if self._fresh(state) and state.sampled_soc is not None:
            for leg, segment in segments:
                if leg.interval.start <= state.sample_time <= state.observed_at < leg.interval.end:
                    reached = (state.sampled_soc >= segment.target_soc if segment.direction is SlotDirection.CHARGE
                               else state.sampled_soc <= segment.target_soc)
                    if reached:
                        self._completed.add(leg)
        native = () if not commissioned else self._allocate(
            [segment for leg, segment in segments if leg not in self._completed], state)
        if problem:
            self._report(None, problem, controls_reported_at)
        wanted = {n.key: n for n in native}
        native_now = state.persistent.inverter_time if state.persistent is not None else state.observed_at
        minute = _local_minute(native_now, writer.timezone)
        pending = {issue.entity_id for issue in issues if issue.code == "write_unconfirmed"}
        conflicts = [
            direction.key for slot in state.slots for direction in (slot.charge, slot.discharge)
            if writer.config.direction(direction.key).enable_entity_id not in pending
            and (direction.key in self._uncertain_enables or (
                direction.enabled and (direction.key not in wanted or
                    not _direction_matches(direction, wanted[direction.key], now_minute=minute))))
        ]
        if conflicts:
            index = conflicts.index(self._last_stop) + 1 if self._last_stop in conflicts else 0
            self._last_stop = conflicts[index % len(conflicts)]
            result = await writer.stop(self._last_stop, deadline=deadline, force=self._last_stop in self._uncertain_enables)
            if result.success:
                self._last_report = None
                self._uncertain_enables.discard(self._last_stop)
            else:
                self._report(None, result.message or str(result.outcome), controls_reported_at)
                if pending:
                    await writer.refresh_pending(deadline=deadline)
            return result.success
        if pending:
            await writer.refresh_pending(deadline=deadline)
            return not writer._pending_entities()
        if self._closing:
            return False
        if problem or any(d.enabled is None for s in state.slots for d in (s.charge, s.discharge)):
            return False
        change = writer.next_native_change(state, native)
        if change is None:
            self._report(None if conversion_issue else state.observed_at, conversion_issue, controls_reported_at)
            return False
        result = await writer.apply(change, deadline=deadline)
        if change.target is True and result.outcome in {
            WriteOutcome.SERVICE_TIMEOUT, WriteOutcome.SERVICE_ERROR, WriteOutcome.READBACK_TIMEOUT,
        }:
            self._uncertain_enables.update(
                item.key for item in native if writer.config.direction(item.key).enable_entity_id == change.entity_id
            )
        if result.success:
            self._last_report = None
        else:
            self._report(None, result.message or str(result.outcome), controls_reported_at)
        return result.success

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            try:
                if await self._reconcile():
                    continue
                if self._closing and not self._uncertain_enables and not self.writer._pending_entities():
                    state = self._state()
                    if all(d.enabled is False for slot in state.slots for d in (slot.charge, slot.discharge)):
                        return
            except Exception as exc:
                self._report(None, str(exc), None)
                _LOGGER.exception("Solis schedule reconciliation failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=5)
            except TimeoutError:
                pass
