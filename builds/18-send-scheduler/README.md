# Send Scheduler

Turns a queue of pending emails into a second-by-second send plan that respects mailbox caps, warmup ramps, recipient business hours and per-domain throttles, and tells you what did not fit and why.

## What you get

- A planner that assigns every send a mailbox and a UTC timestamp inside the **recipient's** local business hours
- Per-mailbox daily caps with a linear **warmup ramp** for new mailboxes
- A per-recipient-domain daily throttle, so one company never gets ten emails on the same morning
- Seeded spacing: a minimum gap plus jitter per mailbox, and a random start offset so the queue does not fire at 09:00:00
- Priority ordering, sticky mailboxes for follow-ups, least-loaded distribution across mailboxes
- A carry-over list with a reason per send, and a capacity report per mailbox per day

## Run it

```bash
python3 send_scheduler.py demo
python3 send_scheduler.py plan sample_data/queue.csv sample_data/mailboxes.json --start 2026-03-02T07:00:00
python3 -m unittest
```

```
utc              recipient local       mailbox                   to
Mon 02 07:30:28  Mon 15:30 +08       ada@tryacme.example       milo@wayne.example
Mon 02 08:08:26  Mon 09:08 CET       ada@getacme.example       omar@wonka.example
Mon 02 14:09:53  Mon 09:09 EST       ada@tryacme.example       bram@northwind.example
Mon 02 17:12:23  Mon 09:12 PST       ada@getacme.example       jude@umbrella.example

scheduled 20, carried over 10 {'recipient domain throttle': 2, 'mailbox capacity': 7, 'no business day in horizon': 1}
  2026-03-02  ada@getacme.example       8/8  ########
  2026-03-02  ada@acme-mail.example     2/2  ##
  carry s04   esme@northwind.example       recipient domain throttle
  carry s25   zoe@prestige.example         no business day in horizon
```

The demo plans 30 sends across three mailboxes (one still warming up) starting Monday 07:00 UTC, with Tuesday marked as a holiday.

## How it works

```mermaid
flowchart TD
    A[Queue of sends] --> B[Sort by priority,<br/>queue order breaks ties]
    B --> C[Next send]
    C --> D[Next recipient-local day in horizon]
    D --> E{Weekday, not a holiday,<br/>window still open?}
    E -- no --> D
    E -- yes --> F{Recipient domain<br/>under daily throttle?}
    F -- no --> D
    F -- yes --> G[Mailboxes, least loaded first<br/>or the sticky one]
    G --> H{Slot with min gap<br/>and cap left?}
    H -- no, all mailboxes --> D
    H -- yes --> I[Book slot]
    D -- horizon exhausted --> J[Carry over with reason]
    I --> C
    J --> C
```

1. Sends are sorted by priority. Python's sort is stable, so equal priorities keep queue order.
2. For each send, the planner walks the recipient's local calendar days from `start`. It skips weekends, holidays and days whose window already closed.
3. The window (default 09:00 to 17:00 local) is converted to UTC. The send starts looking for a slot at a random offset into the window (`spread_s`).
4. Mailboxes are tried least-loaded first, by `used / cap` for that day. A send with a sticky `mailbox` only tries that one.
5. Inside a mailbox, the slot is the earliest time that keeps `min_gap_s + jitter` from every send already booked, on a UTC day where the mailbox still has cap. A warming mailbox has `cap = ramp_start + ramp_step × days since warmup started`, up to `daily_cap`.
6. If no mailbox fits on any day in the horizon, the send goes to the carry-over list with the last reason it failed.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Whose clock | Windows are in the recipient's timezone, caps are counted per UTC day | Open rates depend on the recipient's morning; mailbox providers count volume on their own clock | Your provider resets caps on another clock: change the day key in `_fit` |
| Placement | Greedy, one send at a time, highest priority first | Easy to reason about and to explain when a rep asks why their email went late | You need a provably optimal fill: model it as an assignment problem |
| Distribution | Least-loaded mailbox by share of cap used | A warming mailbox with a cap of 5 should not get the same count as one with 40 | You pin prospects to a sender persona: set `mailbox` on every send |
| Spacing | Minimum gap plus seeded jitter per send, random start offset in the window | Bursts trip provider rate limits and concentrate risk; spreading sends keeps each mailbox well inside its limits | Higher volume per mailbox: lower `min_gap_s`, but look at your caps first |
| Domain throttle | Max 3 per recipient domain per recipient-local day, across all mailboxes | Several cold emails to one company on one morning get you reported by their IT | Enterprise ABM with deliberate multi-threading: raise it for named accounts |
| Warmup | Linear ramp stored on the mailbox | Simple and conservative. The ramp is the single biggest lever on new-domain reputation | Your warmup tool reports a daily allowance: read the cap from it |
| Overflow | Carried over with a reason, never dropped or squeezed in | The reason tells you whether to add mailboxes, extend the horizon or thin a list | Sends expire (event invites): add a `not_after` field and drop past it |
| Randomness | One seeded `random.Random` per plan | Re-planning the same queue gives the same plan, so diffs are meaningful | You re-plan many times a day: derive the seed from the date |

## Free stack and data sources

- **Timezones**: `zoneinfo` from the standard library. Infer the recipient's zone from company HQ country or state, or from the phone prefix; default to the account's zone.
- **Holidays**: a hand-kept list per country goes a long way. Public holiday calendars are published by most governments as `.ics` files.
- **Mailbox caps**: Google Workspace and Microsoft 365 publish hard sending limits. Keep cold outbound far below them (20 to 40 a day per mailbox is the common practice).
- **Queue**: a CSV export from your sequencer or a `pending_sends` table.

## Take it to production

- Run the planner once a day (or hourly) and write the plan to a table. A small worker sends whatever has `at <= now` and marks it sent.
- Subtract what was already sent today from each cap before planning, so a re-plan in the afternoon does not double the volume.
- Feed carry-over back into the next run's queue with a bumped priority, so nothing starves.
- Wire the deliverability monitor (build 13) to lower `daily_cap` or pause a mailbox when bounce or spam rates climb.
- Check the suppression list (build 17) right before the actual send, not at planning time.

## Failure modes

- **Bad timezone on a row.** A send whose `tz` is not a known IANA zone is carried over with the reason `unknown timezone`, and the rest of the queue is still planned.
- **Start time offsets.** `--start` is read as UTC unless it carries an offset (`+02:00`, `Z`), in which case it is converted.

- **Wrong timezone.** A bad zone guess sends at 03:00 local. Track reply rate by local send hour to catch it, and default unknowns to the account's HQ zone.
- **Planning against stale caps.** If another tool also sends from the same mailbox, the plan overshoots. One system must own the cap.
- **Starvation.** A steady stream of high-priority sends can push low-priority ones out forever. Age-based priority bumps fix it.
- **Daylight saving.** `zoneinfo` handles it, but only if the host has current tz data. On minimal containers install `tzdata`.
- **Sticky mailbox at cap.** A follow-up tied to a full or paused mailbox waits. Decide whether thread continuity or timing matters more for that step.

## Extend it

- Subtract already-sent counts and paused mailboxes read from a status table
- Per-step windows (first touch in the morning, follow-ups after lunch)
- Weighted distribution by mailbox health score instead of raw cap
- `not_before` and `not_after` per send for event-driven emails
- An `.ics` or Gantt-style export of the plan for review
