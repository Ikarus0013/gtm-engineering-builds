# SEC Filing Watcher

Watches the SEC filings of your public target accounts and turns executive changes, acquisitions, restructurings and stated priorities into rep-ready triggers, quoted from the filing itself.

## What you get

- A client for EDGAR's free submissions API, with an injectable fetcher and offline fixtures
- New-filing detection for 8-K, 10-K and 10-Q (and their amendments), each reported exactly once
- A map from 8-K item codes to GTM triggers, with a priority and a suggested play for each
- A keyword scanner that pulls the exact sentence where the company talks about AI, cost cutting, expansion, go-to-market, consolidation or modernization
- Appointment versus departure detection for item 5.02 executive changes

## Run it

```bash
python3 sec_watcher.py demo
python3 sec_watcher.py watch sample_data/watchlist.csv --fixtures sample_data --lookback 3650
python3 sec_watcher.py watch my_watchlist.csv --live --user-agent "Your Company you@yourdomain"
python3 -m unittest
```

```
[P3] Globex Corp        2026-11-28  8-K item 2.01  acquisition_completed
     play: Systems and teams are about to be merged: consolidation play
     consolidation: "The integration of Wonka systems, including customer relationship management and billing, is expected to be completed within twelve months."
[P3] Acme Holdings Inc  2026-11-26  8-K item 5.02  exec_change (appointment)
     play: Leadership change: new executives re-evaluate tools in their first 90 days
     expansion+go_to_market: "Ms. Quill will lead the Company's go-to-market organization and its expansion into new markets in Europe."
[P2] Initech Group      2026-11-29  10-K  annual_report
     go_to_market: "We depend on a small direct sales force and a limited pipeline of enterprise customers."

6 triggers; running again finds 0
```

The watchlist is a CSV of `cik,name,domain`. Find a company's CIK with EDGAR's company search, or from `https://www.sec.gov/files/company_tickers.json`. The sample companies and CIKs are made up.

`--live` requires `--user-agent`. The SEC's fair-access policy asks every automated client to identify itself with a company name and contact email, and blocks clients that do not. Use your own. Nothing is hardcoded here.

## How it works

```mermaid
flowchart TD
    A[Watchlist: CIK, name, domain] --> B[GET data.sec.gov/submissions/CIK##########.json]
    B --> C[Zip parallel arrays into filings]
    C --> D{8-K, 10-K or 10-Q,<br/>inside lookback,<br/>not seen before?}
    D -- no --> X[Skip]
    D -- yes --> E[(Mark accession as seen)]
    E --> F[Fetch primary document,<br/>strip to text]
    F --> G{Form}
    G -- 8-K --> H[Map item codes to triggers]
    G -- 10-K / 10-Q --> I[Periodic report trigger]
    H & I --> J[Scan text for initiative sentences]
    J --> K[Triggers sorted by priority, then recency]
```

1. One request per company returns its recent filings as parallel arrays (`form[i]`, `filingDate[i]`, `items[i]`). They are zipped into one dict per filing.
2. A filing is new if its accession number is not in the `seen` table and it was filed inside the lookback window. The window keeps the first run from replaying years of history.
3. For an 8-K, the `items` field is the signal. `5.02` is a director or officer change, `2.01` a completed acquisition, `2.05` a restructuring. Exhibit-only items such as `9.01` are ignored.
4. The primary document is fetched and stripped to text. If that fetch fails, the item-code trigger is still emitted without excerpts. The document is retried on the next runs (three attempts), and its quotes arrive as a `filing_excerpts` follow-up.
5. The scanner splits text into sentences and returns the first sentence matching each theme. If one sentence matches two themes they are merged.
6. For 5.02 the standard heading is removed first, because it contains both "Departure" and "Appointment" in every filing. Then verbs decide which one actually happened.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Source | The submissions JSON per company | One cheap request per account, structured, and includes item codes | You watch thousands of companies: poll EDGAR's "latest filings" Atom feed once and filter by CIK |
| What counts | 8-K, 10-K, 10-Q | 8-Ks are events, the periodic reports are strategy in the company's own words | You sell to investors or legal: add S-1, DEF 14A, 13D |
| Trigger logic | Item codes first, text second | Item codes are assigned by the filer and are unambiguous. Text is for color | Item 8.01 hides something you care about: add keyword rules for it |
| Excerpts | Verbatim sentences, one per theme | A rep can paste a quote. A summary can be wrong | You want summaries: put an LLM after this step and keep the quote as its citation |
| Dedupe | Accession number in SQLite | Unique per filing, and survives re-runs and overlapping windows | Never |
| Amendments | Treated as their base form and flagged | An 8-K/A often adds the detail (names, numbers) the original lacked | They are noise for you: filter on `amendment` |
| Rate limiting | Injected `pause`, 0.2 s when live | The SEC allows 10 requests per second and bans abusers by IP | You parallelize: use one shared limiter, not one per worker |

## Free stack and data sources

Everything here is free and needs no key:

- **Submissions API**: `https://data.sec.gov/submissions/CIK{10-digit CIK}.json`
- **Filing documents**: `https://www.sec.gov/Archives/edgar/data/{cik}/{accession without dashes}/{primaryDocument}`
- **Ticker and CIK list**: `https://www.sec.gov/files/company_tickers.json`
- **Full-text search** over filings since 2001: `https://efts.sec.gov/LatestSearch/` (useful for "which companies mention my competitor")
- **XBRL company facts** for revenue and headcount trends: `https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json`

Outside the US, comparable free registries exist: Companies House (UK), SEDAR+ (Canada) and ESEF filings (EU).

## Take it to production

- Run on a schedule during US market hours with a file-backed `--db`. Most 8-Ks land shortly after the close.
- Emit `exec_change` and `acquisition_completed` into the signal engine (build 01) and the champion tracker (build 02).
- Post P3 triggers to the account owner. Batch P1 and P2 into a weekly digest.
- Keep `ITEMS` and `INITIATIVES` in config. The themes should be the problems your product solves.
- Cache fetched documents. Filings never change after they are accepted, apart from amendments under a new accession number.

## Failure modes

- **Public companies only.** This covers SEC registrants. Private targets need other sources (builds 04 and 01).
- **Boilerplate matches.** Risk-factor language mentions "artificial intelligence" in almost every 10-K. Weight excerpts from MD&A and business sections above risk factors.
- **Subsidiaries.** Filings come from the parent. Map your account domains to the parent CIK deliberately.
- **Item 5.02 for directors.** Many 5.02 filings are board changes, not operating executives. Check the title before sequencing.
- **Missing User-Agent.** Requests without a proper one get HTTP 403 and repeated abuse gets the IP blocked for a while.

## Extend it

- Section-aware parsing of 10-Ks (Item 1, 1A, 7) with a diff against last year's text
- Extract names and titles from 5.02 filings and open contact records
- Poll the EDGAR Atom feed for near-real-time detection
- Pull revenue and employee counts from XBRL facts into the ICP model (build 07)
