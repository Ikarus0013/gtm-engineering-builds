# Email Pattern Finder

Learns a company's email format from addresses you already have, then produces ranked, scored guesses for a new contact and checks whether the domain can receive mail at all.

## What you get

- Pattern inference per domain from `(name, email)` pairs, with a prior that a few real addresses quickly override
- A name parser that handles accents, umlauts, hyphens, particles (`van der`, `de la`), double surnames, titles and suffixes
- Ranked candidate addresses with the pattern that produced each one
- Domain checks over DNS: MX present, null MX, mail provider, security gateway, disposable and free-mail domains
- A confidence score that is capped by how much evidence you have and zeroed when the domain takes no mail

## Run it

```bash
python3 email_pattern_finder.py demo
python3 email_pattern_finder.py guess "Zoë van der Berg" acme.example --known sample_data/known_emails.csv
python3 email_pattern_finder.py guess "Ada Quill" yourtarget.com --live     # real MX lookup
python3 -m unittest
```

```
Zoë van der Berg  @acme.example  mx=google  catch_all_risk=unknown  known_addresses=3
    0.67  zvanderberg@acme.example               {f}{last}
    0.24  zberg@acme.example                     {f}{last}
    0.16  zoe.vanderberg@acme.example            {first}.{last}
Jude Akande  @umbrella.example  mx=proofpoint  catch_all_risk=high  known_addresses=2
    0.70  jude.akande@umbrella.example           {first}.{last}
Ines Novak  @nomail.example  mx=-  catch_all_risk=unknown  known_addresses=0 flags=null_mx
    0.00  ines.novak@nomail.example              {first}.{last}
Max Reiter  @gmail.com  mx=google  catch_all_risk=unknown  known_addresses=0 flags=free_mail
    no guesses: company patterns do not apply to this domain
```

`--live` sends the domain name (never the person's name or address) to a public DNS-over-HTTPS resolver.

## How it works

```mermaid
flowchart TD
    K[Known name + email pairs] --> I[Match each address against 12 patterns]
    I --> P[Pattern probabilities<br/>= observed counts + weak prior]
    N[New contact name] --> V[Parse name, build spelling variants]
    P --> G[Render every pattern x variant]
    V --> G
    G --> R[Rank, dedupe, keep top N]
    D[Domain] --> M[MX lookup, injectable resolver]
    M --> F{Mail possible?}
    F -- null MX / no MX --> Z[Confidence near 0]
    F -- yes --> C[Confidence = pattern score x domain factor,<br/>capped by evidence]
    R --> C
```

1. **Infer.** Each known address at the domain is matched against the pattern list. If an address fits two patterns, the credit is split. Role addresses (`sales@`) are ignored.
2. **Blend with a prior.** `p = (count + prior × 2) / (n + 2)`. With no evidence you get the prior. With three matching addresses the observed pattern dominates.
3. **Parse the name.** Accents fold to ASCII, `ß` becomes `ss`, umlauts yield both `muller` and `mueller`. Hyphenated names yield joined, hyphenated and single-part forms. Particles stay attached to the surname with the bare surname as an alternate.
4. **Render and rank.** Every pattern is rendered for every spelling. Alternates are down-weighted to 35% of the primary spelling.
5. **Check the domain.** One MX query. No MX and null MX (`0 .`) kill the score. The MX host identifies the provider, and security gateways are flagged because they tend to accept every recipient and bounce later.
6. **Confidence.** Pattern score × domain factor, with a ceiling of 0.6 with no known addresses, 0.85 with one or two, 0.95 with three or more. It is never 1.0: only a delivered email proves an address.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Evidence over priors | Prior worth two observations | Companies are internally consistent: two real addresses beat any global statistic | A company clearly runs two formats (pre and post acquisition): keep the top two patterns |
| Priors | Hand-set rough shares in `PATTERNS` | A starting point is needed for domains with no known address. These are assumptions, not measured data | You have send history: replace them with pattern shares from your delivered mail, per region |
| Verification | DNS only. **No SMTP `RCPT TO` probing** | See below | Never run probing from infrastructure you care about |
| DNS errors | Treated as unknown, not invalid | A resolver timeout must not delete a good lead | You batch at scale: retry before scoring |
| Catch-all | Reported as `high` behind known gateways, otherwise `unknown` | DNS cannot reveal catch-all behaviour. Claiming otherwise would be made up | You have bounce history per domain: use it to label domains |
| Free and disposable domains | No guesses returned | A pattern guess at `gmail.com` would be someone else's mailbox | Never |
| Name ambiguity | Several spellings, primary first | Nobody can know whether `García López` uses one surname or both | A domain's known addresses show the convention: learn it per domain |
| Confidence ceiling | Rises with evidence, never reaches 1 | Keeps guesses distinguishable from verified addresses in the waterfall (build 06) | You log delivery outcomes: calibrate the ceilings against bounce rate |

### Why there is no SMTP probing

Connecting to a mail server and issuing `RCPT TO` to see whether it accepts an address is the classic free "verification". It is left out on purpose:

- **It gets the probing IP blocklisted.** Receivers and blocklist operators treat connect-probe-quit behaviour as directory harvesting. Do it from your sending IP and your real mail suffers.
- **It is unreliable.** Catch-all domains and gateways (Proofpoint, Mimecast, Barracuda) often accept every recipient and bounce later. Large providers rate-limit, greylist or give deliberately uninformative answers to unknown senders.
- **Most networks block port 25 outbound**, including residential ISPs and the major clouds by default.
- **It probes systems you do not own**, which some providers' terms forbid.

What to use instead: known-address inference (this build), a reputable verification API as one step in the waterfall when volume justifies the cost, and your own bounce data. Send first to the highest-confidence guesses in small batches, record hard bounces, and feed them back as negative evidence.

## Free stack and data sources

- **Known addresses:** your CRM, past replies, email signatures in your inbox, the company's press and contact pages, public commit emails on GitHub, `security.txt`, PDF author metadata in published documents
- **DNS:** Cloudflare or Google DNS-over-HTTPS JSON API, free and keyless
- **Disposable domains:** community-maintained open-source lists on GitHub, to replace the short built-in set

## Take it to production

- Store pattern counts per domain in a table and update them from every verified or replied-to address.
- Record bounces as negative evidence: a hard bounce on `{first}.{last}` should lower that pattern for the domain.
- Cache MX results for a day or more. They rarely change.
- Run it as the free first provider in the enrichment waterfall (build 06) with `base_confidence` set from this build's confidence.
- Keep guessed and verified addresses in separate fields, or mark the source. Never let a guess overwrite a verified address.

## Failure modes

- **Collisions.** `jsmith@` may belong to a different J. Smith. More common at large companies; lower the ceiling for `{f}{last}` when headcount is high.
- **Pattern changes over time.** Early employees have `first@`, later hires `first.last@`. Weight recent evidence more.
- **Aliases and subdomains.** Mail may live at `corp.acme.example` or a parent company's domain. If MX is missing on the website domain, check the domains seen in known addresses.
- **Guesses that bounce hurt deliverability.** Keep bounce rate low by sending only above a confidence threshold, and ramp slowly on new domains.
- **Personal data.** A guessed work address is still personal data in many jurisdictions. Have a lawful basis for contacting the person and honour opt-outs (build 17).
- **Name formats.** "Last, First" is reordered, trailing credentials (", PhD") are dropped, and a leading initial ("J. R. Smith") is kept as the first name while middle initials are dropped. Names that are only initials produce few useful guesses.
- **Lookalike MX hosts.** Provider detection matches on a dot boundary, so `mx.notgoogle.com` is not read as Google.

## Extend it

- Negative evidence from bounces
- Per-domain learned name conventions (which surname, which umlaut spelling)
- SPF and DMARC lookups to label domains with strict inbound policies
- Batch mode over a CSV with one MX lookup per unique domain
- Headcount-aware collision penalty
