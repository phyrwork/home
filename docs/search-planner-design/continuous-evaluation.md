# Continuous policy evaluation

The experiment starts at 16:00 UTC on 12 November 2026 with 7.716864 kWh. Each planner continues from its own previous decisions through 08:00 UTC on 21 November. All six runs receive 1,030 common decision events, a rolling twelve-hour forecast and the same realised site conditions. The final forecast has its full lookahead. The ledger records import expense minus export revenue plus battery wear, with no terminal adjustment. The finite EV assumes a 75% arrival SOC. Its comparison with unlimited charging measures the effect of a forecast assumption. The recorder has no usable EV SOC observations for these visits.

The site simulation follows measured charger changes and five-minute PV means. Household demand is modelled and settlement uses one recorded rate per half-hour. Three charger telemetry gaps require estimation. The charger first exceeded 1.5 kW at 17:15:08 on 12 November. Pricing the preceding fifteen minutes using the half-hour mean would assign demand to the wrong decisions. Separate regression tests cover this timing, the 15 November power dropout and a one-minute example in which physical settlement costs 3p despite zero net energy.

## Results over 208 hours

Lower operating cost and higher savings are better. Energy differences use candidate minus legacy. Timings are wall-clock measurements under concurrent benchmark load.

| Planner | EV assumption | Cost (£) | Saving (p) | Saving (p/day) | Closing Δ (kWh) | Planner p95 (s) |
|---|---|---:|---:|---:|---:|---:|
| Legacy | Both | 7.6313 | +0.00 | +0.00 | +0.00 | 0.024 |
| Heuristic | Finite SOC | 7.6739 | -4.26 | -0.49 | +0.06 | 0.094 |
| Heuristic | Unlimited | 7.8093 | -17.80 | -2.05 | +2.40 | 0.075 |
| Bucket search | Finite SOC | 7.5239 | +10.74 | +1.24 | +0.06 | 0.824 |
| Bucket search | Unlimited | 7.5694 | +6.19 | +0.71 | -0.59 | 0.746 |

## Why the winner changes

At 16:00 on 13 November the finite-EV bucket search held 15.14 kWh more than legacy and had spent 146.48p more. By 05:30 the next morning it was within one 0.321536 kWh step of legacy, and had saved 0.72p cumulatively. That was the first matching half-hour checkpoint after the initial 24 hours. The comparison gives each policy credit when it actually sells or uses that energy.

A second mechanism appears between 08:00 on 19 November and 08:00 on 20 November. Opening and closing battery differences for the finite-EV heuristic were under 0.09 kWh. The heuristic spent 16.90p less on imports and 3.79p less on wear, but received 29.38p less from exports. Legacy saved 8.68p. Between 08:00 and 09:00 legacy exported while the heuristic waited. The 08:00 published input had no expected grid-charging windows in its next twelve hours and priced the 09:00 bin at 36.294p/kWh. It settled at 6.6p/kWh.

The forecast allowed flexibility in *when* to export. From the same legacy battery state at 08:00, replaying either new planner's schedule against that forecast gave 16.84p lower operating cost than replaying legacy's schedule. On the heuristic's own trajectory, a diagnostic forced maximum discharge for the first half-hour and replanned the remainder of the same forecast. The predicted cost changed by less than a trillionth of a penny. Substituting that one decision, then letting the same heuristic continue normally, saved 6.75p in the physical replay through 21 November. Closing inventory was identical. This is a retrospective intervention on one known loss. It identifies a tie-breaking opportunity to test on subsequent unseen dispatches.

## Interpreting validation

Use the finite-domain physical reference when the test requires a proof. Include the legacy schedule's decision times and installable commands in the domain, then replay its witness under identical physics. A separate regression exercises this inequality. The energy-bucket search prunes distinct stored energies. Its internal minute settlement also differs from physical settlement across some intraminute events. Across seven frozen requests sampled on 19 November, physical rescoring changed its reported schedule cost by up to 0.03p. Neither search diagnostics nor optimality certificates substitute for physical replay in the comparative ledger.

The 369 rolling 24-hour windows and 273 rolling 72-hour windows overlap. Use their extrema and endpoint inventories to locate failures. The headline score charges each settlement interval once. Matching inventories is a diagnostic filter, and the full trajectory includes all windows. Retirement needs evidence from later, untouched periods, particularly days with discontinuous dynamic charging.

On the finite-EV legacy trajectory, I gave the heuristic the same physical state and information at all 1,030 decisions, and independently replayed both complete schedules through the physical forecast simulator. The heuristic's smallest predicted advantage was 2.46p. Testing the bucket search every two hours on the same trajectory gave 104 paired forecasts and a smallest predicted advantage of 6.20p. These checks measure the quality of a plan under a fixed forecast. The continuous run measures what happens when subsequent forecasts change and policies repeatedly replace their plans.

The finite-EV heuristic intervention used its own 18.904955469 kWh battery state at 08:00 UTC on 19 November. It discharged at 5 kW to the lowest installable target above the reserve for 30 minutes, optimised the rest of the original forecast, then resumed normal replanning. The original heuristic spent £7.67392 over 208 hours. The intervention spent £7.60643, and both closed at 18.995705263 kWh. The result was selected after inspecting the loss and cannot estimate the value of applying that rule routinely.

The heuristic was benchmarked with explicit acceptance of feasible, uncertified schedules. A separate audit called the default strict planning entry point on each decision from those trajectories. It accepted zero of 1,030 decisions for either EV assumption. That strict entry point was subsequently removed. The public planner now returns the same feasible result used in this benchmark.
