"""Compare the minute optimiser with independent enumeration of every installable target."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import product

import pytest

from test_simulator import constant_margin, START, energy, power, request
from planners import Efficiency, EnergyTargetRange, GridChargingWindow, Interval, Price
from planners.search import StateSpacePlanner


def small_request(offset: int):
    """Build a short forecast with import, export, negative prices and a reserve margin."""
    r = request()
    horizon = Interval(START + timedelta(seconds=offset), START + timedelta(minutes=4))
    ends = [horizon.start] + [START + timedelta(minutes=i) for i in range(1, 5)]
    ranges = EnergyTargetRange(energy("1"), energy("2"), energy(".25"))
    house = replace(r.simulator_params.battery_parameters, battery_capacity=energy("2"),
                    minimum_energy=energy("1"), charge_targets=ranges, discharge_targets=ranges,
                    maximum_charge_power=power("37"), maximum_discharge_power=power("19"),
                    charge_efficiency=Efficiency(Decimal(".8")), discharge_efficiency=Efficiency(Decimal(".9")))
    rows = tuple(replace(r.simulator_params.forecast[0], interval=Interval(start, end),
                         house_consumption=energy(load), pv_generation=energy(pv),
                         import_price=Price(Decimal(buy)), export_price=Price(Decimal(sell)))
                 for start, end, (load, pv, buy, sell) in zip(ends, ends[1:], (
                     (".1", ".01", "-.3", ".21"), ("0", ".42", ".35", "-.1"),
                     (".43", "0", ".55", ".11"), (".01", ".02", ".15", ".07"))))
    params = replace(r.simulator_params, horizon=horizon, battery_parameters=house, forecast=rows,
                     grid_charging_windows=(GridChargingWindow(rows[0].interval, True),
                                            GridChargingWindow(rows[1].interval, True)))
    return replace(r, simulator_params=params, state=replace(r.state,
                   battery_energy=replace(r.state.battery_energy, value=energy("1.39"))),
                   reserve_margin=constant_margin(params.horizon, ".12"), battery_policy=replace(r.battery_policy,
                                          cycle_cost=Price(Decimal(".012"))))


def all_installations(req):
    b = req.simulator_params.battery_parameters
    commands = [(None, None)]
    for value in (Decimal(1) + Decimal(".25") * i for i in range(5)):
        commands.append((b.maximum_charge_power, value))
        if value >= b.minimum_energy + req.margin_energy_at(req.simulator_params.horizon.start):
            commands.append((-b.maximum_discharge_power, value))
    return commands


def settle(req, row, i, stored, action):
    """Compute one energy balance directly from the fixture's independent inputs."""
    battery = req.simulator_params.battery_parameters
    p, target = action
    hours = Fraction((row.interval.end - row.interval.start) // timedelta(seconds=1), 3600)
    net = Fraction(row.house_consumption) - Fraction(row.pv_generation)
    eta_in, eta_out = Fraction(battery.charge_efficiency), Fraction(battery.discharge_efficiency)
    charge = discharge = Fraction(0)
    if p and p > 0 and i < 2 and target > stored:
        charge = min(Fraction(p) * hours, (Fraction(target) - stored) / eta_in)
    elif p and p < 0 and target < stored:
        discharge = min(Fraction(-p) * hours, (stored - Fraction(target)) * eta_out)
    else:
        discharge = min(max(Fraction(0), net), Fraction(battery.maximum_discharge_power) * hours,
                        max(Fraction(0), stored - Fraction(battery.minimum_energy)) * eta_out)
    grid = net + charge - discharge
    cost = grid * Fraction(row.import_price if grid >= 0 else row.export_price)
    return stored + charge * eta_in - discharge / eta_out, cost + discharge / eta_out * Fraction(req.battery_policy.cycle_cost)


@pytest.mark.parametrize("offset", [0, 23])
def test_optimizer_matches_all_target_paths(offset: int) -> None:
    req = small_request(offset)
    rows = req.simulator_params.forecast
    initial = Fraction(req.state.battery_energy.value)
    choices = all_installations(req)
    # Keep every path, even when its energy or cost duplicates another path.
    paths = [(initial, Fraction(0))]
    for i, row in enumerate(rows):
        paths = [(future, prefix + cost) for (stored, prefix), action in product(paths, choices)
                 for future, cost in (settle(req, row, i, stored, action),)]
    answer = StateSpacePlanner().search(req)
    assert answer.cost == answer.lower_bound == min(cost for _, cost in paths)
    stored, total = initial, Fraction(0)
    for i, row in enumerate(rows):
        control = next(c for c in answer.result.schedule if c.interval.start <= row.interval.start < c.interval.end)
        action = control.forced_battery_power, control.target_energy
        assert action in choices
        stored, incurred = settle(req, row, i, stored, action)
        total += incurred
    assert total == answer.cost


def test_suffix_bound_below_every_feasible_continuation() -> None:
    from planners.search.minute import minutes
    from planners.search.minute_bound import suffix_bounds

    req = small_request(23)
    slices = tuple(minutes(req))
    bounds = suffix_bounds(slices, Fraction(req.state.battery_energy.value))
    choices = all_installations(req)
    for offset in range(len(slices)):
        for opening in map(Fraction, ("1", "1.13", "1.39", "1.995", "2")):
            paths = [(opening, Fraction(0))]
            for i, row in enumerate(req.simulator_params.forecast[offset:], offset):
                paths = [(future, prefix + cost) for (stored, prefix), action in product(paths, choices)
                         for future, cost in (settle(req, row, i, stored, action),)]
            assert bounds[offset](opening) <= min(cost for _, cost in paths)


def test_integer_coordinates_preserve_every_grouped_transition() -> None:
    from planners.search.minute import controls, minutes, transition
    from planners.search.minute_integer import MinuteDomain

    req = small_request(23)
    steps = tuple(minutes(req))
    domain = MinuteDomain(req, steps)
    states = {Fraction(req.state.battery_energy.value)}
    for index, step in enumerate(steps):
        following = set()
        for stored in states:
            energy_units = stored * domain.energy_scale
            assert energy_units.denominator == 1
            reference = {control: transition(req, step, stored, control)
                         for control in controls(req, step, stored)}
            actual = {domain.control(index, command): (Fraction(end, domain.energy_scale),
                                                       Fraction(cost, domain.cost_scale))
                      for end, cost, command in domain.successors(index, int(energy_units))}
            assert actual == reference
            following.update(end for end, _ in actual.values())
        states = following


def test_day_with_short_export_opportunity_certified_from_initial_path() -> None:
    """A four-minute export premium is enough to choose the day's only discharge."""
    req = request()
    horizon = Interval(START, START + timedelta(days=1))
    opening = horizon.end - timedelta(minutes=4)
    template = replace(req.simulator_params.forecast[0], house_consumption=energy("0"))
    rows = (replace(template, interval=Interval(START, opening), export_price=Price(Decimal(0))),
            replace(template, interval=Interval(opening, horizon.end), export_price=Price(Decimal(1))))
    params = replace(req.simulator_params, horizon=horizon, forecast=rows)
    req = replace(req, simulator_params=params, battery_policy=replace(req.battery_policy, cycle_cost=Price(Decimal(0))))
    report = StateSpacePlanner().search(req)
    assert report.cost == -Fraction(4 * 4, 60)
    assert report.reached_states == 1
    assert all(row.forced_battery_power is None for row in report.result.schedule[:-4])


@pytest.mark.parametrize("width", ["0.002", "0.02", "2", "101"])
def test_bucket_bounds_contain_exact_minimum(width: str) -> None:
    req = small_request(23)
    exact = StateSpacePlanner().search(req)
    bucketed = StateSpacePlanner(energy_step=energy(width)).search(req)
    assert bucketed.lower_bound <= exact.cost <= bucketed.cost
    assert bucketed.gap >= bucketed.cost - exact.cost


@pytest.mark.parametrize("width", ["0", "-1", "-Infinity", "NaN", "Infinity"])
def test_invalid_energy_step(width: str) -> None:
    with pytest.raises(ValueError):
        StateSpacePlanner(energy_step=energy(width))


def test_dropped_states_leave_an_open_optimality_gap() -> None:
    req = small_request(0)
    params = req.simulator_params
    rows = tuple(
        replace(params.forecast[i % 4], interval=Interval(START + timedelta(minutes=i),
                START + timedelta(minutes=i + 1)), import_price=Price(Decimal(0)), export_price=Price(Decimal(".3")))
        for i in range(12)
    )
    horizon = Interval(START, rows[-1].interval.end)
    req = replace(req, reserve_margin=constant_margin(horizon, ".12"), simulator_params=replace(params, horizon=horizon, forecast=rows,
                  grid_charging_windows=(GridChargingWindow(horizon, True),)))
    result = StateSpacePlanner(energy_step=energy("2")).search(req)
    assert result.gap > 0
    assert result.lower_bound <= StateSpacePlanner().search(req).cost <= result.cost
