"""Change only the pre-publication action, then resume the same planner in each world."""

from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
import json

from custom_components.house_battery_control.planners import Interval, ScheduleInterval
from custom_components.house_battery_control.planners.heuristic.reserve import HouseholdReserve
from test_headroom_backtests import Case, RelaxationPlanner, replay

PUBLISHED = "000" + "1" * 5 + "0" * 6 + "1" * 5 + "0" * 5
OUTCOMES = {
    "published": PUBLISHED,
    "extended": PUBLISHED[:8] + "1" * 6 + PUBLISHED[14:],
    "withdrawn": "0" * 24,
}


def evaluate(job):
    soc, outcome, force = job
    actual = OUTCOMES[outcome]
    case = Case(Decimal(soc), actual, ((0, PUBLISHED), (3, actual)))
    planner = RelaxationPlanner()

    def opening(req, baseline):
        battery = req.simulator_params.battery_parameters
        period = Interval(req.simulator_params.horizon.start, req.simulator_params.forecast[0].interval.end)
        power = battery.maximum_discharge_power.copy_negate() if force else None
        control = ScheduleInterval(period, power, battery.discharge_targets.minimum if force else None)
        return HouseholdReserve(req).protect((control,), list(baseline.simulation))

    ledger, _ = replay(case, None, planner=planner, first_event=2, opening_controls=opening)
    return soc, outcome, force, ledger[0][1], ledger[-1]


if __name__ == "__main__":
    with ProcessPoolExecutor(4) as pool:
        for row in pool.map(
            evaluate,
            [
                (soc, outcome, force)
                for soc in (26, 53, 92)
                for outcome in OUTCOMES
                for force in (False, True)
            ],
        ):
            print(json.dumps(row), flush=True)
