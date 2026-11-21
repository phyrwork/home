"""Conservative operating-cost certificate for the house simulator's usual numerical range."""

from datetime import timedelta
from decimal import Decimal, DecimalException, Overflow, getcontext
from fractions import Fraction
from typing import TypeVar

from .relaxation import _slabs, _trace
from .types import PlanningRequest, SimulationState

T = TypeVar("T")
_TICK = timedelta(microseconds=1)
_HOUR = 3_600_000_000


def certified_relaxation_bound(request: PlanningRequest[T]) -> Fraction | None:
    """Bound exact rational operating cost on the simulator's returned Decimal rows.

    The certificate covers all successful schedule replays under the current
    Decimal context, including a command change every microsecond. Return None
    outside the range of this proof. Calculations deriving the bound use exact
    fractions except when reproducing the simulator's forecast-rate conversion.

    For the ranges checked below a rounded scalar with exact magnitude below
    100,000 has absolute error <= d = 100,000 * 10**(1-precision) + 10**-50
    for any Decimal rounding mode. All quantities compared in this proof
    satisfy that limit: <=336 hours, <=21 kW per stream and <=100 kWh initial
    capacity. Four additions of row totals remain below 100,000. Divisions by
    battery efficiencies amplify error by at most two. Timeline decisions and
    conversion of EV energy to a Fraction are exact or merely select a row
    endpoint; the proof is uniform in that selection.

    For a row of h exact hours, construct a shadow AC transfer by clipping
    its actual (one directional) transfer to the physical power times h.
    Clip changes energy by <=21d: the simulator takes the minimum of a
    storage limit and rounded power * rounded hours. The averaged shadow
    power is admissible in the relaxation, including when a discharge falls
    back to unforced operation. The exact stored change for that shadow
    differs from the simulator's stored change by <=50d (42d from AC
    clipping/efficiency, 2d from its capped or uncapped conversion, 2d from
    state additions). In the capped branch ac_to_floor=round(usable*eta)
    and ac_to_full=round(headroom/eta), so choosing stored/withdrawn directly
    at the cap also satisfies these inequalities.

    Actual state can leave [min(initial,floor),capacity] by at most 8d more
    per row: rounded usable/headroom differ from exact physical headroom by
    <=d, their AC caps and reconversion add <=3d, and state additions add
    <=2d. Bounds also hold with a tighter directional target. By induction
    for N <= 336*_HOUR rows these errors keep the state below 101 kWh. The
    shadow's cumulative deviation from the nominal box is thus <=64*N*d.
    Linear interpolation also covers extra ideal slab boundaries inside a row.

    Grid energy differs from the ideal sum for that row by <=96d plus the
    precomputed forecast rate errors times h (2*22d for house/PV products,
    <=d for exact EV transfer converted to Decimal, <=21d for the single
    AC clipping, <=4d for grid summation). The signed tariff function is
    Lipschitz with constant max(abs(buy),abs(sell)). An EV finishing in the
    final microsecond of a row can make this tariff on row-average flow
    differ from piecewise pricing. Against a reference with constant EV
    power the two costs differ by at most price_bound * one tick of EV
    draw each. A connected EV can finish only once. Wear is linear in the
    discharged AC flow, with error <=42d * wear_rate per row. Therefore the
    padded exact Bellman optimum minus these cost allowances bounds every
    successful replay, even with negative prices or clipped target hits.
    """
    params = request.simulator_params
    battery = params.battery_parameters
    ctx = getcontext()
    # A nontrapping overflow can saturate to a finite value outside the
    # relative rounding-error model used by these bounds.
    if not ctx.traps[Overflow]:
        return None
    horizon_ticks = (params.horizon.end - params.horizon.start) // _TICK
    if not (24 <= ctx.prec <= 256 and ctx.Etiny() <= -50 and ctx.Emax >= 8
            and horizon_ticks <= 336 * _HOUR
            and battery.battery_capacity <= 100 and battery.charge_efficiency >= Decimal(".5")
            and battery.discharge_efficiency >= Decimal(".5")
            and max(battery.maximum_charge_power, battery.maximum_discharge_power, params.ev_charging_power) <= 20):
        return None

    d = Fraction(100_000, 10**(ctx.prec - 1)) + Fraction(1, 10**50)
    price_bound = Fraction(0)
    forecast_error = Fraction(0)
    for row in params.forecast:
        left = max(row.interval.start, params.horizon.start)
        right = min(row.interval.end, params.horizon.end)
        if left >= right:
            continue
        ticks = (row.interval.end - row.interval.start) // _TICK
        h = Fraction(ticks, _HOUR)
        if h > 336:
            return None
        hours_used = Fraction((right - left) // _TICK, _HOUR)
        price = max(abs(Fraction(row.import_price)), abs(Fraction(row.export_price)))
        price_bound = max(price_bound, price)
        for energy in (row.house_consumption, row.pv_generation):
            rate = Fraction(energy) / h
            if rate > 20:
                return None
            try:
                reported = Fraction(energy / (Decimal(ticks) / Decimal(_HOUR)))
            except DecimalException:
                return None
            if reported > 21:
                return None
            forecast_error += abs(rate - reported) * hours_used * price

    initial = SimulationState(params.horizon.start, request.state.battery_energy.value,
                              request.ev_state.battery_energy if request.ev_state else None, None)
    initial_energy = Fraction(initial.battery_energy)
    padding = 64 * horizon_ticks * d
    floor = min(initial_energy, Fraction(battery.minimum_energy)) - padding
    ceiling = Fraction(battery.battery_capacity) + padding
    try:
        slabs = _slabs(request, initial)
    except DecimalException:
        return None
    relaxed, _ = _trace(slabs, initial_energy, floor, ceiling)
    error = horizon_ticks * d * (96 * price_bound + 42 * Fraction(request.battery_policy.cycle_cost))
    if params.ev_parameters is not None:
        error += 2 * price_bound * Fraction(params.ev_charging_power) / _HOUR
    return relaxed - forecast_error - error
