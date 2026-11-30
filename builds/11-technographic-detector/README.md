# Technographic Detector

Works out which tools a company runs from what its domain exposes in public: page source, response headers, cookie names and DNS records. Then compares snapshots to spot installs, removals and replacements.

## What you get

- A detector that reads seven evidence sources: HTML, resource URLs, headers, cookie names, MX, TXT/SPF and CNAMEs on common subdomains
- A JSON signature file with 38 starter technologies across CRM, marketing automation, analytics, chat, email, hosting and more
- Confidence per technology, combined across independent evidence, with the evidence listed
- Snapshot diffing that reports `REPLACED marketing_automation: HubSpot -> Marketo` style changes
- Injectable `fetch` and `resolver`, offline fixtures, and a `--live` mode that needs no API key

## Run it

```bash
python3 tech_detector.py demo
python3 tech_detector.py scan acme.example --fixture sample_data/acme.example/2026-01.json --save jan.json
python3 tech_detector.py scan acme.example --fixture sample_data/acme.example/2026-04.json --save apr.json
python3 tech_detector.py diff jan.json apr.json
python3 tech_detector.py scan yourtarget.com --live       # one homepage GET + about 16 DNS queries
python3 -m unittest
```

```
January snapshot
acme.example: 10 technologies
  email_provider        Google Workspace                        0.985  via mx, txt
  marketing_automation  HubSpot                                 0.999  via cookie, script, txt
  support               Zendesk                                 0.9    via cname

Changes January -> April
  REPLACED  marketing_automation: HubSpot -> Marketo
  REPLACED  email_provider: Google Workspace -> Microsoft 365
  INSTALLED crm: Salesforce
  INSTALLED intent_data: 6sense
  REMOVED   cms: WordPress
```

## How it works

```mermaid
flowchart TD
    D[Domain] --> F[fetch homepage]
    D --> R[resolver: MX, TXT,<br/>CNAME on 14 subdomains]
    F --> E1[HTML body]
    F --> E2[Resource URLs<br/>script, link, iframe, anchors]
    F --> E3[Headers + cookie names]
    R --> E4[MX hosts, TXT records, CNAME targets]
    E1 --> M[Match every signature check]
    E2 --> M
    E3 --> M
    E4 --> M
    S[signatures.json] --> M
    M --> C[Combine hits per technology<br/>noisy-OR confidence]
    C --> O[Snapshot JSON]
    O --> X[Diff against previous snapshot]
```

1. **Collect.** One GET of the homepage gives the body, headers and `Set-Cookie` names (values are discarded). An HTML parser pulls every `src` and `href`. DNS gives MX hosts, TXT records and the CNAME target of 14 common subdomains (`help`, `status`, `go`, `careers` and so on).
2. **Match.** Each signature has one or more checks: a regex and the evidence source it applies to. A check either matches or it does not.
3. **Score.** Each check carries a confidence. Hits from different kinds of evidence (page, header, cookie, MX, TXT, CNAME) combine as `1 - (1-a)(1-b)`. A match in the HTML and in a script URL counts once, since the script tag is part of the HTML.
4. **Snapshot.** The result is plain JSON. Save it with a date.
5. **Diff.** Compare two snapshots by technology name. Exactly one install and one removal in the same category are reported as a replacement; anything messier is listed as separate installs and removals. If a snapshot failed to fetch the page or a DNS record, changes that rest on that source are reported as `UNVERIFIED`, not as removals.

The most useful evidence is often DNS, not the website. SPF `include:` entries list the systems allowed to send mail for the domain (marketing automation, CRM, support desk, transactional email), and TXT verification records reveal SaaS products that never touch the website at all.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Signatures as data | One JSON file, regex per evidence source | Adding a technology is a pull request to a data file, not code | Signatures need logic (version extraction, implies/excludes): add fields, keep them declarative |
| Evidence sources | Scripts and DNS over visible text | A blog post that mentions HubSpot is not a HubSpot install. Loaded resources and DNS are facts | Never match on page copy |
| Cookies | Names only | Names identify the vendor. Values are session data you have no business storing | Never |
| Confidence | Per check, combined as noisy-OR | A script tag plus a cookie plus an SPF include is stronger than any one alone | Checks for one vendor are clearly not independent: cap the combined value |
| One page | Homepage only | One polite request per domain, and most site-wide tags are on every page | You need pricing-page or app-subdomain tech: add a short, fixed URL list |
| No JavaScript execution | Static HTML only | Zero dependencies and fast. Tag-manager-injected tools are partly recovered through cookies and DNS | You need tags loaded inside GTM: render with a headless browser as a separate, slower tier |
| CNAME probing | A fixed list of 14 subdomains | Finds support desks, status pages and marketing subdomains without enumerating DNS | You have certificate-transparency data: use the real subdomain list |
| Replacement heuristic | Added + removed in the same category | Surfaces the switch a seller cares about | Categories are broad (analytics): show both and let a human judge |

## Free stack and data sources

- **DNS-over-HTTPS** JSON APIs from Cloudflare or Google: free, no key
- **The site itself:** one GET per domain
- **Certificate transparency logs** (crt.sh) for real subdomain lists
- **Open-source signature sets** on GitHub to grow `signatures.json`. Check each project's licence before copying
- **Public job posts** (build 04) as a second technographic source: tools named in requirements are tools in use

## Take it to production

- Schedule a scan of every TAM account monthly, and store snapshots keyed by domain and date.
- Emit diffs as signals to the signal engine (build 01). "Removed a competitor" and "installed a complementary tool" are the two that drive outreach.
- Feed detected technologies into ICP scoring (build 07) and lookalike ranking (build 08).
- Rate-limit per target host, send an honest User-Agent, and respect `robots.txt` and site terms.
- Track signature precision: sample detections monthly and verify by hand.

## Failure modes

- **Tag managers hide tools.** Anything injected by Google Tag Manager at run time is invisible in static HTML. Expect under-detection on marketing tech.
- **Stale DNS.** SPF includes and verification TXT records outlive the contract. A DNS-only hit means "has used", not "uses today". This is why DNS-only checks carry lower confidence.
- **CDNs and bot protection.** A challenge page returns no real HTML. The fetch succeeds and detects nothing. Record response size and status, and treat tiny bodies as "unknown", not "no tech".
- **A removal that is really a failed fetch.** If the homepage could not be fetched this month, every HTML-based technology looks removed. Check `errors` before trusting a diff.
- **Website is not the company.** The marketing site may run on a stack the product team never touches. Technographics describe the domain you scanned.
- **Signature rot.** Vendors rename script hosts. Keep a test fixture per signature where you can.

## Extend it

- Version extraction (`WordPress 6.4`) with a capture group in the pattern
- `implies` and `excludes` relations between technologies
- Subdomain discovery from certificate transparency
- A headless-browser tier for accounts that pass ICP scoring
- First-seen and last-seen dates per technology per domain
