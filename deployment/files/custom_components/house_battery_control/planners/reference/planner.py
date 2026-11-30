"""Exact operating-cost search on an explicitly supplied finite command domain."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from typing import TypeVar

from ..errors import InfeasiblePlanError, PlanningRequestError
from ..simulator import Simulator
from ..operating_cost import OperatingCost
from .._schedule import physical_schedule
from ..types import (
    Energy, Interval, PlanningRequest, PlanningResult, Power, ScheduleInterval,
    SimulationState,
)

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class ControlDomain:
    """Allowed command boundaries, power settings and directional target subsets."""

    times: tuple[datetime, ...]
    """Ordered instants at which commands may be installed."""
    powers: tuple[Power | None, ...]
    """Permitted signed power settings, including unforced when supplied."""
    charge_targets: tuple[Energy, ...]
    """Installable ceilings for positive power."""
    discharge_targets: tuple[Energy, ...]
    """Installable floors for negative power."""

    def __post_init__(self) -> None:
        if any(t.tzinfo is None or t.utcoffset() is None for t in self.times):
            raise ValueError("command times must be timezone-aware")
        times = tuple(t.astimezone(timezone.utc) for t in self.times)
        if len(times) < 2 or any(a >= b for a, b in zip(times, times[1:])):
            raise ValueError("supply strictly increasing command times covering a horizon")
        object.__setattr__(self, "times", times)
        if not self.powers:
            raise ValueError("supply at least one power setting")
        for power in self.powers:
            if power is not None and (not isinstance(power, Decimal) or not power.is_finite()):
                raise ValueError("powers must be finite Decimals or None")
            if power == 0:
                raise ValueError("forced zero is not an installable control")
            if power and not (self.charge_targets if power > 0 else self.discharge_targets):
                raise ValueError("directional powers require installable targets")

    def commands(self, request: PlanningRequest[T]) -> list[tuple[Power | None, Energy | None]]:
        """Return all valid command settings for this request."""
        params = request.simulator_params
        if (self.times[0], self.times[-1]) != (params.horizon.start, params.horizon.end):
            raise PlanningRequestError("command times must span the request horizon")
        battery = params.battery_parameters
        for targets, allowed in ((self.charge_targets, battery.charge_targets),
                                 (self.discharge_targets, battery.discharge_targets)):
            for target in targets:
                if not isinstance(target, Decimal) or not target.is_finite() or allowed.at_most(target) != target:
                    raise PlanningRequestError("target is not installable for this direction")
        reserve = Fraction(battery.minimum_energy) + min(request.margin_at(t) for t in self.times[:-1])
        commands = []
        for power in self.powers:
            if not power:
                commands.append((power, None))
                continue
            if power not in battery.installable_powers:
                raise PlanningRequestError("power is not an installable equipment setting")
            targets = self.charge_targets if power > 0 else self.discharge_targets
            commands.extend((power, target) for target in targets if power > 0 or Fraction(target) >= reserve)
        if not commands:
            raise InfeasiblePlanError("no command in this domain satisfies the forced discharge reserve")
        return list(dict.fromkeys(commands))


@dataclass(frozen=True, slots=True)
class SearchMetrics:
    """Work performed by the exact finite-domain search."""

    reached_states: int
    simulated_edges: int
    dominated_edges: int
    bound_pruned_states: int


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    """Exact finite-domain result with its verification metrics."""

    result: PlanningResult[None]
    cost: Fraction
    metrics: SearchMetrics


@dataclass(frozen=True, slots=True)
class _Label:
    cost: Fraction
    previous: SimulationState | None
    command: ScheduleInterval | None


class ReferencePlanner:
    """Enumerate all whole-command edges and retain least-cost full-state labels."""

    def __init__(self, domain: ControlDomain) -> None:
        self.domain = domain

    def plan(self, request: PlanningRequest[T]) -> PlanningResult[None]:
        return self.search(request).result

    def search(self, request: PlanningRequest[T]) -> SearchOutcome:
        times = self.domain.times
        modes = self.domain.commands(request)
        params = request.simulator_params
        simulator = Simulator(params)
        score = OperatingCost(request)

        # After this instant every possible flow costs at least zero, including wear.
        last_negative = max((row.interval.end for row in params.forecast
                             if row.import_price < 0 or row.export_price > 0), default=times[0])
        initial = request.initial_simulation_state
        layers: list[dict[SimulationState, _Label]] = [{} for _ in times]
        layers[0][initial] = _Label(Fraction(0), None, None)
        incumbent: Fraction | None = None
        simulated = dominated = pruned = 0
        for i, layer in enumerate(layers[:-1]):
            for state, prefix in layer.items():
                if incumbent is not None and times[i] >= last_negative and prefix.cost >= incumbent:
                    pruned += 1
                    continue
                # Visit horizon first to establish a replayable incumbent.
                for j in range(len(times) - 1, i, -1):
                    interval = Interval(times[i], times[j])
                    for power, target in modes:
                        if power is not None and power < 0 and Fraction(target) < Fraction(params.battery_parameters.minimum_energy) + request.margin_at(interval.start):
                            continue
                        command = ScheduleInterval(interval, power, target)
                        rows = simulator.step(state, command)
                        simulated += 1
                        end = rows[-1].end
                        total = prefix.cost + score(rows)
                        old = layers[j].get(end)
                        if old is not None and total >= old.cost:
                            dominated += 1
                            continue
                        layers[j][end] = _Label(total, state, command)
                        if j == len(times) - 1 and (incumbent is None or total < incumbent):
                            incumbent = total

        if not layers[-1]:
            raise InfeasiblePlanError("no schedule satisfies the discharge margin")
        label = min(layers[-1].values(), key=lambda entry: entry.cost)
        best = label.cost
        commands = []
        while label.previous is not None and label.command is not None:
            commands.append(label.command)
            state = label.previous
            label = layers[bisect_right(times, state.at) - 1][state]
        schedule = tuple(reversed(commands))
        simulation = []
        state = initial
        for command in schedule:
            rows = simulator.step(state, command)
            simulation.extend(rows)
            state = rows[-1].end
        result = PlanningResult(None, times[0], physical_schedule(schedule, simulation, simulator), tuple(simulation))
        if score(result.simulation) != best:
            raise RuntimeError("reconstructed schedule differs from search cost")
        metrics = SearchMetrics(sum(map(len, layers)), simulated, dominated, pruned)
        return SearchOutcome(result, best, metrics)
