"""Rolling comparisons on recorded dispatches, charger demand, PV and prices.

All schemes cold-start from the same measured house energy. The finite EV
model assumes 75% at the first charging opportunity of each noon-to-noon
visit and integrates completed half-hours of metered charger demand. This
is a modelled NissanConnect scenario, not an observation of historical SOC.
PV forecasting uses current and next hour forecast summaries when available,
then persistence from the previous day. Physical settlement
always uses the recorded PV and EV demand, independent of either assumption.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from time import perf_counter
from typing import TYPE_CHECKING, Callable, Iterator, Literal

from custom_components.house_battery_control.planners import (
    RelaxationPlanner, Energy, EVChargeLimit, EVState, ForecastInterval, GridChargingWindow, Interval, Observation,
    PlanningRequest, Price, Schedule, ScheduleInterval, SimulationState, Simulator, SimulatorParams, State,
)
from custom_components.house_battery_control.planners.search import StateSpacePlanner
from planner_backtest import historical_margin, CHARGER, CHEAP, DYNAMIC, EV, HOUSE, OVERNIGHT, PEAK, PEAK_PRICE, PLANNER, POLICY

if TYPE_CHECKING:
    from recorder_history import History

Scheme = Literal["legacy", "assumed_ev_soc", "infinite_ev"]
BIN = timedelta(minutes=30)
LOOKAHEAD = timedelta(hours=12)
DAY = timedelta(days=1)
EXPORT = Price(Decimal(".12"))
INTERNAL_WAKEUP = timedelta(minutes=1)


@dataclass
class Certificates:
    """Optimality certificates for the search decisions made in a scored window."""

    exact: int = 0
    """Decisions whose upper and lower cost bounds agree."""
    missing_bound: int = 0
    """Decisions with no proved lower bound."""
    worst_gap_gbp: Decimal | None = None
    """Largest available upper bound on suboptimality in GBP."""

    def record(self, gap: Fraction | None) -> None:
        """Include one search decision's proved gap."""
        if gap is None:
            self.missing_bound += 1
            return
        if gap == 0:
            self.exact += 1
        value = Decimal(gap.numerator) / Decimal(gap.denominator)
        if self.worst_gap_gbp is None or value > self.worst_gap_gbp:
            self.worst_gap_gbp = value


@dataclass(frozen=True)
class ReplayResult:
    """Operating costs in GBP and energy totals in kWh."""

    net: Decimal
    imports: Decimal
    revenue: Decimal
    wear: Decimal
    opening_energy: Decimal
    closing_energy: Decimal
    minimum_energy: Decimal
    ev_consumption: Decimal
    pre_static_export: Decimal
    pre_static_charge: Decimal
    static_discharge: Decimal
    energy_at_static_start: tuple[tuple[datetime, Decimal], ...]
    first_command_power: Decimal | None
    decisions: int
    certificates: Certificates | None
    controls: tuple[tuple[datetime, datetime, Decimal | None, Decimal | None], ...]


def bin_start(at: datetime) -> datetime:
    """Return the settlement half-hour containing an instant."""
    return at.replace(minute=30 * (at.minute // 30), second=0, microsecond=0)


def is_static(at: datetime) -> bool:
    """Return static off-peak membership in the UTC November capture."""
    return (at.hour, at.minute) < (5, 30) or (at.hour, at.minute) >= (23, 30)


def finite_energy(history: History, now: datetime) -> Energy:
    """Apply the assumed arrival SOC and credit only previously completed bins."""
    arrival = now.replace(hour=12, minute=0, second=0, microsecond=0)
    if arrival > now:
        arrival -= DAY
    charged = Decimal(0)
    while arrival < bin_start(now):
        row = history.rows.get(arrival)
        if row is not None and row.ev > Decimal(".025"):
            charged += row.ev
        arrival += BIN
    return Energy(min(EV.battery_capacity, EV.battery_capacity * Decimal(".75") + charged * EV.charge_efficiency))


def opportunities(history: History, now: datetime, until: datetime) -> tuple[Interval, ...]:
    """Clip and union only the dispatch intervals known at this decision time."""
    intervals: list[Interval] = []
    for entry in sorted(history.plans(now), key=lambda item: item.start):
        left, right = max(now, entry.start), min(until, entry.end)
        if right <= left:
            continue
        if intervals and left <= intervals[-1].end:
            intervals[-1] = Interval(intervals[-1].start, max(right, intervals[-1].end))
        else:
            intervals.append(Interval(left, right))
    return tuple(intervals)


def planning_inputs(history: History, now: datetime, scheme: Scheme):
    """Build a 12-hour as-of forecast from published plans and causal PV persistence."""
    at, until = bin_start(now), now + LOOKAHEAD
    periods = opportunities(history, now, until)
    rows = []
    while at < until:
        current = history.rows[at]
        rows.append(ForecastInterval(Interval(at, at + BIN), Energy(history.forecast_pv(now, at)),
                                     Energy(current.load), PEAK_PRICE, EXPORT, PEAK))
        at += BIN
    limit = EVChargeLimit.BATTERY_CAPACITY if scheme == "assumed_ev_soc" else EVChargeLimit.UNLIMITED
    params = SimulatorParams(Interval(now, until), HOUSE, tuple(rows), (), EV if periods else None,
                             CHARGER, periods, ev_charge_limit=limit)
    ev = EVState(finite_energy(history, now)) if periods and limit is EVChargeLimit.BATTERY_CAPACITY else None
    expected = Simulator(params).expected_ev_charging(ev)
    windows = []
    priced = []
    deadline = history.permission_end(now)
    for index, row in enumerate(rows):
        interval = row.interval
        static = is_static(interval.start)
        drawing = any(p.start < interval.end and interval.start < p.end for p in expected)
        if static:
            windows.append(GridChargingWindow(interval, True))
        else:
            left = max(now, interval.start)
            if deadline is not None and left < deadline:
                stop = min(interval.end, deadline)
                windows.append(GridChargingWindow(Interval(left, stop), True))
                left = stop
            if index and left < interval.end and any(p.start < interval.end and left < p.end for p in periods):
                windows.append(GridChargingWindow(Interval(left, interval.end), False))
        if index == 0:
            buy = history.buy(now)
            if buy is None:
                buy = CHEAP if static else PEAK_PRICE
            tariff = OVERNIGHT if static else DYNAMIC if buy == CHEAP else PEAK
        else:
            tariff = OVERNIGHT if static else DYNAMIC if drawing else PEAK
            buy = CHEAP if tariff.is_off_peak else PEAK_PRICE
        priced.append(replace(row, import_price=Price(buy), import_tariff=tariff))
    return replace(params, forecast=tuple(priced), grid_charging_windows=tuple(windows)), ev


def applied_controls(schedule: Schedule, now: datetime, external: datetime, *, external_events_only: bool = False) -> Iterator[ScheduleInterval]:
    """Execute scheduled changes exactly while coalescing sub-minute internal wakeups.

    Meter bins and publication events always trigger an immediate replan.
    A planner can schedule actions with finer resolution than its internal
    replanning clock. Keeping such actions avoids rounding away a short
    command or stretching it until the next observation.
    """
    wakeup = external if external_events_only else min(external, max(now + INTERNAL_WAKEUP, schedule[0].interval.end))
    for control in schedule:
        start, end = control.interval.start, min(control.interval.end, wakeup)
        if start >= end:
            break
        yield replace(control, interval=Interval(start, end))
        if end == wakeup:
            break


def run(history: History, start: datetime, end: datetime, scheme: Scheme, *,
        planner: Literal["legacy"] | StateSpacePlanner | RelaxationPlanner | None = None,
        external_events_only: bool = False,
        physical: dict[datetime, tuple[ForecastInterval, ...]] | None = None,
        checkpoint: Callable[[datetime, Decimal, Decimal, Decimal, Decimal], None] | None = None,
        decision_times: list[float] | None = None, use_plan: bool = False) -> ReplayResult:
    """Apply scheduled controls and price actual transfers over a contiguous window.

    Args:
        history: Published forecast inputs, observed permissions and settlement prices.
        start: Inclusive opening half-hour.
        end: Exclusive closing half-hour.
        scheme: EV demand assumption supplied to the planning request.
        planner: Policy to run, defaulting to the scheme’s original benchmark planner.
        external_events_only: Replan on the common publication and meter clock.
        physical: Chronological PV and site consumption by settlement half-hour.
        checkpoint: Receives time, cumulative import expense, export revenue, wear and battery energy.
        decision_times: Optional destination for planner call durations in seconds.
        use_plan: Use the public plan method with its configured acceptance criterion.

    Returns:
        Settled totals, applied controls and optional search diagnostics.
    """
    if scheme not in ("legacy", "assumed_ev_soc", "infinite_ev"):
        raise ValueError(f"unknown scheme {scheme}")
    if start != bin_start(start) or end != bin_start(end) or end <= start:
        raise ValueError("scored windows must have increasing half-hour boundaries")
    check = start
    while check < end + LOOKAHEAD:
        if check not in history.rows:
            raise ValueError(f"missing scored or lookahead bin at {check.isoformat()}")
        check += BIN

    if planner is None:
        planner = "legacy" if scheme == "legacy" else StateSpacePlanner()
    search = None if planner == "legacy" else planner
    certificates = Certificates() if search is not None and not use_plan else None
    opening = history.rows[start].opening
    state = SimulationState(start, Energy(opening), None, None)
    revisions = sorted(history.revisions(start, end))
    previous = first_power = None
    imports = revenue = wear = ev_load = pre_export = pre_charge = Decimal(0)
    minimum, decisions = opening, 0
    controls = []
    static_starts = []
    static_discharge = Decimal(0)
    while state.at < end:
        now = state.at
        at = bin_start(now)
        row = history.rows[at]
        if now == at and (now.hour, now.minute) == (23, 30):
            static_starts.append((now, state.battery_energy))
        params, ev = planning_inputs(history, now, scheme)
        observation_at = history.rows[start].opening_at if decisions == 0 else now
        request = PlanningRequest(params, State(Observation(state.battery_energy, observation_at)), ev, POLICY, previous, historical_margin(params.horizon))
        clock = perf_counter()
        if search is None:
            previous = PLANNER.plan(request)
        elif use_plan:
            previous = search.plan(request)
        else:
            report = search.search(request)
            assert certificates is not None
            certificates.record(report.gap)
            previous = report.result
        if decision_times is not None:
            decision_times.append(perf_counter() - clock)
        if decisions == 0:
            first_power = previous.schedule[0].forced_battery_power
        decisions += 1
        index = bisect_right(revisions, now)
        external = min(at + BIN, revisions[index] if index < len(revisions) else end)
        interval = Interval(at, at + BIN)
        if physical is None:
            site = (ForecastInterval(interval, Energy(row.pv), Energy(row.load + row.ev),
                                     Price(row.buy), Price(row.sell), PEAK),)
        else:
            site = physical[at]
        windows = (GridChargingWindow(interval, True),) if is_static(at) or history.authorized(now) else ()
        simulator = Simulator(SimulatorParams(interval, HOUSE, site, windows, None, CHARGER, ()))
        for command in applied_controls(previous.schedule, now, external, external_events_only=external_events_only):
            controls.append((command.interval.start, command.interval.end, command.forced_battery_power, command.target_energy))
            for step in simulator.transitions(state, command):
                state = step.end
                minimum = min(minimum, state.battery_energy)
                imports += step.grid_import * row.buy
                revenue += step.grid_export * row.sell
                wear += step.battery_discharge / HOUSE.discharge_efficiency * POLICY.cycle_cost
                if is_static(at):
                    static_discharge += step.battery_discharge
                elif at.hour >= 16:
                    pre_export += step.grid_export
                    pre_charge += step.battery_charge
        if state.at <= now:
            raise RuntimeError(f"planner failed to advance at {now}")
        if state.at == interval.end:
            ev_load += (sum(r.house_consumption for r in physical[at]) - row.load
                        if physical is not None else row.ev)
            if checkpoint is not None:
                checkpoint(state.at, imports, revenue, wear, state.battery_energy)
    return ReplayResult(imports - revenue + wear, imports, revenue, wear, opening, state.battery_energy,
                        minimum, ev_load, pre_export, pre_charge, static_discharge, tuple(static_starts),
                        first_power, decisions, certificates, tuple(controls))
