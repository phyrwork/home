"""Small, offline design experiment. Run with Python 3.11+ from any directory."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction as F
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deployment/files/custom_components/house_battery_control"))
from planners import (BatteryParameters, Efficiency, Energy, EnergyTargetRange, EVParameters,
                      ForecastInterval, GridChargingWindow, Interval, Power, Price,
                      ScheduleInterval, SimulationState, Simulator, SimulatorParams, TariffClassification)

# All oracle cases below have unit efficiencies, zero wear, exact decimal tick
# durations in hours and a single active energy reservoir. Values are in kWh/GBP.
Point = tuple[F, F]
Cell = tuple[F, F, F, F, bool]  # hours, net site kW, import/export price, permission
START = datetime(2026, 1, 2, 5, tzinfo=timezone.utc)
ONE = F(1)


def decimal(x: F) -> Decimal:
    return Decimal(x.numerator) / Decimal(x.denominator)


def hull(points: list[Point]) -> list[Point]:
    """Lower convex envelope, keeping the cheapest point at each abscissa."""
    chain: list[Point] = []
    for x, y in sorted(set(points)):
        if chain and x == chain[-1][0]:
            continue
        while len(chain) >= 2:
            a, b = chain[-2:]
            if (b[1] - a[1]) * (x - b[0]) < (y - b[1]) * (b[0] - a[0]):
                break
            chain.pop()
        chain.append((x, y))
    return chain


def lower_bound(cells: list[Cell], start: F, capacity: F, limit: F) -> F:
    """Propagate relaxed time-shared (energy, cost) envelopes using rationals."""
    value = [(start, F(0))]
    for hours, net, buy, sell, allowed in cells:
        upper = limit if allowed else F(0)
        rates = {-limit, F(0), upper, max(-limit, min(upper, -net))}
        edges = [(p * hours, hours * (net + p) * (buy if net + p >= 0 else sell)) for p in rates]
        curve = hull([(x + dx, y + dy) for x, y in value for dx, dy in edges])
        clipped = [(x, y) for x, y in curve if 0 <= x <= capacity]
        for (x, y), (xx, yy) in zip(curve, curve[1:]):
            for boundary in (F(0), capacity):
                if x < boundary < xx:
                    clipped.append((boundary, y + (yy - y) * (boundary - x) / (xx - x)))
        value = hull(clipped)
    return min(y for _, y in value)


def params(cells: list[Cell], capacity: F, limit: F) -> SimulatorParams:
    floor, cap = Energy(Decimal(0)), Energy(decimal(capacity))
    targets = EnergyTargetRange(floor, cap, cap)
    power = Power(decimal(limit))
    battery = BatteryParameters(cap, floor, power, power, Efficiency(Decimal(1)), Efficiency(Decimal(1)), targets, targets)
    rows, windows = [], []
    at = START
    for hours, net, buy, sell, allowed in cells:
        interval = Interval(at, at + timedelta(microseconds=int(hours * 3_600_000_000)))
        rows.append(ForecastInterval(interval, Energy(decimal(max(-net, 0) * hours)),
                                     Energy(decimal(max(net, 0) * hours)), Price(decimal(buy)),
                                     Price(decimal(sell)), TariffClassification.PEAK))
        if allowed:
            windows.append(GridChargingWindow(interval, True))
        at = interval.end
    return SimulatorParams(Interval(START, at), battery, tuple(rows), tuple(windows), None, Power(Decimal(1)), ())


def exhaustive(cells: list[Cell], start: F, capacity: F, limit: F, tick: F,
               powers: tuple[int, ...]) -> tuple[F, int]:
    """Enumerate every action sequence on the declared test alphabet, without pruning."""
    context = params(cells, capacity, limit)
    simulator = Simulator(context)
    actions = (None, *powers)
    best, leaves = None, 0

    def visit(state: SimulationState, cost: Decimal) -> None:
        nonlocal best, leaves
        if state.at == context.horizon.end:
            leaves += 1
            best = cost if best is None else min(cost, best)
            return
        forecast = next(row for row in context.forecast if row.interval.start <= state.at < row.interval.end)
        end = min(state.at + timedelta(microseconds=int(tick * 3_600_000_000)), forecast.interval.end)
        for kw in actions:
            p = Power(Decimal(kw)) if kw is not None else None
            target = None if not p else (context.battery_parameters.battery_capacity if p > 0 else Energy(Decimal(0)))
            rows = simulator.step(state, ScheduleInterval(Interval(state.at, end), p, target))
            visit(rows[-1].end, cost + sum(row.grid_import * forecast.import_price - row.grid_export * forecast.export_price for row in rows))

    visit(SimulationState(START, Energy(decimal(start)), None, None), Decimal(0))
    assert best is not None
    return F(best), leaves


def check(name: str, cells: list[Cell], start: F, cap: F, limit: F, tick: F,
          powers: tuple[int, ...], expected: F) -> None:
    bound = lower_bound(cells, start, cap, limit)
    replay, count = exhaustive(cells, start, cap, limit, tick, powers)
    assert bound == replay == expected, (name, bound, replay, expected)
    print(f"{name}: relaxed bound = best replay = GBP {decimal(bound)} ({count} schedules)")


def partition_check() -> None:
    """Identical house commands with an extra cut must preserve EV qualification."""
    base = params([(ONE, F(0), F(".07"), F(".12"), False)], F(10), F(4))
    params_ev = replace(base, ev_parameters=EVParameters(Energy(Decimal("3.7")), Efficiency(Decimal(1))),
                        ev_charging_power=Power(Decimal("7.4")), ev_charging_intervals=(base.horizon,),
                        grid_charging_windows=(GridChargingWindow(base.horizon, False),))
    simulator = Simulator(params_ev)
    midnight = START
    half = midnight + timedelta(minutes=30)
    delivered = []
    for extra in ([], [midnight + timedelta(microseconds=6)]):
        state = SimulationState(midnight, Energy(Decimal(0)), Energy(Decimal(0)), None)
        for end in [*extra, half]:
            control = ScheduleInterval(Interval(state.at, end), None)
            state = simulator.step(state, control)[-1].end
        charge = ScheduleInterval(Interval(half, base.horizon.end), Power(Decimal(4)), Energy(Decimal(10)))
        delivered.append(sum(row.battery_charge for row in simulator.step(state, charge)))
    assert delivered == [0, 0], delivered
    print("EV split after 6 microseconds: house AC charge = 0 kWh in both runs")


def strict_gap() -> None:
    """A relaxed direction can be unavailable for every installed control."""
    cells = [(F(1, 2), F(0), F(".07"), F(0), True), (F(1, 2), F(2), F(".4"), F(0), False)]
    base = params(cells, ONE, F(2))
    zero = Energy(Decimal(0))
    restricted = replace(base.battery_parameters, charge_targets=EnergyTargetRange(zero, zero, Energy(Decimal(1))))
    sim = Simulator(replace(base, battery_parameters=restricted))
    state = SimulationState(START, zero, None, None)
    cost = Decimal(0)
    for row in base.forecast:
        attempt = ScheduleInterval(row.interval, Power(Decimal(2)), zero)
        for part in sim.step(state, attempt):
            cost += part.grid_import * row.import_price
            state = part.end
    # Empty initially; the only installable ceiling is zero, and unforced
    # operation never charges. The entire morning load must be imported.
    bound = lower_bound(cells, F(0), ONE, F(2))
    assert bound == F(".07") and cost == Decimal(".40")
    print("Restricted target: relaxed GBP 0.07, attainable optimum GBP 0.40, gap GBP 0.33")


def whole_command_check() -> None:
    """Compare command-edge label search with exhaustive complete schedule replay."""
    from itertools import combinations, product

    cells = [(F(1, 2), F(0), F(".07"), F(".11"), True),
             (F(1, 2), ONE, F(".40"), F(".11"), False),
             (F(1, 2), F(0), F("-.05"), F(".11"), True)]
    base = params(cells, ONE, F(2))
    context = replace(base, battery_parameters=replace(base.battery_parameters,
                      charge_targets=EnergyTargetRange(Energy(Decimal(0)), Energy(Decimal(1)), Energy(Decimal(".5")))))
    sim = Simulator(context)
    times = [START, *(f.interval.end for f in context.forecast)]
    initial = SimulationState(START, Energy(Decimal(0)), None, None)
    modes = [(None, None), (Power(Decimal(2)), Energy(Decimal(".5"))),
             (Power(Decimal(2)), Energy(Decimal(1))), (Power(Decimal(-2)), Energy(Decimal(0)))]

    def step_cost(state: SimulationState, end: datetime, mode: tuple[Power | None, Energy | None]) -> tuple[SimulationState, F]:
        rows = sim.step(state, ScheduleInterval(Interval(state.at, end), *mode))
        cost = F(0)
        for row in rows:
            tariff = next(f for f in context.forecast if f.interval.start <= row.start.at < f.interval.end)
            cost += F(row.grid_import) * F(tariff.import_price) - F(row.grid_export) * F(tariff.export_price)
        return rows[-1].end, cost

    layers: list[dict[SimulationState, F]] = [{initial: F(0)}, {}, {}, {}]
    for i, layer in enumerate(layers[:-1]):
        for state, prefix in layer.items():
            for j in range(i + 1, len(times)):
                for mode in modes:
                    following, edge = step_cost(state, times[j], mode)
                    total = prefix + edge
                    layers[j][following] = min(total, layers[j].get(following, total))
    costs = []
    for size in range(len(times) - 1):
        for interior in combinations(times[1:-1], size):
            ends = (*interior, times[-1])
            for commands in product(modes, repeat=len(ends)):
                state, cost = initial, F(0)
                for end, mode in zip(ends, commands, strict=True):
                    state, edge = step_cost(state, end, mode)
                    cost += edge
                costs.append(cost)
    assert len(costs) == 100 and min(costs) == min(layers[-1].values())
    # A released charge stays released on one long edge. A fresh command
    # at the third boundary can charge again after the intervening demand.
    long, _ = step_cost(initial, times[-1], modes[1])
    mid, _ = step_cost(initial, times[2], modes[1])
    rearmed, _ = step_cost(mid, times[-1], modes[1])
    assert (long.battery_energy, rearmed.battery_energy) == (0, Decimal(".5"))
    print(f"Whole-command DAG vs all {len(costs)} schedules: GBP {decimal(min(costs))}; release latch verified")


if __name__ == "__main__":
    cheap = (F(1, 2), F(0), F(".07"), F(0), True)
    morning = (F(1, 2), F(2), F(".40"), F(0), False)
    check("Ends at 05:30", [cheap], F(0), ONE, F(2), F(1, 2), (2, -2), F(0))
    check("Includes morning demand", [cheap, morning], F(0), ONE, F(2), F(1, 2), (2, -2), F(".07"))
    solar = [(ONE, -ONE, F(".50"), F("-.20"), True)]
    assert lower_bound(solar, F(0), ONE, F(2)) == 0
    best, _ = exhaustive(solar, F(0), ONE, F(2), ONE, (2, -2))
    assert best == F(".20")
    print("Surplus PV: relaxed GBP 0; best whole-hour installable control GBP 0.20")
    check("Repeated interior cycles", [(ONE, F(0), F(".01"), F(".10"), True)],
          F(1, 4), F(1, 4), ONE, F(1, 8), (-1, 1), F("-.05875"))
    strict_gap()
    partition_check()
    whole_command_check()
