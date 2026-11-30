# Research Agent

Builds an account brief from public sources in which every line carries a verbatim quote and a citation, and throws out anything it cannot prove.

## What you get

- A source gatherer with an injectable fetcher that skips dead, blocked and empty pages instead of researching an error message
- Optional live fetching with `--live` (plain `urllib`): any manifest entry without a local `file` is downloaded from its `url`
- A rule-based claim extractor that needs no model: stated priorities, admitted pains, hiring signals and numbers
- A `generate=` hook where an LLM writes the claims instead
- A verifier that acts as the hallucination guardrail: quote must exist in the source, numbers must match, the quote must support the claim, the source must be recent
- A Markdown brief with numbered citations, plus the list of rejected claims and why

## Run it

```bash
python3 research_agent.py demo
python3 research_agent.py brief sample_data/sources.json --account "Acme" --today 2026-11-30
python3 research_agent.py brief my_sources.json --account "Acme" --live --user-agent "Your Name you@yourcompany.com"
python3 -m unittest
```

```
# Account brief: Acme (acme.example)
_2026-11-30 | 11 verified claims from 3 sources, 0 rejected_

## Stated priorities
- To support new customer acquisition, we plan to double the size of our outbound sales team in fiscal 2027. [1]
- Our top priority is getting speed to lead under five minutes for inbound. [2]

## Admitted pains
- And we still reconcile territories by hand in spreadsheets every quarter. [2]

## Sources
[1] Acme annual report, fiscal 2026 (10-K, 2026-09-15) https://investors.acme.example/10-k-2026

--- same sources, claims written by a (simulated) LLM, then verified ---
  KEPT      Plans to double the outbound sales team next fiscal year
  REJECTED  Recently signed a strategic partnership with Globex
            quote_not_in_source
  REJECTED  Net revenue retention reached 135%
            number_not_in_quote: 135
  REJECTED  The CEO is frustrated with the current CRM vendor and wants to switch
            claim_not_supported_by_quote
  REJECTED  Opening a new office in Lisbon
            stale_source: 1004 days old
```

The second half of the demo feeds the verifier six claims from a stand-in for a model. Two are honest. Four fail in the ways models usually fail: an invented quote, a real quote with a changed number, a real quote attached to an unrelated claim, and a true statement from a source that is years old.

### What is fixtures and what is live

- `demo` and the tests read only the five files in `sample_data/`. Nothing touches the network.
- `brief` without `--live` reads manifest entries that have a `file` key and lists the rest under "Not used".
- `brief --live` downloads entries that have no `file`. A manifest for a real account looks like this:

```json
[
  {"id": "careers", "type": "careers", "title": "Careers page", "url": "https://company.com/careers", "published": "2026-11-20"},
  {"id": "podcast", "type": "podcast", "title": "Show feed", "url": "https://show.example/feed.xml", "published": "2026-10-02"},
  {"id": "10k", "type": "10-K", "title": "Annual report", "url": "https://www.sec.gov/Archives/edgar/data/<cik>/<accession>/<doc>.htm", "published": "2026-02-14"}
]
```

- `published` is yours to supply: the fetcher does not guess dates, and an entry without one is skipped.
- SEC URLs are refused unless you pass `--user-agent` with your own name and contact, which SEC's fair-access policy requires. Nothing is hardcoded.
- Live mode is a plain GET of at most 2 MB. It does not render JavaScript, follow feeds to audio, or transcribe. RSS and Atom bodies (CDATA, escaped HTML) are flattened to text.
- The live path is tested with a fake `get`. It has not been run against every site you will meet: expect bot walls, which show up as "too little text".

## How it works

```mermaid
flowchart TD
    A[Source manifest:<br/>10-K, podcast, careers page] --> B[Fetch and strip to text]
    B -- fetch error or<br/>under 20 words --> X[Listed under Not used]
    B --> C{Claim generator}
    C -- default --> D[Rules: sentence matches a<br/>category pattern.<br/>Claim = the sentence]
    C -- generate= hook --> E[LLM writes claim + quote + source_id]
    D & E --> F[Verifier]
    F --> G{Quote verbatim in cited source?<br/>Numbers in claim also in quote?<br/>Claim words supported by quote?<br/>Source fresh for its type?}
    G -- any no --> R[Rejected with reasons]
    G -- all yes --> H[Deduplicate by quote]
    H --> I[Brief with numbered citations]
```

1. Each source is fetched, markup is stripped, and block boundaries are kept so a page heading never fuses with the paragraph after it.
2. The default generator is extractive. A sentence that matches a category pattern becomes a claim, and its quote is itself. It is less elegant than a model's summary, and it cannot be wrong about what the source said.
3. A generator you pass in returns `{text, quote, source_id, category}` per claim. That is the contract to put in your prompt.
4. The verifier checks the quote, the numbers, the support and the source date.
   - **Quote.** After normalizing whitespace, case and curly quotes, it must appear in the cited source on whole-token boundaries. A quote may not start or stop inside a word or number, so "retention was 11" does not match "retention was 112%".
   - **Numbers.** Every number in the claim must appear in the quote, in the same order. Number words are converted first ("one hundred thirty-five" is 135) and a minus sign is part of the number.
   - **Support.** At least half of the claim's content words must appear in the quote, and a claim with no content words is rejected.
   - **Date.** The source must be younger than the limit for its type and not dated in the future.
5. Rejected claims never reach the brief. They are returned with reasons so you can measure your prompt.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Guardrail | Deterministic checks, no second model | A model grading a model shares its blind spots. A substring check does not | You need paraphrase-level entailment: add an NLI or LLM check after these, never instead |
| Quote requirement | Every claim carries a verbatim quote of at least five words | It makes verification cheap and gives the rep something safe to reference | Never. This is the point of the build |
| Number check | Any number in the claim must be in its quote | Changed figures are the most damaging kind of error in outreach | Claims do arithmetic ("grew 20%" from two figures): compute it in code and cite both quotes |
| Support check | Half the claim's stemmed content words must be in the quote | Stops a real quote being used as cover for an invented claim | Too strict for your model's paraphrasing: lower `MIN_SUPPORT` and measure what slips through |
| Quote boundaries | Whole tokens only; a quote ending right before `%` or mid-number fails | A truncated quote is the easiest way to change a figure and still "match" | Never |
| Number order | Claim numbers must be a subsequence of the quote's numbers | Catches "3 of 10" becoming "10 of 3" | Your model legitimately reorders figures: drop the `numbers_reordered` check and accept the risk |
| Number words | Converted to digits before comparison; a lone "one" is ignored | "one hundred thirty-five percent" must not dodge the check, and "one of the largest" is not a quantity | You need "one" counted: remove the exception |
| Recency | Maximum age per source type | A careers page from last quarter describes a role that is filled | You research slow-moving industries: raise the limits |
| Thin pages | Under 20 words is treated as a failed fetch | Bot walls and cookie pages return 200 with no content | Sources are legitimately short: lower the floor |
| Default generator | Rules, extractive | Free, deterministic, and good enough to brief a rep | You want synthesis across sources: use the hook |

## Free stack and data sources

- **10-K and 10-Q text** from SEC EDGAR (build 05 finds and fetches them)
- **Podcast transcripts**: many shows publish them. For those that do not, run a local open-source speech-to-text model on the audio from the public RSS feed
- **Careers pages and job descriptions** (build 04 fetches the structured version)
- **Company blog, changelog, press page and engineering blog** via RSS
- **Earnings-call prepared remarks** on investor-relations pages
- **A local model** through any runner that exposes an HTTP endpoint works with the `generate=` hook at no API cost

To plug in a model, write a function that takes the list of `Source` objects, sends their text with instructions to return claims as JSON with an exact quote for each, and returns the parsed list.

## Take it to production

- Cache fetched text by URL and content hash. Re-verify the brief when a source changes.
- Log acceptance rate per prompt version. A drop means the prompt or the model changed behavior.
- Store briefs on the CRM account with the citations intact, and show the quote on hover.
- Run research when a signal fires (build 01), not on every account in the CRM.
- Respect `robots.txt` and site terms. Fetch once, cache, and identify your client.

## Failure modes

- **True quote, wrong company.** A podcast guest describing a previous employer passes every check here. Keep speaker and context in the source metadata and review briefs for tier-1 accounts.
- **Quote out of context.** "We do not plan to expand into Europe" contains "expand into Europe". Require the quote to be a full sentence, and check for negation near it.
- **Risk-factor boilerplate.** 10-K risk sections list problems the company may not have. Treat `pain` claims from risk factors as weaker than ones a person said out loud.
- **Numbers the parser does not read.** "A dozen", "half", "double", fractions and ranges written in words are not converted. Negation is not handled either.
- **Abbreviations at sentence ends.** The splitter does not break after "U.S.", "vs.", "Corp.", "Co." or "Ltd.", so two sentences can merge when one ends with them. Merged sentences still verify; they are just longer.
- **Over-rejection.** A strict verifier with a loose model throws away most claims. That is the correct failure direction, but track it.
- **Prompt injection.** Fetched pages are untrusted input to your model. The verifier limits the damage to claims that are quotable from the page, but never let page text change the agent's instructions or tools.

## Extend it

- Sentence-level negation and hedging detection ("may", "could", "do not")
- Corroboration score: the same point made in two independent sources
- A talking-points step that maps verified pains to your product's use cases
- Section-aware 10-K parsing so each claim records which item it came from
