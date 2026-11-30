# Reply Classifier

Labels every inbound reply, extracts the facts you need to act on it, and routes it: hot replies to Slack, opt-outs to suppression, out-of-office replies to a new send date.

## What you get

- A **cleaner** that removes quoted threads, Outlook and Gmail reply headers, signatures and mobile footers, so only what the person wrote this time is classified.
- A **rule-based classifier** with eight labels: `positive`, `referral`, `objection`, `not_now`, `unsubscribe`, `ooo`, `bounce`, `wrong_person`, plus `unclear`.
- **Fact extraction**: out-of-office return date and the date to resume, referred contact name and email, snooze date for "not now", erasure-request flag.
- A **date parser** for ISO, US and European numeric dates, month names, weekdays and relative phrases ("next week", "in two weeks", "Q2").
- A **router** that returns an action and an event for the [orchestrator](../14-multi-channel-orchestrator), and posts a Slack-shaped payload through an injectable `post=` function.
- An **`llm=` hook** that is only called when the rules are not confident.
- A **labelled sample set** and an accuracy report, so every rule change is measured.

## Run it

```bash
python3 reply_classifier.py demo
python3 -m unittest -q
```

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

1. **Clean.** Everything from the first reply header (`On ... wrote:`, `From: / Sent:`, `--- Original Message ---`) down is removed, then quoted `>` lines, then the signature starting at a sign-off line near the end. This matters more than any rule: your own email contains "unsubscribe" and "interested", and without cleaning every reply matches both.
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
| ooo | reschedule to the business day after they return | none | none |
| bounce | mark_email_invalid | bounced | none |

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| Rules before model | Regex patterns with weights | Free, instant, explainable, and they handle the bulk: opt-outs, auto-replies and bounces are formulaic | Never remove them; add the LLM for the ambiguous remainder |
| Opt-out priority | Checked before scoring, beats every other label | Missing one opt-out costs more than missing ten positives, and it is a legal requirement | Never |
| Hostile replies | "How did you get my address", "leave me alone" count as unsubscribe | The safest reading is the right one | Never |
| LLM hook | A plain function `llm(text, labels) -> label`, called only under 60% confidence | Keeps cost near zero and makes the model swappable and testable | You have labelled data showing the model beats the rules on a label: route that label to it directly |
| Low confidence without a model | Keep the best guess, flag `needs_review`, post to `#reply-review` | A human reading 20% of replies is cheap; a wrong auto-action is not | Volume makes review impractical: add the LLM |
| "until X" | Back the day after X | "Until Friday" usually means returning Monday | Your audience writes "until" to mean the return day |
| Resume date | Next business day after the return date | Their first morning back is the worst moment to arrive | You prefer a longer buffer |
| Numeric dates | `03/15` month-first; `15/03` and anything with dots day-first | Covers the unambiguous cases; `03/04` stays a guess (read as US) | Your market is mostly European: flip the default |
| Wrong person with a referral | Labelled `referral`, not treated as a conflict | "Not me, ask Dana" is one message with one next step | Never |
| Out-of-office backup contact | Extracted but not auto-enrolled | The backup did not ask to hear from you | A rep chooses to reach out by hand |

## Free stack and data sources

- **Reading the inbox**: `imaplib` and `email` in the standard library, or your sending tool's reply webhook.
- **Slack**: an incoming webhook URL is free. `post=` can be `lambda p: urllib.request.urlopen(url, json.dumps(p).encode())`.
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
| "Not interested" matches "interested" | Negative lookbehind on the positive pattern, with a test |
| A polite opt-out is read as positive | Opt-out is checked first |
| Out-of-office with "contact Leo for urgent matters" is read as a referral | Auto-reply check runs before scoring; the backup contact is stored as a fact only |
| A date like "February 31" or a year-less date in the past | Invalid dates are dropped; year-less dates roll to the next occurrence |
| Sarcasm, indirect objections, other languages | Low confidence goes to review or the LLM hook. Rules cover English only |
| Rule change silently breaks another label | Sample-set accuracy test fails under 90% |

## Extend it

- Add your own labelled replies to `sample_data/replies.jsonl` and report precision and recall per label.
- Implement the `llm=` hook and compare its accuracy and cost with the rules on the same set.
- Detect language and route non-English replies to the hook.
- Parse meeting-time proposals ("Thursday at 2pm") into calendar holds.
- Track objection reasons (competitor names, budget, timing) as a dataset for product marketing.
