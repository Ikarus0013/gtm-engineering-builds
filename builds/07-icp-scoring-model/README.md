# ICP Scoring Model

Scores accounts 0 to 100 against a scorecard you can read, then checks that scorecard against your closed-won and closed-lost history and proposes weights the data supports.

## What you get

- A JSON scorecard: firmographic and technographic attributes, each with a weight and a score per bucket
- A scorer that returns the score, an A/B/C/D tier, and the points earned per attribute, so every score can be explained to a rep
- A backtest: win rate and lift per tier, plus AUC computed by hand
- A weight-fitting step (weight of evidence) that turns win/loss history into a proposed scorecard
- A stable train/holdout split so the fitted scorecard is judged on deals it never saw

## Run it

```bash
python3 icp_scoring.py demo
python3 icp_scoring.py score sample_data/accounts.csv
python3 icp_scoring.py backtest sample_data/historical_deals.csv
python3 icp_scoring.py fit sample_data/historical_deals.csv > fitted_config.json
python3 -m unittest
```

```
prospect005.example     70.0  tier A
    region         na                      25.0 / 25.0
    industry       saas                    20.0 / 20.0
    employees      51-500                  12.0 / 20.0
    ...

Hand-set scorecard, all history: 600 deals, base win rate 42.8%, AUC 0.688
  tier  deals  won  win_rate  lift
  A     124    80   64.5%     1.51x
  B     282    129  45.7%     1.07x
  C     175    45   25.7%     0.6x
  D     19     3    15.8%     0.37x

Weights: hand-set vs fitted on 430 training deals
  attribute       hand   fitted  IV
  industry          20    28.4  0.5
  employees         20    25.0  0.342
  region            25     8.6  0.076
  hiring_sales       5    11.2  0.184

Holdout (170 deals the fit never saw): hand-set AUC 0.682, fitted AUC 0.699
```

The sample scorecard carries two beliefs the synthetic history does not support: that region matters a lot and that bigger companies are better. The fit finds both. The holdout gain is small, which is the usual outcome: a sensible hand-set scorecard is hard to beat by much, and the value of the fit is mostly in showing which beliefs are wrong.

## How it works

```mermaid
flowchart TD
    A[Account row] --> B[Bucket each attribute<br/>category, size band, tech set]
    C[icp_config.json<br/>weights + bucket scores] --> D
    B --> D[Points = weight × bucket score<br/>normalised to 100]
    D --> E[Score, tier, explanation]
    H[Closed-won / closed-lost history] --> I[Stable hash split]
    I -- train 70% --> J[Weight of evidence per bucket]
    J --> K[Fitted scorecard]
    I -- holdout 30% --> L[Backtest: win rate by tier, lift, AUC]
    C --> L
    K --> L
```

1. **Bucket.** Categories are lowercased, employee counts fall into bands, tech is a `|`-separated set.
2. **Score.** Each attribute contributes `weight × bucket_score`. Weights are normalised, so they do not need to sum to 100.
3. **Tier.** Thresholds in the config map the score to A, B, C or D.
4. **Backtest.** Score every historical deal. Win rate per tier should fall from A to D. AUC is the probability that a random won deal outscores a random lost one (0.5 is a coin flip).
5. **Fit.** For each bucket, weight of evidence is `ln(share of wins in bucket / share of losses in bucket)`. Bucket scores are WoE rescaled to 0..1 inside the attribute, and the attribute weight is its WoE spread. The weighted sum is then a naive-Bayes log-odds score on the same 0 to 100 scale as the hand-set card.
6. **Compare on holdout.** Fit on 70% of deals, compare both scorecards on the other 30%.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Model form | Additive scorecard, not a black-box classifier | Reps and leadership need to see why an account is tier A, and the config is editable by RevOps | You have 5k+ labelled deals and a team to maintain a model: try logistic regression, keep the scorecard as the explanation layer |
| Weight fitting | Weight of evidence per bucket | Works on a few hundred deals, needs no libraries, and each number can be checked by hand | Attributes are strongly correlated (headcount and funding stage): WoE double counts, use regularised logistic regression |
| Smoothing | 0.5 pseudo-count per bucket | A bucket with 3 wins and 0 losses should not get infinite evidence | Buckets are tiny: merge them instead of raising the smoothing |
| Validation | Hash-based 70/30 split on domain | The split is stable across runs and no account lands on both sides | You have enough history: split by time (fit on last year, test on this year), which is closer to real use |
| Metric | AUC plus win rate and lift per tier | AUC ranks the whole list; tier lift is what the sales team will feel | You only work the top N accounts: measure precision in the top N |
| Unknown values | Scored with the attribute's `default` | Missing data is common and should not crash or silently score as zero unless you say so | Missingness is itself predictive: give `unknown` its own score |
| Tiers | Fixed thresholds in config; `fit` moves them so each tier keeps the share of deals it had under the hand-set card | Fitted scores sit on a different scale, so old cut-offs would silently resize every tier | You want tier A to be a fixed share of the TAM: set thresholds by percentile of the scored universe |

## Free stack and data sources

- **Your CRM export** is the main input: closed-won and closed-lost opportunities with the account fields at the time the deal opened
- **Technographics** from build 11 (HTML, headers and DNS fingerprints)
- **Hiring signals** from public job boards (build 04)
- **Headcount and industry** from company websites, Wikidata, or SEC EDGAR filings for public companies
- **Funding stage** from press releases and company news pages

## Take it to production

- Store the config in version control. Every weight change is a reviewed commit with the backtest output in the description.
- Score on a schedule and write `score`, `tier` and the top three reasons to the CRM account record.
- Snapshot account attributes when an opportunity opens. Fitting on today's attributes for a deal won two years ago leaks the future (the customer grew because they bought).
- Re-run the backtest quarterly. Alert when tier A win rate drops toward tier B.
- Track score-to-meeting and score-to-pipeline too. Closed-won is a slow label.

## Failure modes

- **Selection bias.** History only contains accounts sales chose to work. The model learns who wins among pursued accounts, not who would win in the whole market. Run a small random-outreach holdout to check.
- **Small samples.** With under about 200 deals the fitted weights are mostly noise. In this repo's sample the fit lost to the hand-set card at 225 training deals and only edged ahead at 430.
- **Overfitting the buckets.** Many buckets with few deals each will show strong, fake evidence. Merge buckets until each has at least 20 to 30 deals.
- **Leakage.** Attributes updated after the sale (seats, tools they installed because of you) make the backtest look far better than reality.
- **Correlated attributes.** WoE adds evidence as if attributes were independent. Two proxies for company size count twice.
- **Fit is not intent.** A perfect-fit account with no trigger is still a cold account. Combine with signals (build 01).

## Extend it

- Negative attributes that subtract points (existing competitor contract, recent layoffs)
- Per-segment scorecards (SMB and enterprise rarely share weights)
- Time-based split and a drift report between quarters
- Percentile-based tiers that keep tier A at a fixed share of the TAM
- An LLM step that turns the `why` list into one sentence for the rep
