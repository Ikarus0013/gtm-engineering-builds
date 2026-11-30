# Waterfall Enrichment Router

Fills in missing contact fields by calling data providers from cheapest expected hit to most expensive, and stops paying the moment a record is good enough.

## What you get

- A router that orders providers by **cost per expected hit**, learned from real calls rather than vendor claims
- A SQLite cache that stores hits *and* misses, so you never pay twice for the same lookup
- Confidence scoring: provider trust × field validation, raised when independent sources agree
- A per-record budget cap and a trace of every call, skip and conflict
- A spend and hit-rate report per provider

## Run it

```bash
python3 waterfall_router.py demo
python3 waterfall_router.py enrich sample_data/contacts.csv --want email,phone --budget 0.10
python3 -m unittest
```

```
Ada Quill          $0.05  pattern_guess > cheapdata > midgraph
                   filled: email=0.98, linkedin_url=0.96, phone=0.85
Finn Okafor        $0.30  pattern_guess > cheapdata > midgraph > premium_dials
                   filled: email=0.99, linkedin_url=0.96, phone=0.95

waterfall spend $2.85 vs calling every provider $3.60 (21% saved)
  midgraph       calls=12  billed=$0.48   hit_rates={'email': 0.75, 'linkedin_url': 0.67, 'phone': 0.25}
second run over the same list (cache): $0.00
```

The demo providers are deterministic fakes. Swap in real ones by writing a `lookup(record) -> dict` function per vendor.

## How it works

```mermaid
flowchart TD
    A[Record + wanted fields] --> B{Any field below<br/>min confidence?}
    B -- no --> Z[Return result + trace]
    B -- yes --> C[Rank untried providers by<br/>cost / expected hits on missing fields]
    C --> D{Fits the per-record budget?}
    D -- no --> C
    D -- yes --> E{In cache and fresh?}
    E -- yes --> G[Merge values]
    E -- no --> F[Call provider, bill it,<br/>cache result, update hit rates]
    F --> G
    G --> B
```

1. Fields already on the record count as filled with confidence 1.0.
2. For the fields still missing, each untried provider gets a score: `cost_per_call / sum(hit_rate[field])`. Lowest goes next. For vendors that bill only on a hit (`bill_on_miss=False`), the cost is first multiplied by the chance that anything comes back, so a $0.25 hit-only vendor is priced at $0.25 per hit, not $0.25 divided by its hit rate.
3. Hit rates start at the provider's prior and are pulled toward observed reality with every billed call (the prior is worth 10 calls).
4. Each returned value is scored `base_confidence × validator`. The validator checks syntax, flags role addresses, and marks emails on a different domain than the company.
5. When a second provider returns the same value, confidences combine as noisy-OR: `1 - (1-a)(1-b)`. Two mediocre sources agreeing beat one good source.
6. When they disagree, the higher-confidence value wins and the conflict is logged.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Ordering | Cost per expected hit, re-ranked after every call | A $0.01 provider with 10% coverage is more expensive per hit than a $0.04 one with 70% | You have contractual minimums to burn: add a fixed priority override |
| Hit rates | Learned per provider *and* field, with a Beta-style prior | Vendors are strong on email and weak on phone, or the reverse. One number per vendor hides that | You segment by region or company size: add the segment to the stats key |
| Negative caching | Misses are cached for the same TTL as hits | Re-running a list is the most common way enrichment budgets leak | A vendor refreshes data fast: shorten its TTL |
| Confidence | Provider trust × validator, noisy-OR on agreement | Simple, explainable, and tunable from bounce data | You have bounce and connect outcomes: fit `base_confidence` to them |
| Stop condition | Every wanted field ≥ `min_confidence` | Stops paying once the record is usable | Phone matters only for tier-1 accounts: pass a different `want` list per tier |
| Budget | Hard cap per record, skip providers that would exceed it | Prevents one stubborn record from eating the run | You want a per-run cap as well: sum `res.spent` in the caller and stop |
| Vendor errors | Caught, traced, not cached, run continues | One vendor outage should not kill a 50k-row job | Add retry with backoff for rate limits |

## Free stack and data sources

Zero-cost providers worth putting at the top of a real waterfall:

- **Email pattern guess** from known addresses at the same domain (see build 09)
- **MX and catch-all checks** over DNS-over-HTTPS (`https://dns.google/resolve?name=...&type=MX`)
- **Company website**: team pages, press pages, `security.txt`, `humans.txt`
- **GitHub public API** for developer contacts with public commit emails
- **Your own CRM and past sequences**: the cheapest provider is data you already paid for
- Free tiers of paid vendors, each wrapped as a `Provider` with `cost_per_call=0` until the quota runs out

## Take it to production

- Point `db_path` at a file, or move the three tables to Postgres. The schema is the same.
- Run it as a batch job over new and stale records, not inline on form submit.
- Feed bounce and wrong-number outcomes back into `base_confidence` per provider.
- Keep provider API keys in environment variables and build the `Provider` list from config.
- Log `res.trace` to your warehouse. It is the audit trail when finance asks about the enrichment bill.

## Failure modes

- **Correlated sources.** Many vendors resell the same upstream data. Agreement between them is not independent evidence. Group resellers and count them once.
- **Stale cache.** A 90-day-old email for someone who changed jobs is worse than no email. Tie TTL to job-change signals (build 02).
- **Catch-all domains.** Validation passes for any address. Cap confidence for known catch-all domains.
- **Pattern guesses poisoning agreement.** If a vendor is itself guessing by pattern, it will "agree" with your guess. Treat guess-type sources as one family.
- **Personal data rules.** Enriching personal contact data is regulated in many regions. Keep the source of every value (`sources`) so you can answer access and deletion requests.

## Extend it

- Async calls with per-provider rate limits
- Per-segment hit rates (region, company size)
- A daily report that flags providers whose cost per hit has drifted above the next one in line
- Company-level waterfall (industry, headcount, tech stack) alongside the contact-level one
