# Contributing

Every build in this repo follows the same rules so that anyone can clone, run, read and steal any folder on its own.

## The rules

1. **Free to run.** Python 3.10+ standard library only. No `pip install`, no API keys, no paid data. If a build can use a free public source (DNS-over-HTTPS, SEC EDGAR, public job-board APIs, RSS), put it behind a `--live` flag.
2. **Offline by default.** `demo` and the tests never touch the network. Anything that does I/O takes an injectable function (`fetch=`, `resolver=`, `now=`) so tests can fake it.
3. **Self-contained folders.** No imports across builds. Copy one folder out of the repo and it still works.
4. **Synthetic data only.** Sample data uses made-up companies on reserved domains (`acme.example`, `example.com`). No real people, no scraped personal data.
5. **Deterministic.** Seed any randomness; pass time in as a parameter instead of calling `datetime.now()` deep inside logic.
6. **Rules first, LLM optional.** Ship a baseline that works with no model. Say in the README where an LLM would slot in and what it would improve.
7. **Document the decisions.** The code is half the value. The other half is why it is built that way and when you would choose differently.

## Folder layout

```
builds/NN-build-name/
  README.md              # follows the template below
  build_name.py          # the one entrypoint: library + CLI with a `demo` subcommand
  _helpers.py            # optional; extra modules start with an underscore
  test_build_name.py     # unittest, offline, fast
  sample_data/           # small synthetic inputs
```

Exactly one `.py` file per build may lack a `test_` or `_` prefix. `make demo` runs `python3 <that file> demo` for every build, and `make test` runs `python3 -m unittest` inside every build folder. Both must pass.

Keep the entrypoint around 150 to 300 lines. If it needs more, the scope is too wide: split the build.

## README template

```markdown
# Build name

One sentence: what it does and for whom.

## What you get
Three to five bullets describing the working pieces.

## Run it
The exact commands, and a trimmed sample of the output.

## How it works
A mermaid flowchart plus a short walkthrough of the pipeline.

## Decisions
| Decision | What this build does | Why | Change it when |

## Free stack and data sources
What to plug in for real data without paying.

## Take it to production
What changes at real volume: scheduling, storage, secrets, the systems it connects to.

## Failure modes
How this breaks in the real world and what guards against it.

## Extend it
Three to five next steps.
```

## Adding a new build

1. Pick an idea from [docs/backlog.md](docs/backlog.md) or open an issue proposing one.
2. Copy the layout of [builds/06-waterfall-enrichment-router](builds/06-waterfall-enrichment-router), the reference for style.
3. Run `make test demo`.
4. Add a row to the catalog in the root README and remove the idea from the backlog.

## Compliance note

These are engineering references. Sending email, scraping sites and processing personal data are regulated (CAN-SPAM, GDPR, CASL, site terms of service). Each build's README flags the obvious issues, but you are responsible for how you use them.
