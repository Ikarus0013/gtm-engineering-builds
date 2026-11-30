# Experiment Harness

Runs GTM experiments you can defend in a pipeline review: stable assignment with a global holdout, a sample-size plan made before launch, and a readout that refuses to name a winner too early.

## What you get

- **Deterministic assignment** by hashing the unit id: no assignment table, same answer on every machine
- A **global holdout** that keeps the same units out of every experiment, so you can measure what the whole program adds
- A **sample-size calculator** for a target lift
- A two-proportion z-test and confidence interval written out with `math.erf`, plus a chi-square tail function
- A **sample-ratio-mismatch** check that catches broken assignment or tracking
- A **peeking guard**: no verdict before the planned horizon and the planned sample
- **Holm correction** when several variants are compared with one control

## Run it

```bash
python3 experiment_harness.py demo
python3 experiment_harness.py size --baseline 0.04 --lift 0.25
python3 experiment_harness.py assign sample_data/experiment.json acct-0001 acct-0002
python3 experiment_harness.py readout sample_data/experiment.json sample_data/outcomes.csv --today 2026-04-21
python3 -m unittest
```

```
plan: baseline 8%, smallest lift worth detecting +40% -> 1330 units per arm

--- peeking on day 6 ----------------------------------------
  blocker: day 6 of 14: the horizon was fixed in advance, do not stop early
  blocker: smallest arm has 558 units, plan needs 1330
  B vs A: +2.49% points (+25% relative), 95% CI [-1.11%, +6.09%], p=0.1758, Holm-adjusted p=0.3517 -> KEEP RUNNING

--- planned readout on day 15 -------------------------------
  arm        units  conv    rate
  A           1476   125   8.47%   (control)
  B           1471   167  11.35%
  C           1405   121   8.61%
  holdout      448    18   4.02%

  sample ratio check: chi2=2.16, p=0.339 -> ok

  B vs A: +2.88% points (+34% relative), 95% CI [+0.73%, +5.04%], p=0.0088, Holm-adjusted p=0.0176 -> WINNER
  C vs A: +0.14% points (+2% relative), 95% CI [-1.90%, +2.19%], p=0.8906, Holm-adjusted p=0.8906 -> NO DETECTABLE DIFFERENCE

  all treated vs holdout: 9.49% vs 4.02% (+5.47% points, CI [+3.46%, +7.49%], p=0.00011)
```

The sample outcomes are simulated with true rates of 8% (A), 11.5% (B), 8.3% (C) and 3% (holdout). The harness finds B, correctly declines to call C, and shows the program as a whole beats doing nothing.

## How it works

```mermaid
flowchart TD
    P[Plan: baseline, smallest lift worth detecting,<br/>alpha, power, horizon] --> N[Sample size per arm]
    U[Unit id] --> H{hash holdout salt + id<br/>below holdout share?}
    H -- yes --> HO[Holdout: no treatment,<br/>in every experiment]
    H -- no --> V[hash experiment name + id<br/>picks the variant by weight]
    V --> O[Outcomes per unit]
    HO --> O
    O --> S{Arm sizes match<br/>the planned split?}
    S -- no --> X[INVALID: fix assignment or tracking]
    S -- yes --> G{Horizon reached and<br/>every arm at planned size?}
    N --> G
    G -- no --> K[KEEP RUNNING]
    G -- yes --> T[z-test per variant vs control,<br/>Holm-adjusted]
    T --> R[Winner / loser /<br/>no detectable difference]
```

1. **Plan.** Decide the baseline rate, the smallest relative lift you would act on, alpha and power. `sample_size` gives the units per arm. Fix the horizon in days.
2. **Assign.** `sha256("global-holdout|<unit>")` decides the holdout. `sha256("<experiment>|<unit>")` picks the variant. Different experiment names give independent splits.
3. **Check the split.** A chi-square goodness-of-fit test compares arm sizes with the planned weights. A p-value below 0.001 means units are being lost or misassigned, and the readout is marked invalid.
4. **Guard against peeking.** Until the horizon has passed and the smallest arm has the planned sample, every verdict is `keep running`, whatever the p-value says.
5. **Test.** Each variant is compared with control using a pooled two-proportion z-test. The interval uses the unpooled standard error.
6. **Correct.** Holm-Bonferroni adjusts p-values across variants so the chance of any false winner stays at alpha.
7. **Program lift.** All treated units against the holdout shows what the motion adds over doing nothing.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Assignment | Hash of experiment name and unit id | No state to store or lose; re-running a list gives the same split | You need to rebalance mid-flight: you cannot, start a new experiment name |
| Unit | Whatever id you pass, the sample uses accounts | Two people at one company talk; splitting contacts leaks treatment across arms | One contact per account in the list: contact-level is fine |
| Holdout | Global, salted independently of the experiment | A per-experiment holdout cannot answer "does outbound work at all?" | The holdout is too expensive at your volume: shrink it, do not remove it |
| Test | Fixed-horizon two-proportion z-test | Easy to explain and to verify by hand | You must stop early: use a sequential method (alpha spending, mSPRT) instead of peeking |
| Peeking guard | Hard block on verdicts before horizon and sample | Checking daily and stopping at the first p < 0.05 produces false winners far above 5% | Never loosen it. Use a sequential design if you need flexibility |
| SRM threshold | p < 0.001 | The check runs on every readout, so a strict threshold avoids false alarms | Very large samples: keep 0.001, it is the common convention |
| Multiple variants | Holm step-down | More powerful than plain Bonferroni, same guarantee | Many variants with exploration as the goal: use a bandit, not a test |
| Stats code | Hand-written with `math.erf` and `math.lgamma` | No dependencies, and every formula is readable | You already use scipy or statsmodels: swap them in, the tests still apply |

## Free stack and data sources

- **Units**: the account or contact list you were going to sequence anyway.
- **Assignment**: call `assign()` when building the campaign and write the variant to a CRM or sequencer field.
- **Outcomes**: sequencer export (replies, meetings) or CRM export, one row per unit with a 0/1 outcome.
- **Holdout outcomes**: the same CRM fields. Held-out accounts can still book inbound meetings; that is the baseline you are measuring against.

## Take it to production

- Keep experiment definitions in version control. The plan (baseline, lift, horizon) is committed before launch.
- Enforce the holdout at send time: the sequencer upload step filters out `holdout` units.
- Pick a metric that is close to revenue and arrives in time: positive replies or meetings held, not opens.
- Schedule the readout for the horizon date. Share blockers before then, not p-values.
- Log every readout. When someone asks "did we test that?", the answer is a file.

## Failure modes

- **Underpowered tests.** With 200 sends per arm and a 3% reply rate you cannot detect anything realistic. Run `size` first; if the answer is more than your list, test a bolder change or a higher-rate metric.
- **Contamination.** Holdout accounts get touched by another team or campaign. Sync the holdout to the suppression list (build 17).
- **Novelty and seasonality.** A two-week test that spans a holiday or a launch measures the holiday. Keep arms concurrent, never before-and-after.
- **Deliverability confound.** If variants send from different mailboxes or domains, you are testing infrastructure, not copy. Randomize within mailbox.
- **Metric drift.** Classifying replies by hand after seeing the variant biases the outcome. Classify blind or by rule (build 15).

## Extend it

- Continuous metrics (pipeline per account) with a t-test or bootstrap
- Sequential testing with alpha spending, for planned interim looks
- Stratified assignment by segment, and per-segment readouts with correction
- CUPED-style variance reduction using pre-period engagement
- A registry page listing every experiment, its plan and its outcome
