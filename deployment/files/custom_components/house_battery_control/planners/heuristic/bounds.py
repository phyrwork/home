"""Global lower bounds for rational operating cost on the simulator's Decimal rows."""

from datetime import timedelta
from decimal import Decimal, DecimalException, Overflow, getcontext
from fractions import Fraction
from typing import TypeVar

from ..types import PlanningRequest

T = TypeVar("T")

_HOUR = 3_600_000_000
_TICK = timedelta(microseconds=1)
_Range = tuple[Fraction, Fraction]


def operating_lower_bound(request: PlanningRequest[T]) -> Fraction | None:
    """Enclose metered power per tariff irrespective of switching, storage or EV history.

    Each row lasts at least one microsecond. In a finite Decimal calculation the
    absolute one-operation error is at most 10**(1-prec)*abs(exact) + 10**Etiny.
    Dividing by true row hours makes the additive term at most HOUR * 10**Etiny.
    Repeated outward interval operations below enclose the actual *row averages*.
    Conservation of elapsed time then allows multiplication by the whole tariff
    duration regardless of how many internal events or commands partition it.
    """
    params = request.simulator_params
    ctx = getcontext()
    # A nontrapping overflow can saturate to a finite value outside the
    # relative rounding-error model used by these bounds.
    if not ctx.traps[Overflow]:
        return None
    if ctx.prec > 1000 or ctx.Etiny() > -50:
        # The practical envelope below substitutes 1e-50 for the subnormal term.
        return None
    relative = Fraction(1, 10 ** (ctx.prec - 1))
    absolute = Fraction(_HOUR, 10**50)
    zero = Fraction(0)

    def rounded(lo: Fraction, hi: Fraction) -> _Range:
        if lo == hi == 0:
            return zero, zero
        return lo - abs(lo) * relative - absolute, hi + abs(hi) * relative + absolute

    def times_hours(rate: Fraction) -> _Range:
        # The simulator rounds integer ticks / HOUR, then rate * rounded hours.
        hlo, hhi = rounded(Fraction(1), Fraction(1))
        lower, upper = rounded(max(zero, hlo) * rate, hhi * rate)
        return max(zero, lower), upper

    battery = params.battery_parameters
    charge = times_hours(Fraction(battery.maximum_charge_power))[1] if params.grid_charging_windows else zero
    discharge = times_hours(Fraction(battery.maximum_discharge_power))[1]
    # Exact EV AC energy is clipped before conversion to Decimal. This also
    # encloses the multiplication path when EV power is zero.
    ev = rounded(zero, Fraction(params.ev_charging_power))[1] if params.ev_parameters else zero
    bound = zero
    for row in params.forecast:
        start = max(row.interval.start, params.horizon.start)
        end = min(row.interval.end, params.horizon.end)
        if start >= end:
            continue
        ticks = (row.interval.end - row.interval.start) // _TICK
        try:
            # Use the actual simulator rates, including its initial divisions.
            hours = Decimal(ticks) / Decimal(_HOUR)
            base = Fraction(row.house_consumption / hours)
            generation = Fraction(row.pv_generation / hours)
        except (DecimalException, OverflowError, ValueError, ZeroDivisionError):
            return None
        house_lo, house_hi = times_hours(base)
        pv_lo, pv_hi = times_hours(generation)
        # Follow the exact association of the simulator's grid expression.
        lo, hi = rounded(house_lo, house_hi + ev)
        lo, hi = rounded(lo, hi + charge)
        lo, hi = rounded(lo - pv_hi, hi - pv_lo)
        lo, hi = rounded(lo - discharge, hi)
        buy, sell = Fraction(row.import_price), Fraction(row.export_price)
        candidates = [p * (buy if p >= 0 else sell) for p in (lo, hi)]
        if lo <= 0 <= hi:
            candidates.append(zero)
        # Wear is nonnegative. The metering function is linear on each side of zero.
        bound += min(candidates) * Fraction((end - start) // _TICK, _HOUR)
    # With no site flows at unit efficiency the meter sees each AC transfer
    # directly. SOC clipping and endpoint snapping are enclosed separately.
    # Their total energy and elapsed-time inequalities give a tighter result.
    tariffs = {(f.import_price, f.export_price) for f in params.forecast}
    if (len(tariffs) == 1 and params.ev_parameters is None
            and battery.charge_efficiency == battery.discharge_efficiency == 1
            and all(f.house_consumption == f.pv_generation == 0 for f in params.forecast)):
        buy, sell = next(iter(tariffs))
        ticks = (params.horizon.end - params.horizon.start) // _TICK
        limit = _inventory_bound(Fraction(request.state.battery_energy.value), Fraction(battery.battery_capacity),
                                 charge, discharge, ticks,
                                 Fraction(buy), Fraction(sell) - Fraction(request.battery_policy.cycle_cost),
                                 relative, absolute / _HOUR)
        bound = max(bound, limit)
    return bound


def _inventory_bound(initial: Fraction, capacity: Fraction, charge: Fraction, discharge: Fraction, ticks: int,
                     buy: Fraction, net_sell: Fraction, relative: Fraction,
                     absolute: Fraction) -> Fraction:
    """Optimise two linear transfer totals over a conservative inventory polygon."""
    hours = Fraction(ticks, _HOUR)
    max_in, max_out = charge * hours, discharge * hours
    # Holds preserve S exactly; every actual S and installable endpoint E
    # stays in [0, capacity]. At unit efficiency, |rounded(E-S)| is
    # the reported transfer on saturation, so snapping to E introduces
    # at most u*capacity+a error. Otherwise q is bounded by the rounded
    # endpoint distance, so exact S +/- q lies outside [S,E] by at most
    # that same amount. Projecting rounded(S +/- q) into the interval
    # therefore gives error bounded by the larger of this overshoot and
    # the addition's own error. Multiplication/division of the already
    # representable AC transfer by one is exact. There are at most ticks rows.
    error = ticks * (relative * (capacity + max_in + max_out) + absolute)
    inventory = initial + error
    # Nonnegative final SOC implies out <= initial + in + error. Only one
    # direction operates per row, hence in/charge + out/discharge <= hours.
    vertices = [(Fraction(0), Fraction(0)), (max_in, Fraction(0)),
                (Fraction(0), min(max_out, inventory))]
    if charge and max_out > inventory:
        incoming = (max_out - inventory) * charge / (charge + discharge)
        vertices.append((incoming, inventory + incoming))
    return min(buy * incoming - net_sell * outgoing for incoming, outgoing in vertices)
