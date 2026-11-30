# Deliverability Monitor

Watches bounce, complaint and unsubscribe rates per mailbox and per domain, and pauses sending before a mailbox provider does it for you.

## What you get

- **Rolling 7-day rates** per mailbox and per sending domain from a daily stats table.
- **Two-level thresholds** (warn and pause) for hard bounces, complaints, soft bounces and unsubscribes.
- An **auto-pause state machine**: active, paused (7-day cooldown), probation (half volume, stricter rules), back to active.
- **Domain cascade**: a paused domain stops every mailbox on it, including the healthy ones.
- A **bounce classifier** that maps DSN status codes (`5.1.1`, `5.7.26`, `4.7.0`) to a category and an action. Policy and authentication blocks are logged and feed the pause decision: three in a window pause sending at any volume.
- **Alerts**: an exit code for cron, and an optional Slack incoming-webhook post with `--slack`.
- A **health score** per entity and a plain-text dashboard.

## Run it

```bash
python3 deliverability_monitor.py demo
python3 deliverability_monitor.py check sample_data/daily_stats.csv --today 2026-11-13 \
    --bounces sample_data/bounce_log.csv                               # exit code 1 if anything is paused
SLACK_WEBHOOK_URL=https://hooks.slack.com/services/... \
    python3 deliverability_monitor.py check stats.csv --today 2026-11-13 --slack
python3 -m unittest -q
```

```
deliverability on 2026-11-13 (last 7 days)
entity                    state      vol score  sent   hard   cmpl  reply
getacme.example           active    100%    62   300   4.3%  0.00%   4.7%
                            ! hard_bounce 4.33% over 300 sends (warn at 2.0%)
                            ! 1 policy/auth block bounce(s) in window (pause at 3)
  ada                     active    100%    97   150   0.0%  0.00%   4.7%
  bram                    paused      0%    56   150   8.7%  0.00%   4.7%
                            ! hard_bounce 8.67% over 150 sends (pause at 5.0%)
                            ! 1 policy/auth block bounce(s) in window (pause at 3)
...
tryacme.example           paused      0%    55   290   0.0%  1.03%   4.5%
                            ! complaint 1.03% over 290 sends (pause at 0.3%)
...
  dax                     active      0%    94   140   0.0%  0.00%   5.0%
                            ! domain tryacme.example is paused
...
```

Input is one row per mailbox per day: `date,mailbox,sent,hard_bounce,soft_bounce,complaint,reply,unsubscribe`. Raw bounce messages are optional: `date,mailbox,text`.

## How it works

```mermaid
flowchart LR
    E[Daily stats per mailbox] --> DB[(SQLite)]
    B[Bounce messages] --> C[DSN classifier]
    C --> BL[(Bounce log)]
    BL -->|policy and auth blocks| T
    DB --> W[7-day window per domain and mailbox]
    W --> T{Rates vs thresholds}
    T -->|under warn| OK[active, 100%]
    T -->|over warn| WA[active, flagged]
    T -->|over pause| P[paused, 0%]
    P -->|7 days| PR[probation, 50%]
    PR -->|clean for 7 days| OK
    PR -->|warn on a pausable metric| P
    OK & WA & P & PR --> D[Dashboard and volume factor]
```

1. **Ingest.** Daily counts go into SQLite, keyed by day and mailbox. Re-ingesting a day replaces it, so late corrections are safe.
2. **Window.** For each entity, sum the last 7 calendar days and divide by sends. Under 50 sends in the window the entity is not judged at all.
3. **Judge.** Compare each rate with its warn and pause line. Domains are judged first.
4. **State.** A pause is stored with its date. After 7 days the entity moves to probation at half volume; on probation only mail sent since the restart is counted, and a warn-level rate on a metric that can pause (hard bounce, complaint, soft bounce, blocks) is enough to pause again. An unsubscribe spike never pauses, on probation or off it.
   Policy and authentication blocks from the bounce log are a count rule, not a rate: one in the window is a warning, three pause the entity even under 50 sends. Bounce messages do not change the daily counts, so nothing is counted twice.
5. **Cascade.** Each mailbox takes the lower of its own volume factor and its domain's.
6. **Output.** Every decision carries a `volume_factor` (0, 0.5 or 1). Your sender multiplies the mailbox's daily cap by it.

| Metric | Warn | Pause | Why these numbers |
|---|---|---|---|
| Hard bounce | 2% | 5% | Above 2% the list was not verified; above 5% providers start throttling |
| Spam complaint | 0.1% | 0.3% | Gmail and Yahoo's bulk-sender rules: stay under 0.1%, never reach 0.3% |
| Soft bounce | 5% | 10% | Sustained deferrals mean you are being rate limited |
| Unsubscribe | 1% | never | A targeting problem, not a reputation emergency: fix the audience |

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Window | 7 calendar days | Long enough to smooth one bad day, short enough to react within a week | Volume is tiny: widen to 14 days rather than lowering the minimum |
| Minimum sample | 50 sends before any judgement | One bounce in ten sends is 10% and means nothing | You want a hard count rule as well (for example any 2 complaints) |
| Judge domains too | Domain aggregated across mailboxes, then cascaded down | Reputation is mostly per domain; four mailboxes at 0.2% complaints each are one domain in trouble | Never |
| Pause is sticky | Stored state, not recomputed from rates | A paused mailbox sends nothing, so its rates would "recover" on their own and flap | Never |
| Resume | 7-day cooldown, then 50% volume, stricter thresholds | Returning at full volume to the same list repeats the problem | A human has fixed the cause and wants to override: delete the status row |
| Unsubscribes | Warn only | People using the unsubscribe link is the system working; they must always be honoured | You see unsubscribe spikes preceding complaints |
| Complaint data | Whatever you feed it | Most providers do not send complaints back; see sources below | You have feedback loops wired up |
| Time | `today` is a parameter | Reproducible runs and tests | Never |

## Free stack and data sources

- **Sent, bounce, reply, unsubscribe counts**: your sending tool's export or webhook events, or read the mailbox over IMAP (`imaplib` is in the standard library) and count DSNs and replies yourself.
- **Complaints**: Google Postmaster Tools (free, domain-level spam rate), Yahoo's Complaint Feedback Loop (free, needs DKIM), Microsoft SNDS and JMRP (free).
- **DSN codes**: defined in RFC 3463 and the IANA enhanced status code registry.
- **Alerting**: a Slack incoming webhook is free; post the lines that start with `!`.

## Take it to production

- Run `evaluate` daily after stats land, from cron or a scheduled workflow, with a file-backed SQLite path so pause state survives between runs.
- Have the sender read `volume_factor` before each day's sends. The monitor only decides; something else has to obey.
- Every hard bounce and complaint should also go to the [suppression service](../17-suppression-service) so that address is never mailed again from any mailbox.
- When something pauses, the fix is upstream: list verification for bounces, targeting and copy for complaints, DNS for auth blocks (see the [inbox infrastructure audit](../12-inbox-infrastructure-stack)).
- Keep the daily table. Month-over-month trends per domain are the best early warning you have.

## Failure modes

| What goes wrong | Guard |
|---|---|
| One bounce on a brand-new mailbox triggers a pause | Minimum sample of 50 sends |
| Each mailbox looks fine but the domain is burning | Domain-level judgement and cascade |
| Paused mailbox auto-recovers because it has no recent sends | Sticky stored state with an explicit cooldown |
| Resumed mailbox goes straight back to the bad list | Half volume and warn-level pause on probation |
| Complaints are invisible because no feedback loop is set up | Complaint rate reads 0%: treat unsubscribe and reply rates as proxies and wire up Postmaster Tools |
| Auth failure counted as a bad address | Every `5.7.x` code (including `5.7.23`, `5.7.25`, `5.7.515`) is classified as a block with a different action |
| An IP address in the bounce text is read as a status code | Codes that are part of a longer dotted number (`192.5.1.1`) are ignored |
| Stats arrive late or twice | `INSERT OR REPLACE` on (day, mailbox) |

## Extend it

- Pull Google Postmaster Tools reputation and spam-rate data and add them to the score.
- Add per-recipient-provider breakdowns (Gmail vs Microsoft) since problems are often provider specific.
- Feed seed-inbox placement results in as another metric.
- Post pause and resume transitions to Slack with the reasons.
- Add consecutive soft-bounce tracking per recipient and promote three in a row to a suppression.
