"""Offline reachability experiment for discharge pressure before cheap charging."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from decimal import Decimal
from math import ceil
from zoneinfo import ZoneInfo

from custom_components.house_battery_control.planners import (
    Energy,
    Interval,
    PlanningResult,
    Power,
    RelaxationPlanner,
    ScheduleInterval,
    Simulator,
)
from custom_components.house_battery_control.planners._schedule import physical_schedule
from custom_components.house_battery_control.planners.heuristic.reserve import HouseholdReserve
from custom_components.house_battery_control.planners.operating_cost import OperatingCost
from custom_components.house_battery_control.planners.relaxation import relaxed_schedule
from test_headroom_backtests import DATA, Case, cases, replay
from headroom_intervention import PUBLISHED
from recorder_history import FIXTURE, load_history
from recorder_replay import BIN, is_static, run
from continuous_evaluation import physical_trace
from headroom_observations import evaluate as observed_replay

ZONE = ZoneInfo("Europe/London")
HOUR = timedelta(hours=1)
ZERO = Decimal(0)
CAP = 6 * HOUR


@dataclass(frozen=True)
class Reach:
    minutes: Decimal
    cheap: bool
    floor: Decimal
    natural: Decimal = ZERO


def admitted_durations(periods, used, extra, cap=CAP, *, late=False, touched=None, replace_later=False):
    """Reserve daily time for supplied dynamic periods before allocating hypothetical additions."""
    result = [timedelta() for _ in periods]
    balance = {}
    counted = set(touched or ())
    dynamic = [i for i, (_, status) in enumerate(periods) if status == "dynamic"]
    speculative = [i for i, (_, status) in enumerate(periods) if status == "extra"]
    order = (
        sorted(dynamic + speculative)
        if replace_later
        else dynamic + (speculative[::-1] if late else speculative)
    )
    stress_left = extra
    for i in order:
        period, kind = periods[i]
        day = period.start.astimezone(ZONE).date()
        left = balance.setdefault(day, max(timedelta(), cap - used.get(day, timedelta())))
        unit = period.start.replace(minute=(period.start.minute // 30) * 30, second=0, microsecond=0)
        if touched is None:
            duration = min(period.end - period.start, left)
        else:
            duration = period.end - period.start if unit in counted or left >= BIN else timedelta()
        if kind == "extra":
            duration = min(duration, stress_left)
            stress_left -= duration
        result[i] = duration
        if touched is None:
            balance[day] -= duration
        elif duration and unit not in counted:
            balance[day] -= BIN
            counted.add(unit)
    return result


def first_window_slack(battery, stored, floor, peak_minutes, charge_minutes, residual_kw):
    """Calculate signed latest-start minutes under constant load, power and reserve."""
    charge = battery.maximum_charge_power * battery.charge_efficiency * charge_minutes / 60
    target = max(floor, battery.charge_targets.maximum - charge)
    natural = min(battery.maximum_discharge_power, max(ZERO, residual_kw))
    extra_ac = (stored - target) * battery.discharge_efficiency - natural * peak_minutes / 60
    if extra_ac <= ZERO:
        return peak_minutes
    extra_power = battery.maximum_discharge_power - natural
    return peak_minutes - 60 * extra_ac / extra_power if extra_power else Decimal("-Infinity")


def uptake(stored, reaches, battery):
    """Estimate gross cheap AC input under maximum protected discharge between opportunities."""
    total = ZERO
    for row in reaches:
        if row.cheap:
            ac = min(
                row.minutes / 60 * battery.maximum_charge_power,
                max(ZERO, battery.charge_targets.maximum - stored) / battery.charge_efficiency,
            )
            stored += ac * battery.charge_efficiency
            total += ac
        else:
            forced = min(
                max(ZERO, stored - row.floor),
                row.minutes / 60 * battery.maximum_discharge_power / battery.discharge_efficiency,
            )
            stored -= forced
            if row.natural and battery.maximum_discharge_power:
                idle_hours = max(
                    ZERO,
                    row.minutes / 60
                    - forced * battery.discharge_efficiency / battery.maximum_discharge_power,
                )
                stored -= min(
                    max(ZERO, stored - battery.minimum_energy),
                    idle_hours
                    * min(row.natural, battery.maximum_discharge_power)
                    / battery.discharge_efficiency,
                )
    return total


class Pressure:
    """Size the opening discharge by the cheap energy that waiting would strand."""

    def __init__(self, mode, coverage=(), cap=CAP):
        self.mode = mode
        self.coverage = coverage
        self.cap = cap
        self.base = RelaxationPlanner()
        self.comparisons = 0
        self.diagnostics = []

    def plan(self, req):
        base = self.base.plan(req)
        if self.mode == "baseline":
            return base
        params = req.simulator_params
        now = params.horizon.start
        first = next(f for f in params.forecast if f.interval.end > now)
        if first.import_tariff.is_off_peak:
            return base
        stop = min(first.interval.end, params.horizon.end)
        if stop >= params.horizon.end:
            return base
        battery = params.battery_parameters
        floor = battery.discharge_targets.at_least(battery.minimum_energy)
        if floor is None:
            return base
        sim = Simulator(params)
        reserve = HouseholdReserve(req)
        discharge = ScheduleInterval(
            Interval(now, params.horizon.end), Power(battery.maximum_discharge_power.copy_negate()), floor
        )
        protected = reserve.protect((discharge,), list(base.simulation))

        def prefix(schedule):
            state = req.initial_simulation_state
            for cmd in schedule:
                if state.at >= stop:
                    break
                cut = replace(cmd, interval=Interval(state.at, min(stop, cmd.interval.end)))
                state = sim.step(state, cut)[-1].end
            return state.battery_energy

        normal, forced = prefix(base.schedule), prefix(protected)
        if normal - forced < Decimal(".000001"):
            return base
        midnight = datetime.combine(now.astimezone(ZONE).date(), time(), ZONE)
        used = sum(
            (min(b, now) - max(a, midnight) for a, b in self.coverage if a < now and b > midnight),
            timedelta(),
        )
        touched = None
        if "bins" in self.mode:
            touched = {
                a.replace(minute=a.minute // 30 * 30, second=0, microsecond=0)
                for a, b in self.coverage
                if midnight <= a < now
            }
            used = len(touched) * BIN
        used_by_day = {now.astimezone(ZONE).date(): used}
        periods, floors, loads = [], [], []
        seen_static = False
        # Simulation rows split at EV and permission transitions; protected commands also split at reserve changes.
        for row in base.simulation:
            if row.end.at <= stop:
                continue
            tariff = next(
                f.import_tariff for f in params.forecast if f.interval.start <= row.start.at < f.interval.end
            )
            static = tariff.is_off_peak and not tariff.is_dynamic
            if seen_static and not static:
                break
            seen_static |= static
            permitted = sim.grid_charging_permission(row.start)[0]
            kind = "static" if static else "dynamic" if permitted and tariff.is_dynamic else "peak"
            if (
                kind == "peak"
                and not tariff.is_off_peak
                and self.mode.startswith(("soon", "guard", "late", "safe"))
            ):
                kind = "extra"
            left = max(stop, row.start.at)
            while left < row.end.at:
                cmd = next(c for c in protected if c.interval.start <= left < c.interval.end)
                tomorrow = datetime.combine(left.astimezone(ZONE).date() + timedelta(days=1), time(), ZONE)
                right = min(
                    row.end.at,
                    cmd.interval.end,
                    tomorrow,
                    left.replace(minute=left.minute // 30 * 30, second=0, microsecond=0) + BIN,
                )
                periods.append((Interval(left, right), kind))
                hours = Decimal((row.end.at - row.start.at) // timedelta(microseconds=1)) / 3_600_000_000
                loads.append(
                    max(ZERO, row.house_consumption + row.ev_consumption - row.pv_generation) / hours
                    if "natural" in self.mode
                    else ZERO
                )
                floors.append(
                    cmd.target_energy if cmd.target_energy is not None else battery.battery_capacity
                )
                left = right
        if not periods:
            return base
        extra = timedelta(minutes=int(self.mode.split("-")[-1])) if "-" in self.mode else timedelta()
        if req.ev_state is not None and params.ev_parameters is not None:
            ev = params.ev_parameters
            hours = (ev.battery_capacity - req.ev_state.battery_energy) / (
                params.ev_charging_power * ev.charge_efficiency
            )
            spare = max(
                timedelta(),
                timedelta(microseconds=int(hours * 3_600_000_000))
                - sum((i.end - i.start for i in sim.expected_ev_charging(req.ev_state)), timedelta()),
            )
            extra = min(extra, spare)
        allowed = admitted_durations(
            periods,
            used_by_day,
            extra,
            self.cap,
            late=self.mode.startswith("late"),
            touched=touched,
            replace_later="replace" in self.mode,
        )
        reaches = []
        seen_cheap = False
        for (period, kind), limit, protected_floor, load in zip(periods, allowed, floors, loads, strict=True):
            duration = period.end - period.start
            cheap = duration if kind == "static" else limit
            if self.mode == "next" and seen_cheap and cheap == timedelta():
                break
            seen_cheap |= cheap > timedelta()
            segments = ((cheap, True), (duration - cheap, False))
            if kind == "extra" and self.mode.startswith("late"):
                segments = tuple(reversed(segments))
            for length, is_cheap in segments:
                if length:
                    minutes = Decimal(length // timedelta(microseconds=1)) / 60_000_000
                    reaches.append(Reach(minutes, is_cheap, protected_floor, load))
        lost = uptake(forced, reaches, battery) - uptake(normal, reaches, battery)
        if lost <= Decimal(".000001"):
            return base
        # Round the requested extra space up to an installable amount, subject to reserve protection below.
        target = battery.discharge_targets.at_most(Energy(normal - lost * battery.charge_efficiency))
        if target is None:
            target = floor
        if self.mode.startswith("safe"):
            # A discretionary extra export can be assessed with all provisional refills removed.
            required = ZERO
            for r in base.simulation:
                tariff = next(
                    f.import_tariff
                    for f in params.forecast
                    if f.interval.start <= r.start.at < f.interval.end
                )
                if tariff.is_off_peak and not tariff.is_dynamic:
                    break
                required += max(ZERO, r.house_consumption - r.pv_generation) / battery.discharge_efficiency
            safe_floor = battery.discharge_targets.at_least(
                battery.minimum_energy + req.margin_energy_at(now) + required
            )
            if safe_floor is None:
                return base
            target = max(target, safe_floor)
        command = replace(discharge, interval=Interval(now, stop), target_energy=target)
        head = reserve.protect((command,), list(base.simulation))
        if "latest" in self.mode:
            desired = prefix(head)
            minute = stop.replace(second=0, microsecond=0)
            while minute > now:
                before = tuple(
                    replace(c, interval=Interval(c.interval.start, min(c.interval.end, minute)))
                    for c in base.schedule
                    if c.interval.start < minute
                )
                after = tuple(
                    replace(c, interval=Interval(max(minute, c.interval.start), min(stop, c.interval.end)))
                    for c in head
                    if minute < c.interval.end and c.interval.start < stop
                )
                if after and prefix((*before, *after)) <= desired + Decimal(".000001"):
                    head = (*before, *after)
                    break
                minute -= timedelta(minutes=1)
        state = req.initial_simulation_state
        for leg in head:
            state = sim.step(state, leg)[-1].end
        if state.battery_energy >= normal - Decimal(".000001"):
            return base
        tail = relaxed_schedule(req, initial=state)[1]
        schedule = (*head, *tail)

        def settle(controls):
            state = req.initial_simulation_state
            rows = []
            for leg in controls:
                part = sim.step(state, leg)
                state = part[-1].end
                rows.extend(part)
            return rows

        rows = settle(schedule)
        controls = reserve.protect(schedule, rows)
        if controls != schedule:
            rows = settle(controls)
        if prefix(controls) >= normal - Decimal(".000001"):
            return base
        if self.mode.startswith("guard"):
            score = OperatingCost(req)
            if score(rows) > score(base.simulation):
                return base
        self.comparisons += 1
        self.diagnostics.append((now.isoformat(), float(lost), float(normal - prefix(controls))))
        return PlanningResult(None, now, physical_schedule(controls, rows, sim), tuple(rows))


def history_coverage(history):
    periods = []
    for i, (at, deadline) in enumerate(history.permissions):
        next_at = history.permissions[i + 1][0] if i + 1 < len(history.permissions) else deadline
        if deadline is None:
            continue
        left = at
        while left < min(next_at, deadline):
            right = min(
                next_at,
                deadline,
                left.replace(minute=30 * (left.minute // 30), second=0, microsecond=0) + BIN,
            )
            if not is_static(left):
                periods.append((left, right))
            left = right
    return periods


def synthetic_cases():
    result = cases()
    # Two extra half hours join the first published run, giving exactly six dynamic hours.
    longer = PUBLISHED[:1] + "11" + PUBLISHED[3:]
    for soc in (26, 53, 92):
        for outcome, realised in (
            ("as-published", PUBLISHED),
            ("extended", longer),
            ("moved", "0" + "1" * 11 + "0" * 2 + "1" + "0" * 9),
            ("withdrawn", "0" * 24),
        ):
            result[f"{soc}-{outcome}"] = Case(
                Decimal(soc), realised, ((0, PUBLISHED), (1, realised)), Decimal(".025")
            )
        for duration in (0, 1, 3, 6):
            # The first announcement arrives after the opening decision.
            realised = "0" + "1" * (2 * duration) + "0" * (23 - 2 * duration)
            result[f"{soc}-unannounced-{duration}h"] = Case(
                Decimal(soc), realised, ((0, "0" * 24), (1, realised)), Decimal(".025")
            )
    return result


def evaluate(job):
    name, mode, *discount = job
    if name.startswith("continuous"):
        h = load_history(FIXTURE.with_name("continuous.json.gz"))
        start = datetime.fromisoformat("2026-11-12T16:00+00:00")
        end = datetime.fromisoformat("2026-11-21T08:00+00:00")
        planner = Pressure(mode, history_coverage(h))
        times = []
        r = run(
            h,
            start,
            end,
            "assumed_ev_soc" if name == "continuous-finite" else "infinite_ev",
            planner=planner,
            use_plan=True,
            external_events_only=True,
            physical=physical_trace(h, start, end),
            decision_times=times,
        )
        return (
            name,
            mode,
            float(r.net * 100),
            float(r.closing_energy),
            r.decisions,
            planner.comparisons,
            sorted(times)[ceil(0.95 * len(times)) - 1],
            max(times),
        )
    if name.startswith("2026"):
        src = json.loads(DATA.with_name("pressure_validations.json").read_text())
        midnight = datetime.fromisoformat(name + "T00:00+00:00")
        coverage = [(midnight + timedelta(seconds=a), midnight + timedelta(seconds=b)) for a, b in src[name]]
        planner = Pressure(mode, coverage)
        return observed_replay((name, mode), model=planner)
    case = synthetic_cases()[name]
    if discount:
        case = replace(case, early_discount=Decimal(discount[0]))
    coverage = [
        (case.span(i * 30, (i + 1) * 30).start, case.span(i * 30, (i + 1) * 30).end)
        for i, flag in enumerate(case.actual[:23])
        if flag == "1"
    ]
    planner = Pressure(mode, coverage) if mode != "baseline" else RelaxationPlanner()
    rows, times = replay(case, None, planner=planner)
    return (
        name,
        mode,
        *rows[-1],
        len(times),
        getattr(planner, "comparisons", 0),
        sorted(times)[ceil(0.95 * len(times)) - 1],
        max(times),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--discount", help="Synthetic early export discount in GBP/kWh.")
    parser.add_argument("--unannounced", action="store_true")
    parser.add_argument("--stress", action="store_true")
    parser.add_argument("--finite", action="store_true")
    parser.add_argument("--continuous", action="store_true")
    parser.add_argument("--modes", nargs="+", default=["next", "chain", "soon-60", "soon-180", "guard-60"])
    args = parser.parse_args()
    names = (
        ["continuous"]
        if args.continuous
        else [
            *json.loads(DATA.with_name("pressure_validations.json").read_text()),
            "stable",
            "surprise",
            "withdrawn",
            "low-reserve",
        ]
    )
    if args.finite:
        names = ["continuous-finite"]
    if args.stress:
        names = [
            n for n in synthetic_cases() if n.split("-")[0] in {"26", "53", "92"} and "unannounced" not in n
        ]
    if args.unannounced:
        names = [n for n in synthetic_cases() if "unannounced" in n]
    with ProcessPoolExecutor(4) as pool:
        for result in pool.map(
            evaluate, [(n, m, *([args.discount] if args.discount else [])) for n in names for m in args.modes]
        ):
            print(json.dumps(result), flush=True)
