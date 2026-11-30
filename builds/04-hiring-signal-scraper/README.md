# Hiring Signal Scraper

Reads the public job boards of your target accounts and tells you who just started hiring for the team you sell to, and which tools their job descriptions name.

## What you get

- Parsers for the public, key-free job-board JSON of Greenhouse, Lever and Ashby, normalized into one job shape
- Title classification into function (revops, sales, marketing, data, ...) and seniority (IC to C-level)
- Tool extraction from descriptions: a technographic signal that no website scan can see
- A SQLite snapshot store that diffs each scan against history
- Signals: `new_reqs`, `hiring_spike`, `first_hire_in_function`, `leadership_hire`, `tool_mentioned`, `reqs_pulled`

## Run it

```bash
python3 hiring_signals.py demo
python3 hiring_signals.py scan sample_data/watchlist.csv --fixtures sample_data/week1 --db /tmp/hiring.db
python3 hiring_signals.py scan my_watchlist.csv --live --watch-tools Salesforce,Outreach
python3 -m unittest
```

```
week1 (2026-11-23)
  acme.example        baseline                                  3 open reqs recorded
week2 (2026-11-30)
  acme.example        leadership_hire         sales             VP of Sales
  acme.example        tool_mentioned          revops            Clay in 'Revenue Operations Manager'
  acme.example        hiring_spike            sales             4 new reqs: Account Executive, Enterprise; SDR; SDR Manager; VP of Sales
  acme.example        first_hire_in_function  revops            Revenue Operations Manager
  northwind.example   new_reqs                marketing         1 new: Content Marketing Lead
  globex.example      reqs_pulled                               4 of 5 reqs closed at once (filled, or a freeze)

open reqs by function
  acme.example        {'sales': 5, 'revops': 1, 'product': 1, 'engineering': 1}
```

The watchlist is a CSV of `domain,ats,token`. The token is the company's slug in its job-board URL: `boards.greenhouse.io/<token>`, `jobs.lever.co/<token>`, `jobs.ashbyhq.com/<token>`.

## How it works

```mermaid
flowchart TD
    A[Watchlist: domain, ATS, token] --> B[Fetch public board JSON<br/>live or fixture]
    B -- error --> X[fetch_failed signal,<br/>history untouched]
    B --> C[Parse per ATS into one job shape]
    C --> D[Classify title: function + seniority]
    D --> E[Extract tools from description]
    E --> F{First scan for<br/>this company?}
    F -- yes --> G[Store as baseline, no signals]
    F -- no --> H[Diff against stored job ids]
    H --> I[New reqs by function]
    H --> J[Closed reqs]
    I --> K[Signals: spike, first hire,<br/>leadership, tool mention]
    J --> L[Signal: reqs pulled]
    K & L --> M[(SQLite: first_seen, last_seen, closed_on)]
```

1. Each ATS has one public URL pattern. The fetcher is injected, so the demo and tests read fixtures and `--live` uses `urllib`.
2. Titles are matched against ordered regex lists. Order matters: "Sales Operations" has to hit `revops` before the generic `sales` pattern sees it.
3. Tools are matched with boundaries on both sides so "Segmentation" is not Segment and "Snowflake-like" is not Snowflake. Names that are also ordinary words (Outreach, Clay, Segment, Apollo, Gong, Looker, Stripe, Intercom) must be capitalized and not open a sentence, so "cold outreach" does not fire. That trades a few missed mentions for far fewer false ones.
4. The first scan of a company only records a baseline, even when the board is empty. Otherwise every existing req would be reported as new.
5. New reqs are grouped by function. Three or more in one diff is a spike. A function never seen at that company before is a first hire, which often means a team is being founded and tooling is about to be chosen.
6. If at least three reqs and half the board disappear at once, that is `reqs_pulled`: either a hiring freeze or a batch fill. Both change how you approach the account.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Sources | The three ATSs with open JSON endpoints | No key, no scraping, stable shape, and they cover a large share of venture-backed companies | Targets use Workday or a custom page: add a parser per source behind the same job shape |
| Identity | ATS job id | Titles get edited and reposted. Ids survive edits | A company reposts stale reqs under new ids to look fresh: also dedupe on title + location |
| Baseline | First scan emits nothing | Avoids a flood of false "new" signals when you add an account | You want the starting picture: read `open_by_function()` |
| Classification | Ordered regex on the title only | Transparent, testable, fast. Descriptions are too noisy for function | Titles are creative ("Revenue Wizard"): add an LLM fallback for `other` only |
| Spike rule | ≥ 3 new reqs in a function per diff | Absolute counts are easy to explain to a rep | Large enterprises always trip it: use growth versus the company's own open-req baseline |
| Failed fetch | Reported, history left alone | A 404 from a renamed board must not read as "all reqs closed" | Three failures in a row: flag the token for a human to re-find |
| Tool list | A fixed dictionary plus a watch list | Free-text extraction invents tools. A list you own does not | You sell into a niche stack: replace `TOOLS` with your competitors and complements |

## Free stack and data sources

All three endpoints are public and need no key:

- **Greenhouse**: `https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true`
- **Lever**: `https://api.lever.co/v0/postings/{token}?mode=json`
- **Ashby**: `https://api.ashbyhq.com/posting-api/job-board/{token}`

To find a company's ATS and token, open its careers page and look at where the "Apply" links point. Other free sources that fit the same job shape: the monthly Hacker News "Who is hiring" thread, `schema.org/JobPosting` JSON-LD embedded in careers pages, and public-sector job feeds.

## Take it to production

- Scan daily with a file-backed `--db`. Daily diffs keep spikes tied to a date.
- Be polite: one request per company per day, a real `User-Agent`, and backoff on 429.
- Emit `hiring_spike` and `tool_mentioned` as events into the signal engine (build 01).
- Use the first-hire and leadership signals as sequence triggers, with the job title quoted in the opener.
- Keep the function and tool dictionaries in config and review the `other` bucket monthly.

## Failure modes

- **Evergreen reqs.** Some companies leave "Account Executive" open permanently. A req that has been open for 200 days is not a signal. Use `first_seen`.
- **Reposts.** Closing and reopening a req under a new id looks like a new hire. Dedupe on title and location within 30 days.
- **Token drift.** Companies switch ATS or rename their board. That shows up as `fetch_failed`, not as silence.
- **Agencies and subsidiaries.** One board can list roles for several brands. Check the department before attributing.
- **Terms of use.** These endpoints are published for job listings to be displayed. Keep request volume low and do not republish descriptions wholesale.

## Extend it

- Age-based signals: reqs open more than 90 days (pain) or closed within 14 (urgency)
- Location expansion: first req in a new country
- Extract team size and quota hints from descriptions ("team of 8 SDRs")
- Auto-discover the ATS and token from a company's careers page
