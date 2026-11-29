# Evaluating battery planners

The planner objective is minimum operating cost over the supplied forecast. Price imports, subtract export revenue and add the configured discharge wear cost. Use the shared installable controls and target grids. Keep HA reads, Solis configuration and charge authorisation enforcement in the integration.

## Continuous policy comparison

- Start paired runs from the same observed battery energy and installed configuration. Give each policy its own evolving battery state, previous result and installed controls. Execute its schedule until the next common decision event and replan from its own outcome.
- Share equipment, as-of forecast publications, external event clock and physical settlement data. Compare planners under the same EV forecast first. Label finite-SOC and unlimited-demand assumptions separately. Settle every arm against the same realised EV demand. Identify inferred SOC, modelled household consumption and telemetry gap estimates.
- Reserve enough data beyond the scored period to supply the last decision with its normal lookahead. Score the continuous trajectory once. Report operating cost in GBP, savings relative to legacy in pence and pence/day, and closing battery energy difference in kWh. Positive saving means cheaper operation. Keep terminal inventory outside the score.
- Calculate sliding 24-hour and 72-hour savings by subtracting cumulative ledgers at both endpoints. Report opening and closing energy differences. Count overlapping windows as diagnostics. Follow a disputed endpoint forward under each policy until inventories come within one configured energy step, recording when that occurs and the cumulative saving then.
- Keep fixed benchmark periods and ordinary tests reproducible from small sanitised Git fixtures. Use private recorder history on demand for random-window fuzz comparisons. Record the sample seed and archive digest. Reserve untouched periods for evaluating changes discovered on historical losses.

## Validation criteria

1. Verify physically feasible commands, chronological settlement, energy balance and the common decision clock. Price import and export when they occur. Exercise subinterval flow reversals, short telemetry gaps and guard expiry.
2. For an optimality claim, freeze one state, forecast, objective and command domain. Include the comparator’s schedule as a feasible witness. Score both schedules through the same physical simulator. A finite-domain reference can certify its domain. Minute-model bounds and bucketed results must state their scope.
3. Investigate every material legacy win during migration. Trace the first consequential action, split its bill into import, export and wear, check inventories and compare what was forecast with what settled. Test an explanation by changing one decision and resuming the original policy. Preserve tests for identified accounting or planner defects. Historical winner rankings are migration evidence and can be retired with legacy.
4. Exercise the public planner entry point. Report failures and p95 and maximum planning latency. Record optimality gaps as evaluation diagnostics. Review held-out results and outstanding losses when evaluating the policy.

Run the continuous comparison and read the published investigation using the [fixture instructions](../../../../tests/fixtures/planner_history/recorder/README.md) and [evaluation report](../../../../../docs/search-planner-design/continuous-evaluation.md).
