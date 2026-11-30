# Title Normalizer

Turns free-text job titles into a seniority, a function and a buying persona, so lists can be segmented, routed and sequenced without anyone reading titles by hand.

## What you get

- A rules engine that maps titles to seniority (`c_level`, `vp`, `head`, `director`, `manager`, `ic`, `entry`, `founder`) and to one or more of 17 functions
- Abbreviation expansion (`Sr. Dir, Rev Ops`, `CRO`, `V.P.`), noise stripping (regions, pronouns, "at Company"), and basic German, French, Spanish, Portuguese, Dutch and Italian titles
- Trap handling: `Assistant to the VP of Sales` is not a VP, `Sales Engineer` is not sales, `Product Manager` is not a manager
- A persona layer driven by a JSON file, so "who is the economic buyer" is config, not code
- A confidence score, an unmatched bucket, and a batch mode whose coverage report tells you which rules to add next

## Run it

```bash
python3 title_normalizer.py demo
python3 title_normalizer.py classify "Sr. Dir, Rev Ops (EMEA)"
python3 title_normalizer.py batch sample_data/titles.csv --out classified.csv
python3 -m unittest
```

```
title                                       seniority function                  persona             conf
VP Sales & Marketing                        vp        sales (+marketing)        economic_buyer      0.8
Sr. Dir, Rev Ops                            director  revops                    champion            0.9
Sales Engineer                              ic        sales_engineering         end_user            0.9
Assistant to the VP of Sales                ic        admin                     not_relevant        0.9
Leiterin Vertrieb                           head      sales                     champion            0.81
Marketing                                   ic        marketing                 end_user            0.6
Chief Happiness Wizard                      unknown   unknown                   unknown             0.0

50 titles: 94% fully matched, 2% partial, 4% unmatched
unmatched (add rules for these first): ['Ninja', 'Chief Happiness Wizard']
```

## How it works

```mermaid
flowchart TD
    A[Raw title] --> B[Clean: lowercase, fold accents,<br/>drop brackets and 'at Company']
    B --> C[Expand abbreviations<br/>vp, sr, cro, revops]
    C --> D[Translate known non-English phrases]
    D --> E[Function: longest phrase first,<br/>mask matched words]
    D --> F[Seniority: mask IC roles,<br/>then first matching rule]
    E --> G{admin phrase found?}
    G -- yes --> H[Function = admin only]
    G -- no --> I[Functions in order of appearance]
    F --> J[Confidence from what matched]
    H --> J
    I --> J
    J --> K[Persona: first matching rule in personas.json]
```

1. **Clean.** Accents are folded, bracketed text is dropped, everything after ` at ` or ` @ ` is cut, `&`, `/` and `+` become `and`.
2. **Expand.** Tokens like `svp`, `sr`, `cro`, `ae`, `revops` are replaced with their long form, so every later rule works on one vocabulary. `it` is expanded to "information technology" only when the raw title wrote `IT` in capitals or the title does not read like a sentence.
3. **Translate.** A small phrase table turns `leiterin vertrieb` into `head of sales`. Translated titles lose 10% confidence.
4. **Function.** Phrases are tried longest first, and each match masks its words. `sales engineer` is consumed before `sales` can match. Functions are returned in the order they appear, so the first one is the primary.
5. **Seniority.** Known individual-contributor roles that contain rank words (`account manager`, `account executive`, `product owner`, `lead generation`) are masked first. Then an ordered rule list runs and the first hit wins: assistant traps, interns, founders, chief-of-staff, C-level, VP, director, head, manager, IC.
6. **Confidence.** 0.9 with seniority and one function, 0.8 with several functions, 0.6 with a function but no rank (defaults to IC), 0.5 with a rank only, 0 otherwise.
7. **Persona.** `personas.json` is an ordered list of `{persona, functions, seniority}` rules. A title matches when any of its functions is listed.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Rules, not a model | Ordered regex and phrase tables | Deterministic, free, fast over millions of rows, and every wrong answer can be traced to one rule | The unmatched bucket stays above about 5% after tuning: send only that bucket to an LLM and cache the answers as new rules |
| Longest phrase first with masking | `sales engineer` beats `sales` | Removes the whole class of substring false positives without negative lookaheads everywhere | Never, this is the core trick |
| `head` as its own level | Separate from `director` and `vp` | "Head of" is the top of the function at a startup and mid-level at an enterprise. Keeping it separate lets the persona config decide | You have company size: map `head` to `vp` under 200 employees, `director` above |
| `managing director` = `c_level` | Treated as the top executive | True for most European companies | You sell to banks and consultancies, where it is a rank: move it to `director` |
| Functionless rank | `Vice President` scores 0.5 with function unknown | Half an answer is still useful for seniority filters | You need precision: drop anything below 0.8 |
| Admin trap | Any assistant phrase overrides everything else | The most damaging error in outbound is treating an assistant as the executive | You deliberately target executive assistants: add an `admin` persona |
| Persona as config | First matching rule in a JSON list | Personas differ per product. The classifier should not | You sell several products: keep one persona file per product |
| Multilingual scope | A few dozen high-frequency phrases | Covers common DACH, French, Iberian, Dutch and Italian titles without pretending to be a translator | A market matters to you: extend `TRANSLATE` from its unmatched report |

## Free stack and data sources

- **Your own CRM contact export** is the best test set. Run `batch`, read the unmatched list, add rules, repeat.
- **Public job postings** (Greenhouse, Lever and Ashby boards expose public JSON) show how real companies phrase titles.
- No external service is needed at run time.

## Take it to production

- Run on every new contact and on any title change. Write `seniority`, `function` and `persona` to their own CRM fields and keep the raw title untouched.
- Version the rules. Re-run the whole base after a rules change and diff the result before writing back.
- Review the `top_unmatched` and `top_partial` lists monthly. Ten new rules usually cover most of what is left.
- Keep a hand-labelled set of a few hundred of your own titles as a regression test, and add every reported misclassification to it.

## Failure modes

- **Title inflation and deflation.** A "VP" at a five-person startup and at a bank are different buyers. Combine with company size before routing.
- **Ambiguous abbreviations.** `CPO` is product, people or procurement. `CCO` is commercial, customer or compliance. `MD` may be a physician. This build picks the most common B2B reading. Check your own data.
- **Stacked roles.** "Founder, CEO & Head of Sales" returns several functions. The primary is the first in the title, which is not always the one you care about.
- **Creative titles.** "Chief Happiness Wizard" correctly lands in unmatched. Resist adding rules for one-offs.
- **Stale titles.** The best classifier cannot fix a title that is two jobs old. Pair with job-change tracking (build 02).
- **Language coverage.** Anything outside the phrase table falls to unmatched or partial, which is the right failure, but watch the rate per region.

## Extend it

- Company-size-aware seniority (`head` and `vp` adjusted by headcount)
- A department-size estimate from counts of titles per function at an account
- An LLM fallback for the unmatched bucket that proposes new rules for human review
- A labelled regression set with precision and recall per class
- Buying-committee completeness per account: which personas are still missing
