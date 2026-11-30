"""Check as-of decision inputs and controlled comparisons of alternate openings."""

from decimal import Decimal

from custom_components.house_battery_control.planners.relaxation import relaxed_schedule
from headroom_intervention import evaluate
from headroom_observations import observed_request
from test_headroom_backtests import T, cases, scenario


def test_current_price_dispatch_and_permission_are_independent():
    case = cases()["2026-11-28"]
    # At 15:35 the future publication includes the current half hour.
    tick = 43
    mask = "000000111111111111100000"
    req = observed_request(case, tick, Decimal(12), [tick, ".066", 0, 0, mask])
    params = req.simulator_params
    assert params.horizon.start == case.span(215, 240).start
    assert params.forecast[0].import_tariff is T.DYNAMIC_OFF_PEAK
    assert params.forecast[0].house_consumption == Decimal(".25") * 5 / 6
    assert all(w.interval.start >= params.forecast[0].interval.end for w in params.grid_charging_windows)
    confirmed = observed_request(case, tick, Decimal(12), [tick, ".066", tick * 300 + 120, 1, mask])
    current = confirmed.simulator_params.grid_charging_windows[0]
    assert current.confirmed and current.interval == case.span(215, 217)


def test_alternative_trace_preserves_ideal_cost():
    case = cases()["2026-11-28"]
    req = scenario(case, 7, Decimal("5.9404"), case.forecast(7), 48)
    usual, other = relaxed_schedule(req), relaxed_schedule(req, early_export=True)
    assert usual[0] == other[0]
    assert usual[1] != other[1]


def test_counterfactual_shares_the_opening_until_publication():
    opening_energy = {}
    for realised in ("extended", "withdrawn"):
        for force in (True, False):
            _, _, _, stored, ledger = evaluate((26, realised, force))
            assert stored == opening_energy.setdefault(force, stored)
            assert abs(ledger[1] - 32.1536) < 0.001
    assert opening_energy[True] < opening_energy[False]


def test_next_slot_calibration_on_earlier_fixture():
    from fractions import Fraction
    from headroom_continuous import next_denial_probabilities
    assert next_denial_probabilities() == {False: Fraction(21, 25), True: Fraction(9, 47)}
