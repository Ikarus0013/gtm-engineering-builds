# Champion Tracker

Watches the people who already liked your product, notices when they change jobs, and queues the right play with a warm path in.

## What you get

- A snapshot differ that separates real job moves from retitles, departures and plain data gaps
- Destination classification: open opportunity, prospect in CRM, new ICP account, existing customer, out of ICP, left the workforce
- Warm-path mapping: the teammate who owned the relationship, plus teammates who used to work at the new company
- A prioritized, idempotent trigger queue in SQLite with a ramp delay before outreach
- A churn-risk flag on the customer account the champion just left

## Run it

```bash
python3 champion_tracker.py demo
python3 champion_tracker.py diff sample_data --today 2026-12-30
python3 -m unittest
```

```
9 tracked contacts, 7 new triggers

[115] Ada Quill      prospect_open_opp  -> Tyrell, VP Revenue Operations
      act on 2026-11-30 | owner Priya (AE)
      play: Tell the opp owner today: a past champion just joined the buying account
      warm path: Mara (CSM) (CSM at acme.example)
[105] Bram Oduya     prospect_in_crm    -> Cyberdyne, VP Growth
      act on 2026-12-30 | owner Jonas (AE)
      warm path: Theo (AE) (AE at northwind.example)
      warm path: Jonas (AE) (worked at cyberdyne.example 2021-2024)
[ 35] Esme Larkin    left_workforce     -> (no current employer), -
      churn risk: umbrella.example is a customer and just lost this champion

re-running the same snapshots creates 0 new triggers
due today: 3, due after the 30-day ramp: 7
```

The `diff` command expects a folder with `snapshot_prev.csv`, `snapshot_curr.csv`, `champions.csv`, `crm_accounts.csv` and `team_history.csv`, shaped like the files in `sample_data/`.

## How it works

```mermaid
flowchart TD
    A[Previous snapshot] --> C[Diff by contact_id]
    B[Current snapshot] --> C
    C -- domain changed --> D[moved]
    C -- same domain, new title --> E[retitled]
    C -- no employer --> F[left]
    C -- row missing --> X[Ignored: data gap]
    D --> G{New domain in CRM?}
    G -- customer --> H[existing_customer]
    G -- prospect + open opp --> I[prospect_open_opp]
    G -- prospect --> J[prospect_in_crm]
    G -- no --> K{Passes ICP check?}
    K -- yes --> L[new_icp_account]
    K -- no --> M[non_icp]
    E -- crossed into senior title --> N[promoted]
    F --> O[left_workforce]
    H & I & J & L & M & N & O --> P[Priority + warm paths + act-on date]
    P --> Q[(SQLite queue, one row per move)]
```

1. Snapshots are joined on a stable `contact_id`. Domains and titles are compared after lowercasing and whitespace cleanup, so `ACME.example ` is not a move.
2. A contact missing from the current snapshot is skipped. Enrichment vendors drop rows all the time, and "we lost the row" is not "they lost the job".
3. A retitle only counts when the person crosses into a senior title (director, head, VP, C-level). Sideways renames are noise.
4. Priority is a base per category, plus the champion's strength (exec sponsor, power user, admin), plus seniority of the new title, plus 5 if any warm path exists.
5. Moves into an open opportunity, into an existing customer, and departures act today. Everything else waits 30 days so the person has settled in and knows what they inherited.
6. A trigger is skipped when it matches the contact's most recent queue row (same new domain and title), so re-running the same snapshots adds nothing, while leaving, rejoining and leaving again queues each time. `Tracker.close(contact_id)` marks a contact's open triggers as handled.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Who is tracked | Only contacts with a row in `champions.csv` | A job change by someone who never logged in is a cold lead, not a champion | You want all past users: default missing strength to a low bonus |
| Detection | Diff two full snapshots | Works with any data source that can export a list, and is easy to audit | Your vendor pushes job-change webhooks: feed those into `detect_moves` output directly |
| Missing rows | Ignored | Treating gaps as departures floods CSMs with false churn alarms | A contact is missing three snapshots running: then escalate |
| Ramp delay | 30 days for non-urgent moves | New hires cannot buy in week one, but they are choosing tools by month two | Your cycle is short and competitive: cut to 14 days |
| Open-opp moves | No delay, routed to the opp owner | A past champion inside an active deal is the highest-leverage event here | Never |
| ICP check | Headcount range and industry list | Enough to stop reps chasing a champion into a company you cannot sell to | You have a scoring model (build 07): call it instead |
| Departures | Kept in the queue as a churn flag on the old account | Losing the champion is the most common leading indicator of churn | You have no CS motion: drop the category |

## Free stack and data sources

- **Your product database and CRM**: the champion list (admins, power users, exec sponsors) is data you already own
- **Monthly re-export** of the same contacts from whatever enrichment source you have, even a free tier, gives you the second snapshot
- **Public company pages and press releases** for senior moves ("appoints", "joins as")
- **SEC 8-K item 5.02** for executive changes at public companies (build 05)
- **Team history**: a one-time spreadsheet of where your own employees worked before

## Take it to production

- Snapshot monthly into a table keyed by `contact_id, as_of`. Diff the latest two.
- Create a CRM task for the owner on `act_on` instead of printing. For `new_icp_account`, create the account first.
- Send `prospect_open_opp` to Slack immediately. It should not wait for a task queue.
- Close the loop: mark queue rows `done` or `skipped`, and track meetings booked per category to re-tune the base priorities.
- Verify the new email before sequencing (build 09). The old address is dead.

## Failure modes

- **Name collisions.** Matching on name instead of a stable id turns two different "Sam Lee" records into a fake move. Always diff by id.
- **Stale snapshot.** Vendors lag reality by weeks to months. The 30-day ramp may already have passed. Use the vendor's job start date when it exists.
- **Acquisitions and rebrands.** A domain change for a whole company looks like everyone moving. If more than a few contacts move from one domain to the same new one, treat it as a rename.
- **Creepy outreach.** "I saw you changed jobs" is fine from someone they know and odd from a stranger. That is why the warm path is part of the trigger.
- **Personal data.** Tracking named individuals across employers is regulated in many regions. Keep a lawful basis and honor opt-outs across job changes.

## Extend it

- Rename detection: collapse mass moves between two domains into one account event
- Track closed-lost champions (people who wanted to buy but lost the internal fight)
- Draft the congratulation note with an LLM from the relationship history
- Feed `job_change` events into the signal engine (build 01)
