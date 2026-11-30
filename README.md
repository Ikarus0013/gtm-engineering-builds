# GTM Engineering Builds

An open catalog of the systems GTM engineers build, each one implemented from scratch so you can run it, read it and adapt it.

Outbound is an infrastructure problem before it is a copy problem. This repo is the infrastructure: 25 working reference builds and a backlog of 26 more ideas waiting for a contributor.

**Everything here is free to run.** Python standard library only. No `pip install`, no API keys, no paid data. Every build runs offline on synthetic sample data, and several can also pull from free public sources with a `--live` flag.

```bash
git clone https://github.com/Ikarus0013/gtm-engineering-builds.git
cd gtm-engineering-builds
cd builds/06-waterfall-enrichment-router
python3 waterfall_router.py demo
```

`make test` runs every test suite (over 400 tests). `make demo` runs every demo.

## See it work as one system

[examples/full-funnel](examples/full-funnel) chains thirteen of the builds on one dataset: 28 companies go in, and target accounts, scored tiers, enriched contacts, a linted sequence, a send schedule, classified replies, routed leads and attributed pipeline come out. Its README also lists every place the builds did not fit together cleanly, which is the honest map of what an integration layer has to do.

```bash
cd examples/full-funnel && python3 full_funnel.py demo
```

## Use it with an AI agent

The repo ships a [Claude Code skill](.claude/skills/gtm-builds/SKILL.md). Open the repo in Claude Code and ask for things like "audit the email authentication on mydomain.com" or "lint this sequence", and the agent picks the right build and runs it on your data.

## Practise with it

[docs/learning-path.md](docs/learning-path.md) gives every build a difficulty rating, a time estimate, a minimal rebuild spec, three exercises that extend the real code, and three interview questions. There is also a [browsable catalog](https://ikarus0013.github.io/gtm-engineering-builds/) with an in-browser sending-domain checker.

## How to use this repo

- **Learning GTM engineering?** Pick three builds, read the README, then rebuild them without looking. The Decisions table in each README is the part worth memorizing.
- **Shipping one at work?** Copy the folder. Each build is self-contained, and its README has a "Take it to production" section.
- **Hiring or interviewing?** The builds make good take-home prompts and the Failure modes sections make good interview questions.

Each build has the same shape: one runnable Python file, tests, sample data, and a README covering what it does, how it works, the decisions behind it, free data sources, production notes and failure modes.

## The catalog

### Signals: know when to reach out

| # | Build | What it does |
|---|---|---|
| 01 | [Signal Detection Engine](builds/01-signal-detection-engine) | Receives job-change, funding, hiring and intent webhooks; dedupes; scores accounts with weights, time decay and signal stacking |
| 02 | [Champion Tracker](builds/02-champion-tracker) | Detects past-customer job moves, maps warm intros, queues re-engagement |
| 03 | [Website Visitor De-anonymizer](builds/03-website-visitor-deanonymizer) | Reverse IP to company, filters ISPs and bots, scores sessions, alerts the account owner |
| 04 | [Hiring Signal Scraper](builds/04-hiring-signal-scraper) | Reads public job boards, classifies roles, extracts tools mentioned, detects hiring spikes |
| 05 | [SEC Filing Watcher](builds/05-sec-filing-watcher) | Watches EDGAR for new filings and maps 8-K items to sales triggers |

### Data: know who to reach

| # | Build | What it does |
|---|---|---|
| 06 | [Waterfall Enrichment Router](builds/06-waterfall-enrichment-router) | Calls providers by cost per expected hit, caches everything, scores confidence |
| 07 | [ICP Scoring Model](builds/07-icp-scoring-model) | Weighted fit scorecard, backtested against closed-won, with data-derived weights |
| 08 | [TAM Builder](builds/08-tam-builder) | Filters a company universe, applies exclusions, finds lookalikes, does the coverage math |
| 09 | [Email Pattern Finder](builds/09-email-pattern-finder) | Infers a domain's email pattern, ranks permutations, checks MX and catch-all risk |
| 10 | [Title Normalizer](builds/10-title-normalizer) | Turns messy job titles into seniority, function and buying role |
| 11 | [Technographic Detector](builds/11-technographic-detector) | Fingerprints a company's stack from HTML, headers and DNS; diffs installs and removals |

### Outbound infrastructure: get delivered

| # | Build | What it does |
|---|---|---|
| 12 | [Inbox Infrastructure Stack](builds/12-inbox-infrastructure-stack) | Sizes domains and mailboxes, spreads sends across them, generates DNS records and warmup ramps, audits SPF/DKIM/DMARC, runs seed-inbox placement tests |
| 13 | [Deliverability Monitor](builds/13-deliverability-monitor) | Tracks bounce and complaint rates, parses DSN codes, auto-pauses unhealthy mailboxes |
| 14 | [Multi-Channel Orchestrator](builds/14-multi-channel-orchestrator) | Sequence state machine across email, LinkedIn tasks and calls with cross-channel suppression |
| 15 | [Reply Classifier](builds/15-reply-classifier) | Tags reply intent, parses out-of-office return dates, routes to Slack |
| 16 | [Copy QA Linter](builds/16-copy-qa-linter) | Catches broken merge tags, bad spintax, missing unsubscribe and risky phrasing before send |
| 17 | [Suppression Service](builds/17-suppression-service) | One hashed source of truth for who must not be contacted, with reasons, scopes and expiry |
| 18 | [Send Scheduler](builds/18-send-scheduler) | Turns a send queue into a schedule that respects caps, ramps, timezones and throttles |

### RevOps: keep the system of record clean

| # | Build | What it does |
|---|---|---|
| 19 | [CRM Hygiene Pipeline](builds/19-crm-hygiene-pipeline) | Dedupe, lead-to-account matching and stale record decay, as a dry-run merge plan |
| 20 | [Inbound Lead Router](builds/20-inbound-lead-router) | Territory rules, fair weighted round-robin, speed-to-lead SLA timers with escalation |
| 21 | [Pipeline Hygiene Alerts](builds/21-pipeline-hygiene-alerts) | Flags stale, pushed, single-threaded and stuck deals; digests per rep and manager |

### Measurement: know what worked

| # | Build | What it does |
|---|---|---|
| 22 | [Attribution Ledger](builds/22-attribution-ledger) | Touchpoint stitching, five attribution models side by side, cost per meeting and opportunity |
| 23 | [Experiment Harness](builds/23-experiment-harness) | Deterministic assignment, holdouts, sample sizing, significance tests, peeking guard |
| 24 | [Outbound Unit Economics](builds/24-outbound-unit-economics) | Cost per meeting, CAC payback, break-even reply rate, infrastructure sizing |

### AI: research with guardrails

| # | Build | What it does |
|---|---|---|
| 25 | [Research Agent](builds/25-research-agent) | Account research across filings, podcasts and careers pages, where every claim needs a verbatim quote |

## How the builds fit together

```mermaid
flowchart LR
    subgraph Data
      TAM[08 TAM Builder] --> ICP[07 ICP Scoring]
      ICP --> ENR[06 Enrichment Router]
      ENR --> EML[09 Email Patterns]
      ENR --> TTL[10 Title Normalizer]
      TECH[11 Technographics] --> ICP
    end
    subgraph Signals
      SIG[01 Signal Engine]
      CH[02 Champion Tracker] --> SIG
      WV[03 Visitor De-anon] --> SIG
      HS[04 Hiring Signals] --> SIG
      SEC[05 SEC Watcher] --> SIG
    end
    subgraph Outbound
      ORC[14 Orchestrator] --> SCH[18 Send Scheduler]
      LINT[16 Copy QA] --> ORC
      SUP[17 Suppression] --> ORC
      SCH --> INF[12 Inbox Infrastructure]
      INF --> DEL[13 Deliverability Monitor]
      REP[15 Reply Classifier] --> ORC
      REP --> SUP
    end
    subgraph RevOps
      RTR[20 Lead Router]
      HYG[19 CRM Hygiene]
      PIPE[21 Pipeline Alerts]
    end
    subgraph Measurement
      ATT[22 Attribution Ledger]
      EXP[23 Experiment Harness]
      ECON[24 Unit Economics]
    end
    ENR --> ORC
    SIG --> ORC
    RES[25 Research Agent] --> ORC
    REP --> RTR
    RTR --> PIPE
    ORC --> ATT
    EXP --> ORC
    ATT --> ECON
```

## Suggested paths

| If you want to... | Build these, in order |
|---|---|
| Stand up outbound from zero | 12 → 17 → 16 → 18 → 13 → 15 |
| Stop wasting money on data | 08 → 07 → 06 → 09 |
| Move from lists to triggers | 04 → 02 → 01 → 14 |
| Fix a messy CRM | 19 → 10 → 20 → 21 |
| Prove what works | 23 → 22 → 24 |

## What's next

[docs/backlog.md](docs/backlog.md) lists 26 more builds that are specified but not written: competitor change monitors, PQL scoring, forecast models, meeting prep briefs, AI-search visibility tracking and more. Each has a scope and a definition of done, and many name a free data source. Pick one and open a PR. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Using this responsibly

These are engineering references, not a license to spam. Email, scraping and personal data are regulated (CAN-SPAM, GDPR, CASL, site terms of service). The outbound builds are designed around authentication, low volume per mailbox, honoring opt-outs and suppression. Keep it that way when you adapt them.

## License

[MIT](LICENSE)
