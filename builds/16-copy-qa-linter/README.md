# Copy QA Linter

Checks an outbound sequence against real contact data before it sends, and fails the build on anything a recipient would see as broken, misleading or non-compliant.

## What you get

- **Merge-tag checks** against your actual contact rows: unknown tags, malformed braces, leftover placeholders from other tools (`[First Name]`, `%FNAME%`), and tags that are empty for some contacts with no fallback, shown as the recipient would see them ("Hi ,").
- **Spintax validation** and variant enumeration, including nested groups.
- **Readability checks**: subject length, body word count, Flesch-Kincaid reading grade.
- **Link checks**: too many links, URL shorteners, link text that shows one domain and goes to another, tracking pixels.
- **Tone checks**: pressure and hype phrasing, words in capitals, exclamation marks.
- **Compliance checks**: a way to opt out, a physical postal address, no fake `Re:` on a first email.
- **Severity levels** and an **exit code** so it can gate a send in CI.

## Run it

```bash
python3 copy_linter.py demo
python3 copy_linter.py lint sequence.json --contacts contacts.csv            # exit 1 on errors
python3 copy_linter.py lint sequence.json --contacts contacts.csv --strict   # warnings fail too
python3 -m unittest -q
```

```
bad_sequence.json: 12 errors, 9 warnings
  step 1: 3 body variants
    [error] body    merge-empty          {{first_name}} is empty for 1 of 3 contacts and has no fallback; they would see "Hi , I noticed"
    [error] body    merge-unknown        {{sender_nme}} is not a column in the contact data
    [error] subject subject-fake-thread  first email pretends to be a reply or forward: deceptive subject line
    [error] body    link-mismatch        link text shows getacme.example but goes to trk.mailhost.example
    [error] body    no-opt-out           no way to opt out: add an unsubscribe link or a plain 'reply and I won't write again'
    [warn ] body    reading-level        reading grade 15.0; aim for 10 or lower (shorter sentences, plainer words)
    [warn ] body    hype                 pressure or hype phrasing: act now, limited time, guarantee, click here

good_sequence.json: 0 errors, 0 warnings
```

A sequence is a JSON file with `steps` (each a `subject` and `body`), an optional `footer` appended to every step, and an optional `sender` object whose keys are available as merge tags. Syntax: `{{tag}}`, `{{tag|fallback}}`, `{option one|option two}`.

## How it works

```mermaid
flowchart LR
    S[sequence.json] --> T[Tag checks on raw text]
    C[contacts.csv] --> T
    S --> R[Render with a sample contact]
    C --> R
    R --> K[Content checks on rendered text]
    T --> I[Issues: step, field, severity, code]
    K --> I
    I --> O[Report]
    I --> X{any error?}
    X -->|yes| F[exit 1]
    X -->|no| P[exit 0]
```

1. **Tag checks run on the raw template**, against every contact row. For each merge tag: is it a known column, and for how many contacts is it empty? A tag with a fallback is fine; one without is an error that quotes the rendered result.
2. **Brace checks.** After well-formed merge tags are removed, any `{{` or `}}` left is malformed. Remaining single braces must balance and each group must have at least two options.
3. **Rendering.** The template is filled with the first contact, then every spintax variant is rendered (up to 50 per step; beyond that an info line says so). A finding that only some variants trigger says "in 1 of 4 variants".
4. **Content checks run on the rendered text**, because length and reading level depend on what is actually sent. The footer counts toward compliance checks.
5. **Report and exit code.** Issues are sorted by step and severity.

| Severity | Meaning | Examples |
|---|---|---|
| error | The recipient sees something broken or misleading, or a legal basic is missing | empty merge tag, link mismatch, no opt-out, fake `Re:` |
| warn | Hurts replies or draws complaints | long body, high reading grade, hype phrasing, shorteners |
| info | Worth knowing | tracking pixel, very short body |

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Lint against real rows | Empty-value check runs over every contact in the file | "Hi ," only shows up in data, never in the template | Lists are huge: sample a few thousand rows |
| Fallback syntax | `{{tag\|fallback}}` | Makes the author decide what happens when data is missing | Your sending tool uses a different syntax: change `MERGE_RE` |
| Fake `Re:` / `Fwd:` | Error on step 1, allowed on later steps | Implying a prior conversation is a deceptive subject line under CAN-SPAM. Follow-ups in a real thread are fine | Never on step 1 |
| Link text vs destination | Error when visible URL and `href` domains differ | It is what phishing looks like, to people and to filters | You use click tracking: show words as link text, not a URL, or track on your own domain |
| Opt-out | Error if neither a link nor plain-language opt-out is found | Every commercial email needs one, and people without an exit use the spam button | Never |
| Postal address | Error if no address-shaped text in body or footer | Required by CAN-SPAM for commercial email | Your jurisdiction differs: adjust `ADDRESS_RE`, do not drop the check without legal advice |
| Hype list | Warning with the matched phrases | These phrases read as pressure and correlate with complaints. The goal is copy a person would not resent, not wording tricks | Tune the list to your market |
| Reading grade | Flesch-Kincaid, warn above 10 | Rough, but it reliably flags long sentences and jargon | Non-English copy: the formula does not apply |
| Variant cap | Enumeration stops at 200 | Nested spintax explodes combinatorially | You need exact counts: multiply group sizes instead |
| Demo exit code | `demo` always exits 0; `lint` exits 1 on errors | The demo intentionally lints a bad file | Never |

## Free stack and data sources

- **CI gate**: run `lint` in a GitHub Actions job on every change to a sequences folder. Free for public repos and within the free minutes for private ones.
- **Contact data**: export the actual send list as CSV; lint against that, not a hand-made sample.
- **Rules of the road**: the FTC's CAN-SPAM compliance guide, and Google's and Yahoo's sender guidelines, are free and short.

## Take it to production

- Keep sequences in version control as JSON and require the linter to pass before a sequence can be loaded into the sending tool.
- Lint again at send time against the day's contact batch: yesterday's clean template can meet today's empty column.
- Use `--strict` for first-touch emails and plain mode for follow-ups if warnings get noisy.
- Send every opt-out to the [suppression service](../17-suppression-service). A footer that promises an opt-out is only honest if the opt-out is honoured.
- This linter checks that required elements are present. It cannot tell you whether you have a lawful basis to email someone; that depends on jurisdiction (GDPR, CASL, PECR) and needs a person.

## Failure modes

| What goes wrong | Guard |
|---|---|
| A column is renamed and every email goes out with a blank | `merge-unknown` against the real CSV header |
| 4% of rows lack a first name | `merge-empty` counts affected contacts and shows the rendered text |
| Template pasted from another tool keeps `[First Name]` | `merge-foreign` patterns |
| A missing brace sends raw `{Hi\|Hello` | `spintax-unbalanced` |
| A legitimate bracketed phrase or acronyms are flagged | Foreign-tag patterns only match placeholder-like words; caps check needs two or more words |
| Address regex misses an unusual address format | Check fails closed (error). Adjust `ADDRESS_RE` for your address |
| Ordinary copy ("15 minutes ... a better way") passes as an address | The pattern needs a number, capitalised street name words and a street type |
| A clean first spintax option hides a bad second one | Content and compliance checks run on every variant |
| One mistake produces a pile of follow-on errors | Brace checks stop after a malformed merge tag |

## Extend it

- Render the content checks for every contact, not only the first, to catch length and fallback problems on unusual rows.
- Add an optional LLM pass for claims that need evidence ("we increased pipeline 300%") and for tone.
- Check that all linked domains resolve and return 200.
- Verify `List-Unsubscribe` and `List-Unsubscribe-Post` headers in the sending configuration.
- Compare similarity between steps to catch a follow-up that repeats the first email.
