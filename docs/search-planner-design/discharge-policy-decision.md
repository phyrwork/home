# Decision to retain the current discharge policy

**30 November 2026. Keep the current RelaxationPlanner. Retain the additional historical backtest.** The planner minimises forecast import cost less export revenue plus battery wear. Across 18 detailed days, a preference for earlier export produced zero measured savings. Requiring confirmed cheap charging before borrowing household reserve protected against a specific cancellation, but its effect on cost depended on the EV assumption and the period scored.

## Why earlier discharge seemed promising

A newly announced EV dispatch can make electricity cheap sooner or for longer than the current plan anticipates. Battery discharge power is finite. Waiting can leave too little time to export surplus before the cheap slot opens, even when the house has ample stored energy. Exporting earlier creates room for a cheap refill. The risk runs both ways. If the expected refill disappears, the house may later have to buy at peak rates. If the EV is drawing power, discharging can also supply the car instead of earning export revenue.

## What the experiments separated

- **Trying an earlier opening versus preferring it.** The first prototype offered another discharge schedule and preferred spending less time above reserve, either at equal forecast cost or with up to a 1p premium per decision. Its 5.02p gain in a synthetic surprise case was reproducible by adding the candidate alone. The gain appeared after the new dispatch was published. It gave us no evidence that paying to make room *before* publication was worthwhile. [Candidate and timing experiments](dispatch-uncertainty.md)
- **Forecasting dispatch uncertainty.** Giving an early end to the remaining dynamic slot 5% weight raised cost from 786.14p to 812.38p over 208 hours at equal closing inventory. The policy saved on imports and wear but gave up more in export revenue. Current validation helped predict qualification of the next slot. The recordings gave much weaker evidence about when a surprise multi-hour extension would arrive. [Forecast experiments and calibration](dispatch-uncertainty.md)
- **Discharge pressure.** We estimated the extra cheap energy the battery could accept by exporting immediately, with a six-hour daily dynamic-validation budget as a modelling assumption. In the 53% SOC example, pressure captured 2.37 kWh more cheap energy and saved 10.35p if the slot extended. It cost 4.11p if the schedule held and 6.00p if withdrawn. The best historical pressure variant saved less than a quarter of a penny in 208 hours. The signal identified a physical deadline, but gave no reliable estimate of the financial value of acting on it. [Pressure variants and break-even analysis](discharge-pressure.md)
- **Borrowing reserve against confirmed charging.** With 5 kWh initially stored, the draft allowed a 2.8 kWh discharge floor with a confirmed refill and required 4.4 kWh with the same refill provisional. The 1.6 kWh difference was the energy that could actually be stored during the confirmed window. Withdrawing the provisional slot still left enough for the household. That establishes the protection the rule buys. Whether it lowers the bill is a separate empirical question. [Reserve and cancellation tests](confirmed-reserve-refills.md)

## Final comparison

The four arms shared the same candidates. Rule 1 preferred an earlier export only at exactly equal simulated cost, total battery export and closing energy. Rule 2 credited only simulated charging within confirmed cheap windows toward an earlier forced export. Each arm executed its own schedule and replanned from its own battery state. Lower operating cost is better.

| Replay | Current | Rule 1 | Rule 2 | Both |
|---|---:|---:|---:|---:|
| 18 days, unlimited EV demand | 1360.27p | 1360.27p | 1377.96p | 1377.96p |
| Same days, assumed 75% EV arrival SOC | 1382.22p | 1382.22p | 1382.10p | 1382.10p |
| Earlier 13-day hindsight replay | 1302.92p | 1302.92p | 1318.28p | 1318.28p |
| Five overlapping evenings, alternate household load model | 1804.68p | 1804.68p | 1791.09p | 1791.09p |

With finite EV energy the saving was about **0.009%**. The five-evening saving of **0.75%** came from a different load model and overlapping dates. The earlier hindsight replay provided future measured conditions and approximated dynamic permission. These runs answer different questions and should be reported separately.

The unlimited-EV result also shows why an endpoint matters. On the later nine-day panel, rule 2 cost 17.76p more at midnight and held 1.822 kWh more energy. Letting each planner continue through 05:30 reduced the gap to 4.94p with 0.274 kWh more stored, within one installable energy step. Across twelve synthetic dispatch cases, ten tied and rule 2 cost more in two. Rule 1 matched current cost throughout. The measured gains do not justify changing the live policy for the lowest-cost objective. A future requirement to guarantee household reserve after cancellation would give rule 2 a distinct purpose. [Daily costs, overnight follow-up and synthetic cases](export-policy-comparison.md)

## Backtest retained

The additional benchmark covers 12–29 November in two nine-day panels. It preserves the forecast publications and permission expiries available at each decision, settles all arms against common physical inputs, and follows the second panel for seven extra hours. Household load is modelled. The finite-EV arm assumes arrival SOC. The small sanitised fixtures allow offline replay without HA or the private recorder archives. For future changes, compare paired costs and closing energy, and follow apparent wins or losses forward where inventory differs. Historical rankings are evaluation evidence. [Fixtures and reproduction command](../../deployment/tests/fixtures/planner_history/recorder/README.md#four-policy-comparison)
