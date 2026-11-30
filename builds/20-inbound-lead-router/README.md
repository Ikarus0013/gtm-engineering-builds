# Inbound Lead Router

Decides which rep gets each inbound lead, starts a response-time clock, and reassigns or escalates when the clock runs out, with a written reason for every decision.

## What you get

- A small **rules engine** driven by one JSON file: disqualification, existing-account-owner match, ordered territory rules
- **Smooth weighted round-robin** inside each pool, with daily caps and out-of-office handling
- Rotation state in SQLite, so fairness holds across restarts, deploys and cron runs
- **Speed-to-lead SLA timers** that count business hours only, with reassignment and manager escalation on breach
- An append-only **audit trail** per lead: what matched, who was skipped and why, who got it

## Run it

```bash
python3 lead_router.py demo
python3 lead_router.py route sample_data/routing.json sample_data/leads.csv --db router.db
python3 -m unittest
```

```
L01  lena@acme.example            -> ben           due Mon 09:20  owns existing account acme.example
L02  milo@northwind.example       -> ana           due Mon 09:27  rule 'EMEA enterprise', round-robin
L03  nora@freemail.example        -> disqualified                 free-mail address with no company
L14  yuri@globex.example          -> ana           due Tue 09:05  owns existing account globex.example

SLA actions
  10:30  L06 reassigned: ben -> eli (notify mia)
  11:01  L06 escalated: eli -> mia (notify mia)

audit trail for L06
  10:02  rule         matched 'Americas enterprise' -> pool amer_enterprise
  10:02  assigned     ben (rule 'Americas enterprise', round-robin); first touch due Mon 2026-03-02 10:17 UTC
  10:30  sla_breach   ben did not respond in time; notifying mia
  10:30  skip         ben: already had this lead
  10:30  assigned     eli (reassigned from ben after SLA breach); first touch due Mon 2026-03-02 10:45 UTC
  11:01  escalated    handed to mia
```

The demo replays one day of 15 leads. Reps answer after four minutes, except on two leads, so you see a reassignment and an escalation. Lead L14 arrives at 17:50, so its 15-minute SLA ends at 09:05 the next morning.

## How it works

```mermaid
flowchart TD
    A[Lead arrives] --> B{Matches a<br/>disqualify rule?}
    B -- yes --> X[Disqualified, reason logged]
    B -- no --> C{Email domain belongs to<br/>an existing account?}
    C -- yes, owner available --> O[Assign to account owner]
    C -- no, or owner out --> D[First territory rule that matches]
    D --> E[Pool: drop reps who are<br/>out of office or at daily cap]
    E -- nobody left --> F[Fallback owner]
    E --> G[Weighted round-robin pick]
    G --> H[Assign + start SLA timer<br/>in business minutes]
    O --> H
    F --> H
    H --> I{Rep responds<br/>before due time?}
    I -- yes --> Z[Done]
    I -- no, first breach --> J[Notify manager,<br/>reassign to next rep in pool]
    J --> H
    I -- no, again --> K[Escalate to manager]
```

1. **Disqualify first.** Each rule is a list of conditions (`field`, `op`, `value`) that must all hold. The first match ends routing.
2. **Existing accounts go to their owner.** A lead from a domain someone already owns skips territories. Caps do not apply to owners; out-of-office does.
3. **Territory rules are ordered.** The first rule that matches picks the pool. The last rule has no conditions and catches everything.
4. **Round-robin inside the pool.** Every available rep earns their `weight` in credit, the rep with the most credit takes the lead and pays the pool's total weight. With weights 2:1 the sequence is `dee, eli, dee, dee, eli, dee`, not `dee, dee, dee, dee, eli, eli`.
5. **The SLA clock counts open hours.** `add_business_minutes` skips nights and weekends in the team's timezone.
6. **Breach handling.** `check_sla(now)` finds open assignments past due. The first breach moves the lead to the next rep in the same pool. After `max_reassignments` it goes to the manager and stops moving.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Config | Rules, pools and reps in one JSON file | RevOps can change routing with a pull request and see the diff. No code deploy | Non-technical admins need to edit it: put a form on top that writes the same JSON |
| Rule order | First match wins, top to bottom | The only model people can reliably predict in their heads | You have dozens of overlapping rules: add explicit priorities and a conflict linter |
| Owner match | Before territories, ignoring daily caps | A customer's new contact landing with a random rep is the costliest routing mistake | You run a pooled SDR model with no account ownership: delete the block |
| Rotation | Smooth weighted round-robin with persisted credit | Fair over any window, interleaved, and survives restarts | You want to balance by open workload: weight by inverse of open leads |
| Unavailable reps | Earn no credit while out or capped | Nobody returns from holiday to a flood of make-up leads | Reps are paid on lead count and expect make-up: let credit accrue |
| SLA clock | Business minutes in one team timezone | A lead at 23:00 should not breach at 23:15 | Follow-the-sun coverage: use hours per pool, or route by who is open now |
| Duplicate deliveries | A lead id that already has an assignment is returned as `duplicate` and changes nothing | Webhooks retry. A retry must not overwrite a response, restart the timer or spend a rotation turn | A lead should be re-routed on purpose (recycled MQL): give it a new id |
| Daily cap | Counts leads received that day, including ones later reassigned away | A rep who ignored a lead should not be rewarded with a fresh one | You cap by open workload instead: count open assignments |
| Breach | Reassign once, then escalate to the manager | One fast retry usually saves the lead. Endless bouncing means nobody owns it | Low volume, high value: page the manager on the first breach |
| Audit | Every step and skip written at decision time | "Why did I not get this lead?" is the most common routing question | Never remove it. Export it to the warehouse |

## Free stack and data sources

- **Lead intake**: any form tool with webhooks (Tally, Typeform free tier, a plain HTML form posting to a serverless function).
- **Account owners**: a nightly CSV export of `domain, owner` from your CRM, loaded into `account_owners`.
- **Region and size**: country from the form, employee count from free enrichment (build 06) before routing.
- **Notifications**: Slack incoming webhooks are free. Send the `assigned` and `sla_breach` audit rows.
- **Scheduler**: cron running `check_sla` every minute.

## Take it to production

- Put `Router` behind a webhook endpoint. Route inside the request, write the owner to the CRM, post to Slack.
- Use a file-backed SQLite database or move the three tables to Postgres. Wrap pick and assign in one transaction so two leads arriving together cannot take the same turn.
- Call `touch()` from the CRM's first-activity webhook (email sent, call logged, meeting booked), not from a manual checkbox.
- Run lead-to-account matching (build 19) before routing, so owner match also works for free-mail addresses.
- Report median and 90th-percentile time to first touch per rep from the `assignments` table.

## Failure modes

- **Enrichment lag.** Routing on employee count before it is filled sends enterprise leads to the SMB pool. Enrich first, or re-route once when enrichment lands.
- **Stale owner map.** Reps leave and territories change. Validate that every owner and pool member exists in `reps` when loading the config.
- **A touch that is not a touch.** An auto-reply sequence closes the timer and hides slow humans. Count only human actions.
- **Cherry-picking through SLA.** Reps can let weak leads breach on purpose. Track breach rate per rep.
- **Duplicate submissions.** The same person submitting twice gets two owners. Deduplicate by email within a window before routing.

## Extend it

- Per-pool business hours and follow-the-sun routing
- A config linter: unreachable rules, empty pools, unknown reps
- Lead scoring gate (build 07) so high scores go to a fast lane with a 5-minute SLA
- A "why" endpoint that returns the audit trail for a lead as JSON
- Meeting-link fast path: a booked demo assigns the owner straight from the calendar round-robin
