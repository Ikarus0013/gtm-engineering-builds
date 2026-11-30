# Full funnel: thirteen builds as one system

One script that takes a raw company list and carries it all the way to attributed pipeline, calling the real code of thirteen builds along the way.

## What it shows

- How the builds hand off to each other: what each stage receives, what it passes on, and why items drop out
- Suppression enforced three times: at list build, at enrollment, and again when a reply says "remove me"
- A reply changing the system's state: an unsubscribe is written to the suppression list, a positive reply stops every colleague at the account and reaches an AE inside the SLA
- Pauses that are not stops: an out-of-office snoozes one person until she is back, and a reply the classifier could not read puts one person on hold for a human without stopping her colleague
- Ten simulated days: sends are confirmed when they actually leave, and follow-up emails go out from the mailbox that started each thread
- The same opportunity credited five ways, next to what the outbound motion cost
- The glue a real integration layer needs. That list is further down and is the most useful part of this folder

Nothing here reimplements a build. `full_funnel.py` loads each build's entrypoint by file path and calls its library functions. It is the only place in the repo that imports across builds.

## Run it

```bash
python3 full_funnel.py demo
python3 full_funnel.py run sample_data --now 2026-11-30T09:00:00
python3 -m unittest
```

```
08 TAM builder          28 -> 15  companies -> accounts  -1 duplicate, -1 no domain, -5 outside ICP, -6 excluded {'customer': 3, 'competitor': 1, 'dnc': 1, 'open_opp': 1}
07 ICP scoring          15 -> 10  accounts -> worked     tiers {'A': 6, 'B': 4, 'C': 3, 'D': 2}; working A/B
01 signal engine        11 -> 9   events -> stored       -1 duplicate, -1 rejected; 2 alerts, +1 lower-tier account pulled in by signals
10 title normalizer     28 -> 23  people -> targets      kept ['economic_buyer', 'champion']; dropped ['end_user', 'gatekeeper', 'not_relevant', 'technical_evaluator']
06 enrichment router    23 -> 21  targets -> reachable   email at >= 0.7 confidence; spent $0.63
17 suppression          21 -> 17  reachable -> sendable  blocked for ['bounced', 'legal_dnc', 'unsubscribed']
16 copy linter           2 -> 2   steps -> clean steps   0 errors, 0 warnings
14 orchestrator         17 -> 17  sendable -> due today  enrolled; step 1 (email) due today
18 send scheduler       17 -> 14  due -> sent today      on the recipient's calendar; 3 pushed to a later day, 0 carried over
15 reply classifier      8 -> 2   replies -> positive    labels {'ignored_unknown_sender': 1, 'not_now': 1, 'objection': 1, 'ooo': 1, 'positive': 2, 'unclear': 1, 'unsubscribe': 1}; 5 Slack posts
follow-ups (14+18)       8 -> 8   emails -> in thread    over 10 days, each from the mailbox that sent step 1; human tasks {'call': 10, 'linkedin': 13}; 0 sends cancelled by a stop; snoozed ['Pia Sorensen until 2026-12-10']
20 lead router           2 -> 2   positives -> routed    acme.example -> ana, wonka.example -> eli
22 attribution ledger   38 -> 2   touches -> opps        outbound linear credit $50,400, meeting-sourced $66,000
24 unit economics       17 -> 2   sends -> meetings      this run $200 per meeting
...
Where each enrolled contact ended up:
  Ada Quill        acme.example         stopped   replied
  Cleo Varga       acme.example         stopped   colleague_replied
  Pia Sorensen     oscorp.example       active    waiting for step 4
  Quinn Adler      oscorp.example       paused    needs_review
  Kai Lindqvist    tyrell.example       stopped   opted_out
  ...
Pipeline credit by channel (first touch / linear / last touch):
  events          $ 48,000 / $  9,600 / $      0   cost $ 1,500   per meeting -
  outbound_email  $      0 / $ 50,400 / $ 66,000   cost $   401   per meeting $200
  paid_search     $ 18,000 / $  3,000 / $      0   cost $   900   per meeting -
  ...
  suppression list now holds {'bounced': 1, 'legal_dnc': 1, 'not_now': 1, 'unsubscribed': 2}
```

Read the attribution block before quoting any of it: first touch gives outbound nothing and last touch gives it everything. Same data, same deals. Which model you report decides which team looks good.

The sample is 17 first emails with hand-written replies. The reply and meeting rates are not realistic and the unit-economics line says so. The point is the plumbing, not the numbers.

## How it works

```mermaid
flowchart TD
    U[universe.csv] --> TAM[08 TAM builder<br/>dedupe, ICP filter, exclusions, lookalikes]
    TAM --> ICP[07 ICP scoring<br/>tier each account]
    EV[events.json] --> SIG[01 signal engine<br/>dedupe, score, alert]
    ICP --> PICK{tier A/B<br/>or signal alert}
    SIG --> PICK
    PICK --> TTL[10 title normalizer<br/>keep buyers and champions]
    TTL --> ENR[06 enrichment router<br/>email within budget]
    ENR --> SUP[17 suppression<br/>drop blocked contacts]
    SEQ[sequence.json] --> LINT[16 copy linter<br/>errors stop the run]
    SUP --> ORC[14 orchestrator<br/>enroll, emit what is due]
    LINT --> ORC
    ORC --> SCH[18 send scheduler<br/>mailbox and minute]
    SCH -- confirm_sent: when, which mailbox --> ORC
    REP -- ooo: snooze / unclear: hold for review --> ORC
    SCH --> REP[15 reply classifier<br/>label, extract, route]
    REP -- opted_out --> ORC
    ORC -- on_opt_out --> SUP
    REP -- positive --> RTR[20 lead router<br/>rep, SLA]
    SCH --> LED[22 attribution ledger<br/>every touch]
    REP --> LED
    RTR --> LED
    LED --> ECON[24 unit economics<br/>cost per meeting]
```

1. **08** removes duplicates and blank domains, applies the ICP filter and the exclusion list, and ranks what is left by similarity to the best customers.
2. **07** scores fit. Tiers A and B are worked.
3. **01** ingests events and scores timing. An account below the fit line is pulled in when it fires an alert: Wonka Labs is tier C but hired, installed a CRM and visited pricing in one week.
4. **10** classifies every title and keeps economic buyers and champions.
5. **06** finds an email for each target inside a ten-cent budget and drops anyone it cannot reach with enough confidence.
6. **17** blocks an unsubscribed address, a bounced address and a whole domain under a legal hold.
7. **16** lints the sequence against the real contact rows. Any error ends the run before a single enrollment.
8. **14** enrolls everyone and emits the step that is due. Its `is_suppressed` hook asks build 17 again on every tick.
9. **18** turns "due today" into a mailbox and a minute inside each recipient's business hours, within mailbox caps. When that minute comes, the glue asks 14 `should_send`, then reports back with `confirm_sent`. 14 times the next step from the real send and remembers the mailbox.
10. **15** reads the replies. Each label becomes an orchestrator event. An unsubscribe travels through the orchestrator's `on_opt_out` hook into build 17. An out-of-office becomes a snooze until the return date. An unclear reply becomes a review hold on that one person.
11. **The following days.** The script then plays ten days forward: every morning 14 ticks, human tasks (LinkedIn, calls) pile up for the reps, and email follow-ups are scheduled by 18 from each thread's own mailbox. Sends and replies are handled in the order they happen.
12. **20** routes the positive replies by territory and checks the first response against the SLA.
13. **22** has been recording every touch since step 9. It now credits the opportunities.
14. **24** takes this run's observed rates and models a month.

## Glue and friction

Chaining the builds took about 200 lines of glue. Each item below is something a real integration layer has to own.

| Friction | Between | What the glue does | What you would do in production |
|---|---|---|---|
| Five representations of time | 01 epoch seconds, 14 naive UTC `datetime`, 18 aware `datetime`, 15 `date`, 22 ISO string | Converts at every call | Pick one (aware UTC) at your boundary and convert once |
| Two representations of timezone | 14 wants whole hours from UTC, 18 wants an IANA zone | Derives the offset from the zone at run time | Store the IANA zone only; an offset is wrong twice a year |
| Who owns time of day | 14 and 18 both have a business-hours window | Opens 14's window to the full day so it picks the day and 18 picks the minute | Keep one owner per decision |
| No shared identity | 06 keys on name and domain, 14 and 20 on a contact id, 17 on a hashed email, 22 on email then domain | Carries one dict per contact and uses the domain as the account id | A contact id and an account id, minted once and passed everywhere |
| Replies arrive by address | 15 gets `from`, 14 needs a contact id | Looks the sender up among addresses that were sent to; unknown senders are ignored | Match on the `In-Reply-To` header. Bounces come from a mailer daemon and need the original recipient parsed out, which this example does not do |
| Two block lists | 08 excludes accounts from a CSV, 17 blocks people from a hashed store | Runs both | Load account exclusions into 17 as domain entries so there is one answer |
| Copy lives in two places | 16 lints the copy, 14 only knows template names | A `template` key in `sequence.json` ties them together by convention | One sequence definition that both read |
| Merge fields are assembled by hand | 16 needs `first_name` and `company`; the contact has `full_name` and a domain | Builds the rows from contact plus account | Render with the same function you lint with |
| Scorecard thresholds do not travel | 07's sample tiers put 13 of 15 accounts in tier A here | Uses its own tier cut-offs | Refit the tiers on your own closed-won data |
| Economics is a model, not a ledger | 24 projects from rates; 22 measures what happened | Feeds observed rates into 24 and prints both | Compare them monthly; the gap is your forecasting error |

No build needed a code change to be chained the first time.

### Resolved since the first version

Four frictions from the first pass turned out to be gaps in the builds, not glue problems, and were fixed there:

| Friction | Fix |
|---|---|
| "Emitted" was counted as "sent" | Build 14 has `confirm_sends=True`: an email stays `emitted` until `confirm_sent`, the next step is timed from the real send, and a stop cancels an email that has not left yet (`should_send`) |
| No pause in the orchestrator | Build 14 has `snooze(contact, until)` and an `ooo` event; build 15 now emits that event with `resume_on` |
| Unclear replies stopped the account | Build 15 emits `needs_review` instead of `replied`; build 14 holds that one contact, opens a review task, and leaves colleagues running |
| Follow-ups could not stay in thread | Build 14 stores the mailbox from the first `confirm_sent` and returns it on later email steps; build 18's sticky `mailbox` does the rest |

What remains of these four is ordinary glue: the script plays the timeline and makes the two callbacks.

## Use your own data

`run` takes a folder with the same file names as `sample_data/`:

| File | Read by | Columns or shape |
|---|---|---|
| `universe.csv` | 08, 07 | `company, domain, industry, employees, region, tech, funding_stage, hiring_sales, contacts_found` |
| `customers.csv`, `exclusions.csv` | 08 | `domain, arr` and `domain, reason` |
| `tam_config.json`, `icp_config.json` | 08, 07 | Same format as those builds' sample configs |
| `events.json` | 01 | List of webhook-shaped events |
| `contacts.csv` | 10, 06 | `id, full_name, title, domain, phone, linkedin_url, tz` |
| `suppressions.csv` | 17 | `kind, value, reason, source` |
| `sequence.json` | 16 | `sender`, `footer`, `steps` |
| `mailboxes.json` | 18 | List of `{address, daily_cap, warmup_started?}` |
| `replies.jsonl` | 15 | `{received_at, from, subject, body}` per line |
| `routing.json` | 20 | Same format as that build's config |
| `prior_touches.csv`, `costs.csv`, `outcomes.csv` | 22 | Earlier touches, cost per channel, and which accounts became opportunities |
| `economics_assumptions.json` | 24 | Same format as that build's assumptions |
| `funnel_config.json` | this script | Thresholds, target personas, budget, rep per region, `simulate_days` |

Regions in `universe.csv` must match the keys of `outbound_reps` in `funnel_config.json`.

The enrichment stage uses build 06's demo providers, which are deterministic fakes that invent `first.last@domain`. Replace `demo_providers()` in `full_funnel.py` with your own `Provider` list before trusting an address.

## What this is not

It is one cohort played forward ten days, in memory. It does not send email, human tasks are queued but never completed, and nothing is re-enriched or re-scanned. Later-step emails reuse the scheduler with a fresh plan per day, so mailbox caps are not shared across days. The builds it skips (hygiene, deliverability monitoring, experiments, research and the rest) run beside this path, not on it.
