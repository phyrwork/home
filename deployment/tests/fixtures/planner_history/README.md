# November 2026 recorder backtests

These files freeze household energy inputs from a read-only query of the Home Assistant SQLite recorder on 19 November 2026. Each row starts a 30-minute interval in UTC. Prices are GBP per AC kWh. Power is mean watts over the interval. Overlapping runs read the same rows.

- Solar generation uses `sensor.solar_generation_meter_power`. Charger demand uses `sensor.ev_charger_energy_meter_power`. The 10 and 16 November files average six complete five-minute `statistics_short_term.mean` values per half-hour. Import and export use the last state at or before the interval midpoint from the house battery integration's fused import and export day-rate entities.
- The 2 November file predates fine-resolution retention. It repeats each UTC hour's `statistics.mean` for both constituent half-hours, including Octopus import and export current rates. Blended prices in transition hours make this a lower-resolution sensitivity case. Initial SOC is the 05:00–06:00 hourly mean (89.0681%, range 85–92%). For the other starts the SOC is the last available inverter remaining-battery-capacity state at or before 05:30.
- Household demand uses the legacy planner's weekday/weekend non-EV profile. Combining grid, battery, PV and charger meters produced implausible negative residual load in some intervals. Recorded battery dispatch, realised import/export and controller actions are excluded from scoring inputs.
- These are rolling 12-hour hindsight forecasts with a full forecast available even at the scoring cutoff. Measured PV, charger energy and prices are available to the planner for this common comparison. Static off-peak is 23:30–05:30 local time. Outside it, prices below the midpoint of the 6.6p and 36.294p bands identify dynamic slots. Current dynamic permission is approximated by a discounted interval with charger mean above 50 W. Future dynamic permission remains conditional. Actual guard decisions and individual dispatch revisions were not archived in these fixtures.
- To preserve metered energy without inventing historical EV SOC, each charging bin uses an equivalent 7.5 kW pulse. Standby contributes to household load. These hindsight replays use unlimited EV charging within the metered pulses and leave EV stored energy unknown. House battery energy carries across the entire replay. The benchmark uses 32.1536 kWh capacity, 5 kW each way, 95% efficiencies, 10% minimum SOC, 2 kWh reserve margin and £0.0165 wear per stored kWh discharged.
- All complete 1–3 day runs target full at 05:30. The 19 November failure-day case uses the observed 10% start and ends at the original scoring cutoff, 21:30. Its terminal requirement is to preserve starting inventory. Later SOC samples are never supplied to the simulated house battery. The scenario exercises the starting condition and does not simulate inverter outages or establish their cause.

The continuous 30 October fixture covers 05:30 UTC that day to 17:30 UTC on 12 November. It starts at 97.49397% house SOC, the observed 05:00–06:00 recorder mean. It uses hourly recorder means through 04:30 on 9 November, then six five-minute means per half-hour. The five hourly bins starting at midnight on 9 November came from a supplementary read-only recorder query. From 05:30 on 10 November the prices use the existing midpoint settlement-rate export. Overlapping rows match the earlier 2 and 10 November fixtures exactly.

The seven- and thirteen-day replays start from the same observation and score uninterrupted operation through 05:30 on their respective last day. Both planners receive the usual rolling 12-hour forecast, including measured conditions beyond the scoring cutoff. The score is realised operating cost. Each run reports opening and closing house battery energy. The seven-day period is the first week of the thirteen-day period.

A sensitivity case gives both planners 18 hours of forecast over the same first seven days. The same unlimited EV charge limit applies throughout both forecast horizons. The long tests independently replay the legacy schedule on each eligible legacy-path request and check its operating cost against the search result before comparing the two rolling trajectories.

For hourly-source data the replay applies the known 6.6p import tariff within the guaranteed local static window. It retains the frozen CSV values for the raw-price counterfactual. Half-hours outside that window can still carry blended hourly estimates. The repricing regression feeds the original forecasts to both planners and independently bills their realised flows at the corrected tariff.

The 2 and 10 November scored windows use the longer 30 October fixture to supply the following 12 hours. For the 19 November failure-day window, a supplementary read-only recorder query supplied 24 half-hours from 21:30 UTC through 09:30 UTC the next day (exclusive). Each power value averages six five-minute means, and rates use the last fused state at or before the midpoint. These additional rows provide forecasts only.

## Early discharge comparison

Run `PYTHONPATH=deployment/files deployment/.venv/bin/python deployment/tests/test_headroom_backtests.py`. Each output row contains the case, policy, the 23:30 and 05:30 checkpoints (operating cost in pence, stored kWh, peak import kWh, dynamic battery charge kWh), then p95 and maximum planning time in seconds. Lower cost is better. Policies share the same half-hour clock and each carries its own battery state from noon to the next 05:30. The forecast rolls forward 24 hours at every decision. Terminal inventory is reported separately.

The four November 2026 captures in `headroom_dispatch.json` retain noon SOC, dispatch vintages sampled at half-hour boundaries, actual dispatch at each half-hour midpoint, five-minute mean roof PV and charger watts, and changes in five-minute midpoint fused import and export prices. Each binary digit represents one half-hour from noon UTC. Publication indices are relative to noon. The fixture excludes entity and account identifiers and historical house-battery commands. The four evening windows start on 24, 27, 28 and 29 November. They do not constitute a continuous four-day replay.

Household demand is modelled at 500 W. Planners assume zero PV and 7.4 kW EV draw in announced dispatches. Unannounced future dynamic periods are absent from the forecast. Static off-peak is 23:30–05:30. The test uses a constant 2 kWh margin, 1p/kWh wear and 95% efficiencies. Historical settlement uses five-minute measured PV and EV energy. Dynamic charge permission is approximated by discounted price, dispatch and charger demand above 1.5 kW. Timing within those bins and the real controller's guard lease are unresolved. Synthetic cases settle their specified flows directly. The stable, surprise and withdrawn high-SOC cases discount the first hour's export price by 0.1p/kWh. The flat-price control removes the discount. The low-reserve control starts at 16% SOC.

Both experimental policies evaluate the additional protected opening discharge with a new relaxation continuation. They score the replayed candidates by integrated energy above the simulated reserve. Option 1 admits only the cheapest forecast witnesses found. Option 2 admits witnesses up to 1p above the cheapest per planning decision. This budget can be spent repeatedly. Differences against the current planner include the additional candidate, while differences between options isolate the premium.

| Operating cost through 05:30 (p) | Current | Equal-cost preference | 1p premium |
|---|---:|---:|---:|
| 24 Nov | 413.91 | 413.91 | 413.91 |
| 27 Nov | 406.77 | 406.77 | 406.77 |
| 28 Nov | 399.82 | 412.50 | 411.18 |
| 29 Nov | 316.64 | 311.08 | 311.08 |
| High SOC, stable | 17.96 | 17.96 | 18.02 |
| High SOC, surprise | 296.80 | 291.78 | 291.78 |
| High SOC, withdrawn | 17.96 | 17.96 | 18.02 |
| Flat export price, surprise | 296.32 | 291.30 | 291.30 |
| Low reserve, surprise | 465.78 | 461.12 | 461.12 |

On 28 November the first material difference appeared at 15:30. The current planner took 2.65 kWh of dynamic charging in that half-hour. Both experimental policies skipped it, expecting more qualifying time later. They took 2.65 kWh less dynamic charging across the day. At the endpoint the premium arm retained 31.998 kWh and the other two retained 32.154 kWh. On 29 November both preferences reduced peak import from 0.829 to 0.600 kWh. In the high-SOC surprise scenario both preferences took 0.73 kWh more dynamic charging than the current planner and saved 5.02p. All other closing inventories matched within 0.001 kWh.
