# Discharge pressure with a six-hour dynamic budget

## Decision and measurement

Use pressure as a diagnostic or a counterfactual candidate generator. Keep the current controller in service. This investigation leaves the earlier equal-cost headroom preference separate. The physical question is how many AC kWh the battery could buy cheaply if it discharged now that it would miss if it followed the existing opening. The economic question is what those extra kWh are worth after export timing, conversion losses, wear and the risk that discounted recharge disappears.

For one impending charge window under constant conditions, the deadline can be expressed in minutes. Subtract the energy the window could store from battery capacity, respecting the protected discharge floor. Project ordinary house-load following to the start of the window. Any energy still above the resulting target must come out at the **additional** discharge rate over ordinary drawdown. Subtract those required minutes from the time until the window. Negative slack means immediate maximum discharge can no longer create all the desired room. The replay also checks chains of cheap windows with discharge gaps using an energy calculation.

At the illustrative 13:05 state, 53% of 32.1536 kWh leaves 15.11 kWh empty. At 5.3 kW and 95% charge efficiency, 13:30–16:00 can store 12.59 kWh. It creates no immediate pressure by itself. If this particular window lasted an hour longer it could store 17.62 kWh. With 0.5 kW modelled residual household demand, the latest start for making that room would have been about 13:03. Adding the hour to the evening window instead gives a different deadline. These are illustrations, not a reconstruction of the original live PV and usage forecast.

## Daily validation

The experiment budgets six elapsed hours of dynamic validation per Europe/London calendar day. Completed portions of observed non-static guard intervals debit the budget even if the house battery did not charge. Every forecast alternative gets its own remaining balance. Published opportunities claim it chronologically. The additional-slot experiment spends only the remaining balance. The retiming experiment admits the earlier surprise first and displaces later published hours when needed. Static off-peak remains available independently. The cap belongs to the pressure forecast; actual prices, meter values and permissions remain the settlement evidence for every planner.

In the November 28 guard trace, 13 distinct non-static half-hours contained 5.84 elapsed hours of permission. Using whole touched settlement periods instead made no material difference to the tested three-hour pressure variant across the five recent evenings or the continuous replay. On November 17 the earlier fixture showed **6.26 hours of guard permission**, **7.00 hours with a discounted midpoint price**, and **5.62 hours of measured EV draw above 1.5 kW** outside static off-peak. They are distinct quantities. The six-hour modelling limit does not establish a supplier billing rule.

## Policy variants

Each decision starts with the ordinary RelaxationPlanner schedule. During a peak opening, replay its first interval and compare against maximum discharge to an installable, reserve-protected floor. Use each resulting energy to project the maximum cheap refill over the next opportunity, or over the chain through the first static period or available forecast horizon. Count low-price stored capacity once; cycling at a full battery generates no additional capacity in the pressure calculation. The suffix projection respects the power limits, efficiencies and forecast reserve floor. It estimates feasible refill, rather than certifying a global optimum. A variant allows natural load following below a reached forced target.

When the lower opening energy can earn additional cheap intake, size the discharge target by that difference and round it to the hardware grid. Replay the protected opening, relax the remainder from its projected state, reapply reserve protection and replay the complete candidate. Each policy settles only the prefix until the next common external event. Variants place missing dynamic time as early or late as possible; require no extra nominal forecast cost; preserve household energy even if provisional recharge disappears; or delay forced export within the opening to the latest minute that achieves the selected energy. Safe reserve applies to the incremental export only. It is calculated from residual non-EV house load, conversion losses, physical floor and opening margin until static charging or the forecast horizon.

## Historical results

Cost in pence, lower is better. For the five later evenings the current planner cost 1804.68p. Every tested pressure variant made the same decisions there (251 common replans). The earlier 208-hour replay used 1,030 common replans and an independent site settlement trace. Unlimited-EV policies all closed at 21.494 kWh. The finite-EV comparison used inferred 75% arrival SOC and closed at 18.996 kWh for every arm.

| Pressure assumption | Earlier continuous cost, unlimited EV | Saving from current |
|---|---:|---:|
| Current planner | 786.140p | — |
| Published chain only | 786.127p | 0.013p |
| Up to one extra hour soon | 786.054p | 0.086p |
| Up to three extra hours soon | 785.968p | 0.172p |
| Up to three hours late | 786.054p | 0.086p |
| Up to three hours earlier, possibly displacing later slots; cancellation-safe reserve | 785.892p | 0.248p |
| One extra hour, nominal forecast cost must not increase | 786.140p | <0.001p |

With inferred finite EV energy the current cost was 761.598p, the published-chain policy matched it and the early three-hour pressure case cost 761.490p. The available EV headroom restricts additional opportunity in requests carrying a finite EV state. No vehicle model is inferred for a future reconnection.

The three-hour unlimited case changed 14 openings. It added 0.669p export revenue, 0.406p import cost and 0.092p wear. End inventories matched. The largest apparent 24-hour saving was 59.61p, but the baseline ended that window with 6.11 kWh more energy; another 24-hour window showed a 59.53p loss. Neither describes the full-run economics. The local early three-hour run took 0.109 seconds p95 and 0.207 seconds maximum per decision.

As a separate check on the motivating uncertainty, at least one hour of subsequently observed non-static permission outside the 13:05 dispatch publication occurred on 12 of 14 sampled dates. Only three of those 14 snapshots already contained at least four planned hours before static off-peak. Dates come from 12–20 and 24, 25, 27–29 November. The recent snapshots use the published half-hour mask. This is a selected sample of days and gives no reliable extension probability for a five-hour published plan.

## Controlled counterfactuals

At noon, 13:30–16:00 and 19:00–21:30 are published. At 12:30 they persist, gain an hour, are retimed earlier, or disappear. Extension and retiming each deliver at most six hours. The early export price is deliberately 2.5p/kWh lower for the first hour to create an economic reason to wait. All endpoints are full. Positive figures below are savings against the current planner for the one-hour early pressure policy with cancellation-safe reserve.

| Starting SOC | Published plan persists | Extended one hour | Retimed earlier | Withdrawn |
|---|---:|---:|---:|---:|
| 26% | 0.00p | 0.00p | 0.00p | 0.00p |
| 53% | −4.11p | +10.35p | +10.65p | −6.00p |
| 92% | 0.00p | 0.00p | 0.00p | 0.00p |

At 53%, the extension bought 2.37 more AC kWh during dynamic charging. Comparing just extension and persistence, it would need to occur more than 28% of the time to pay for this intervention. Against withdrawal alone, the threshold is about 37%. These are conditional break-even calculations. The variants preserving the published five hours could add only one hour, even when asked to stress three. With flat export or a 0.1p/kWh early discount, the cancellation-safe latest-minute variant matched baseline costs in all nine tested persistent/extended/withdrawn cases. With the 2.5p discount it retained the trade-off above. Without the extra reserve protection, the 26% withdrawal case cost 51.89p more and imported 1.94 additional peak kWh.

With no dynamic slots initially announced, tests independently added zero, one, three or six hours after the first decision. At 92% opening SOC, the safe one-hour pressure variant saved 11.66p for a one-hour surprise, saved 3.84p for three hours, lost 0.94p for six hours and lost 5.53p with no surprise. At 53% the safe six-hour stress saved 6.05p on a full six-hour surprise but lost 12.00p if nothing appeared. The cap bounds the stress; it does not supply a likelihood or guarantee that more space is economical.

## Reproduction

From `deployment/` with `PYTHONPATH=files:tests` and the deployment virtual environment:

- `python tests/discharge_pressure.py` runs the fixed evening and original synthetic panel.
- `python tests/discharge_pressure.py --continuous --modes baseline next chain soon-60 soon-180 late-180 guard-60 safe-replace-180` runs continuous unlimited EV. Use `--finite` in place of `--continuous` for inferred EV SOC.
- `python tests/discharge_pressure.py --stress --modes baseline soon-60 safe-60 safe-latest-60 safe-replace-180` runs the existing-slot interventions. Use `--discount 0` or `--discount .001` for export-price sensitivity.
- `python tests/discharge_pressure.py --unannounced --modes baseline safe-60 safe-180 safe-360` runs the no-publication cases. The optional `bins` modifier tests a whole-touched-period budget; `natural` includes residual house-load following below the forced target in the capacity projection.
- `pytest -q tests/test_discharge_pressure.py` checks capacity, slack, reset and partial-period budget examples.

The recent validation fixture contains only permission intervals, in seconds relative to midnight on the five scored dates. The earlier continuous fixture uses its stored permission revisions. The five later evenings use five-minute PV/EV measurements and a modelled 500 W household load; the earlier continuous fixture has its own household profile and tariff/dispatch event clock. No live equipment was changed.
