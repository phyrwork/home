"""Read the November recorder snapshot as metered half-hours and as-of events."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import cache
import gzip
import json
from math import ceil
from operator import itemgetter
from pathlib import Path
from zoneinfo import ZoneInfo

from custom_components.house_battery_control.planner import forecast_load
from custom_components.house_battery_control.planners import Interval

FIXTURE = Path(__file__).parent / "fixtures/planner_history/recorder/fixed.json.gz"
EV_POWER = "sensor.ev_charger_energy_meter_power"
EV_METER = "sensor.ev_charger_energy_meter_energy"
PV = "sensor.roof_pv_power"
LEGACY_PV = "sensor.solar_generation_meter_power"
GRID = "sensor.garage_inverter_telemetry_garage_inverter_power_grid_total_power"
BATTERY = "sensor.garage_inverter_telemetry_garage_inverter_battery_power"
ENERGY = "sensor.house_battery_energy"
GUARD = "sensor.house_battery_control_action"
PV_THIS_HOUR = "sensor.energy_current_hour"
PV_NEXT_HOUR = "sensor.energy_next_hour"
HALF = timedelta(minutes=30)


def decimal(value: str | float | None) -> Decimal | None:
    """Return a finite numeric measurement, preserving unavailable boundaries."""
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


@dataclass(frozen=True)
class Row:
    """Realised site inputs and the latest house energy at the opening boundary."""

    pv: Decimal
    load: Decimal
    ev: Decimal
    buy: Decimal
    sell: Decimal
    opening: Decimal
    opening_at: datetime
    ev_meter_fallback: bool
    metered_load_residual: Decimal | None
    """AC load reconstructed from PV, grid, battery and EV meters for balance checks."""


Samples = tuple[tuple[datetime, str], ...]


def observation(samples: Samples, at: datetime) -> tuple[datetime, str] | None:
    """Return the most recently published state, including unavailable states."""
    index = bisect_right(samples, at, key=itemgetter(0))
    return samples[index - 1] if index else None


@dataclass
class History:
    """Half-hour inputs and publication-timed dispatch, pricing and permissions."""

    rows: dict[datetime, Row]
    streams: dict[str, Samples]
    dispatch_entity: str
    import_entity: str
    publications: list[tuple[datetime, tuple[Interval, ...]]]
    permissions: list[tuple[datetime, datetime | None]]
    events: list[datetime]
    actual_pv: dict[datetime, Decimal]

    def samples(self, entity: str) -> Samples:
        """Return raw states in publication order, including unavailable states."""
        return self.streams[entity]

    def forecast_pv(self, now: datetime, at: datetime) -> Decimal:
        """Estimate half-hour kWh from published hourly totals or yesterday's measured bin.

        Each summary describes the publication's clock hour or the following hour.
        A previous-hour "next" forecast stays usable until a "current" update arrives.
        """
        hour = at.replace(minute=0, second=0, microsecond=0)
        candidates = []
        for name, offset in ((PV_THIS_HOUR, timedelta()), (PV_NEXT_HOUR, timedelta(hours=1))):
            publication_hour = hour - offset
            end = min(now, publication_hour + timedelta(hours=1) - timedelta(microseconds=1))
            sample = observation(self.samples(name), end)
            if sample is not None and sample[0] >= publication_hour:
                energy = decimal(sample[1])
                if energy is not None and energy >= 0:
                    candidates.append((sample[0], energy))
        if candidates:
            return max(candidates)[1] / 2
        prior = at - timedelta(days=1)
        if prior + HALF <= now:
            return self.actual_pv.get(prior, Decimal(0))
        return Decimal(0)

    def plans(self, at: datetime) -> tuple[Interval, ...]:
        """Return opportunities in the latest dispatch publication as of at."""
        index = bisect_right(self.publications, at, key=itemgetter(0))
        return self.publications[index - 1][1] if index else ()

    def revisions(self, start: datetime, end: datetime) -> tuple[datetime, ...]:
        """Return dispatch, guard, rate and solar forecast changes strictly inside the interval."""
        return tuple(self.events[bisect_right(self.events, start):bisect_left(self.events, end)])

    def buy(self, at: datetime) -> Decimal | None:
        """Return the published current import rate available to a planner."""
        sample = observation(self.samples(self.import_entity), at)
        return decimal(sample[1]) if sample else None

    def dispatching(self, at: datetime) -> bool:
        """Return whether the dispatch sensor most recently reported on."""
        sample = observation(self.samples(self.dispatch_entity), at)
        return sample is not None and sample[1] == "on"

    def permission_end(self, at: datetime) -> datetime | None:
        """Return the recorded guard deadline known at the decision."""
        i = bisect_right(self.permissions, at, key=itemgetter(0))
        deadline = self.permissions[i - 1][1] if i else None
        return deadline if deadline is not None and at < deadline else None

    def authorized(self, at: datetime) -> bool:
        """Check the recorded guard deadline as it was known at the decision."""
        return self.permission_end(at) is not None


def meter_boundary(samples: Samples, at: datetime) -> Decimal | None:
    """Interpolate a cumulative boundary only across a small monotone increment."""
    i = bisect_left(samples, at, key=itemgetter(0))
    if i < len(samples) and samples[i][0] == at:
        return Decimal(samples[i][1])
    if not 0 < i < len(samples):
        return None
    left, right = samples[i - 1], samples[i]
    lo, hi = Decimal(left[1]), Decimal(right[1])
    if right[0] - left[0] > timedelta(hours=2) or not 0 <= hi - lo <= Decimal(".01"):
        return None
    fraction = Decimal((at - left[0]) // timedelta(microseconds=1)) / (
        (right[0] - left[0]) // timedelta(microseconds=1))
    return lo + (hi - lo) * fraction


def load_snapshot(path: Path) -> History:
    """Read a private recorder export, omitting bins without physical coverage."""
    names = {}
    dispatch_attrs = {}
    guard_attrs = {}
    units = {}
    states = defaultdict(list)
    metrics = {}
    means = defaultdict(dict)
    selected = {EV_POWER, EV_METER, ENERGY, GUARD, PV_THIS_HOUR, PV_NEXT_HOUR, "binary_sensor.car_plugged_in"}
    with gzip.open(path, "rt") as stream:
        for line in stream:
            record = json.loads(line)
            kind = record[0]
            if kind == "bounds":
                lower, upper = record[1:]
            elif kind == "entity":
                _, identifier, name = record
                names[identifier] = name
                if name.endswith(("intelligent_dispatching", "intelligent_state_of_charge",
                                  "fused_day_rates", "fused_export_day_rates", "_current_rate")):
                    selected.add(name)
            elif kind == "attributes":
                _, identifier, attrs = record
                if unit := attrs.get("unit_of_measurement"):
                    units[identifier] = unit
                if "planned_dispatches" in attrs:
                    dispatch_attrs[identifier] = tuple(Interval(datetime.fromisoformat(d["start"]),
                                                                datetime.fromisoformat(d["end"]))
                                                       for d in attrs["planned_dispatches"])
                if deadline := attrs.get("charge_authorized_until"):
                    guard_attrs[identifier] = datetime.fromisoformat(deadline)
            elif kind == "state":
                _, state_id, identifier, timestamp, _, _, value, attrs_id = record
                if (name := names[identifier]) in selected:
                    if name in (ENERGY, PV_THIS_HOUR, PV_NEXT_HOUR) and decimal(value) is not None:
                        if units.get(attrs_id) != "kWh":
                            raise ValueError(f"Unexpected energy unit on {name}: {units.get(attrs_id)}")
                    states[name].append((datetime.fromtimestamp(timestamp, UTC), state_id, value, attrs_id))
            elif kind == "metric":
                _, identifier, name, unit, _ = record
                if name in (EV_POWER, PV, LEGACY_PV, GRID, BATTERY):
                    if unit != "W":
                        raise ValueError(f"Unexpected power unit on {name}: {unit}")
                    metrics[identifier] = name
                if name == EV_METER and unit != "kWh":
                    raise ValueError(f"Unexpected energy unit on {name}: {unit}")
            elif kind == "5min" and record[1] in metrics:
                if (value := decimal(record[3])) is not None:
                    means[metrics[record[1]]][int(record[2])] = value
    if kind != "complete":
        raise ValueError("Incomplete recorder export")
    for samples in states.values():
        samples.sort()
    streams = {name: tuple((t, v) for t, _, v, _ in samples) for name, samples in states.items()}
    dispatch = next(n for n in streams if n.endswith("intelligent_dispatching"))
    buy = next(n for n in streams if n.endswith("fused_day_rates"))
    sell = next(n for n in streams if n.endswith("fused_export_day_rates"))
    publications = []
    permissions = []
    events = set()
    for t, _, value, identifier in states[dispatch]:
        plans = dispatch_attrs.get(identifier, ())
        if not publications or publications[-1][1] != plans:
            publications.append((t, plans))
            events.add(t)
    for t, _, value, identifier in states[GUARD]:
        deadline = guard_attrs.get(identifier) if value not in ("unknown", "unavailable") else None
        if not permissions or permissions[-1][1] != deadline:
            permissions.append((t, deadline))
            events.add(t)
            if deadline:
                events.add(deadline)
    for name in (PV_THIS_HOUR, PV_NEXT_HOUR):
        events.update(t for t, _ in streams[name])
    for name in (buy, dispatch):
        previous = None
        for t, value in streams[name]:
            if value != previous:
                events.add(t)
                previous = value
    rows = {}
    start = ceil(lower / 1800) * 1800
    profile = {r.interval.start: r.energy_kwh / 2 for r in forecast_load(
        now=datetime.fromtimestamp(start, UTC), horizon_end=datetime.fromtimestamp(upper, UTC),
        timezone=ZoneInfo("Europe/London"))}
    actual_pv = {}
    for ts in range(start, int(upper) - 1799, 1800):
        bins = range(ts, ts + 1800, 300)
        for meter in (PV, LEGACY_PV):
            if all(b in means[meter] for b in bins):
                actual_pv[datetime.fromtimestamp(ts, UTC)] = sum(means[meter][b] for b in bins) / 12000
                break
    numeric_meter = tuple(s for s in streams[EV_METER] if decimal(s[1]) is not None)
    for ts in range(start, int(upper) - 1799, 1800):
        at = datetime.fromtimestamp(ts, UTC)
        energy = observation(streams[ENERGY], at)
        prices = [observation(streams[n], at + HALF / 2) for n in (buy, sell)]
        if not energy or decimal(energy[1]) is None or any(
            p is None or decimal(p[1]) is None for p in prices):
            continue
        bins = range(ts, ts + 1800, 300)
        if at not in actual_pv:
            continue
        pv = actual_pv[at]
        fallback = any(b not in means[EV_POWER] for b in bins)
        if fallback:
            before = meter_boundary(numeric_meter, at)
            after = meter_boundary(numeric_meter, at + HALF)
            if before is None or after is None or after < before:
                continue
            first = bisect_right(numeric_meter, at, key=itemgetter(0))
            last = bisect_left(numeric_meter, at + HALF, key=itemgetter(0))
            cumulative = [before, *(Decimal(v) for _, v in numeric_meter[first:last]), after]
            if any(later < earlier for earlier, later in zip(cumulative, cumulative[1:])):
                continue
            ev = after - before
        else:
            ev = sum(means[EV_POWER][b] for b in bins) / 12000
        residual = None
        if all(b in means[GRID] and b in means[BATTERY] for b in bins):
            # Recorder grid power is positive on export, battery power positive on charge.
            residual = pv - sum(means[GRID][b] + means[BATTERY][b] for b in bins) / 12000 - ev
        rows[at] = Row(pv, profile[at.replace(minute=0)], ev, Decimal(prices[0][1]),
                       Decimal(prices[1][1]), Decimal(energy[1]), energy[0], fallback, residual)
    return History(rows, streams, dispatch, buy, publications, permissions, sorted(events), actual_pv)

@cache
def load_history(path: Path = FIXTURE) -> History:
    """Load the checked-in, account-independent fixed benchmark inputs."""
    with gzip.open(path, "rt") as stream:
        data = json.load(stream)
    dt = datetime.fromisoformat
    rows = {dt(t): Row(*(Decimal(v) for v in values[:6]), dt(values[6]), values[7],
                       Decimal(values[8]) if values[8] is not None else None)
            for t, *values in data["rows"]}
    names = {"charger": EV_POWER, "meter": EV_METER, "energy": ENERGY,
             "plug": "binary_sensor.car_plugged_in", "pv_current": PV_THIS_HOUR,
             "pv_next": PV_NEXT_HOUR, "dispatch": "dispatch", "buy": "buy"}
    streams = {names[name]: tuple((dt(t), value) for t, value in samples)
               for name, samples in data["samples"].items()}
    return History(rows, streams, "dispatch", "buy",
                   [(dt(t), tuple(Interval(dt(a), dt(b)) for a, b in slots))
                    for t, slots in data["publications"]],
                   [(dt(t), dt(end) if end else None) for t, end in data["permissions"]],
                   [dt(t) for t in data["events"]],
                   {dt(t): Decimal(v) for t, v in data["prior_pv"]})
