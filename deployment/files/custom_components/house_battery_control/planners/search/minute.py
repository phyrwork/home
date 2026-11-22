"""Exact energy transfers for controls installed on a UTC minute clock."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from math import ceil, floor
from typing import TypeVar

from ..simulator import Simulator
from ..types import (
    Energy, EnergyTargetRange, Interval, PlanningRequest, Power, ScheduleInterval,
    SimulatedInterval, SimulationState,
)

T = TypeVar("T")
TICK = timedelta(microseconds=1)
HOUR = 3_600_000_000
ZERO = Fraction(0)


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


@dataclass(frozen=True, slots=True)
class Minute:
    """Integrated conditions for one control interval of at most one minute.

    Import and export are settled on the interval's net AC energy, at the
    duration-weighted import and export prices respectively. Charging power
    is available for the authorised fraction of the minute. The first and
    last intervals use their actual durations when the horizon is unaligned.
    """

    interval: Interval
    pv: Fraction
    house: Fraction
    ev: Fraction
    net: Fraction
    buy: Fraction
    sell: Fraction
    charge: Fraction
    """Maximum AC charge transfer during the authorised portion, in kWh."""
    discharge: Fraction
    """Maximum AC discharge transfer over the interval, in kWh."""
    charge_efficiency: Fraction
    discharge_efficiency: Fraction
    wear: Fraction
    minimum: Fraction
    maximum: Fraction
    start_state: SimulationState
    """Control-independent EV energy and permission at the start."""
    end_state: SimulationState
    """Control-independent EV energy and permission at the end."""


def minutes(request: PlanningRequest[T]) -> Iterator[Minute]:
    """Integrate forecasts and EV/permission events onto civil-minute boundaries."""
    params = request.simulator_params
    simulator = Simulator(params)
    battery = params.battery_parameters
    initial = request.initial_simulation_state
    forecast = iter(params.forecast)
    row = next(forecast)
    while initial.at < params.horizon.end:
        end = min(params.horizon.end, initial.at.replace(second=0, microsecond=0) + timedelta(minutes=1))
        interval = Interval(initial.at, end)
        ticks = (end - initial.at) // TICK
        pv = house = ev = weighted_buy = weighted_sell = authorised = ZERO
        observation = initial
        site_state = replace(initial, battery_energy=battery.minimum_energy)
        for step in simulator.transitions(site_state, ScheduleInterval(interval, None)):
            while row.interval.end <= step.start.at:
                row = next(forecast)
            elapsed = (step.end.at - step.start.at) // TICK
            share = Fraction(elapsed, (row.interval.end - row.interval.start) // TICK)
            pv += share * Fraction(row.pv_generation)
            house += share * Fraction(row.house_consumption)
            ev += simulator.ev_consumption(step.start, step.end.at)
            weighted_buy += elapsed * Fraction(row.import_price)
            weighted_sell += elapsed * Fraction(row.export_price)
            if simulator.grid_charging_permission(step.start)[0]:
                authorised += elapsed
            observation = step.end
        yield Minute(interval, pv, house, ev, house + ev - pv, weighted_buy / ticks, weighted_sell / ticks,
                     Fraction(battery.maximum_charge_power) * authorised / HOUR,
                     Fraction(battery.maximum_discharge_power) * ticks / HOUR,
                     Fraction(battery.charge_efficiency), Fraction(battery.discharge_efficiency),
                     Fraction(request.battery_policy.cycle_cost), Fraction(battery.minimum_energy),
                     Fraction(battery.battery_capacity), initial, observation)
        initial = observation


def _targets(settings: EnergyTargetRange, low: Fraction, high: Fraction) -> Iterator[Energy]:
    """Yield installable targets in the closed energy range."""
    origin, step = Fraction(settings.minimum), Fraction(settings.step)
    first = max(0, ceil((low - origin) / step))
    last = floor((min(high, Fraction(settings.maximum)) - origin) / step)
    for index in range(first, last + 1):
        exact = origin + index * step
        # Both factors originate in finite Decimals. Construct the target at
        # their common scale so a high-precision installable value stays exact.
        scale = min(settings.minimum.as_tuple().exponent, settings.step.as_tuple().exponent)
        coefficient = int(exact * (Fraction(10) ** -scale))
        yield Energy(Decimal((0, Decimal(coefficient).as_tuple().digits, scale)))


def controls(request: PlanningRequest[T], minute: Minute, energy: Fraction) -> tuple[ScheduleInterval, ...]:
    """Group directional targets giving the same minute transfer and cost.

    An already-met target is equivalent to unforced. All targets beyond the
    one-minute physical reach share the transfer at maximum power.
    """
    battery = request.simulator_params.battery_parameters
    choices = [ScheduleInterval(minute.interval, None)]
    if minute.charge and energy < minute.maximum:
        targets = battery.charge_targets
        reach = min(minute.maximum, energy + minute.charge * minute.charge_efficiency)
        step, origin = Fraction(targets.step), Fraction(targets.minimum)
        high = max(origin, origin + ceil((reach - origin) / step) * step)
        for target in _targets(targets, energy, high):
            if target > energy:
                choices.append(ScheduleInterval(minute.interval, battery.maximum_charge_power, target))
    if energy > minute.minimum:
        targets = battery.discharge_targets
        reserve = minute.minimum + Fraction(request.battery_policy.reserve_margin)
        reach = max(reserve, energy - minute.discharge / minute.discharge_efficiency)
        step, origin = Fraction(targets.step), Fraction(targets.minimum)
        low = max(reserve, min(Fraction(targets.maximum), origin + floor((reach - origin) / step) * step))
        # Include the last installable value even if the reported maximum
        # lies between adjacent target settings.
        if reach >= targets.maximum:
            low = max(reserve, origin + floor((Fraction(targets.maximum) - origin) / step) * step)
        for target in _targets(targets, low, energy):
            if target < energy:
                choices.append(ScheduleInterval(minute.interval, Power(battery.maximum_discharge_power.copy_negate()), target))
    return tuple(choices)


def _flow(minute: Minute, energy: Fraction, control: ScheduleInterval) -> Fraction:
    """Return signed AC battery kWh, clipping the installed command once per minute."""
    target = control.target_energy
    power = control.forced_battery_power
    if power is not None and power > 0 and target is not None and target > energy and minute.charge:
        return min(minute.charge, (Fraction(target) - energy) / minute.charge_efficiency)
    usable = max(ZERO, energy - minute.minimum) * minute.discharge_efficiency
    if power is not None and power < 0 and target is not None and target < energy:
        return -min(minute.discharge, usable, (energy - Fraction(target)) * minute.discharge_efficiency)
    return -min(max(ZERO, minute.net), minute.discharge, usable)


def transition(request: PlanningRequest[T], minute: Minute, energy: Fraction,
               control: ScheduleInterval) -> tuple[Fraction, Fraction]:
    """Return ending kWh and operating cost in GBP for an admitted minute control.

    A command reaching its target transfers only the energy needed in this
    minute. At a later decision boundary a target already met releases to
    ordinary drawdown. Unforced operation serves residual site demand down
    to the physical minimum. Export receives the export price.
    """
    flow = _flow(minute, energy, control)
    change = flow * minute.charge_efficiency if flow >= 0 else flow / minute.discharge_efficiency
    grid = minute.net + flow
    cost = grid * (minute.buy if grid >= 0 else minute.sell) - min(ZERO, change) * minute.wear
    return energy + change, cost


def simulated_interval(request: PlanningRequest[T], minute: Minute, energy: Fraction,
                       control: ScheduleInterval) -> SimulatedInterval:
    """Render the exact minute transfer in the public Decimal energy representation."""
    ending, _ = transition(request, minute, energy, control)
    change = ending - energy
    flow = change / minute.charge_efficiency if change >= 0 else change * minute.discharge_efficiency
    grid = minute.net + flow
    return SimulatedInterval(
        replace(minute.start_state, battery_energy=Energy(_decimal(energy))),
        replace(minute.end_state, battery_energy=Energy(_decimal(ending))),
        Energy(_decimal(minute.pv)), Energy(_decimal(minute.house)), Energy(_decimal(minute.ev)),
        Energy(_decimal(max(ZERO, flow))), Energy(_decimal(max(ZERO, -flow))),
        Energy(_decimal(max(ZERO, grid))), Energy(_decimal(max(ZERO, -grid))),
    )
