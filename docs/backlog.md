# Backlog: builds waiting for a contributor

Each idea below is scoped to fit the repo rules: standard library only, offline demo, synthetic data. Pick one, follow [CONTRIBUTING.md](../CONTRIBUTING.md), open a PR.

## Signals

### Competitor Change Monitor
Snapshot competitor pricing, changelog and careers pages; diff them; classify the change (price move, new plan, new feature, messaging shift); alert the right team.
- **Free sources:** the pages themselves, RSS feeds, sitemap.xml `lastmod`
- **Done when:** two HTML snapshots produce a readable diff that ignores nav, footer and timestamps, with a change category

### Community Mention Listener
Watch Hacker News, Reddit and Stack Overflow for mentions of your category, competitors and pain keywords; score relevance; dedupe cross-posts.
- **Free sources:** HN Algolia API, Reddit JSON endpoints, Stack Exchange API
- **Done when:** fixtures of mixed posts produce a ranked list with reason codes and no duplicates

### Open-Source Intent Miner
Turn stars, forks and issues on relevant GitHub repos into account signals by resolving users to companies.
- **Free sources:** GitHub REST API (public profile company field, commit email domains)
- **Done when:** a stargazer fixture resolves to companies with a confidence score and free-mail users are handled

### PQL Scorer
Score product-qualified leads from usage events: activation milestones, seat growth, feature depth, limit hits.
- **Free sources:** your own product events
- **Done when:** an event log produces account scores, a reason per score, and a backtest against converted accounts

### News and Press Trigger Tracker
Parse RSS and press-release feeds for funding, expansion, leadership and launch events; extract company, amount, date.
- **Free sources:** company newsroom RSS, Google News RSS, PR wire RSS
- **Done when:** a feed fixture yields typed events with extracted entities and near-duplicate stories collapsed

### Renewal and Expansion Signal Engine
For existing customers: usage trend, seat utilization, champion departure, support volume, contract date. Output churn risk and expansion readiness.
- **Done when:** sample account histories produce both scores and a recommended play

### Review Site Monitor
Track new reviews of you and competitors; extract complaints by theme; flag reviewers of competitors who match your ICP.
- **Done when:** review fixtures are themed with rules and a weekly digest is produced

## Data

### Account Hierarchy Builder
Resolve parent, subsidiary and brand relationships so reps do not prospect the same company under three names.
- **Free sources:** Wikidata, GLEIF LEI relationship data, SEC Exhibit 21
- **Done when:** a list with subsidiaries rolls up to ultimate parents with the evidence for each link

### Buying Committee Mapper
Given an account and your persona definitions, report which roles are covered, which are missing and who to find next.
- **Depends on:** build 10
- **Done when:** a contact list yields a coverage grid and a gap list per account

### Lead List QA Gate
The last check before a list enters a sequence: syntax, role accounts, disposable domains, duplicates, suppression hits, missing merge fields, ICP mismatch.
- **Done when:** a dirty CSV is split into pass, fix and reject files with a reason per row

### Company Entity Resolver
Match company names across sources: legal suffixes, abbreviations, transliteration, domain redirects.
- **Done when:** two company lists are joined with match confidence and a review queue for the uncertain middle

### Local Business Prospector
Build lists of local businesses for SMB motions from open map data.
- **Free sources:** OpenStreetMap Overpass API
- **Done when:** a bounding box and category return normalized businesses with website and phone where present

### Data Decay Estimator
Measure how fast your contact data goes stale by segment and compute the right re-enrichment interval.
- **Done when:** a history of verification results yields a half-life per segment and a refresh schedule

## Outbound

### Bounce and Feedback Loop Processor
Parse raw DSN emails and ARF complaint reports into structured events for the suppression list and deliverability monitor.
- **Done when:** `.eml` fixtures are parsed into typed events using the `email` module

### Personalization Snippet Builder
Turn verified research facts into first-line snippets with templates per signal type, with a fallback ladder when data is missing.
- **Depends on:** build 25
- **Done when:** every snippet traces to a source fact and no snippet renders with empty data

### Meeting No-Show Recovery
Detect no-shows from calendar events, send a reschedule flow, track recovery rate.
- **Done when:** calendar fixtures produce the right follow-up tasks and a recovery report

### Closed-Lost Recycler
Re-open closed-lost deals when the loss reason expires: timing, budget cycle, champion change, competitor contract end.
- **Done when:** a closed-lost export yields a dated re-engagement queue with the reason for each

## RevOps

### Meeting Prep Brief
One page before every call: account facts, open signals, past touches, attendees and their roles, likely objections.
- **Depends on:** builds 01, 10, 25
- **Done when:** a meeting fixture renders a Markdown brief with a source for every fact

### Territory and Capacity Planner
Balance territories by account potential and workload, not account count.
- **Done when:** accounts and reps go in; assignments, a balance metric and before/after comparison come out

### Forecast Model
Stage-weighted, historical-conversion and velocity-based forecasts side by side, with backtest error.
- **Done when:** a history of opportunity snapshots yields three forecasts and their error on held-out quarters

### Warehouse-to-CRM Sync
A small reverse-ETL: diff a warehouse table against CRM state, emit the minimal set of upserts, respect rate limits, be idempotent.
- **Done when:** running twice produces zero writes the second time

### Call Transcript Miner
Extract competitors mentioned, objections, next steps and talk ratio from call transcripts.
- **Done when:** transcript fixtures yield structured fields with the quote that supports each one

### Lead Form Spam Filter
Score inbound form fills for junk: disposable domains, keyboard mash, mismatched country, velocity from one IP.
- **Done when:** a labeled sample is classified with a precision and recall report

## Measurement

### Funnel Velocity Calculator
Stage conversion, time in stage, and pipeline velocity by segment and source, from opportunity history.
- **Done when:** a stage-history export yields a funnel table and identifies the slowest stage per segment

### Sequence Cohort Analyzer
Reply and meeting rates by step, by persona, by send week. Finds the step where sequences die.
- **Done when:** a send log yields per-step lift and a list of steps that could be cut

### AI Search Visibility Tracker
Track whether and how AI assistants mention your brand for category prompts, and which sources they cite.
- **Done when:** a set of saved answers is parsed into mention rate, position and cited-domain share over time

## Propose your own

Open an issue with: the problem, the three components, a free data source, and what "done" looks like.
