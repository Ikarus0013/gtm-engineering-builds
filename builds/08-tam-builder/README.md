# TAM Builder

Turns a messy company universe into a ranked target account list, and tells you whether you have enough contacts, reps and sending capacity to work it.

## What you get

- Domain normalisation and dedupe, so `https://www.Acme.example/` and `acme.example` are one account
- ICP filters with a count of how many companies failed each one
- Exclusion lists (customers, competitors, do-not-contact, open opportunities) with a reason per removal
- Lookalike ranking: every remaining account scored by similarity to your best customers, with the nearest customer named
- Coverage math: contacts found against personas needed, months for reps to work the list, months of sending runway

## Run it

```bash
python3 tam_builder.py demo
python3 tam_builder.py build sample_data/universe.csv \
    --customers sample_data/customers.csv --exclusions sample_data/exclusions.csv --out tam.csv
python3 -m unittest
```

```
universe 61 rows  -1 duplicates  -38 outside ICP {'employees': 14, 'industry': 21, 'region': 3}  -7 excluded {'customer': 4, 'dnc': 2, 'open_opp': 1}  = TAM 15 accounts
lookalike seed (best customers by ARR): dunder.example, globex.example, initech.example, tyrell.example

domain                 score  tier  looks like           industry    emp   tech
goliath.example         74.5  1     dunder.example       saas         401  hubspot|marketo|salesforce
zenith.example          64.2  1     initech.example      saas         104  gong|segment
yoyodyne.example        56.3  2     globex.example       fintech      226  hubspot|outreach|zendesk

Whole TAM: 15 accounts, 32/45 contacts (71% coverage), 2 accounts with none
  rep capacity 16 accounts/month -> 0.9 months to work every account once
  sending runway 0.3 months on found contacts, 0.4 at full coverage
```

The sample numbers are tiny on purpose. The last two lines are the ones that matter at real scale: a TAM that two reps exhaust in a month is a strategy problem, not a list problem.

## How it works

```mermaid
flowchart TD
    A[Company universe CSV] --> B[Normalise domains, dedupe]
    B --> C{Passes ICP filters?}
    C -- no --> C1[Count by failed filter]
    C -- yes --> D{On an exclusion list?}
    X[Customers, competitors,<br/>DNC, open opps] --> D
    D -- yes --> D1[Count by reason]
    D -- no --> E[Similarity to each best customer]
    S[Best customers by ARR] --> E
    E --> F[Lookalike score = mean of top-k similarities]
    F --> G[Ranked, tiered TAM]
    G --> H[Coverage math:<br/>contacts, rep capacity, send runway]
```

1. **Normalise and dedupe** on the registered domain. The first row for a domain wins.
2. **ICP filters** are hard gates: industry, employee range, region. The first failed filter is recorded so you can see which rule is shrinking the market.
3. **Exclusions** are matched on the normalised domain. Every customer is excluded automatically, and "customer" overrides any other reason.
4. **Lookalike seed.** The top N customers by ARR that exist in the universe (so their attributes are known).
5. **Similarity** between two companies is a weighted sum of: same industry (0 or 1), headcount closeness on a log scale (a 10x gap scores 0), Jaccard overlap of tech stacks, same region (0 or 1).
6. **Lookalike score** is the mean similarity to the `top_k` nearest best customers, times 100. Using the nearest few rather than the average of all lets you have more than one kind of good customer.
7. **Coverage.** Contacts found are capped at the personas you need per account. Runway is `contacts × steps / monthly sends`.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Account key | Normalised domain | The only identifier that survives across data sources | You sell to subsidiaries or franchises: add a parent-account map |
| Filters vs scores | ICP attributes are hard filters, lookalike is the ranking | Filters define who you are allowed to sell to, the score decides order | You want soft ICP fit: rank with the scorecard from build 07 instead |
| Lookalike seed | Top N customers by ARR | ARR is in every CRM and roughly tracks "customers we want more of" | You have retention or NRR data: seed on high-NRR customers, not just large ones |
| Similarity | Hand-weighted mix of four features | Explainable, and works with a seed of five customers | You have hundreds of customers: fit weights, or use the fitted scorecard from build 07 |
| Aggregation | Mean of top-k nearest customers | An account close to one cluster of customers should not be penalised for being far from another | Your customers are homogeneous: similarity to the centroid is simpler |
| Size distance | Log10 of headcount | 50 vs 100 employees is a bigger difference than 5,000 vs 5,050 | You segment strictly by band: compare bands instead |
| Exclusion order | ICP filter first, then exclusions | Keeps the exclusion counts about accounts you would otherwise target | You need an audit of every excluded domain: run exclusions first |
| Coverage cap | Contacts counted up to personas needed | Ten contacts at one account do not make up for zero at another | You run deep multi-threading: raise `personas_per_account` |

## Free stack and data sources

- **Universe:** SEC EDGAR company list, Wikidata, Companies House (UK) and other open registries, Common Crawl domain lists, public directories of marketplaces and review sites, GitHub organisations, conference sponsor and exhibitor lists
- **Tech stack:** build 11 over each domain
- **Headcount and industry:** company websites and public filings
- **Customers and open opportunities:** your CRM export
- **Do-not-contact:** the suppression service in build 17

## Take it to production

- Rebuild weekly. A TAM is a query, not a spreadsheet: the output should be reproducible from inputs plus config.
- Keep the config in version control so ICP changes are visible and reversible.
- Write tier and `looks_like` to the CRM account. Reps use "looks like Dunder" as an opening line.
- Track TAM over time: accounts added, removed, and why. A shrinking tier 1 is an early warning.
- Feed coverage gaps to the enrichment waterfall (build 06): accounts with zero contacts first.

## Failure modes

- **Garbage universe.** Dead companies, parked domains and duplicates under different domains inflate the count. Check that the domain resolves and has MX records before counting it.
- **Seed bias.** Seeding on your current customers finds more of the same. If you are moving upmarket, the lookalike score works against you.
- **Stale exclusions.** An open opportunity from an export two weeks old gets a cold email. Pull exclusions at send time too.
- **Subsidiaries.** Excluding `bigco.example` does not exclude `bigco-labs.example`. Maintain a parent map for strategic accounts.
- **Coverage theatre.** 71% contact coverage means little if the contacts are the wrong personas. Count contacts per persona, not per account.
- **Double counting capacity.** Rep capacity and send capacity are separate limits. The lower one sets the pace.

## Extend it

- Contacts per persona using the title normaliser (build 10)
- A parent/child account hierarchy and exclusion by parent
- Whitespace analysis: which segments have many lookalikes and few customers
- TAM diff between two runs, posted to Slack
- A dollar TAM: accounts × expected ACV per segment
