---
name: gtm-builds
description: Run the GTM engineering reference builds in this repo on the user's own data. Use when the user asks to audit a sending domain's SPF/DKIM/DMARC, guess or check an email pattern, detect a company's tech stack, scan job boards for hiring signals, score or tier accounts against an ICP, build a TAM list, normalize job titles, lint an outbound sequence, classify email replies, size outbound infrastructure, calculate sample size or read out an A/B test, model outbound unit economics, dedupe a CRM export, route leads, or build an account research brief.
---

# GTM builds

Every build is a self-contained Python file under `builds/NN-name/`. Standard library only: run with `python3`, never install anything. Run commands from inside the build's folder.

## Before running

1. Read the build's `README.md` for the input format. Each `sample_data/` folder shows the exact CSV or JSON shape expected.
2. If the user's file has different column names, write a converted copy to a temp folder. Do not edit the user's original and do not edit `sample_data/`.
3. `demo` always works offline and is the fastest way to show what a build does.
4. `--live` makes real network requests to free public endpoints. Only use it when the user asked about a real domain or company, and say that you are doing so.

## Pick the build

| The user wants to... | Command (inside the build folder) |
|---|---|
| Audit a domain's email authentication | `12-inbox-infrastructure-stack`: `python3 inbox_stack.py audit DOMAIN --live` |
| Size domains and mailboxes for a send volume | `12-inbox-infrastructure-stack`: `python3 inbox_stack.py plan --volume N --domain DOMAIN` |
| Guess someone's email address | `09-email-pattern-finder`: `python3 email_pattern_finder.py guess "First Last" DOMAIN [--known known.csv] [--live]` |
| See what tools a company uses | `11-technographic-detector`: `python3 tech_detector.py scan DOMAIN --live` |
| Find hiring signals | `04-hiring-signal-scraper`: `python3 hiring_signals.py scan watchlist.csv --live --db state.db` |
| Watch SEC filings | `05-sec-filing-watcher`: `python3 sec_watcher.py watch watchlist.csv --live --user-agent "NAME EMAIL"` (ask the user for the user-agent; never invent one) |
| Score accounts against an ICP | `07-icp-scoring-model`: `python3 icp_scoring.py score accounts.csv --config config.json` |
| Check whether the ICP predicts wins | `07-icp-scoring-model`: `python3 icp_scoring.py backtest deals.csv` |
| Build a target account list | `08-tam-builder`: `python3 tam_builder.py build universe.csv --customers c.csv --exclusions e.csv` |
| Clean up job titles | `10-title-normalizer`: `python3 title_normalizer.py batch contacts.csv --column title --out out.csv` |
| Enrich contacts at lowest cost | `06-waterfall-enrichment-router`: `python3 waterfall_router.py enrich contacts.csv --want email,phone` (demo providers are fakes; real ones must be wired in code) |
| Check a sequence before sending | `16-copy-qa-linter`: `python3 copy_linter.py lint sequence.json --contacts contacts.csv` |
| Check a list against do-not-contact | `17-suppression-service`: `python3 suppression.py check list.csv --db suppression.db` |
| Schedule sends within safe limits | `18-send-scheduler`: `python3 send_scheduler.py plan queue.csv mailboxes.json --start ISO_DATETIME` |
| Check mailbox and domain health | `13-deliverability-monitor`: `python3 deliverability_monitor.py check events.csv --today YYYY-MM-DD` |
| Classify replies | `15-reply-classifier`: `python3 reply_classifier.py classify replies.jsonl --today YYYY-MM-DD` |
| Dedupe a CRM export | `19-crm-hygiene-pipeline`: `python3 crm_hygiene.py run accounts.csv contacts.csv leads.csv` (dry run only; it never writes to a CRM) |
| Route inbound leads | `20-inbound-lead-router`: `python3 lead_router.py route config.json leads.csv --db router.db` |
| Find risky deals | `21-pipeline-hygiene-alerts`: `python3 pipeline_alerts.py scan opps.json durations.csv team.json` |
| Attribute pipeline to channels | `22-attribution-ledger`: `python3 attribution_ledger.py report FOLDER` (folder of touches, contacts, accounts, opportunities and costs CSVs) |
| Size an A/B test | `23-experiment-harness`: `python3 experiment_harness.py size --baseline 0.04 --lift 0.01` |
| Read out an A/B test | `23-experiment-harness`: `python3 experiment_harness.py readout experiment.json outcomes.csv` |
| Model cost per meeting | `24-outbound-unit-economics`: `python3 outbound_economics.py run assumptions.json --target-meetings N` |
| Research an account | `25-research-agent`: `python3 research_agent.py brief manifest.json --account NAME [--live]` |
| Score intent signals | `01-signal-detection-engine`: `python3 signal_engine.py score events.json` |
| Track champion job moves | `02-champion-tracker`: `python3 champion_tracker.py diff FOLDER` |
| Identify companies visiting a site | `03-website-visitor-deanonymizer`: `python3 visitor_deanon.py run FOLDER` |

Run `python3 <file>.py <subcommand> -h` for the exact flags. They are the source of truth if this table is out of date.

## Reporting results

- Say whether the result came from the user's data, sample data, or a live lookup.
- Carry over the build's caveats. For example, an email guess is a ranked guess with a confidence, not a verified address, and a tech-stack scan only sees what is public.
- These builds produce plans and reports. None of them sends email, writes to a CRM or contacts anyone. If the user asks for that, explain that the build's output is the input to their sending tool or CRM.
- Respect the suppression service: if the user has one, check lists against it before suggesting any outreach.
