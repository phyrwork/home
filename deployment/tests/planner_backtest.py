"""Equipment, tariff assumptions and scoring shared by offline planner backtests."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from custom_components.house_battery_control.planners import (
    BatteryParameters, BatteryPolicy, ReserveMarginInterval, Efficiency, Energy, EnergyTargetRange, EVParameters,
    ForecastInterval, Interval, LegacyPlanner, Power, Price, SimulatedInterval,
    SimulatorParams, TariffClassification,
)

PEAK = TariffClassification.PEAK
DYNAMIC = TariffClassification.DYNAMIC_OFF_PEAK
OVERNIGHT = TariffClassification.STATIC_OFF_PEAK
PLANNER = LegacyPlanner(timedelta(minutes=10))
EV = EVParameters(Energy(Decimal(63)), Efficiency(Decimal(".95")))
CHARGER = Power(Decimal("7.4"))
HOUSE_CAPACITY = Energy(Decimal("32.1536"))
RESERVE = Energy(HOUSE_CAPACITY / 10)
TARGETS = EnergyTargetRange(RESERVE, HOUSE_CAPACITY, Energy(HOUSE_CAPACITY / 100))
HOUSE = BatteryParameters(HOUSE_CAPACITY, RESERVE, Power(Decimal(5)), Power(Decimal(5)),
                          Efficiency(Decimal(".95")), Efficiency(Decimal(".95")), TARGETS, TARGETS)
POLICY = BatteryPolicy(Price(Decimal(".0165")))
CHEAP, PEAK_PRICE = Price(Decimal(".066")), Price(Decimal(".36294"))


@dataclass(frozen=True)
class TerminalTarget:
    """Minimum stored energy required at the scenario deadline."""

    energy: Energy
    deadline: datetime


@dataclass(frozen=True)
class Score:
    imports: Decimal
    revenue: Decimal
    wear: Decimal
    shortfall: Energy
    opening_energy: Energy
    closing_energy: Energy

    @property
    def net(self) -> Decimal:
        return self.imports - self.revenue + self.wear


def score(rows: tuple[SimulatedInterval, ...], params: SimulatorParams,
          policy: BatteryPolicy, target: TerminalTarget) -> Score:
    if (not rows or rows[0].start.at != params.horizon.start or rows[-1].end.at != target.deadline
            or params.horizon.end < target.deadline):
        raise ValueError("terminal energy must be evaluated at the scenario deadline")
    imports = revenue = wear = Decimal(0)
    for row in rows:
        rate = next(f for f in params.forecast if f.interval.start <= row.start.at < f.interval.end)
        assert row.end.at <= rate.interval.end
        imports += row.grid_import * rate.import_price
        revenue += row.grid_export * rate.export_price
        wear += row.battery_discharge / params.battery_parameters.discharge_efficiency * policy.cycle_cost
    shortfall = Energy(max(Decimal(0), target.energy - rows[-1].end.battery_energy))
    return Score(imports, revenue, wear, shortfall, rows[0].start.battery_energy, rows[-1].end.battery_energy)


@dataclass(frozen=True)
class HistoricalSlot:
    forecast: ForecastInterval
    charging: Interval | None
    charger_energy: Energy


def history_slots(source: str, start: datetime, end: datetime, *, raw_hourly_rates: bool = False) -> list[HistoricalSlot]:
    """Build fixed weather, demand and tariff inputs for a recorder-backed replay."""
    import csv
    from zoneinfo import ZoneInfo
    from custom_components.house_battery_control.planner import forecast_load

    profile = forecast_load(now=start, horizon_end=end, timezone=ZoneInfo("Europe/London"))
    slots = []
    with (Path(__file__).parent / "fixtures/planner_history" / f"{source}.csv").open() as stream:
        for raw in csv.DictReader(stream):
            at = datetime.fromisoformat(raw["start_utc"])
            if not start <= at < end:
                continue
            interval = Interval(at, at + timedelta(minutes=30))
            tariff = PEAK
            buy = Decimal(raw["import_gbp_kwh"])
            local = at.astimezone(ZoneInfo("Europe/London"))
            if (local.hour, local.minute) >= (23, 30) or (local.hour, local.minute) < (5, 30):
                tariff = OVERNIGHT
                # Hourly means can mix two prices across the 05:30 or 23:30
                # boundary. The static rate in these recordings is known.
                hourly = (source == "2026-11-02" or
                          (source == "2026-10-30" and at < datetime.fromisoformat("2026-11-09T04:30+00:00")))
                if hourly and not raw_hourly_rates:
                    buy = Decimal(".066")
            elif buy < Decimal(".21447"):  # Midpoint of recorded 6.6p and 36.294p rates.
                tariff = DYNAMIC
            load = next(i.energy_kwh for i in profile if i.interval.start <= at < i.interval.end) / 2
            charger = Decimal(raw["charger_w"]) / 2000
            charging = None
            if Decimal(raw["charger_w"]) > 50:
                # Equivalent 7.5 kW pulse preserves metered AC energy in each bin.
                micros = int((charger / Decimal("7.5") * 3_600_000_000).to_integral_value())
                charging = Interval(at, at + timedelta(microseconds=micros))
                assert charging.end <= interval.end
            else:
                load += charger  # Standby is site demand and cannot qualify a dispatch.
            row = ForecastInterval(interval, Energy(Decimal(raw["solar_w"]) / 2000), Energy(load),
                                   Price(buy), Price(Decimal(raw["export_gbp_kwh"])), tariff)
            slots.append(HistoricalSlot(row, charging, Energy(charger)))
    assert len(slots) == (end - start) // timedelta(minutes=30)
    assert all(s.forecast.interval.start == start + i * timedelta(minutes=30) for i, s in enumerate(slots))
    return slots


def historical_margin(horizon: Interval) -> tuple[ReserveMarginInterval, ...]:
    """Historical comparison fixtures use a fixed two kWh margin."""
    return (ReserveMarginInterval(horizon, Energy(Decimal(2)), Energy(Decimal(2))),)
