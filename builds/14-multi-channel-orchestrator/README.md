# Multi-Channel Orchestrator

Runs one sequence per contact across email, LinkedIn and phone, and stops every channel the moment the contact or a colleague responds.

## What you get

- A **sequence state machine**: ordered steps with a channel, a template and a delay in business days.
- **Per-contact state in SQLite**: current step, next due date, status and the reason it stopped.
- **Local business hours**: a touch is only emitted on a weekday between 09:00 and 17:00 in the contact's own time.
- **Cross-channel suppression**: reply, meeting booked, opt-out, not interested or wrong person on any channel stops all of them. Replies and meetings also stop colleagues at the same account.
- **Channel fallback**: no phone number means the call step is skipped and the sequence keeps its rhythm. A bounced email disables email steps but leaves calls and LinkedIn running.
- **Per-rep daily caps** and a daily task queue: emails are `send` items for your sending tool, LinkedIn and calls are `task` items for a human.

## Run it

```bash
python3 orchestrator.py demo
python3 -m unittest -q
```

```
Mon 02 Nov 14:00  maya  send email    step 1 intro            -> Ada Quill
Tue 03 Nov 14:00  maya  task linkedin step 2 connection_note  -> Ada Quill
Thu 05 Nov 14:00  maya  task call     step 3 first_call       -> Ada Quill
Thu 05 Nov 18:00  EVENT  c1 replied
...
final state:
  acme.example       Ada Quill      stopped   replied                  reached step 3/6
  acme.example       Bram Oduya     stopped   colleague_replied        reached step 3/6
  globex.example     Cleo Varga     finished  sequence_complete        reached step 6/6
  hooli.example      Greta Ilves    stopped   opted_out                reached step 2/6
```

## How it works

```mermaid
flowchart TD
    EN[enroll contact] --> ST[(enrollments: step, due, status)]
    CL[tick, as often as you like] --> Q{active and due?}
    ST --> Q
    Q -->|weekend or outside 9 to 17 local| WAIT[wait]
    Q -->|suppressed| STOP[stopped]
    Q -->|no data for channel| SKIP[skip step, keep cadence] --> Q
    Q -->|rep over daily cap| WAIT
    Q -->|ok| EMIT[emit send or task] --> ADV[advance step, set next due] --> ST
    EV[events: replied, meeting_booked, opted_out, bounced] --> RULES{stop rules}
    RULES -->|contact| STOP
    RULES -->|colleagues at account| STOP
    RULES -->|bounced| NOEMAIL[email disabled, other channels continue]
```

1. **Enroll.** The contact is stored and the first step becomes due on the next business day in their timezone. Suppressed contacts are stored as stopped and never start.
2. **Tick.** Call `tick(now)` from a scheduler. It looks at every active enrollment, converts `now` to the contact's local time, and emits at most one touch per contact.
3. **Skip.** If the step's channel has no usable data, the step is logged as skipped and the next step is timed from where the skipped one would have been, so a contact without a phone number does not get emails bunched together.
4. **Advance.** After a touch, the next step is due `delay_days` business days later, and never on the same day.
5. **Events.** Anything that happens anywhere goes into `record_event`. Stop rules are a small table, `STOP_RULES`, that says what stops the contact and what stops the account.

### Why it creates LinkedIn tasks instead of sending them

LinkedIn's User Agreement prohibits bots and automated activity on the site, and accounts that automate get restricted. The account belongs to a person, not to your company, so the risk is theirs. This build puts a task in the rep's queue with the contact and the template; the rep sends it. The same goes for calls. You lose a little speed and keep the channel.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Engine | Polling `tick` over a state table | Idempotent, restartable, easy to reason about. A missed run just catches up on the next | You need second-level precision: move to a job queue with scheduled jobs |
| One touch per contact per tick, never two per day | `max(1, delay)` between steps | Two channels on the same day reads as pressure | A deliberate double tap (call then voicemail email): model it as one step |
| Delays | Business days in the contact's timezone | "Two days later" on a Friday should be Tuesday, not Sunday | You sell to people who work weekends |
| Timezones | Fixed `utc_offset` per contact | No timezone database needed, runs anywhere | You care about daylight saving: store IANA names and use `zoneinfo` |
| Reply | Stops the contact and their colleagues | Continuing to email a team after one of them answered is the fastest way to lose the account | Very large accounts with independent business units: scope by division |
| Opt-out | Stops only that person, calls `on_opt_out` | An opt-out is personal and must be recorded permanently somewhere other than this sequence | Never weaken it |
| Bounce | Disables email, keeps other channels | The address is dead; the person may still be reachable | The bounce says the person left the company: stop and find the replacement |
| Missing data | Skip the step, keep the calendar slot | Shifting later steps earlier compresses the sequence | You would rather substitute a channel (no phone: send an extra email) |
| Suppression | Checked at enrol and again before every touch | Lists change while sequences run | Never |
| Caps | Per rep, per channel, per day (UTC); overflow waits | A task queue nobody can finish gets ignored | Reps work in very different timezones: key the cap on the rep's local day |

## Free stack and data sources

- **State**: SQLite, in the standard library.
- **Scheduler**: cron, or a scheduled GitHub Actions workflow, calling `tick` every 15 minutes.
- **Email sends**: hand `send` items to your own SMTP sender (`smtplib`) within each mailbox's cap, or to your sending tool's API.
- **Tasks**: write `task` items to a Google Sheet, a CRM task object or a Slack message per rep.
- **Events**: the [reply classifier](../15-reply-classifier) produces `replied`, `opted_out`, `wrong_person` and `bounced`; your calendar tool's webhook produces `meeting_booked`.

## Take it to production

- Use a file-backed database and run `tick` from a single scheduler so two workers never emit the same step.
- Pass `is_suppressed` a function that calls the [suppression service](../17-suppression-service), and `on_opt_out` one that writes to it. The built-in `opt_outs` table is a safety net for this one database, not a replacement for a shared suppression list.
- Have reps (or your dialer) call `complete_task(contact_id, step)`; read the live queue from `open_tasks(rep)`.
- Record events from every channel: email replies, call dispositions logged by the rep, LinkedIn replies the rep marks by hand. Suppression is only as good as the events you feed in.
- Give reps a way to mark a task done or skipped, and do not advance past a task that was never done if order matters to you.
- Keep the `log` table. "Why did this person get that email" is a question you will be asked.

## Failure modes

| What goes wrong | Guard |
|---|---|
| The scheduler runs twice or restarts mid-run | The step is advanced in the same transaction as the task; a second tick emits nothing |
| A reply arrives on a channel the system does not watch | Nothing can catch what it is not told. Make event capture part of the rep's workflow |
| A colleague replies and the rest of the account keeps getting emails | Account-level stop on `replied` and `meeting_booked` |
| An opt-out is forgotten when the contact is re-enrolled later | Opt-outs are stored in the orchestrator's own `opt_outs` table by contact id and email, and checked at enrolment and before every touch, even with no `is_suppressed` hook. `restart=True` never overrides one |
| Re-importing a list restarts people who replied, or revives a bounced address | `enroll` on an existing contact is a no-op unless `restart=True`; a bounce stays on record until the address changes |
| A rep works a call task queued before the prospect replied | Open human tasks are cancelled on any stop; `open_tasks(rep)` returns only live ones |
| Contacts with no account stop each other | Account-level stops apply only when the account field is set |
| An event arrives for a contact id this database has never seen | Logged, returns `False`; an opt-out is still remembered and passed to `on_opt_out` |
| Email at 03:00 local time | Local business-hours window |
| Bad phone data produces empty call tasks | Steps without data are skipped and logged |
| A rep is out and tasks pile up | Caps limit the daily queue; overflow waits rather than vanishing |

## Extend it

- Branching: different next steps after "connection accepted" or "voicemail left".
- Task completion tracking, with the next step waiting until the task is marked done.
- Priority ordering inside the cap using an ICP or intent score.
- Holiday calendars per country.
- A/B assignment of sequences through the [experiment harness](../23-experiment-harness).
