# Confirmed refills and household reserve

The draft changes which simulated charge can fund a forced export. Between now and static off-peak, the backward reserve calculation credits the stored-energy increment of a charge only within a confirmed permission interval. Simulator transitions split at permission boundaries. A charge ending at its target earns only the delivered amount. A published dynamic slot remains eligible in the cost forecast. The existing static off-peak boundary, household demand, PV forecast, physical minimum, margin, and EV model retain their existing semantics.

In a synthetic case with 5 kWh initially and 3 kWh of later household demand, confirming the half-hour refill allowed the opening discharge floor to fall from 4.4 to 2.8 kWh. The difference is exactly the available 4 kW × 0.5 h × 80% efficiency. Both plans scheduled charging. Removing the provisional slot and EV dispatch in physical replay still left enough energy to meet all demand. This checks forecast feasibility under cancellation, not equipment delivery in the event of a fault.

## Paired replay

These figures compare the original baseline at bc433f5 with the initial reserve draft. The final reproducible comparison runs the live baseline directly and the confirmed-refill variant from the test package. [Four-policy comparison and reproduction instructions](../../deployment/tests/fixtures/planner_history/recorder/README.md#four-policy-comparison). The fixed five evenings use five-minute EV/PV data and modelled household load. Each arm replans on the same external clock and carries its own energy forward. Cost includes import, export and wear. Closing energy is excluded from cost.

| Replay | Checkpoint, p | Draft, p | Saving, p |
|---|---:|---:|---:|
| Nov 24 | 436.15 | 436.15 | 0.00 |
| Nov 25, held out | 247.71 | 250.63 | −2.91 |
| Nov 27 | 408.10 | 408.10 | 0.00 |
| Nov 28 | 402.43 | 402.43 | 0.00 |
| Nov 29 | 310.29 | 293.79 | +16.50 |
| Earlier 208 hours, unlimited EV | 786.14 | 786.17 | −0.03 |
| Same 208 hours, finite EV, assumed 75% arrival | 761.60 | 761.46 | +0.14 |

On Nov 25 export revenue fell 9.20p, import cost fell 5.55p and wear fell 0.73p. On Nov 29 export revenue fell 22.35p, import cost fell 37.92p and wear fell 0.93p. Peak import on Nov 29 fell from 0.842 kWh to zero. Closing energies matched to within 0.000001 kWh in every pair. The continuous comparisons each covered 1,030 replans. The five evenings covered 251.

Ten of the twelve synthetic dispatch stress comparisons tied. The draft cost 4.70p more with 26% opening SOC when the published dispatch materialised, and 8.01p more with 92% when the dispatch moved. All four original synthetic cases tied.

With the same validated cheap window and export tariff, a full EV allowed 1.00 kWh of battery export in the opening 15 minutes. With 1.85 kWh of EV demand, the schedule exported zero and supplied about 1.00 kWh of that demand from the house battery. Unforced load following can serve the EV. The change gives no guarantee that every discharge goes to the grid.
