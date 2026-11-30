# Reply Classifier

Labels every inbound reply, extracts the facts you need to act on it, and routes it: hot replies to Slack, opt-outs to suppression, out-of-office replies to a new send date.

## What you get

- A **cleaner** that removes quoted threads, Outlook and Gmail reply headers, signatures and mobile footers, so only what the person wrote this time is classified.
- A **rule-based classifier** with eight labels: `positive`, `referral`, `objection`, `not_now`, `unsubscribe`, `ooo`, `bounce`, `wrong_person`, plus `unclear`.
- **Fact extraction**: out-of-office return date and the date to resume, referred contact name and email, snooze date for "not now", erasure-request flag.
- A **date parser** for ISO, US and European numeric dates, month names, weekdays and relative phrases ("next week", "in two weeks", "Q2").
- A **router** that returns an action and an event for the [orchestrator](../14-multi-channel-orchestrator), and posts a Slack payload through an injectable `post=` function. A real incoming-webhook sender is included and is only used with `--slack`. Channels per label are configurable.
- An **`llm=` hook** that is only called when the rules are not confident.
- A **labelled sample set** and an accuracy report, so every rule change is measured.

## Run it

```bash
python3 reply_classifier.py demo
python3 reply_classifier.py classify sample_data/replies.jsonl --today 2026-11-30
python3 -m unittest -q

# post for real: the webhook URL comes from the environment, never from a file
SLACK_WEBHOOK_URL=https://hooks.slack.com/services/... \
  python3 reply_classifier.py classify replies.jsonl --slack --channels channels.json
```

`channels.json` maps a label (or `review`) to a channel, for example `{"positive": "#ae-inbox", "review": "#revops"}`. A Slack incoming webhook is bound to one channel, so the channel in the payload only matters if your `post=` function uses it.

```
r01  positive       67%  notify_rep
r05  referral       80%  add_referred_contact {"referral": {"name": "Jonas Bek", "email": "jonas.bek@umbrella.example"}}
r13  not_now        86%  snooze               {"snooze_until": "2027-04-01"}
r19  unsubscribe    95%  suppress             {"erasure_request": true}
r21  ooo            90%  reschedule           {"return_date": "2026-12-12", "resume_on": "2026-12-14", "referral": {...}}
r26  bounce         95%  mark_email_invalid

accuracy on the labelled sample: 32/34 (6 flagged for review)
  miss r33: expected objection, got unclear
  miss r34: expected not_now, got unclear
```

That accuracy is in-sample: the rules were written while looking at these 34 messages. Treat it as a regression check, not as a measure of how the rules will do on your inbox. Label a few hundred of your own replies before trusting any number.

## How it works

```mermaid
flowchart TD
    M[Inbound message: from, subject, body] --> C[clean: drop quotes and signature]
    C --> B{bounce?}
    B -->|yes| BO[bounce]
    B -->|no| U{opt-out wording?}
    U -->|yes| UN[unsubscribe]
    U -->|no| O{auto-reply or away?}
    O -->|yes| OOO[ooo + return date]
    O -->|no| S[score remaining labels]
    S --> CF{confidence >= 0.6?}
    CF -->|yes| L[label]
    CF -->|no, llm given| LLM[ask the LLM hook]
    CF -->|no, no llm| R[best guess, needs_review]
    BO & UN & OOO & L & LLM & R --> X[extract facts]
    X --> RT[route: action, event, Slack payload]
```

1. **Clean.** Everything from the first reply header (`On ... wrote:`, `From: / Sent:`, `--- Original Message ---`) down is removed, then quoted `>` lines, then the signature starting at a sign-off line near the end. A sign-off word on the first line ("Thanks," followed by the actual message) is not treated as a signature. This matters more than any rule: your own email contains "unsubscribe" and "interested", and without cleaning every reply matches both.
2. **Hard rules in priority order.** Bounce, then unsubscribe, then out-of-office. An opt-out wins over anything else in the message.
3. **Scoring.** The remaining five labels each have weighted patterns. Confidence is `top / (top + runner-up + 1)`: one strong match scores 75%, two competing labels score under 50%.
4. **Review.** Under 60% the message goes to the `llm=` hook if you passed one. Otherwise it keeps the best guess and is flagged `needs_review`.
5. **Extract and route.** `ROUTES` maps each label to a Slack channel, an action and an orchestrator event.

| Label | Action | Event sent to the orchestrator | Slack |
|---|---|---|---|
| positive | notify_rep | replied | #hot-replies |
| referral | add_referred_contact | wrong_person | #hot-replies |
| objection | stop_sequence | not_interested | #reply-review |
| wrong_person | stop_sequence | wrong_person | #reply-review |
| not_now | snooze until parsed date, or 90 days | not_interested | none |
| unsubscribe | suppress | opted_out | none |
| ooo | reschedule to the business day after they return | ooo (with `resume_on` as the snooze date) | none |
| bounce | mark_email_invalid | bounced | none |
| unclear | review | needs_review | #reply-review |

An out-of-office is a pause, not a stop: the event carries the date so the orchestrator (build 14) holds that one contact until they are back. An `unclear` reply is deliberately not reported as `replied`. Nobody has read it yet, so it must not stop the sender's colleagues as if a conversation had started, and it may turn out to be an opt-out, so the sender is put on hold until a person has looked.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Rules before model | Regex patterns with weights | Free, instant, explainable, and they handle the bulk: opt-outs, auto-replies and bounces are formulaic | Never remove them; add the LLM for the ambiguous remainder |
| Opt-out priority | Checked before scoring, beats every other label | Missing one opt-out costs more than missing ten positives, and it is a legal requirement | Never |
| Hostile replies | "How did you get my address", "leave me alone" count as unsubscribe | The safest reading is the right one | Never |
| LLM hook | A plain function `llm(text, labels) -> label`, called only under 60% confidence. A label it returns that is not in `ROUTES` is discarded and the message goes to review | Keeps cost near zero and makes the model swappable and testable | You have labelled data showing the model beats the rules on a label: route that label to it directly |
| Low confidence without a model | Keep the best guess, flag `needs_review`, post to `#reply-review` | A human reading 20% of replies is cheap; a wrong auto-action is not | Volume makes review impractical: add the LLM |
| "until X" | Back the day after X | "Until Friday" usually means returning Monday | Your audience writes "until" to mean the return day |
| Resume date | Next business day after the return date | Their first morning back is the worst moment to arrive | You prefer a longer buffer |
| Numeric dates | `03/15` month-first; `15/03` and anything with dots day-first | Covers the unambiguous cases; `03/04` stays a guess (read as US) | Your market is mostly European: flip the default |
| Wrong person with a referral | Labelled `referral`, not treated as a conflict | "Not me, ask Dana" is one message with one next step | Never |
| Out-of-office backup contact | Extracted but not auto-enrolled | The backup did not ask to hear from you | A rep chooses to reach out by hand |

## Free stack and data sources

- **Reading the inbox**: `imaplib` and `email` in the standard library, or your sending tool's reply webhook.
- **Slack**: an incoming webhook URL is free. `slack_webhook_poster(url)` returns a ready `post=` function; the CLI reads the URL from `SLACK_WEBHOOK_URL`.
- **LLM hook**: a local model through Ollama costs nothing; a hosted API costs a fraction of a cent per reply when called only for the low-confidence share.
- **Labelled data**: export last quarter's replies and label them yourself. An hour of labelling beats a week of rule guessing.

## Take it to production

- Poll each mailbox or receive webhooks, classify, then call `route` and act: write `opted_out` to the [suppression service](../17-suppression-service), send the event to the [orchestrator](../14-multi-channel-orchestrator), store `resume_on` and `snooze_until`.
- Act on `unsubscribe` automatically and immediately. Never queue an opt-out for human review before honouring it.
- For `erasure_request`, start your data-deletion process as well as suppressing.
- Store the message, the label, the confidence and what a human corrected it to. Corrections are your next training set and your accuracy metric.
- Check the `Auto-Submitted` and `X-Autoreply` headers when you have raw messages: they identify auto-replies more reliably than wording.

## Failure modes

| What goes wrong | Guard |
|---|---|
| Your own quoted email triggers "unsubscribe" or "interested" | `clean` runs before any pattern |
| "Not interested", "not really interested", "no longer interested" match "interested" | Negated phrases are rewritten to "not interested" before scoring, with tests |
| A polite opt-out is read as positive | Opt-out is checked first |
| Out-of-office with "contact Leo for urgent matters" is read as a referral | Auto-reply check runs before scoring; the backup contact is stored as a fact only |
| A date like "February 31" or a year-less date in the past | Invalid dates are dropped. A year-less date more than 60 days back rolls to next year; a recent one is kept, so a stale "out of office until Nov 28" resumes on the next business day, not in a year |
| "3 marketing tools" or "24/7" read as a date | Month names must be whole words; `24/7` is skipped. Year-less numeric dates stay ambiguous: check `snooze_until` before trusting it |
| A reply containing `<!channel>` pings your Slack workspace | `&`, `<` and `>` are escaped before posting |
| Sarcasm, indirect objections, other languages | Low confidence goes to review or the LLM hook. Rules cover English only |
| Rule change silently breaks another label | Sample-set accuracy test fails under 90% |

## Extend it

- Add your own labelled replies to `sample_data/replies.jsonl` and report precision and recall per label.
- Implement the `llm=` hook and compare its accuracy and cost with the rules on the same set.
- Detect language and route non-English replies to the hook.
- Parse meeting-time proposals ("Thursday at 2pm") into calendar holds.
- Track objection reasons (competitor names, budget, timing) as a dataset for product marketing.
