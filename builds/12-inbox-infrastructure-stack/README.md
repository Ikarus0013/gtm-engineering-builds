# Inbox Infrastructure Stack

Plans the domains, mailboxes, warmup ramp and DNS records for a target outbound volume, spreads each day's sends across them within their caps, audits the email authentication of domains you already own, and checks where test messages land in seed inboxes.

## What you get

- A **capacity planner**: daily volume in, number of mailboxes and sending domains out, at a conservative per-mailbox cap with headroom.
- A **warmup schedule** per mailbox, by business day, until the cap is reached.
- The **DNS records to create** for each sending domain: MX, SPF, DKIM, a staged DMARC policy and a custom tracking-link CNAME, each with the reason it exists.
- An **auditor** that reads SPF, DKIM, DMARC and MX and reports what is broken: multiple SPF records, `+all`, the 10-lookup limit (following nested includes), revoked DKIM keys, `p=none` without reports, unprotected subdomains.
- A **send distributor** that assigns a day's sends across mailboxes and domains, levelled, never above a cap, with overflow reported instead of squeezed in.
- A **placement test runner** that looks for a tokened test message in seed inboxes you own over IMAP and reports inbox, spam and missing per provider.
- A free **live mode** that queries real DNS over HTTPS with no API key.

## Run it

```bash
python3 inbox_stack.py demo
python3 inbox_stack.py plan --volume 600 --domain yourbrand.com --provider google
python3 inbox_stack.py audit yourbrand.com getyourbrand.com --live   # exit code 1 on any fail
python3 inbox_stack.py audit good.example --fixture sample_data/dns_fixtures.json
SEED1_APP_PASSWORD=... python3 inbox_stack.py placement seeds.json --token plc-7f3a9c21 --live
python3 -m unittest -q
```

`audit` needs `--live` or `--fixture`: it will not grade a real domain against the sample data.

```
target 600/day at 30 per mailbox -> 24 mailboxes on 8 domains (capacity 720/day after ramp)
...
warmup per mailbox, by business day (14 days): 5 7 9 11 13 15 17 19 21 23 25 27 29 30
...
distributing 280 sends: getacme.example 25, goacme.example 36, helloacme.example 36, ...
  per mailbox: min 0, max 13
...
sprawl.example: FAIL
  [fail] spf   15 DNS lookups, limit is 10: SPF fails for everyone
  [fail] dkim  selector 'selector1' is revoked (empty p=)
  [ok  ] dmarc enforcing with p=quarantine
  ...
  [warn] dmarc sp=none leaves subdomains unprotected
  [warn] mx    no MX record: replies and bounces have nowhere to go

placement test:
  gmail      inbox 2  spam 1  missing 0  error 0  inbox rate 67%
  outlook    inbox 1  spam 1  missing 0  error 0  inbox rate 50%
  yahoo      inbox 0  spam 0  missing 1  error 0  inbox rate 0%
```

## How it works

```mermaid
flowchart LR
    V[Target daily volume] --> P[Planner]
    P --> M[Mailboxes and domains]
    P --> W[Warmup ramp]
    W --> DI[Distribute today's sends within caps]
    M --> DI
    SI[Seed inboxes you own] --> PT[Placement test over IMAP]
    PT --> G
    M --> R[DNS records to create]
    D[Existing domain] --> Q[Resolver: fixtures or DNS-over-HTTPS]
    Q --> S[SPF: count, all, lookups]
    Q --> K[DKIM: selectors, key present]
    Q --> C[DMARC: policy, reports, alignment]
    Q --> X[MX]
    S & K & C & X --> G[Graded findings]
```

1. **Plan.** `mailboxes = ceil(volume x 1.2 / cap)` and `domains = ceil(mailboxes / 3)`. The 20% headroom covers mailboxes that are paused or still ramping.
2. **Ramp.** Each mailbox starts at 5 sends per business day and adds 2 per day until it reaches the cap.
3. **Records.** For each domain the planner prints the five records and why each one exists. DMARC starts at `p=none` with reports on, then moves to `quarantine` and `reject` as weeks pass (`dmarc_stage`).
4. **Distribute.** `todays_caps(plan, business_day)` gives each mailbox its cap for that day of the ramp. `distribute(sends, mailboxes)` hands out sends one at a time to the least-loaded mailbox that still has room, so load is level across mailboxes and domains. A paused mailbox has cap 0 and gets nothing. Whatever does not fit comes back as `overflow`: it waits for tomorrow, it is never pushed over a cap.
5. **Audit.** The auditor asks a resolver for TXT and MX records. SPF lookups are counted recursively through `include` and `redirect` (a repeated include costs its lookups again, and `a/24` or `mx/24` count like `a` and `mx`), because the limit applies to the whole tree and vendors' includes are where it gets blown.

### Placement testing with seed inboxes

DNS can be perfect and mail can still land in spam, so test where it lands:

1. Create seed inboxes you own at the providers your buyers use (Gmail, Google Workspace, Outlook.com, Microsoft 365, Yahoo). Two or three each. Enable IMAP and create an app password for each.
2. List them in a `seeds.json`: `[{"provider": "gmail", "address": "...", "host": "imap.gmail.com", "password_env": "SEED1_APP_PASSWORD"}]`. The file names the environment variable that holds each password. Passwords themselves never go in a file.
3. Pick a unique token (`python3 -c "import uuid; print('plc-' + uuid.uuid4().hex[:8])"`), put it in the subject of your real template, and send it from every sending mailbox to the seed list. Do this weekly and after any change to copy, links or DNS.
4. Wait a few minutes, then run `inbox_stack.py placement seeds.json --token <token> --live`. For each seed it searches `INBOX`, then the provider's spam or junk folder, read-only. The result is `inbox`, `spam`, `missing` (not delivered, blocked outright, or moved by a rule) or `error` (could not log in). The exit code is 1 if anything landed in spam.
5. Open one delivered message's headers and confirm `spf=pass`, `dkim=pass` and `dmarc=pass` with your own domain in `header.d`.
6. Track the inbox rate per sending domain over time. A drop on one domain is a reputation problem on that domain; a drop on all of them is a content or list problem. Feed the result to the [deliverability monitor](../13-deliverability-monitor) as another signal.

Limits: Gmail's Promotions and Updates tabs are labels inside the inbox, so they count as `inbox` here. Seed inboxes with no history behave differently from real recipients, so read the trend, not the absolute number. The placement test only reads mailboxes you control.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Per-mailbox cap | 30 cold sends per day | Mailbox providers publish sending limits and throttle accounts that send bulk volume, each mailbox builds its own reputation, and a mistake on one mailbox stays small | Your reply rates are high and bounce and complaint rates stay far below the thresholds for months |
| Separate sending domains | Branded siblings (`getacme`, `tryacme`) that redirect to the main site | A reputation problem on outbound must not take down invoices and password resets on the primary domain. The names stay obviously yours | You only send to opted-in contacts: use a subdomain of the primary instead |
| Spreading sends | Levelled across mailboxes and domains, strictly within caps, overflow deferred | Each domain and mailbox carries its own reputation with receivers. Level load keeps every one under its provider's limits and limits the damage if one has a problem. Every domain is branded, authenticated and redirects to the main site: the point is isolation, not disguise | One domain is under review in the deliverability monitor: set its mailboxes' caps to 0 and let the rest carry less, not more |
| Hard limit on domain count | Refuses plans that need more than 8 domains | Past that point the answer is better targeting, not more domains | Never silently. Raise it only as a deliberate, reviewed decision |
| SPF terminator | `~all` | With DMARC enforcing, softfail is treated like fail, and it is forgiving of forwarding | You have no forwarding paths and want `-all` |
| DMARC rollout | `none` at week 0, `quarantine pct=25` at 4, `quarantine` at 6, `reject` at 8 | Monitoring first shows you every legitimate source before you start rejecting mail | Reports show unaligned legitimate senders: stay in monitor until fixed |
| Lookup counting | Recursive, with loop protection | The 10-lookup limit covers nested includes; counting only the top level hides the failure | Never |
| DKIM discovery | Probes a list of common selectors | DNS has no way to list selectors | You know your selector: pass it and skip the guessing |
| Resolver | Injectable function; fixtures offline, DoH live | Tests stay offline and deterministic | You need other record types: extend `doh_resolver` |

## Free stack and data sources

- **DNS-over-HTTPS**: Cloudflare (`cloudflare-dns.com/dns-query`) and Google (`dns.google/resolve`) both offer free JSON APIs with no key.
- **DMARC aggregate reports**: the `rua=` mailbox receives XML reports from receivers for free. Parse them yourself or use a free tier of a DMARC report viewer.
- **Google Postmaster Tools** and **Microsoft SNDS**: free reputation data for your domains and IPs.
- **Seed inboxes**: free consumer accounts at each provider.

## Take it to production

- Run `audit --live` nightly against every sending domain and alert on any change of grade. DNS records get broken by unrelated changes.
- Store the plan (domain, mailbox, creation date, current ramp day) in a table so the [send scheduler](../18-send-scheduler) can read each mailbox's cap for today.
- Create records through your DNS provider's API from the output of `dns_records` rather than by hand.
- Advance the DMARC stage from data: move forward only when aggregate reports show no legitimate source failing.
- Every message needs a working unsubscribe and your postal address, and Gmail and Yahoo require one-click unsubscribe headers for bulk senders. Infrastructure does not replace that.

## Failure modes

| What goes wrong | Guard |
|---|---|
| A new SaaS tool adds an include and SPF silently exceeds 10 lookups | Recursive lookup count in the nightly audit |
| Two teams each publish an SPF record | Multiple-record check fails the audit |
| DMARC left at `p=none` forever | Audit warns; the staged schedule gives dates to move on |
| DKIM selector not in the probe list reported as missing | Pass your real selector; the finding lists the selectors tried |
| A real domain is audited against sample data and reported as failing | `audit` refuses to run without `--live` or `--fixture` |
| A day's volume exceeds what the ramp allows | `distribute` returns the excess as `overflow` instead of raising caps |
| Seed inbox passwords end up in the repo | `seeds.json` holds only environment variable names; the runner refuses to log in if the variable is unset |
| Volume grows by adding sends to existing mailboxes | The plan is computed from the cap, so more volume means more mailboxes and a new ramp |
| The plan needs ever more domains | Hard limit raises an error instead of producing the plan |

## Extend it

- Parse DMARC aggregate XML reports and show which sources pass and fail alignment.
- Add BIMI, MTA-STS and TLS-RPT checks.
- Check domain age and blocklist status (many DNS blocklists are free to query at low volume).
- Emit Terraform or DNS-provider API calls for the generated records.
- Add List-Unsubscribe header verification and `Authentication-Results` parsing to the placement test.
