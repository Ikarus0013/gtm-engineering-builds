# Pipeline Hygiene Alerts

Scans open opportunities for the warning signs of a slipping deal, scores each one with plain-language reasons, and produces a digest per rep and per manager with pipeline coverage against remaining quota.

## What you get

- Seven deal checks: stale activity (per-stage limits), missing next step, close date in the past, close date pushed repeatedly, stuck in stage, single-threaded, amount cut
- A **stuck-in-stage** check calibrated on your own won deals (p75 days per stage), not on a guess
- A 0 to 100 risk score per deal with the findings that produced it
- Rep and manager digests, ready to paste into Slack or email
- **Coverage** for the quarter: total, and "healthy" coverage with high-risk deals removed

## Run it

```bash
python3 pipeline_alerts.py demo
python3 pipeline_alerts.py scan sample_data/opportunities.json sample_data/won_stage_durations.csv sample_data/team.json --today 2026-05-18 --json
python3 -m unittest
```

```
stage p75 from won deals: {'Discovery': 19.0, 'Demo': 13.8, 'Proposal': 17.8, 'Negotiation': 12.0}

*Team mia*: $705,000 closing this quarter, $444,000 at high risk, healthy coverage 0.9x
  rep    deals    pipeline    at risk  coverage  healthy
  ana        4     265,000     85,000      1.7x     1.1x
  ben        4     282,000    305,000      1.5x     0.4x

*ben*: 4 open deals, $282,000 closing this quarter, $305,000 at high risk
  coverage 1.5x of remaining quota $190,000; 0.4x without high-risk deals  << below 3x
  [HIGH    95] Umbrella Health - Enterprise ($210,000, Negotiation, closes 2026-05-08)
        - no activity for 14d (Negotiation limit 5d)
        - close date passed 10d ago
        - close date pushed 3 times
        - 42d in Negotiation, won deals p75 is 12d
        - amount down 25% from 280,000
```

## How it works

```mermaid
flowchart TD
    W[Won deals:<br/>days spent per stage] --> P[p75 per stage]
    O[Open opportunities<br/>+ field change history] --> C[Run checks per deal]
    P --> C
    C --> S[Sum points, cap at 100,<br/>band: low / medium / high]
    S --> R[Rep digest:<br/>riskiest deals first]
    T[Quotas + closed-won] --> V[Coverage = in-quarter pipeline<br/>/ remaining quota]
    S --> V
    V --> R
    R --> M[Manager roll-up]
```

1. **Baselines.** From won deals, compute the 75th percentile of days spent in each stage. A stage with fewer than five won deals gets no baseline and no stuck check.
2. **Checks.** Each check adds a finding with points and a sentence a rep can act on.

   | Check | Fires when | Points |
   |---|---|---|
   | `no_activity` | no activity was ever logged | 30 |
   | `stale` | days since last activity exceed the stage limit (14, 10, 7, 5 days by stage) | 25 |
   | `close_date_past` | close date is before today | 25 |
   | `stuck_in_stage` | days in stage exceed the won-deal p75 | 20 |
   | `no_next_step` | next step is empty | 15 |
   | `single_threaded` | fewer than two contacts, past the first stage | 15 |
   | `close_date_pushed` | close date moved out two or more times | 10 to 20 |
   | `amount_cut` | amount is 20% or more below its original value | 10 |

3. **Score.** Points are summed and capped at 100. 50 or more is high, 25 or more is medium.
4. **Coverage.** Pipeline closing by quarter end, divided by quota minus closed-won. Healthy coverage leaves out high-risk deals. Below 3x is flagged.
5. **Digest.** Deals are listed riskiest first, largest first within a tie. Healthy deals are counted, not listed.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Scoring | Additive points with a cap, reasons listed | A rep must see why a deal is flagged or the alert gets ignored | You have years of outcomes: fit weights with logistic regression on won vs lost |
| Stage baseline | p75 of won deals | Lost deals linger and would inflate the baseline; p75 tolerates normal variation | Long-tail enterprise cycles: use p90 or segment by deal size |
| Stale limits | Tighter in later stages | A week of silence in negotiation means more than a week in discovery | Your stages differ: edit `Config.stale_days` |
| Pushes | Only moves to a later date count | Pulling a date in is good news | Any change is a forecast-accuracy problem for you: count both |
| Amount cut | Compare the original amount to today's | Three small cuts add up to one big one | Discounting is normal late in your cycle: raise the threshold |
| Coverage | In-quarter pipeline over remaining quota, plus a healthy variant | 3x coverage made of dead deals is not coverage | You forecast by stage probability: weight amounts by stage win rate |
| Output | Text digest plus `--json` | Text goes straight into Slack; JSON feeds a dashboard | Reps live in the CRM: write the risk score to a deal field |
| Healthy deals | Counted, not listed | Alert fatigue kills hygiene tooling faster than bugs do | Managers want the full list: add a flag |

## Free stack and data sources

- **Opportunities**: CSV or API export from any CRM. HubSpot's and Pipedrive's free tiers both expose deals, stages and activity dates.
- **Change history**: Salesforce `OpportunityFieldHistory`, HubSpot property history. Without history, snapshot the export daily and diff the snapshots yourself. That is free and works with every CRM.
- **Stage durations**: derive from stage-change history of closed-won deals.
- **Delivery**: Slack incoming webhook or plain email through your own SMTP account.

## Take it to production

- Run every weekday morning. Send rep digests by DM, the manager roll-up to the team channel on Monday.
- Send only what changed since yesterday on the other days. A daily wall of the same warnings trains people to mute it.
- Write `risk` and the top finding back to the deal record so it shows up in forecast reviews.
- Recompute baselines monthly, per segment once you have enough won deals in each.
- Track whether flagged deals actually lose more often. If a check does not predict outcomes, lower its points or drop it.

## Failure modes

- **Deals nobody owns.** An opportunity whose owner is not in the team file (rep left, name typo) appears in no rep or manager digest. The scan prints a warning listing them, and the JSON output carries them under `unowned`.
- **Missing fields.** A deal with no close date gets a `no_close_date` finding and is left out of in-quarter pipeline. Empty amount and contact counts are read as zero.

- **Activity that is not activity.** Automated sequence emails keep a dead deal looking alive. Count only two-way activity (replies, meetings held).
- **Gaming.** Reps learn to type "follow up" as a next step. Require a date in the next step and flag it once the date has passed.
- **Sandbagging.** Far-out close dates avoid the past-due check and shrink in-quarter coverage. Compare close dates with stage and typical cycle length.
- **Small-sample baselines.** With ten won deals per stage the p75 moves a lot. The minimum-deal guard helps; segmenting too early hurts.
- **Backdated data.** A bulk import sets every `stage_entered_at` to the import date. Sanity-check the date distribution before trusting the stuck check.

## Extend it

- Next-step date parsing, with a finding when the date is in the past
- "Changed since yesterday" mode from stored snapshots
- Stage-weighted and risk-weighted forecast next to coverage
- Fit check weights to historical win/loss with logistic regression
- An optional LLM summary of the last three call notes per high-risk deal
