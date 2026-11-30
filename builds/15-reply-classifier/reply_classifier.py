"""Reply Classifier.

Read an inbound reply, strip the quoted thread and signature, label it
(positive, referral, objection, not_now, unsubscribe, ooo, bounce,
wrong_person), pull out the useful facts (return date, referred contact,
snooze date) and turn it into an action plus a Slack-shaped message.
Rules first; an optional `llm=` hook handles the low-confidence remainder.

    python3 reply_classifier.py demo
"""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Callable
from urllib.request import Request, urlopen

EMAIL_RE = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
REVIEW_BELOW = 0.6  # confidence under this goes to the LLM hook, or to a human

BOUNCE = r"mailer-daemon|postmaster@|undeliverable|delivery status notification|failure notice|" \
         r"address not found|could not be delivered|delivery has failed|\b55\d 5\.\d+\.\d+"
UNSUB = r"\bunsubscribe\b|remove me|take me off|stop (e-?mailing|contacting|sending|messaging)|" \
        r"do(n'?t| not) (contact|e-?mail|message) me|opt(ing)? (me )?out|no more e-?mails|leave me alone|" \
        r"(delete|erase) my (data|details|information)|report(ed|ing)? (this|you) as spam"
OOO = r"\b(?:out of (the )?office|automatic reply|auto-?reply|on (annual |parental |maternity |paternity |sick )?leave|" \
      r"on (vacation|holiday|pto)|away from (my desk|the office)|limited access to e-?mail|currently away|" \
      r"i('m| am| will be) (away|out|travell?ing))\b"
# "not really interested", "no longer interested": rewritten to "not interested" before scoring
NEGATED_INTEREST = r"\b(?:not|no|never|isn'?t|aren'?t|wasn'?t)\s+(?:\w+\s+){0,2}interested\b|\buninterested\b"

SCORED = {  # label -> [(pattern, weight)]; listed in tie-break order
    "referral": [(r"\b(cc'?ing|cc'?d|copying|looping in|adding)\b", 3),
                 (r"(best|right|better) (person|contact) (is|would be|to (talk|speak) (to|with))", 3),
                 (r"forward(ed|ing) (this|it|your (e-?mail|note|message)) to", 3),
                 (r"(reach out to|contact|speak (with|to)|talk to|get in touch with|try)\s+(my colleague |our )?(?-i:[A-Z][a-z]+)", 2),
                 (EMAIL_RE, 1)],
    "wrong_person": [(r"not the (right|best) (person|contact)|wrong person", 3),
                     (r"no longer (with|at|works|working)|(has )?left the (company|business|firm)|has retired", 3),
                     (r"i (don'?t|do not) (handle|manage|own|deal with|look after)", 2),
                     (r"not (my|in my) (area|department|remit|team)|i('m| am) not (involved|responsible)", 2)],
    "positive": [(r"(?<!not )(?<!no )(?<!un)\binterested\b", 3),
                 (r"(let'?s|happy to|open to|(would )?love to|glad to|keen to) (chat|talk|connect|meet|hop on|jump on|learn|hear|see)", 3),
                 (r"(book|schedule|set up|grab|find) (a |some )?(time|call|meeting|demo|slot)", 3),
                 (r"(what|how much).{0,40}(pricing|price|cost)", 3),
                 (r"sounds (good|great|interesting)|tell me more|how does (it|this|that) work", 3),
                 (r"(send|share) (me |over |us |across )*(more|some|the|a|your|details|info)", 2),
                 (r"(i'?m |i am )?(free|available) (on|at|this|next|tomorrow)|works for me|calend(ar|ly)", 2)],
    "not_now": [(r"circle back|maybe later|bad tim(e|ing)|not (a good|the right) time", 3),
                (r"(next|in the new|early next|later this) (quarter|year|month)|\bin q[1-4]\b|after the (holidays|new year)", 3),
                (r"(reach|check|touch base|follow up|ping me|try me|get)( back| out| in touch)?( again)? (in|after|next|once)", 3),
                (r"not (right )?now|not at (this|the) (time|moment)|revisit|(too |very )?busy (right now|at the moment|until)", 2),
                (r"in (a few|a couple of|\d+|two|three|six) (weeks|months)", 2)],
    "objection": [(r"not interested|no interest|not a (priority|fit)|no need", 3),
                  (r"(already|currently) (use|using|have|work with|working with|partnered)", 3),
                  (r"happy with (our|what)|we('re| are) (all )?set|built (this|it|our own)( tool)? in-?house", 3),
                  (r"(too|very) expensive|no budget|budget (is|has been) (frozen|cut)|under contract", 3),
                  (r"(don'?t|do not) (need|see)|we('ll| will) pass|not for us", 2)],
}
ROUTES = {  # label -> (Slack channel or None, action, event to send to the orchestrator)
    "positive": ("#hot-replies", "notify_rep", "replied"),
    "referral": ("#hot-replies", "add_referred_contact", "wrong_person"),
    "objection": ("#reply-review", "stop_sequence", "not_interested"),
    "wrong_person": ("#reply-review", "stop_sequence", "wrong_person"),
    # Deliberately a stop, not an orchestrator snooze: resuming step 3 months later reads as tone-deaf.
    # End this sequence, suppress until snooze_until (build 17, expiring), then enroll afresh.
    "not_now": (None, "snooze", "not_interested"),
    "unsubscribe": (None, "suppress", "opted_out"),
    "ooo": (None, "reschedule", "ooo"),  # pass resume_on along as the date to snooze until
    "bounce": (None, "mark_email_invalid", "bounced"),
    # Not "replied": an unread message must not stop the sender's colleagues, and it may be an opt-out.
    "unclear": ("#reply-review", "review", "needs_review"),
}
MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
NUMBER_WORDS = {"a": 1, "one": 1, "two": 2, "a couple of": 2, "three": 3, "a few": 3, "four": 4, "six": 6}
# Whole month names only: "3 marketing tools" must not read as 3 March.
MONTH_RE = (r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|t|tember|ober|ember)?\b\.?")
RECENT_PAST_DAYS = 60  # a date this recently passed is "already happened", not "next year"


def clean(body: str) -> str:
    """Keep only what the sender wrote this time: drop quoted thread and signature."""
    text = body.replace("\r\n", "\n")
    cut = re.search(r"\n\s*On [^\n]{5,200}(\n[^\n]{0,120})?\bwrote:|\n-{2,} ?Original Message ?-{2,}|"
                    r"\nFrom: [^\n]+\n(Sent|Date): |\n_{5,}", "\n" + text)
    if cut:
        text = ("\n" + text)[:cut.start()]
    lines = [ln for ln in text.split("\n") if not ln.lstrip().startswith(">")]
    for i, ln in enumerate(lines):
        s = ln.strip().lower()
        signoff = re.fullmatch(r"(best|regards|kind regards|best regards|warm regards|thanks|thank you|"
                               r"many thanks|cheers|sincerely|all the best)[,.!]?", s)
        # "Thanks,\nPlease remove me." opens with a sign-off word: only cut when something came before it.
        signoff = signoff and any(prev.strip() for prev in lines[:i])
        if s == "--" or s.startswith(("sent from my ", "get outlook for")) or (signoff and len(lines) - i <= 7):
            lines = lines[:i]
            break
    return "\n".join(lines).strip()


def _safe(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def find_date(text: str, today: date) -> date | None:
    """First date-like thing in the text: ISO, numeric, month names, weekdays, relative phrases."""
    t, found = text.lower(), []

    def roll(month: int, day: int, year: str | None) -> date | None:
        if year:
            return _safe(int(year) + (2000 if len(year) == 2 else 0), month, day)
        d = _safe(today.year, month, day)
        if d and d < today - timedelta(days=RECENT_PAST_DAYS):  # "back Jan 5" said in November
            return _safe(today.year + 1, month, day)
        return d

    for m in re.finditer(r"(\d{4})-(\d{2})-(\d{2})", t):
        found.append((m.start(), _safe(int(m[1]), int(m[2]), int(m[3]))))
    for m in re.finditer(r"(?<![\d-])(\d{1,2})([./])(\d{1,2})(?:[./](\d{2,4}))?(?![\d-])", t):
        if m[0] == "24/7":  # "24/7 coverage" is not 24 July
            continue
        a, b = int(m[1]), int(m[3])
        day_first = m[2] == "." or a > 12  # 15.03 and 15/03 are day-first; 03/15 is US style
        found.append((m.start(), roll(a if not day_first else b, b if not day_first else a, m[4])))
    for m in re.finditer(MONTH_RE + r" (\d{1,2})(?:st|nd|rd|th)?(?:,? (\d{4}))?", t):
        found.append((m.start(), roll(MONTHS[m[1]], int(m[2]), m[3])))
    for m in re.finditer(r"(\d{1,2})(?:st|nd|rd|th)? (?:of )?" + MONTH_RE + r"(?:,? (\d{4}))?", t):
        found.append((m.start(), roll(MONTHS[m[2]], int(m[1]), m[3])))
    for m in re.finditer(r"\b(" + "|".join(WEEKDAYS) + r")\b", t):
        ahead = (WEEKDAYS.index(m[1]) - today.weekday() - 1) % 7 + 1
        found.append((m.start(), today + timedelta(days=ahead)))
    for m in re.finditer(r"\bin (\d+|" + "|".join(NUMBER_WORDS) + r") (day|week|month)s?", t):
        n = int(m[1]) if m[1].isdigit() else NUMBER_WORDS[m[1]]
        found.append((m.start(), today + timedelta(days=n * {"day": 1, "week": 7, "month": 30}[m[2]])))
    for m in re.finditer(r"\b(tomorrow|next week|next month|next quarter|\bq[1-4]\b|next year|new year)", t):
        word = m[1]
        if word == "tomorrow":
            d = today + timedelta(days=1)
        elif word == "next week":
            d = today + timedelta(days=7 - today.weekday())
        elif word == "next month":
            d = date(today.year + today.month // 12, today.month % 12 + 1, 1)
        elif word in ("next year", "new year"):
            d = date(today.year + 1, 1, 5)
        else:
            q = int(word[1]) if word.startswith("q") else (today.month - 1) // 3 + 2
            d = date(today.year + (q - 1) // 4, (q - 1) % 4 * 3 + 1, 1)
            if d <= today:
                d = date(d.year + 1, d.month, 1)
        found.append((m.start(), d))
    found = [(pos, d) for pos, d in found if d]
    return min(found)[1] if found else None


def next_business_day(day: date) -> date:
    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def parse_return_date(text: str, today: date) -> date | None:
    """When an out-of-office sender is back. 'until/through X' means back the day after X."""
    for m in re.finditer(r"\b(back|return(?:ing)?|until|till|through|thru)\b(.{0,60})", text.lower(), re.S):
        d = find_date(m.group(2), today)
        if d:
            return d + timedelta(days=1) if m.group(1) in ("until", "till", "through", "thru") else d
    return None


def extract_referral(text: str, sender: str = "") -> dict | None:
    emails = [e for e in re.findall(EMAIL_RE, text) if e.lower() != sender.lower()]
    name = re.search(r"(?i:reach out to|contact|speak (?:with|to)|talk to|get in touch with|cc'?ing|cc'?d|copying|"
                     r"looping in|adding|person is|(?:talk|speak) (?:to|with) is|would be|try)\s+(?i:my colleague |our )?([A-Z][a-z]+(?: [A-Z][a-z]+)?)", text)
    if not emails and not name:
        return None
    return {"name": name.group(1) if name else None, "email": emails[0] if emails else None}


def classify(message: dict, today: date, llm: Callable[[str, list], str] | None = None) -> dict:
    """message = {from, subject, body}. Returns label, confidence and extracted facts."""
    text = clean(message.get("body", ""))
    header = f"{message.get('from', '')} {message.get('subject', '')}"
    low = text.lower()
    result = {"label": "unclear", "confidence": 0.0, "source": "rules", "text": text, "needs_review": False}
    if re.search(BOUNCE, header + " " + low, re.I):
        result.update(label="bounce", confidence=0.95)
    elif re.search(UNSUB, low):  # compliance outranks every other reading of the message
        result.update(label="unsubscribe", confidence=0.95,
                      erasure_request=bool(re.search(r"(delete|erase) my|gdpr", low)))
    elif re.search(OOO, header + " " + low, re.I):
        back = parse_return_date(text, today)
        if back and back > today:
            resume = next_business_day(back)
        elif back:                       # stale auto-reply: they are already back
            resume = next_business_day(today)
        else:
            resume = next_business_day(today + timedelta(days=7))
        result.update(label="ooo", confidence=0.9, return_date=back, resume_on=resume)
    else:
        scoring = re.sub(NEGATED_INTEREST, "not interested", text, flags=re.I)
        scores = {label: sum(w for pattern, w in rules if re.search(pattern, scoring, re.I))
                  for label, rules in SCORED.items()}
        if scores["referral"] <= 1:  # an email address alone is not a referral
            scores["referral"] = 0
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])  # stable: ties keep SCORED order
        (best, top), (runner_up, second) = ranked[0], ranked[1]
        if {best, runner_up} == {"referral", "wrong_person"}:  # "not me, ask Dana" is one message, not a conflict
            second = ranked[2][1]
        if top:
            result.update(label=best, confidence=round(top / (top + second + 1), 2))
        if result["confidence"] < REVIEW_BELOW:
            guess = llm(text, list(ROUTES)) if llm is not None else None
            if guess in ROUTES:
                result.update(label=guess, source="llm", confidence=REVIEW_BELOW)
            else:                        # no model, or it answered with a label we do not know
                result["needs_review"] = True
    if result["label"] in ("referral", "wrong_person", "ooo"):
        result["referral"] = extract_referral(text, message.get("from", ""))
    if result["label"] == "not_now":
        when = find_date(text, today)
        result["snooze_until"] = when if when and when > today else today + timedelta(days=90)
    return result


def escape(text: str) -> str:
    """Slack mrkdwn control characters. Without this a reply containing <!channel> pings the workspace."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def route(message: dict, result: dict, post: Callable[[dict], None] = lambda payload: None,
          channels: dict | None = None) -> dict:
    """Decide what happens next and post a Slack-shaped payload when a human should see it.
    `channels` overrides the default channel per label, e.g. {"positive": "#ae-inbox", "review": "#ops"}."""
    channels = channels or {}
    default_channel, action, event = ROUTES[result["label"]]
    channel = channels.get(result["label"], default_channel)
    if result["needs_review"]:
        channel = channels.get("review", "#reply-review")
    out = {"action": action, "event": event, "channel": channel}
    for key in ("return_date", "resume_on", "snooze_until", "referral", "erasure_request"):
        if result.get(key):
            out[key] = result[key].isoformat() if isinstance(result[key], date) else result[key]
    if channel:
        flag = " (low confidence, please check)" if result["needs_review"] else ""
        sender = escape(message.get("from", "?"))
        quoted = escape(result["text"][:280]).replace("\n", "\n>")
        post({"channel": channel,
              "text": f"{result['label']} reply from {sender}{flag}",
              "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text":
                          f"*{result['label']}* ({result['confidence']:.0%}){flag}\n"
                          f"*From:* {sender}\n>{quoted}"}}]})
    return out


def slack_webhook_poster(url: str, send=urlopen) -> Callable[[dict], None]:
    """post= function for a Slack incoming webhook. A webhook is bound to one channel, so Slack
    ignores the payload's channel: create one webhook per channel if you need several."""
    if not url.startswith("https://"):
        raise ValueError("Slack webhook URL must be https")

    def post(payload: dict) -> None:
        body = json.dumps({"text": payload["text"], "blocks": payload["blocks"]}).encode()
        send(Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=10)
    return post


def demo() -> None:
    today = date(2026, 11, 30)
    path = Path(__file__).parent / "sample_data" / "replies.jsonl"
    messages = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    posted, wrong, review = [], [], 0
    for msg in messages:
        result = classify(msg, today)
        action = route(msg, result, post=posted.append)
        review += result["needs_review"]
        if result["label"] != msg["label"]:
            wrong.append((msg["id"], msg["label"], result["label"]))
        extra = {k: v for k, v in action.items() if k not in ("action", "event", "channel")}
        print(f"{msg['id']:<4} {result['label']:<13}{result['confidence']:>5.0%}  {action['action']:<21}"
              f"{json.dumps(extra) if extra else ''}")
    print(f"\naccuracy on the labelled sample: {len(messages) - len(wrong)}/{len(messages)} "
          f"({review} flagged for review)")
    for mid, expected, got in wrong:
        print(f"  miss {mid}: expected {expected}, got {got}")
    print(f"\n{len(posted)} Slack messages; first payload:\n{json.dumps(posted[0], indent=2)}")


def run(path: str, today: date, slack: bool, channels_path: str | None) -> None:
    channels = json.loads(Path(channels_path).read_text()) if channels_path else None
    post = (lambda payload: None)
    if slack:  # explicit opt-in; the URL never lives in a file
        url = os.environ.get("SLACK_WEBHOOK_URL")
        if not url:
            raise SystemExit("--slack needs the SLACK_WEBHOOK_URL environment variable")
        post = slack_webhook_poster(url)
    for line in Path(path).read_text().splitlines():
        if line.strip():
            msg = json.loads(line)
            result = classify(msg, today)
            print(json.dumps({"id": msg.get("id"), "label": result["label"], "confidence": result["confidence"],
                              **route(msg, result, post=post, channels=channels)}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    c = sub.add_parser("classify", help="classify a JSONL file of {from, subject, body} messages")
    c.add_argument("jsonl")
    c.add_argument("--today", default=date.today().isoformat())
    c.add_argument("--channels", help="JSON file mapping label (or 'review') to a Slack channel")
    c.add_argument("--slack", action="store_true", help="post to the webhook in $SLACK_WEBHOOK_URL")
    args = parser.parse_args()
    if args.cmd == "demo":
        demo()
    else:
        run(args.jsonl, date.fromisoformat(args.today), args.slack, args.channels)


if __name__ == "__main__":
    main()
