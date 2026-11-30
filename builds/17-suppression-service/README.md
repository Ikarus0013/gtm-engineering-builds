# Suppression Service

One list that answers "may we contact this person on this channel?" for every tool you send from, with reasons, expiry and an audit trail.

## What you get

- **Three levels** of entry: a single email, a whole domain (including its subdomains), or an account ID.
- **Reasons with built-in policy**: `unsubscribed`, `complaint`, `legal_dnc` and `gdpr_erasure` are permanent and cannot be removed without force; `bounced` blocks email only; `customer` and `competitor` are removable; `not_now` expires after 90 days.
- **Channel scopes**: an entry blocks `all` channels or just `email`, `call` or `linkedin`.
- **Normalisation**: case, plus-addressing, Gmail dots and `googlemail.com`, URLs and `www.` on domains, so one person is one entry.
- **Hashed storage**: only SHA-256 hashes are stored, with an optional shared pepper. The list survives a deletion request and can be exported without exposing addresses.
- **Bulk check** of a send list that returns clear rows and blocked rows with every reason.
- **Audit log** of every add, remove, import, export and bulk check, with the actor.

## Run it

```bash
python3 suppression.py demo
python3 suppression.py add --db suppression.db email someone@example.com unsubscribed --actor maya
python3 suppression.py add --db suppression.db email someone@example.com not_now --scope email --expires-days 30
SUPPRESSION_PEPPER=... python3 suppression.py export --db suppression.db    # peppered hashes; set it on every command
python3 suppression.py check send_list.csv --db suppression.db --channel email   # exit 1 if any row is blocked
python3 suppression.py export --db suppression.db > suppression_hashes.jsonl
python3 -m unittest -q
```

```
channel=email: 4 clear, 8 blocked of 12
  blocked Quinn.Adler+work@Pied.example      unsubscribed (email)
  blocked sami.kato@bluth.example            gdpr_erasure (email)
  blocked r.h.e.a.malik@googlemail.com       complaint (email)
  blocked milo.reyes@oscorp.example          not_now (email)
  blocked dax.moreno@eu.initech.example      customer (domain)
  blocked omar.haddad@vandelay.example       legal_dnc (account)

guards:
  remove an unsubscribe: refused. 'unsubscribed' entries are permanent; removing one needs force=True and a named actor
  suppress gmail.com: refused. refusing to suppress the free-mail domain gmail.com: it would block every address there. Suppress the email instead
```

## How it works

```mermaid
flowchart LR
    A[add: kind, value, reason] --> N[normalise]
    N --> H[SHA-256, optional pepper]
    H --> E[(entries: hash, reason, scope, expires_at)]
    A --> L[(audit log)]
    C[check: email, domain, account_id, channel] --> K[candidate keys: email, domain and parents, account]
    K --> H2[hash each]
    H2 --> Q{live entry with matching scope?}
    E --> Q
    Q -->|yes| B[blocked, with reasons]
    Q -->|no| OK[clear]
    E --> X[export: hashes only] --> I[import into another list]
```

1. **Add.** The value is normalised, hashed and stored with its reason, scope and expiry. Defaults come from the `REASONS` table. A masked hint (`q***@pied.example`) is kept for humans, except for erasure requests, which keep nothing but the hash and also blank the hint on every other entry for the same person. Adding an entry that already exists can only widen it (broader scope, later expiry); permanent reasons refuse a custom scope or expiry unless `force=True`, and forced changes are audited as `add_forced`.
2. **Check.** A contact produces several candidate keys: the email, its domain and each parent domain down to the registrable one, any explicit domain, and the account ID. Each is hashed and looked up. Entries that have expired or apply to another channel are ignored.
3. **Bulk check.** `check_list` splits a send list in two and logs one audit line with the counts.
4. **Share.** `export` emits hash, reason, scope and expiry. `import_hashed` merges such a file into another list. Both sides must use the same pepper for hashes to match.

| Reason | Default scope | Expires | Removable |
|---|---|---|---|
| unsubscribed | all | never | only with `force=True` |
| complaint | all | never | only with `force=True` |
| legal_dnc | all | never | only with `force=True` |
| gdpr_erasure | all | never | only with `force=True` |
| bounced | email | never | yes (address corrected) |
| customer | all | never | yes (churned) |
| competitor | all | never | yes |
| not_now | all | 90 days | yes |
| manual | all | never | yes |

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| One list for every tool | A service the sender, orchestrator and enrichment all call | Opt-outs stored in one sending tool are forgotten the day you add a second | Never |
| Hash only | No plaintext address is stored anywhere, including the audit log | After a deletion request you must stop contacting someone without keeping their data. A hash does that | Ops needs to browse entries: keep the masked hint, which is already there |
| Unsalted hash by default, pepper optional | Plain SHA-256, or HMAC with a shared secret | Plain hashes can be matched by any partner. But emails are guessable, so a plain hash is pseudonymous, not anonymous. Use a pepper whenever the file leaves your systems | Always use a pepper for sharing; rotate it per partner |
| Unsubscribe scope | Blocks every channel | Someone who asked you to stop does not want the phone call either | You run genuinely separate consented programmes: scope explicitly |
| Permanent reasons | Removal raises unless forced, and the forced removal is logged | Re-adding an unsubscribed person is how fines and blocklistings happen | A person explicitly re-subscribes: force, with their request as evidence |
| Bounce scope | Email only | A dead address says nothing about the phone number | The bounce says the person left: stop them in the sequence too |
| Parent-domain matching | `eu.initech.example` is blocked by `initech.example` | Customers and competitors use subdomains | Public-suffix edge cases (`co.uk`): add a suffix list |
| Free-mail guard | Refuses domain entries for Gmail, Outlook and similar | One wrong row would block a large share of any list | Never |
| Gmail dot folding | Only for `gmail.com` and `googlemail.com` | Gmail ignores dots; other providers do not | Never apply it globally |
| Expiry at read time | Expired rows are ignored by `check`; `purge_expired` deletes them | Correct even if the purge job never runs | Never |
| Audit bulk checks as one line | Counts, not one row per contact | Keeps the log useful and free of contact data | You need per-contact evidence of each check |

## Free stack and data sources

- **Storage**: SQLite file. It handles millions of hashed rows on a laptop.
- **Feeds in**: the [reply classifier](../15-reply-classifier) (`unsubscribe`, `not_now`), the [deliverability monitor](../13-deliverability-monitor) (hard bounces, complaints), your unsubscribe link endpoint, a nightly CRM export of customers, a hand-kept competitor list.
- **Feeds out**: the [orchestrator](../14-multi-channel-orchestrator) through its `is_suppressed` hook, and any list builder before export.
- **National do-not-call registries**: many are free or cheap to query for businesses that must comply; import results as `legal_dnc`.

## Take it to production

- Put it behind one small HTTP endpoint or a shared database so every tool checks the same list. Check at list build, at enrolment and immediately before each send.
- Honour opt-outs at once. CAN-SPAM allows 10 business days; nobody should need them.
- Sync customers from the CRM nightly as domain or account entries, and remove them when they churn.
- Schedule `purge_expired` and back up the database. Losing this file means losing every opt-out you were ever given.
- Keep the pepper in a secret store. Changing it invalidates every stored hash, so rotate by re-importing from source systems.
- An erasure request needs more than suppression: delete the person from the CRM, the sequences and the enrichment cache, and keep only the hash here.

## Failure modes

| What goes wrong | Guard |
|---|---|
| Same person re-enters through a different casing or a plus tag | Normalisation before hashing |
| Opt-out recorded in tool A, send goes out from tool B | Single list, checked by everything |
| Someone "cleans up" the list and deletes unsubscribes | Permanent reasons need `force=True`; forced removals are audited |
| A "not now" blocks someone forever | 90-day expiry by default |
| A domain entry for a free-mail provider blocks thousands | Free-mail guard |
| A domain entry for `co.uk` or `github.io` blocks every organisation under it | Bare TLDs and a short built-in public-suffix list are refused. Load the full Public Suffix List in production |
| Someone weakens an unsubscribe by re-adding it with a narrow scope or a one-day expiry | Re-adds only widen; permanent reasons refuse scope and expiry without `force` |
| A typo in the channel (`Email`, `fax`) silently skips channel-scoped entries | The channel is lowercased and validated; unknown channels raise |
| An export leaks the contact list | Export contains hashes only; use a pepper so they cannot be brute-forced by guessing addresses |
| Partner's hashes never match | Both sides must normalise the same way and share the pepper: share `normalize` and `digest` with the export |
| The purge job stops running | `check` ignores expired rows regardless |

## Extend it

- Add a public-suffix list so `acme.co.uk` and `other.co.uk` are never treated as siblings.
- Add phone-number entries with E.164 normalisation.
- Serve it over HTTP with `http.server` and an API key.
- Add a one-click unsubscribe endpoint (RFC 8058) that writes straight to the list.
- Report suppression rate per source list to spot bad data vendors.
