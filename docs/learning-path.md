# Learning path

How to turn this repo into practice instead of reading material.

## How to practise

1. **Read** the build's README once, top to bottom. Pay most attention to the Decisions table.
2. **Close it.** Write down from memory the pipeline and three decisions you would have to make.
3. **Rebuild** it in an empty folder from the "Rebuild it" spec below. Standard library only, offline, with tests. Do not look at the reference code.
4. **Compare.** Diff your decisions against the reference. Where you chose differently, write down which of you is right for which situation. That note is the thing you keep.
5. **Extend.** Do the exercises against the reference code. Each one names the function to change and what the new test must assert.

Hours are an honest estimate for an engineer who knows Python and has seen the GTM problem before. Double them if the domain is new to you.

## All builds

Difficulty: 1 = an afternoon of straightforward logic, 2 = real design choices, 3 = subtle state, statistics or matching.

| # | Build | Difficulty | Hours | Do first |
|---|---|---|---|---|
| 01 | [Signal Detection Engine](../builds/01-signal-detection-engine) | 2 | 6 | |
| 02 | [Champion Tracker](../builds/02-champion-tracker) | 2 | 5 | |
| 03 | [Website Visitor De-anonymizer](../builds/03-website-visitor-deanonymizer) | 2 | 5 | |
| 04 | [Hiring Signal Scraper](../builds/04-hiring-signal-scraper) | 2 | 5 | |
| 05 | [SEC Filing Watcher](../builds/05-sec-filing-watcher) | 2 | 6 | |
| 06 | [Waterfall Enrichment Router](../builds/06-waterfall-enrichment-router) | 2 | 6 | |
| 07 | [ICP Scoring Model](../builds/07-icp-scoring-model) | 3 | 8 | |
| 08 | [TAM Builder](../builds/08-tam-builder) | 2 | 6 | |
| 09 | [Email Pattern Finder](../builds/09-email-pattern-finder) | 2 | 5 | |
| 10 | [Title Normalizer](../builds/10-title-normalizer) | 1 | 4 | |
| 11 | [Technographic Detector](../builds/11-technographic-detector) | 2 | 6 | |
| 12 | [Inbox Infrastructure Stack](../builds/12-inbox-infrastructure-stack) | 3 | 8 | |
| 13 | [Deliverability Monitor](../builds/13-deliverability-monitor) | 2 | 6 | 12 |
| 14 | [Multi-Channel Orchestrator](../builds/14-multi-channel-orchestrator) | 3 | 8 | 17 |
| 15 | [Reply Classifier](../builds/15-reply-classifier) | 2 | 7 | |
| 16 | [Copy QA Linter](../builds/16-copy-qa-linter) | 2 | 5 | |
| 17 | [Suppression Service](../builds/17-suppression-service) | 2 | 6 | |
| 18 | [Send Scheduler](../builds/18-send-scheduler) | 3 | 7 | 12 |
| 19 | [CRM Hygiene Pipeline](../builds/19-crm-hygiene-pipeline) | 3 | 8 | |
| 20 | [Inbound Lead Router](../builds/20-inbound-lead-router) | 3 | 8 | |
| 21 | [Pipeline Hygiene Alerts](../builds/21-pipeline-hygiene-alerts) | 1 | 4 | |
| 22 | [Attribution Ledger](../builds/22-attribution-ledger) | 3 | 8 | |
| 23 | [Experiment Harness](../builds/23-experiment-harness) | 3 | 8 | |
| 24 | [Outbound Unit Economics](../builds/24-outbound-unit-economics) | 1 | 3 | |
| 25 | [Research Agent](../builds/25-research-agent) | 3 | 8 | |

Good first three: 24, 10, 21. Good three for an interview loop: 06, 17, 23.

The same data, machine-readable, is in [builds.json](builds.json).

---

## 01 Signal Detection Engine

**Rebuild it**
- Normalise events from different vendors (funding, job change, hiring spike, tech install, pricing visit) into one shape; reject bad input with a reason instead of raising.
- Dedupe retries and cross-vendor repeats with a fingerprint of account, type, identity keys and a time bucket.
- Compute a score per account at read time: weight per type, exponential decay with a half-life per type, a discount for repeats, a capped bonus for distinct active types.
- Alert on a threshold with a per-account cooldown; expose `ingest` behind an HTTP POST.

**Exercises**
1. Add a negative signal type (`layoffs`) to `SIGNALS`. Test: it lowers `score()` for the account, the score never goes below zero, and it does not count toward the stacking bonus.
2. Give `check_alerts` a set of accounts with an open opportunity. Test: those accounts keep their score and leaderboard position but fire no alert, and the cooldown clock is not started for them.
3. Replace the shared-secret header in `handle_webhook` with an HMAC signature over the body plus a timestamp. Test: a valid signature older than five minutes is rejected, and a replayed body with a fresh timestamp but the old signature is rejected.

**Interview questions**
- Why store events and compute scores at read time instead of keeping a running score? (Decisions: Score storage)
- Two vendors report the same funding round a day apart. What stops it from counting twice, and when does that logic drop a real event? (Decisions: Cross-vendor dedupe)
- An account has six pricing-page visits and nothing else. Should it outrank an account with one funding event and one hiring spike? (Decisions: Repeats, Stacking; Failure modes: Signal inflation)

## 02 Champion Tracker

**Rebuild it**
- Diff two full contact snapshots into moved, retitled and left.
- Classify each move by where the person landed: existing customer, open opportunity, prospect in CRM, ICP account not in CRM, or out of ICP.
- Find warm paths: teammates who overlapped with the champion at a previous company.
- Write a prioritised queue with a due date, idempotent across re-runs.

**Exercises**
1. Make the 30-day ramp delay configurable per category. Test: an open-opportunity move is due today, a prospect move is due after the configured delay, and re-running `Tracker.process` does not change either date.
2. Add rename detection to `detect_moves`: when most contacts at domain A appear at domain B in one diff, emit one account-level event. Test: ten contacts moving together produce one event and zero individual triggers; one contact moving alone still produces a trigger.
3. Make `Tracker.process` also return `job_change` events in the shape build 01 ingests. Test: each event has a domain, timestamp and identity payload, and processing the same snapshots twice yields the same event ids.

**Interview questions**
- Why diff full snapshots instead of consuming a job-change feed? What breaks when a snapshot is partial? (Decisions: Detection, Missing rows)
- A champion left a customer account. Is that a sales trigger, a churn risk, or both? (Decisions: Departures)
- Two people share a name at the same company. Where does this build go wrong? (Failure modes: Name collisions)

## 03 Website Visitor De-anonymizer

**Rebuild it**
- Drop bots and internal IPs, then resolve the rest through an injectable resolver (CIDR table offline, RDAP live).
- Drop ISPs, clouds and other non-business networks, and count every drop in a funnel.
- Sessionise page views, score companies by distinct high-intent pages, match to CRM accounts and owners.
- Alert only on fresh visits, with a cooldown per account.

**Exercises**
1. Add referrer and UTM context to the alert text built in `alerts`. Test: an alert for a company that arrived from a campaign names it, and a company with mixed sources lists the highest-intent session's source.
2. Detect a surge against the company's own baseline: give `identify` or a new function a history of daily scores. Test: a company that normally scores 5 and scores 25 today is flagged; one that always scores 25 is not.
3. Learn IP ranges from identified visitors: when a page view carries a known email domain, add its /24 to the table used by `table_resolver` with a lower confidence. Test: a later anonymous visit from the same /24 resolves to that company, and a visit from a known ISP range never gets learned.

**Interview questions**
- Why does the bot check run before the resolver? (Decisions: Filter before resolve)
- Why score distinct pages instead of page views, and why does `/careers` subtract? (Decisions: Scoring, Negative weights)
- Most of your buyers work from home. What share of traffic can this approach ever identify, and what does a confident wrong match cost? (Failure modes: Remote work, Wrong company)

## 04 Hiring Signal Scraper

**Rebuild it**
- Parse the public board JSON of three applicant tracking systems into one job shape behind an injectable fetch.
- Classify each title into function and seniority; extract tool names from descriptions.
- Store snapshots in SQLite and diff: new requisitions, closed ones, spikes per function, watched tools.
- Treat the first scan as a baseline and a failed fetch as "no information", not "everything closed".

**Exercises**
1. Add an age signal in `HiringTracker.update`: a requisition open more than 90 days. Test: it fires once when the threshold is crossed, not on every later scan.
2. Add a location-expansion signal: the first requisition in a country the company has not hired in before. Test: the baseline scan emits nothing, a new country fires, a second role in that country does not.
3. Handle reposts: the same title and location reappearing under a new id within 14 days of closing. Test: a repost does not count toward the spike rule and does not emit a new-requisition signal, while a genuinely new role with the same title in another location does.

**Interview questions**
- Why does the first scan emit no signals? (Decisions: Baseline)
- The classifier reads only the title. What does that cost, and why not read the description? (Decisions: Classification)
- A company keeps one "Account Executive" requisition open all year. How should the engine treat it? (Failure modes: Evergreen reqs)

## 05 SEC Filing Watcher

**Rebuild it**
- Read a company's EDGAR submissions JSON through an injectable fetch that always sends a caller-supplied User-Agent.
- Report each new 8-K, 10-K and 10-Q once, keyed by accession number.
- Map 8-K item codes to triggers first; scan filing text for initiative sentences second, quoting them verbatim.
- Retry a failed document fetch on later runs without re-firing the item trigger.

**Exercises**
1. Extract the person's name and title from Item 5.02 excerpts next to `exec_direction`. Test: an appointment sentence yields name and title, a departure yields the name and `departure`, and a director-only change is labelled as such.
2. Add a second source: poll the EDGAR Atom feed through the same injectable fetch. Test: a filing seen first in the feed and later in the submissions JSON is reported once.
3. Make 10-K scanning section-aware and diff against last year: only sentences in Item 1A that were not in the prior year's 1A become triggers. Test: unchanged boilerplate yields nothing; one added risk sentence yields exactly one trigger with its quote.

**Interview questions**
- Why trust the item code before the text? (Decisions: Trigger logic)
- Your initiative scan keeps firing on risk-factor boilerplate. What is the fix? (Failure modes: Boilerplate matches)
- Why does live mode refuse to run without a User-Agent, and why is it not hardcoded? (Failure modes: Missing User-Agent)

## 06 Waterfall Enrichment Router

**Rebuild it**
- A provider is a function plus cost, fields, base confidence and whether it bills on a miss.
- For each record, repeatedly call the untried provider with the lowest cost per expected hit on the still-missing fields; stop when every wanted field clears a confidence bar.
- Cache hits and misses with a TTL; learn hit rates per provider and field from billed calls.
- Combine agreeing sources as noisy-OR, record conflicts, cap spend per record.

**Exercises**
1. Add a per-run budget to `Router`. Test: once the run total is reached, later records get cached and free results only, and the trace says why paid providers were skipped.
2. Add a `family` to `Provider` and change `_merge` so agreement inside one family does not raise confidence. Test: two resellers of the same upstream agreeing score no higher than one; two independent families agreeing still combine.
3. Learn hit rates per segment (for example region). Test: after training calls where a provider hits in one region and misses in another, `cost_per_expected_hit` ranks it first for the first region and last for the second.

**Interview questions**
- A provider costs $0.01 and another $0.04. Which goes first? (Decisions: Ordering)
- Why cache misses, and when is that wrong? (Decisions: Negative caching; Failure modes: Stale cache)
- Three vendors return the same email. How confident are you? (Failure modes: Correlated sources, Pattern guesses poisoning agreement)

## 07 ICP Scoring Model

**Rebuild it**
- Score an account from a JSON scorecard of bucketed attributes; return the score, a tier and the points per attribute.
- Backtest on closed-won and closed-lost deals: win rate and lift per tier, AUC computed by hand.
- Fit weights from history with weight of evidence per bucket, smoothed.
- Compare hand-set and fitted scorecards on a held-out split.

**Exercises**
1. Add negative attributes to the config format and `attr_score`. Test: an account with a disqualifying attribute loses points, the total is clamped at 0, and the `why` list shows the deduction.
2. Replace the hash split in `split` with a time-based split on a close date (add the column to a copy of the sample). Test: no training deal closes after any test deal, and the report shows AUC for both split methods.
3. Decide whether the fitted scorecard really beats the hand-set one: bootstrap the holdout AUC difference with a seeded resample. Test: the interval is reproducible for a given seed, and the report states plainly whether it excludes zero.

**Interview questions**
- Why an additive scorecard and not a gradient-boosted model? (Decisions: Model form)
- Your history only contains accounts sales chose to work. What does that do to the fitted weights? (Failure modes: Selection bias)
- Fitted weights beat hand-set by 0.017 AUC on 600 deals. Do you ship them? (Failure modes: Small samples, Overfitting the buckets)

## 08 TAM Builder

**Rebuild it**
- Normalise and dedupe a company universe by domain; count what was dropped and why.
- Apply ICP attributes as hard filters, then exclusions (customers, competitors, do-not-contact, open opportunities), with a reason per exclusion.
- Rank the rest by similarity to the top customers by ARR.
- Do the coverage math: contacts found against personas needed, rep capacity, months of send runway.

**Exercises**
1. Add a dollar TAM to `coverage`: accounts times expected ACV per segment from config. Test: the total equals the sum of segments, and an account in an unknown segment is counted and reported separately.
2. Exclude by parent: an exclusion on a parent domain removes its subsidiaries (add a `parent_domain` column to a copy of the universe). Test: the funnel shows them under their own reason, distinct from direct exclusions.
3. Add a whitespace report: segments ranked by lookalike count against customer count. Test: a segment with many high-similarity accounts and no customers ranks first; a segment where every lookalike is already a customer does not appear.

**Interview questions**
- Why are ICP attributes filters while lookalike similarity is only a ranking? (Decisions: Filters vs scores)
- Why is size distance measured in log10 of headcount? (Decisions: Size distance)
- The report says 92% contact coverage. Why might the team still have nobody to email? (Decisions: Coverage cap; Failure modes: Coverage theatre)

## 09 Email Pattern Finder

**Rebuild it**
- Parse a name into parts, handling accents, hyphens, particles, initials and "Last, First".
- Infer a domain's pattern from known addresses, with a prior worth a couple of observations.
- Produce ranked guesses with a confidence that never reaches 1.
- Check the domain over DNS only: MX present, provider, free or disposable, catch-all risk.

**Exercises**
1. Add a batch mode over a CSV. Test: the injected resolver is called exactly once per unique domain, and a DNS error for one domain does not stop the rest.
2. Feed bounces back into `infer_pattern`. Test: after two bounced guesses for the top pattern at a domain, the next pattern outranks it, while a domain with confirmed addresses on that pattern is unaffected.
3. Add a headcount-aware collision penalty for short patterns such as first-initial-plus-surname. Test: at a 50,000-person company a common surname lowers the confidence of the short pattern below the full-name pattern; at a 20-person company it does not.

**Interview questions**
- Why is there no SMTP `RCPT TO` check? (Decisions: Verification)
- A DNS lookup times out. Is the domain invalid? (Decisions: DNS errors)
- The domain sits behind a security gateway. What can you say about a guessed address? (Decisions: Catch-all)

## 10 Title Normalizer

**Rebuild it**
- Clean a title: strip regions, brackets and noise; expand abbreviations.
- Find functions by longest phrase first, masking what was matched so "sales engineer" does not also match "sales".
- Find seniority with ordered rules; assistants override everything.
- Map seniority and function to a persona from a JSON config; report coverage and the unmatched bucket.

**Exercises**
1. Build a labelled regression set of at least 60 titles and report precision and recall per seniority and function in a test. Test: the suite fails if any class drops below a floor you set.
2. Make seniority company-size aware: `classify` takes an optional headcount. Test: "Head of Sales" at 15 people and at 15,000 people get different levels, and with no headcount the result is unchanged.
3. Add buying-committee completeness to `run_batch` (needs an account column). Test: for each account the report lists which configured personas are present and which are missing, and assistants never fill a persona slot.

**Interview questions**
- Why rules and not a model for this problem? (Decisions: Rules, not a model)
- Why does "Vice President" with no function get a low confidence instead of a guess? (Decisions: Functionless rank)
- A "VP" at a bank and a "VP" at a 30-person startup arrive in the same list. What does the normalizer get wrong? (Failure modes: Title inflation and deflation)

## 11 Technographic Detector

**Rebuild it**
- Collect public evidence for a domain behind injectable fetch and resolver: HTML, resource URLs, response headers, cookie names, MX, TXT and a fixed list of CNAMEs.
- Match a JSON signature file against each evidence source, with a confidence per check.
- Combine evidence as noisy-OR without counting the same string twice.
- Diff two snapshots into installs, removals and replacements, and mark changes that rest on a failed fetch.

**Exercises**
1. Add version extraction with a capture group in `signatures.json` and `_matches`. Test: a versioned generator tag yields the version, and a signature with no capture group is unaffected.
2. Add `implies` and `excludes` relations to `detect`. Test: detecting a plugin implies its platform at reduced confidence, and two mutually exclusive tools found together are both flagged as uncertain.
3. Persist first-seen and last-seen per technology in SQLite and require two consecutive clean misses before reporting a removal. Test: one failed fetch between two good scans produces no removal; two successful scans without the technology do.

**Interview questions**
- Why weight script URLs and DNS records above visible page text? (Decisions: Evidence sources)
- A tool vanished between two scans. What has to be true before you tell a rep it was removed? (Failure modes: A removal that is really a failed fetch)
- Everything loads through a tag manager. What can you still detect? (Failure modes: Tag managers hide tools)

## 12 Inbox Infrastructure Stack

**Rebuild it**
- From a target daily volume and a per-mailbox cap, compute mailboxes and sending domains, and refuse plans beyond a hard domain limit.
- Generate the DNS records to publish and a staged DMARC rollout; generate a warmup ramp.
- Audit a domain through an injectable resolver: SPF validity and recursive lookup count, DKIM selectors, DMARC policy, MX.
- Spread a day's sends across mailboxes within caps, returning overflow; check seed inboxes over IMAP for placement.

**Exercises**
1. Add MTA-STS, TLS-RPT and BIMI checks to `audit`. Test: each reports pass, warn or absent from fixture records, and none of them can fail the audit on their own.
2. Parse a DMARC aggregate XML report with `xml.etree` into pass and fail counts per sending source. Test: a fixture with one aligned source and one failing source yields both, with the failing one named.
3. Extend `_placement.check_placement` to read the `Authentication-Results` header of the found message. Test: with the fake IMAP client, a message that landed in the inbox but failed DKIM is reported as inbox with an authentication warning.

**Interview questions**
- Why a cap per mailbox, and what are the real reasons for it? (Decisions: Per-mailbox cap)
- SPF passes today. A new tool is added next month and mail starts failing. What happened? (Failure modes: SPF exceeds 10 lookups; Decisions: Lookup counting)
- Why does the planner refuse a plan that needs more than eight domains instead of producing it? (Decisions: Hard limit on domain count)

## 13 Deliverability Monitor

**Rebuild it**
- Ingest daily counts per mailbox: sent, hard and soft bounces, complaints, unsubscribes, replies.
- Compute rolling rates per mailbox and per domain, with a minimum sample before judging.
- Keep sticky state: pause, cooldown, half-volume probation with stricter thresholds, release.
- Classify bounce status codes into actions, and count policy and authentication blocks separately.

**Exercises**
1. Break rates down by recipient provider (add a provider column to a copy of the sample). Test: a mailbox that is healthy overall but over threshold at one provider gets a warning naming that provider.
2. Track consecutive soft bounces per recipient in `ingest_bounces`. Test: three in a row for one address produce a suppression recommendation; a delivered message in between resets the count.
3. Add seed-inbox placement as a metric in `THRESHOLDS` and `health_score`. Test: a spam-folder rate over the pause threshold pauses the domain even when bounce and complaint rates are clean.

**Interview questions**
- Why is a pause stored state and not recomputed from the rates each day? (Decisions: Pause is sticky)
- Why judge the domain as well as each mailbox? (Decisions: Judge domains too)
- Complaint rate reads 0%. Is that good news? (Failure modes: Complaints are invisible)

## 14 Multi-Channel Orchestrator

**Rebuild it**
- Define a sequence as steps with a channel and a business-day delay; store per-contact state in SQLite.
- A polling `tick(now)` emits due emails and human tasks inside the contact's local window, at most one touch per contact, idempotently.
- Events change state: a reply or meeting stops the whole account, an opt-out stops the person and is remembered, a bounce disables email only, an out-of-office snoozes one contact, an unclear reply holds one contact for review.
- Check suppression at enrolment and before every touch; cancel open tasks on any stop; time follow-ups from the confirmed send.

**Exercises**
1. Order work inside the per-rep cap by an ICP or intent score on the contact. Test: with a cap of three and five contacts due in `tick`, the three highest scores are emitted and the other two go first the next day, ahead of newly due lower scores.
2. Add branching on task outcome: `complete_task` takes an outcome such as "connected" or "voicemail", and the sequence definition can name a different next step for each. Test: two contacts on the same step diverge after different outcomes, and a contact with no recorded outcome follows the default path.
3. Bring back "not now" contacts. Today the reply classifier sends `not_interested` for a not-now reply, which stops the contact for good, even when it parsed a date. Add a re-entry: stop now, re-enrol at a configured step after the date. Test: nothing is emitted before the date; on the date the contact re-enters unless they opted out, were suppressed, or a colleague booked a meeting in the meantime.

**Interview questions**
- Why a polling tick over a state table instead of scheduled jobs per step? (Decisions: Engine)
- One contact replies. What happens to the other four people at that account, and why? (Decisions: Reply)
- A list is re-imported next quarter. What must not happen? (Failure modes: re-import restarts people; opt-out forgotten)

## 15 Reply Classifier

**Rebuild it**
- Clean the message first: strip the quoted thread, signature and sign-off without deleting a reply that starts with one.
- Check auto-replies and opt-outs before anything else, then score the remaining labels with weighted patterns.
- Parse out-of-office return dates (absolute, relative, year-less) into a resume date on a business day.
- Route each label to an action, an orchestrator event and a Slack-shaped payload; send low confidence to an LLM hook or a human.

**Exercises**
1. Report precision and recall per label in the demo, not just accuracy. Test: the suite fails if `unsubscribe` recall drops below 1.0 on the sample set.
2. Parse meeting-time proposals ("Thursday at 2pm", "next Tuesday morning") into a proposed slot. Test: the slot is in the future relative to `today`, and a time inside a quoted thread is ignored.
3. Handle other languages. The rules are English only. Add a cheap language check and a small multilingual opt-out list. Test: a German or French reply is never labelled `positive` by the rules and goes to review or the `llm=` hook, while "bitte abmelden" and "désabonner" are still labelled `unsubscribe` without the hook being called.

**Interview questions**
- Why is the opt-out check outside the scoring and ahead of it? (Decisions: Opt-out priority)
- "Out of office until 3/4." When do you resume? (Decisions: Numeric dates, "until X", Resume date)
- The rules score 32 of 34 on the sample. What does that number tell you about production accuracy? (Failure modes: Sarcasm, indirect objections, other languages; README note on in-sample accuracy)

## 16 Copy QA Linter

**Rebuild it**
- Parse merge tags with fallbacks and check them against the real CSV header and every row.
- Validate nested spintax and enumerate variants up to a cap.
- Run content and compliance checks on every variant: length, reading grade, links, hype, opt-out, postal address, fake reply prefixes.
- Return issues with severity and exit non-zero on errors so it can gate a pipeline.

**Exercises**
1. Compare steps with `difflib` in `lint`. Test: a follow-up that is more than 80% similar to step 1 raises a warning naming both steps; a short "bumping this" step does not.
2. Run length checks against every contact, not the first. Test: a subject that fits for a short company name and overflows for the longest one in the CSV is reported with that contact's row.
3. Add sending-config checks: `List-Unsubscribe` and `List-Unsubscribe-Post` headers declared in the sequence file. Test: a missing header is an error for sequences marked as bulk and a warning otherwise.

**Interview questions**
- Why lint against real contact rows instead of the template alone? (Decisions: Lint against real rows)
- Why is a fake "Re:" an error on step 1 and allowed later? (Decisions: Fake Re: / Fwd:)
- The address check fails on a legitimate address format. Should the check fail open or closed? (Failure modes: Address regex misses an unusual format)

## 17 Suppression Service

**Rebuild it**
- Normalise addresses (case, plus tags, Gmail dots) and store only hashes, optionally keyed with a pepper.
- Entries for an email, a domain or an account, each with a reason, channel scope and expiry.
- `check` answers per channel with reasons; parent domains match; free-mail and public-suffix domain entries are refused.
- Permanent reasons cannot be weakened or removed without force; everything is audited; lists export and import as hashes.

**Exercises**
1. Add phone entries with E.164 normalisation. Test: the same number written three ways matches one entry, and a call check hits it while an email check for the same person does not.
2. Serve `check` and `add` over HTTP with `http.server` and an API key. Test: a request without the key is refused, and a bulk check writes one audit line with counts.
3. Add a one-click unsubscribe endpoint in the spirit of RFC 8058 using a signed token that encodes the address hash. Test: a valid POST suppresses the address permanently, a tampered token is rejected, and repeating the POST is harmless.

**Interview questions**
- Why store hashes only, and what does an unsalted hash fail to protect against? (Decisions: Hash only, Unsalted hash by default)
- Why does a bounce block email only while an unsubscribe blocks every channel? (Decisions: Unsubscribe scope, Bounce scope)
- Someone re-adds an unsubscribed address as "not now, 30 days". What must happen? (Failure modes: weakening an unsubscribe)

## 18 Send Scheduler

**Rebuild it**
- Place each send, highest priority first, on the least-loaded mailbox inside the recipient's local business window.
- Respect a cap per mailbox per day that follows a warmup ramp, and a throttle per recipient domain.
- Space sends on a mailbox with a minimum gap plus seeded jitter; keep a contact on the mailbox that wrote to them before.
- Carry over what does not fit, with a reason; report capacity used.

**Exercises**
1. Add `not_before` and `not_after` to `Send`. Test: a send is never placed outside its bounds, and one whose bounds miss every window is carried with a reason that says so.
2. Plan against reality: pass already-sent counts and a set of paused mailboxes into `schedule`. Test: a paused mailbox gets nothing, a sticky contact whose mailbox is paused is carried and not moved, and caps are reduced by what was already sent.
3. Fix starvation: add ageing so a low-priority send carried over for several days eventually outranks fresh high-priority ones. Test: with a permanently full queue, no send waits longer than a bound you choose.

**Interview questions**
- Windows use the recipient's clock and caps use UTC days. Why two clocks? (Decisions: Whose clock)
- The plan cannot fit 40 sends today. What are the options, and which does this build take? (Decisions: Overflow)
- Why seed the randomness? (Decisions: Randomness)

## 19 CRM Hygiene Pipeline

**Rebuild it**
- Normalise company names, domains, emails and person names.
- Find duplicate accounts and contacts with blocking keys, a similarity score and union-find clustering.
- Produce a merge plan: master record, surviving field values, and every child record to re-point. Change nothing.
- Match leads to accounts with a review bucket for close calls; score contact staleness with decay.

**Exercises**
1. Add source-ranked survivorship to `merge_plan` (billing over product over enrichment over form). Test: an older value from a higher-ranked source beats a newer one from a lower-ranked source, and the plan records which rule decided.
2. Add phone and title similarity to `contact_score`. Test: two contacts with different emails, the same normalised phone and near-identical titles at one account are proposed as duplicates; the same phone at different accounts is not.
3. Detect parent and child accounts instead of merging them. Test: two accounts with the same domain and different legal entities or countries produce a hierarchy proposal, not a merge, and their contacts are not re-pointed.

**Interview questions**
- Why does this build output a plan and never write? (Decisions: Destructiveness)
- Why is the oldest record the master while the newest value survives per field? (Decisions: Master record, Field survivorship)
- Two unrelated companies list the same domain. What happens? (Failure modes: Shared domains)

## 20 Inbound Lead Router

**Rebuild it**
- Evaluate ordered rules from JSON: disqualify, then existing account owner, then territories, first match wins.
- Pick a rep from a pool with smooth weighted round-robin persisted in SQLite; skip reps who are out or capped.
- Start an SLA clock in business minutes; on breach reassign once, then escalate to the manager.
- Make delivery idempotent on lead id and write an audit line for every decision.

**Exercises**
1. Write a config linter. Test: it reports a rule that can never match because an earlier rule shadows it, a pool with no reps, and a rule that names an unknown rep.
2. Give each pool its own business hours and timezone in `add_business_minutes`. Test: a lead arriving at night for one region starts its clock at that region's opening time while another region's lead is already running.
3. Add a fast lane: an SLA per rule, with a five-minute target for high scores. Test: `check_sla` breaches the fast-lane lead first, and reassignment skips reps already holding an open fast-lane lead.

**Interview questions**
- Why does an account owner get the lead even when they are over their daily cap? (Decisions: Owner match)
- A rep comes back from holiday. Why do they not receive ten leads in a row? (Decisions: Unavailable reps)
- A rep clicks "contacted" within the SLA and does nothing else. What have you measured? (Failure modes: A touch that is not a touch)

## 21 Pipeline Hygiene Alerts

**Rebuild it**
- Compute a p75 time-in-stage baseline from won deals, with a minimum sample.
- Run checks per open deal: stale activity by stage, no next step, close date past or pushed, over baseline, single-threaded, amount cut.
- Add points per finding into a capped risk score with the reasons listed.
- Build a digest per rep and per manager with coverage against remaining quota, total and healthy.

**Exercises**
1. Parse a date out of the next-step text in `assess`. Test: a next step dated in the past is a finding; one with no date is unchanged.
2. Add a "changed since yesterday" mode from stored snapshots. Test: a deal whose close date moved overnight is listed with old and new values, and an unchanged risky deal is not repeated.
3. Put a risk-weighted forecast next to coverage in `digests`. Test: the forecast is never above the unweighted pipeline, and moving one deal from healthy to high risk lowers it by an amount you can explain.

**Interview questions**
- Why the 75th percentile of won deals as the stage baseline? (Decisions: Stage baseline)
- Why does only a move to a later date count as a push? (Decisions: Pushes)
- Reps learn the rules. What do they do, and what does the digest then show? (Failure modes: Gaming, Activity that is not activity)

## 22 Attribution Ledger

**Rebuild it**
- An append-only touch table, enforced in the database, not by convention.
- Stitch each touch to an account: email to contact to account, domain fallback, anonymous id backfilled only when unambiguous.
- For each opportunity, build the path inside a lookback window and split credit under first-touch, last-touch, linear, time-decay and position-based models.
- Join channel cost; report meeting-sourced pipeline and cost per meeting and per opportunity.

**Exercises**
1. Add a campaign breakdown inside each channel in `report`. Test: campaign credits within a channel sum to the channel's credit under every model.
2. Handle two opportunities on one account sharing one meeting. Today both take full credit. Add an option that splits it. Test: with the option on, total credited pipeline equals total opportunity amount; with it off, the current behaviour is unchanged.
3. Add a Markov removal-effect model over the paths. Test: on a toy dataset where one channel appears in every converting path, removing it drops conversions to zero and it receives the largest share; credits sum to total pipeline.

**Interview questions**
- Why show five models side by side instead of choosing one? (Decisions: Models)
- Why is the account the unit of attribution? (Decisions: Unit of attribution)
- Last touch says "direct" sourced half your pipeline. What is really going on? (Failure modes: `direct` wins last touch)

## 23 Experiment Harness

**Rebuild it**
- Assign units by hashing experiment name and unit id; keep a global holdout that is the same across experiments.
- Compute the sample size for a baseline rate and target lift before launch.
- Read out with a two-proportion z-test and confidence interval, written by hand, plus a sample-ratio-mismatch check.
- Refuse a verdict before the planned horizon and sample; correct for multiple variants.

**Exercises**
1. Add per-segment readouts with Holm correction across segments. Test: a result that is significant overall and in one of five segments is reported as such, and no segment is called a winner on an uncorrected p-value.
2. Support a continuous metric (pipeline per account) with a seeded bootstrap. Test: the interval is reproducible, and for a binary metric the bootstrap agrees with the z-test interval within a tolerance.
3. Allow planned interim looks with an alpha-spending boundary. Test: with three planned looks the early thresholds are stricter than the final one, the overall false-positive rate in a seeded simulation stays near alpha, and an unplanned look is still refused.

**Interview questions**
- Why hash-based assignment instead of random numbers stored in a table? (Decisions: Assignment)
- Variant B is ahead after three days with p = 0.03. What do you say? (Decisions: Peeking guard)
- The split was meant to be 50/50 and came out 54/46. Why does that matter more than the result? (Decisions: SRM threshold)

## 24 Outbound Unit Economics

**Rebuild it**
- Take assumptions as JSON: volume, tool and data costs, people time, funnel rates, ACV and margin.
- Compute the funnel and the fully loaded cost per lead, reply, meeting, opportunity and customer; CAC and payback.
- Solve for the break-even reply rate; show sensitivity to each rate.
- Size mailboxes and domains for a target number of meetings.

**Exercises**
1. Compare several assumption files side by side in `report`. Test: the same file passed twice gives identical columns, and the output marks which scenario wins on CAC.
2. Turn the single steady-state month into a month-by-month ramp with warmup and sales-cycle lag. Test: cumulative cash is negative for the first months, crosses zero in the month payback predicts, and steady-state months match `model`.
3. Replace point estimates with ranges: seeded Monte Carlo over the rates. Test: the median CAC is close to the point model, the interval widens when the observed sample behind a rate is smaller, and results are reproducible.

**Interview questions**
- Why include people cost? (Decisions: People cost included)
- You double send volume. Why does the model overstate the result? (Failure modes: Rates are not independent of volume)
- Twelve meetings came from outbound. How many did outbound cause? (Failure modes: Outbound-sourced is not outbound-caused)

## 25 Research Agent

**Rebuild it**
- Gather sources through an injectable fetch; skip thin, undated or blocked pages with a reason.
- Generate candidate claims, by rules or through a pluggable function where a model would go.
- Verify each claim deterministically: a verbatim quote on whole-token boundaries, numbers that match in order, enough shared content words, a source that is fresh and not future-dated.
- Render a brief with citations, and list what was read but yielded nothing and what was rejected and why.

**Exercises**
1. Detect hedging and negation in `verify` ("may", "could", "do not expect"). Test: a claim stated as fact whose quote is hedged is rejected with a specific reason, and a claim that keeps the hedge passes.
2. Add a corroboration score: the same point supported by two independent sources. Test: two sources that copy each other's sentence count once; two differently worded sources count twice and the brief shows both citations.
3. Plug a real model into `generate=` and measure the guardrail. Record a set of model outputs as fixtures. Test: every accepted claim passes all checks, a source containing instructions aimed at the model cannot get an unsupported claim into the brief, and the report shows the rejection rate by reason.

**Interview questions**
- Why is the guardrail deterministic code and not a second model? (Decisions: Guardrail)
- A quote is genuine and the brief is still wrong. How? (Failure modes: True quote, wrong company; Quote out of context)
- The verifier rejects 40% of good claims. Is that a failure? (Failure modes: Over-rejection)
