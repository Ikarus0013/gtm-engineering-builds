# CRM Hygiene Pipeline

Finds duplicate accounts and contacts, matches leads to the account they belong to, and scores how stale every contact is, then hands you a merge plan to review instead of touching your data.

## What you get

- Normalizers for company names (legal suffixes, `&` vs `and`, leading "The"), domains (scheme, `www`, paths) and emails (case, plus-tags)
- A generic **block, compare, union** deduper built on `difflib`, used for both accounts and contacts, with the evidence for every match
- Survivorship rules that produce a field-by-field **merge plan** (dry run, never destructive)
- Lead-to-account matching: domain first, fuzzy company name second, free-mail aware, with a `review` bucket for ambiguous cases
- A freshness score per record with `keep`, `reverify` or `archive` recommendations

## Run it

```bash
python3 crm_hygiene.py demo
python3 crm_hygiene.py run sample_data/accounts.csv sample_data/contacts.csv sample_data/leads.csv --today 2026-06-01 --json
python3 -m unittest
```

```
ACCOUNT merge A002 -> A001   [A001~A002 same domain (1.0)]
    industry = 'Industrial Automation' (from A002)
    employees = '420' (from A002)
ACCOUNT merge A004 -> A003   [A003~A004 similar name (0.97)]
CONTACT merge C004 -> C003   [C003~C004 same company, similar name (0.95)]
    phone = '+1 212 555 0144' (from C004)
CONTACT repoint C015: account A010 -> A009

LEAD L001 -> A001       domain               1.0
LEAD L003 -> A008       fuzzy_name_freemail  1.0
LEAD L006 -> -          unmatched            0.48

STALE C007 freshness=2   archive   965d since activity
STALE C009 freshness=25  reverify  44d since activity, job_changed

summary: {"accounts": 12, "duplicate_accounts": 3, "contacts": 15, "duplicate_contacts": 2, ...}
```

The sample data contains traps on purpose: `Stark Analytics` and `Stork Analytics` are different companies on different domains, and two people called Ines on a free-mail domain are two people. Neither pair is merged.

## How it works

```mermaid
flowchart TD
    A[Accounts] --> N1[Normalize name + domain]
    C[Contacts] --> N2[Normalize email + name]
    N1 --> B1[Block: same domain,<br/>same first 4 letters]
    N2 --> B2[Block: same email,<br/>same company domain, same account]
    B1 --> S1[Score pairs:<br/>domain match or name similarity]
    B2 --> S2[Score pairs:<br/>email match or name similarity]
    S1 --> U[Union-find clusters]
    S2 --> U
    U --> M[Merge plan:<br/>oldest is master,<br/>newest non-empty value per field]
    M --> L[Match leads against all accounts,<br/>attach to the surviving master]
    C --> D[Freshness decay score]
    L --> R[Report + JSON plan]
    D --> R
```

1. **Normalize.** `Acme Robotics Inc.` and `ACME Robotics` both become `acme robotics`. `https://www.acme.example/about` becomes `acme.example`.
2. **Block.** Comparing every record to every other is quadratic. Records are only compared when they share a cheap key: the same domain or the same first four letters of the normalized name.
3. **Score.** Same domain is a match (1.0), unless it is a free-mail domain, which identifies nobody. Otherwise the score is the `difflib` ratio of the normalized names, with a penalty when both records have *different* known domains.
4. **Cluster.** Pairs above the threshold are joined with union-find, so A~B and B~C put all three in one group.
5. **Plan the merge.** The oldest record is the master, because integrations and reports already point at its ID. Each field takes the value from the most recently updated record that has one. Timestamps take the latest value. Contacts whose account is being merged away are re-pointed at the master, whether or not the contact is itself a duplicate (`contact_repoints` in the plan). A record with no `created_at` never becomes master.
6. **Match leads.** Leads are compared against every account, including the ones being merged away, because a merged account's domain and name still identify the company; the match is then attached to the master. A corporate email domain that maps to exactly one surviving account wins. Otherwise the company name is fuzzy-matched. If the best two candidates are within a small margin, the lead goes to `review` rather than to a guess.
7. **Score staleness.** Contacts only in the pipeline; `decay()` takes any record with a date if you want accounts too. Freshness halves every 180 days without activity. A bounce or a job change multiplies it by 0.3, an opt-out sets it to zero.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Destructiveness | Outputs a plan, changes nothing | A bad merge is very hard to undo in most CRMs, and trust in the tool dies with the first one | Never. Apply plans through a separate, logged step |
| Matching | Deterministic rules plus `difflib` similarity | Explainable: every merge carries the pair, the score and the reason | You have labeled pairs: train a classifier on the same features |
| Blocking | Domain and 4-letter name prefix | Cuts comparisons by orders of magnitude and catches most real duplicates | Names differ at the start ("The", typos): add a phonetic or sorted-token key |
| Different domains | Subtract 0.08 from name similarity | `Stark` and `Stork` on two domains are probably two companies | You sell to groups with many domains per company: map domains to a parent first |
| Master record | Oldest by `created_at` | Keeps the ID that integrations, reports and history already reference | Your CRM's merge keeps the record with the most activity: match its behavior |
| Field survivorship | Newest non-empty value, latest timestamp | Fresh data usually beats old data, and an empty field should never erase a filled one | Some sources are more trusted (billing system over form fill): rank by source |
| Free-mail leads | Never matched by domain, only by company name, and labeled | `gmail.com` is not a company | You are PLG-heavy: match free-mail users through product workspace data |
| Ambiguity | `review` bucket when the top two candidates are close | A wrong auto-match routes a lead to the wrong rep with no one noticing | Volume makes review impossible: route `review` to a queue with an SLA |
| Staleness | Exponential decay plus hard-signal multipliers | One number that is easy to threshold and explain | Decay speed differs by persona (SDRs change jobs faster than CFOs): set half-life per segment |

## Free stack and data sources

- **Your CRM export.** HubSpot, Salesforce, Pipedrive and Attio all export accounts, contacts and leads as CSV for free. Column names differ: rename to match the sample files.
- **Free-mail and disposable domain lists** are maintained as open lists on GitHub. Replace the short built-in set with one.
- **Legal suffix lists** per country are public (company registries). Extend `LEGAL_SUFFIXES` for the markets you sell in.
- **Job-change and bounce flags** come from builds 02 (champion tracker) and 13 (deliverability monitor).

## Take it to production

- Run nightly against a CRM export or warehouse copy. Write plans to a `merge_queue` table.
- Auto-apply only the highest-confidence class (same email, same domain with matching name) through the CRM's merge API. Send the rest to a review view.
- Log every applied merge with the plan that caused it. That log is your undo.
- Normalize on write as well: a form handler that lowercases emails and strips `www.` prevents most duplicates from being created.
- Run lead matching inline at lead creation, before routing (build 20), so the lead goes to the account owner.

## Failure modes

- **Shared domains.** Franchises, universities and holding companies have many accounts on one domain. The lead matcher sends multi-account domains to `review`; the deduper would merge them, so add those domains to an exclusion list.
- **Subsidiaries.** `Globex GmbH` and `Globex Logistics` may or may not be the same buyer. This build keeps them apart. Model a parent-child hierarchy instead of merging.
- **Raw values survive.** The plan keeps the newest raw value, which can be a URL with a path or an email with a plus-tag. Normalize when applying.
- **Common names.** Two "John Smith" contacts at one large company can be different people. Titles and phone numbers are worth adding to the contact score before auto-applying.
- **Archiving is not deleting.** Privacy law may require real deletion on request, and may also require keeping opt-out records so you never re-import the person. Keep a suppression entry (build 17) when you archive.

## Extend it

- Parent-child account hierarchy detection instead of merge for subsidiaries
- Phone and title similarity in the contact score
- A review UI: one row per plan with approve and reject
- Source-ranked survivorship (billing > product > enrichment > form)
- An optional LLM pass that only judges pairs in the 0.75 to 0.88 gray zone
