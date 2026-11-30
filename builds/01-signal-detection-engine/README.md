# Signal Detection Engine

Turns a stream of buying signals from many vendors into one decaying intent score per account, and alerts a rep when several different signals land on the same account at once.

## What you get

- A webhook normalizer that maps differently shaped vendor payloads onto one event schema and rejects junk without crashing
- Two-layer dedupe: webhook retries (same vendor id) and the same real-world event reported by two vendors
- A score per account built from signal weights, per-signal half-lives, diminishing returns on repeats, and a stacking bonus for distinct signal types
- Threshold alerts with a per-account cooldown, each carrying the breakdown of why it fired
- A SQLite event store you can re-score at any point in time (events after that moment are left out)
- A webhook receiver (`serve`) built on `http.server`, with an optional shared-secret header

## Run it

```bash
python3 signal_engine.py demo
python3 signal_engine.py score sample_data/events.json --now 2026-12-15T00:00:00Z --threshold 40
python3 -m unittest

# live: receive webhooks on 127.0.0.1:8787 and print alerts as they fire
SIGNAL_WEBHOOK_SECRET=change-me python3 signal_engine.py serve --db signals.db
curl -X POST localhost:8787/hook -H "X-Webhook-Secret: change-me" \
  -d '{"type":"funding","domain":"acme.example","ts":"2026-11-30T12:00:00Z","payload":{"round":"B"}}'
# {"outcomes": ["stored"], "alerts": []}
```

```
ingest: duplicate=2, rejected=2, stored=13

account                 score  stack  breakdown
acme.example            121.5  x1.6   funding=24.89, job_change=23.28, hiring_spike=18.55, pricing_page_visit=9.22
northwind.example        73.2  x1.4   job_change=22.23, hiring_spike=17.72, tech_install=12.33
globex.example           35.9  x1.2   pricing_page_visit=16.43, tech_install=13.52
initech.example          12.2  x1.2   job_change=7.25, funding=2.93

ALERT acme.example score 121.5 (x1.6 stack): funding 24.89, job_change 23.28, ...
second check inside cooldown fires 0 alerts
30 days later with no new signals, acme.example leads at 58.6
```

`initech.example` had funding and a new CRO, but months ago. It scores 12. `globex.example` visited pricing three times this week and still does not alert, because one noisy signal type is capped by diminishing returns.

## How it works

```mermaid
flowchart TD
    A[Vendor webhook JSON] --> B[Normalize: type, domain, time, payload]
    B -- unknown type, no domain,<br/>bad or future timestamp --> R[Rejected, counted]
    B --> C{Vendor id seen<br/>from this source?}
    C -- yes --> D[Duplicate: retry]
    C -- no --> E{Fingerprint exists?<br/>account + type + identity + time bucket}
    E -- yes --> F[Duplicate: second vendor]
    E -- no --> G[(SQLite events)]
    G --> H[Score account:<br/>weight × 0.5^age/half-life]
    H --> I[Halve each repeat of a type,<br/>multiply by stacking bonus]
    I --> J{Score ≥ threshold and<br/>outside cooldown?}
    J -- yes --> K[Alert with breakdown]
```

1. Every event is reduced to `type, domain, occurred_at, source, payload`. Field aliases (`event`, `company_domain`, `ts`, `data`) are mapped, domains are stripped of scheme and `www`.
2. The fingerprint hashes the account, the type, the identity keys for that type (the person for a job change, the round for funding) and a time bucket. Two vendors reporting the same Series B within 30 days collapse into one event.
3. Each stored event is worth `weight × 0.5^(age_days / half_life)`. A pricing-page visit halves every 7 days, a job change every 60.
4. Within one type, events are sorted by value and the second counts half, the third a quarter. Ten pricing visits are worth less than two full ones.
5. The sum is multiplied by `1 + 0.2 × (distinct active types − 1)`, capped at 1.6. A type is active while it is still worth at least one point.
6. `check_alerts()` fires for accounts over the threshold that have not alerted inside the cooldown.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Score storage | Nothing stored: scores are computed from events at read time | Decay means a stored score is wrong a day later, and you can re-score history after changing weights | You have millions of events: materialize daily and prune events older than 6 half-lives |
| Decay | Exponential, with a half-life per signal type | A funding round stays relevant for months, a page visit for days | Your closed-won backtest shows a different shelf life: fit half-lives to it |
| Repeats | Geometric discount within a type | Stops one chatty source (web visits) from outvoting everything else | Volume itself is the signal, such as 20 visitors from one account: add a separate `visitor_surge` type |
| Stacking | Multiplier on distinct active types, capped | Three weak signals of different kinds predict better than one strong signal | You have outcome data: replace the multiplier with a fitted model (build 07) |
| Cross-vendor dedupe | Fingerprint on identity keys and a time bucket | Vendors disagree on ids and timestamps for the same event | Bucket edges split a duplicate: also check the neighboring bucket |
| Bad input | Rejected with a reason, never raised | A webhook endpoint that 500s gets retried forever by the sender | You need replay: write rejects to a dead-letter table |
| Alerting | Threshold plus cooldown per account | Reps mute channels that repeat themselves | You want re-alerts on a big jump: also fire when the score rises 50% since the last alert |

## Free stack and data sources

- **Hiring spikes**: public job-board JSON from Greenhouse, Lever and Ashby (build 04)
- **Funding and exec changes at public companies**: SEC EDGAR 8-K filings (build 05)
- **Job changes**: diff your own customer contact list over time (build 02)
- **Pricing-page visits**: your own web logs with reverse IP (build 03)
- **Tech installs**: fetch the homepage and diff script tags and DNS records (build 11)
- **Funding news**: RSS feeds from company newsrooms and press-release wires

## Take it to production

- `serve` is a single-threaded receiver bound to localhost. For real traffic, put it behind a reverse proxy with TLS, or call `handle_webhook()` from your own framework. Replace the shared-secret header with each vendor's signature scheme, return 200 fast and process on a queue.
- Use a file-backed SQLite or Postgres. The two tables carry over unchanged.
- Run `check_alerts()` on a schedule (every 15 minutes is plenty) and post to Slack with the account owner tagged.
- Write the score and top reasons back to a CRM account field nightly so reps can sort by it.
- Keep `SIGNALS` in config, version it, and log which version scored each alert.

## Failure modes

- **Wrong account.** A signal attached to the wrong domain poisons the score. Resolve names to domains once, upstream, and reject events without a domain.
- **Weights from a hunch.** The defaults are guesses. Backtest against closed-won and closed-lost accounts before trusting the ranking.
- **Signal inflation.** Adding a new source shifts every score up and floods alerts. Re-tune the threshold whenever a source is added.
- **Unknown payload shapes.** Dedupe across vendors needs an identity key (`person`, `round`, `tech`, ... and a few aliases). Without one, only identical payloads count as duplicates, so two vendors describing the same event differently are both stored. Map new vendors onto the identity keys.
- **Late-arriving events.** A funding round reported 60 days late arrives pre-decayed, which is correct, but it can also slip past the dedupe bucket.
- **Personal data.** Job-change events name people. Store the minimum in `payload` and honor deletion requests against it.

## Extend it

- Negative signals: layoffs, churned champion, competitor install
- Per-segment weights (enterprise and SMB respond to different signals)
- Route alerts by account owner and suppress accounts with an open opportunity
- A weekly digest of accounts that rose the most
