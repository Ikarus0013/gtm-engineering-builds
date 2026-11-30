# Attribution Ledger

An append-only log of every marketing and sales touchpoint, stitched from anonymous visitor to account, with pipeline credited under five attribution models side by side and joined to channel cost.

## What you get

- A SQLite **ledger** that rejects updates and deletes at the database level (and ignores `INSERT OR REPLACE` on an existing row), with idempotent appends for webhook retries
- **Identity stitching**: anonymous id → email → contact → account, with free-mail and shared-device guards
- Five models computed together: first touch, last touch, linear, time decay, position-based (W-shaped)
- **Meeting-sourced pipeline**: which channel booked the first meeting on each opportunity
- Cost per meeting and cost per opportunity per channel
- A per-opportunity path view that shows exactly where each model put the credit

## Run it

```bash
python3 attribution_ledger.py demo
python3 attribution_ledger.py report sample_data --lookback-days 60 --opp O5
python3 -m unittest
```

```
32 touches, 29 stitched to an account, 3 unresolved; 6 opportunities, lookback 90d

pipeline credited per channel, by model
  channel               first        last      linear  time_decay    position  mtg-sourced
  outbound_email       40,000     120,000      84,571     117,953      81,133      220,000
  paid_search         115,000      25,000      70,000      27,191      82,000      115,000
  events              120,000           0      17,143          35      54,000            0

unit costs (cost per opp uses linear credit)
  channel             cost  touches  meetings  cost/mtg   opps  cost/opp
  outbound_email     4,000        7         3     1,333   1.11     3,590
  events            15,000        2         0         -   0.14   105,000

path to O1 ($60,000), credit share per model
  date        channel        kind                    first       last     linear time_decay   position
  2026-02-10  linkedin_ads   ad_click                 100%         0%        14%         1%        30%
  2026-03-01  webinar        form_fill                  0%         0%        14%         7%        30%
  2026-03-18  direct         visit                      0%       100%        14%        35%        30%

opportunities with no touches in the window: O6
```

Look at `events`: $120,000 under first touch, $35 under time decay. Same data, different story. That is why the models sit side by side.

## How it works

```mermaid
flowchart TD
    A[Web visits, form fills,<br/>replies, meetings, ad clicks] --> B[(Append-only ledger)]
    B --> C[Stitch identity:<br/>anon id to email to account]
    D[Contacts + account domains] --> C
    C --> E[Per opportunity: touches on the account<br/>inside the lookback window]
    F[Opportunities] --> E
    E --> G[Split credit under 5 models]
    E --> H[First meeting booked<br/>= meeting source]
    G --> I[Channel report]
    H --> I
    J[Channel costs] --> I
```

1. **Record.** Every touch is a row: timestamp, anonymous id and/or email, channel, campaign, kind. Triggers abort any `UPDATE` or `DELETE`.
2. **Stitch.** An email resolves through the contact table, then through its domain (never for free-mail domains). An anonymous id that was ever seen together with an email, typically on a form fill, passes that account back to its earlier anonymous touches. If one anonymous id maps to several accounts, its anonymous touches stay unresolved.
3. **Build paths.** For each opportunity, take the account's touches between `created_at - lookback` and `created_at`.
4. **Split credit.** Each model returns shares that sum to 1:
   - **first / last**: 100% to one touch
   - **linear**: equal shares
   - **time decay**: weight halves for every 7 days before the opportunity
   - **position**: the first touch, the touch where the person became known, and the last touch share 90%; the rest share 10%
5. **Meeting source.** The channel of the first `meeting_booked` touch in the path gets the whole opportunity.
6. **Join costs.** Cost per meeting is cost over meetings booked. Cost per opportunity is cost over linear opportunity credit.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Storage | Append-only, enforced by triggers | Attribution arguments end faster when nobody can quietly edit history | Privacy deletion requests: delete in a logged admin path, or store a pseudonymous key instead of the email |
| Models | Five computed together, none declared the truth | Each model answers a different question; disagreement between them is the insight | Leadership needs one number: pick one for reporting and keep the others for diagnosis |
| Unit of attribution | Account, not person | B2B deals involve several people; person-level paths miss most of the journey | PLG or single-buyer motion: attribute at contact level |
| Anonymous stitching | Backfill only when the id maps to exactly one account | A shared laptop or kiosk would otherwise leak credit across accounts | You have a real identity graph (logged-in product usage): use it |
| Free-mail | Resolved only through an explicit contact record | `gmail.com` is not an account | Never match free-mail by domain |
| Lookback | 90 days before opportunity creation | Long enough for a mid-market cycle, short enough to drop stale touches | Enterprise cycles: 180 to 365 days. Check the path view before deciding |
| Position model | Anchors share 90% equally, even when two anchors coincide | One rule covers 1, 2 and 3 anchors without special cases | You want the textbook 40/20/40 U-shape: change the constants |
| Cost per opp | Linear credit as denominator | Fractional and stable; last-touch denominators punish early-funnel channels | You report on a different primary model: use its credit |
| Meeting source | Channel on the first `meeting_booked` touch | Outbound teams are measured on meetings sourced; it is simple and hard to dispute | Meetings are booked from a shared link: set the channel from the touch before the booking |

## Free stack and data sources

- **Web touches**: a first-party cookie id plus UTM parameters, posted to your own endpoint. Self-hosted Plausible or PostHog also work on free tiers.
- **Form fills**: the form handler sends both the anonymous id and the email. This one event does all the stitching.
- **Email replies and meetings**: sequencer and calendar webhooks, or a daily CSV export.
- **Opportunities and contacts**: CRM export.
- **Costs**: monthly spend per channel from the ad platforms' CSV exports, plus tool and headcount cost for outbound.

## Take it to production

- Point `Ledger` at a file, or use an insert-only table in Postgres or BigQuery with the same columns.
- Give every source a stable `event_id` so retries and re-imports cannot double count.
- Recompute the report from the ledger on every run. Do not store credit: models and lookbacks will change, raw touches will not.
- Report on closed-won revenue as well as pipeline, with the same code and a different opportunity list.
- Match the cost period to the opportunity period, or cost per opportunity is meaningless.

## Failure modes

- **Two opportunities, one meeting.** Credit is computed per opportunity from the account's touches in the lookback window. If an account has two open opportunities, the same meeting and the same touches earn full credit on both, so channel totals count that journey twice. This is deliberate: the build has no way to know which deal a touch belonged to. If your touches carry an opportunity or contact-role id, filter `paths()` by it.
- **Timestamps.** Offset-aware and `Z` timestamps are converted to naive UTC on append. A naive timestamp is assumed to be UTC already.

- **Dark social and word of mouth** never show up as touches. Add a "how did you hear about us" field and record it as its own channel.
- **Touch inflation.** A channel that generates many low-value touches (retargeting impressions, email opens) soaks up linear and position credit. Record only meaningful kinds.
- **`direct` wins last touch.** People type the URL right before a meeting. Last touch then credits nothing useful; exclude `direct` from last touch or prefer the other models.
- **Sales-created opportunities with no touches.** The report lists them instead of hiding them. A high count means tracking gaps, not a channel called "none".
- **Correlation is not incrementality.** Attribution shows who was present, not what caused the deal. Use holdouts (build 23) to measure lift.

## Extend it

- Closed-won and revenue views next to pipeline
- Campaign-level breakdown inside each channel
- Self-reported attribution as a parallel column
- Stage-based models (credit for touches between opportunity creation and close)
- A Markov-chain removal-effect model once you have a few hundred paths
