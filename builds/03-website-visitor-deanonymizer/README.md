# Website Visitor De-anonymizer

Turns anonymous page views into a ranked list of companies on your site, and tells the account owner while the visit is still warm.

## What you get

- IP → organization resolution with longest-prefix matching over a CIDR table, plus an optional free RDAP resolver
- A filter funnel that removes bots, ISPs, cloud hosts, universities and internal traffic, and reports how much each step dropped
- Sessionization (30-minute gap) and company-level rollup across several IPs
- Intent scoring by page, with distinct pages counted once and a bonus for multiple visitors from one company
- CRM matching by domain or normalized name, and rep alerts with a per-account cooldown

## Run it

```bash
python3 visitor_deanon.py demo
python3 visitor_deanon.py run sample_data --now 2026-11-30T18:00:00Z   # your own folder; --fresh-hours 24 by default
python3 visitor_deanon.py run sample_data --live   # resolves through public RDAP; rate limited
python3 -m unittest
```

```
funnel: views=29, bot=3, unresolved=2, non_business=4, business=20 | identified 69% of views

company              score  ips  sess  top pages
Acme Inc                43    2     3  /demo, /pricing, /integrations/salesforce
Tyrell Corp             29    1     1  /contact-sales, /pricing, /customers/acme
Globex Corporation      24    2     2  /integrations/hubspot, /customers, /docs/api/webhooks
Wonka Ltd                2    1     1  /blog/waterfall-enrichment, /
Initech LLC            -15    1     1  /, /careers, /careers/gtm-engineer

ALERT -> Priya (AE): Acme Inc (prospect) score 43, 2 visitor(s), 3 session(s), read /demo, /pricing, ...
ALERT -> unassigned (not in CRM): Tyrell Corp (net new) score 29, 1 visitor(s), ...
re-running one hour later fires 0 alerts (cooldown)
```

Globex scores 24 and does not alert: it is a customer reading docs. Initech is someone reading the careers page. The sample identifies 69% of views because it is built to show every branch. Real B2B traffic usually resolves to a business for 10 to 30% of views.

## How it works

```mermaid
flowchart TD
    A[Page views: ts, ip, path, user agent] --> B{Bot or empty<br/>user agent?}
    B -- yes --> X1[Dropped: bot]
    B -- no --> C[Resolve IP<br/>CIDR table or RDAP]
    C -- internal or no match --> X2[Dropped: unresolved]
    C -- ISP, cloud, VPN, education --> X3[Dropped: non-business]
    C -- business --> D[Sessionize per IP, 30 min gap]
    D --> E[Roll up to company<br/>across IPs]
    E --> F[Score: distinct page weights<br/>+ multi-visitor bonus]
    F --> G[Match CRM account and owner]
    G --> H{Score ≥ threshold,<br/>seen within the freshness window,<br/>not customer support traffic,<br/>outside cooldown?}
    H -- yes --> I[Alert the owner]
```

1. Views with a bot-like or missing user agent are dropped before any lookup, so they never cost a resolver call.
2. The resolver is any function `ip -> {org, domain, kind}`. The table resolver sorts networks by prefix length so a company's /26 inside an ISP's /24 wins.
3. Views are grouped per IP into sessions, then per company. The company key is the domain when known, otherwise the normalized organization name.
4. Query strings and trailing slashes are stripped, then each distinct page counts once. `/demo` is 15, `/pricing` 10, `/careers` is −8.
5. Each extra IP from the same company adds 5. Two people looking independently is a buying-committee signal.
6. Alerts skip customers who did not look at pricing, and skip any account alerted within the last 24 hours.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Resolver | Injectable function, CIDR table by default | The lookup source is the part you will swap most often, and tests need to fake it | You buy an IP-to-company feed: wrap it as a resolver and put it first |
| Filter before resolve | Bot check runs first | Half of raw traffic is automated, and lookups are the scarce resource | Never |
| Non-business traffic | Dropped, counted in the funnel | Attributing a home-broadband visit to "Coastal Broadband" is the classic false alert | Remote-heavy audience: add a first-party identify step (form fill, email click) instead |
| Scoring | Distinct pages, not page views | A stuck tab refreshing `/pricing` should not page a rep | You want depth: add a small log-scaled bonus for time on site |
| Negative weights | `/careers` subtracts | Job seekers come from real company networks and look like intent otherwise | You sell recruiting software: flip the sign |
| Customers | Suppressed unless pricing was viewed | Docs traffic from customers belongs to support and CS | You run expansion plays: route to the CSM with a different threshold |
| Freshness | Only companies seen in the last 24 hours alert (`fresh_hours`) | Re-processing an old log must not page a rep about last month's visit | You run a weekly digest: widen the window |
| Cooldown | 24 hours per account, state passed in | Keeps the function pure and the alert channel quiet | You alert in a digest: drop the cooldown and send hourly |

## Free stack and data sources

- **Your own web server or CDN logs**: every access log already has IP, path, user agent and time
- **RDAP** (`https://rdap.org/ip/<ip>`): the free registry lookup behind `--live`. It names the network owner. Good for companies with their own address space, useless for anyone behind an ISP
- **Free IP-to-ASN dumps** (the regional registries publish them, and several projects ship monthly CSVs): load them as the CIDR table and mark ASN types as `isp`, `cloud` or `business`
- **Reverse DNS** (`socket.gethostbyaddr`): corporate gateways sometimes have PTR records under the company domain
- **Your own identified traffic**: when someone fills a form or clicks an email link, record their IP range against their company. That table gets better every week and costs nothing

## Take it to production

- Stream views from a first-party collector or log shipper into a queue. Run this every few minutes over a sliding window.
- Cache resolver results per IP for at least a week. Address ownership changes slowly.
- Persist `last_alerted` in a table. Post alerts to the owner's Slack DM with a link to the account.
- Write a `pricing_page_visit` event to the signal engine (build 01) rather than treating this as a separate score.
- Track precision: sample alerts weekly, have reps mark right or wrong company, and tune the filters from that.

## Failure modes

- **Remote work.** Most employees browse from home ISPs. IP resolution sees a minority of real visits and skews toward large companies with offices.
- **Shared egress.** VPN providers, security proxies and co-working spaces put many companies behind one IP. Maintain a blocklist of known proxy networks.
- **Wrong company, confident alert.** A rep who gets burned twice stops reading alerts. Show the evidence (pages, visitors) and keep the threshold high.
- **Consent.** IP addresses are personal data in several jurisdictions. Company-level identification still needs to respect your cookie and analytics consent choices and be disclosed in your privacy notice.
- **Bots with real browser user agents.** The UA check catches polite bots only. Add rate and behavior checks (many pages per second, no asset requests).

## Extend it

- Learn IP ranges from identified visitors and feed them back into the table
- Add UTM and referrer context to the alert
- Detect return visits across days and surge versus a company's own baseline
- Suppress accounts with an open opportunity, or route those to the opportunity owner
