"""Deliverability Monitor.

Turn daily send stats into pause / warn / resume decisions per mailbox and per
domain, before a mailbox provider makes the decision for you. Rolling bounce,
complaint and unsubscribe rates are compared with thresholds; anything over
the pause line stops sending, cools down, then returns at half volume on
probation. Bounce messages are classified by their DSN status code.

    python3 deliverability_monitor.py demo
    python3 deliverability_monitor.py check stats.csv --today 2026-11-13
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

METRICS = ("hard_bounce", "soft_bounce", "complaint", "reply", "unsubscribe")
# metric -> (warn rate, pause rate, weight in the health score). None = never pauses.
THRESHOLDS = {
    "hard_bounce": (0.02, 0.05, 40),
    "complaint": (0.001, 0.003, 40),
    "soft_bounce": (0.05, 0.10, 10),
    "unsubscribe": (0.01, None, 10),
}
WINDOW_DAYS = 7
MIN_SENDS = 50        # below this a rate is noise, not signal
COOLDOWN_DAYS = 7     # paused entities stay silent this long
PROBATION_DAYS = 7    # then run at half volume this long before full release
PROBATION_FACTOR = 0.5
BLOCK_PAUSE = 3       # this many policy/auth blocks in the window pause sending, whatever the volume

DSN_CATEGORIES = [  # (status-code regex, category, kind, what to do)
    (r"5\.1\.(1|10)", "invalid_recipient", "hard", "suppress the address; fix list verification"),
    (r"5\.1\.2", "invalid_domain", "hard", "suppress the domain"),
    (r"5\.2\.1", "mailbox_disabled", "hard", "suppress the address"),
    (r"[45]\.2\.2", "mailbox_full", "soft", "retry later; suppress after 3 in a row"),
    (r"5\.7\.\d+", "policy_or_auth_block", "block", "check SPF, DKIM, DMARC and reputation; pause"),
    (r"4\.7\.\d+", "rate_limited", "soft", "slow down; the receiver is deferring you"),
    (r"5\.4\.\d+", "routing_error", "hard", "check the recipient domain's MX"),
    (r"4\.\d+\.\d+", "transient", "soft", "retry later"),
    (r"5\.\d+\.\d+", "other_permanent", "hard", "suppress the address"),
]
BLOCK_WORDS = re.compile(r"\b(spam|blocked|blocklist|blacklist|reputation|unauthenticated)\b", re.I)


def classify_dsn(text: str) -> dict:
    """Map a bounce message to a category using its enhanced status code (RFC 3463)."""
    # Not part of a longer dotted number: "from 192.5.1.1" is an IP address, not status 5.1.1.
    match = re.search(r"(?<![\d.])([245]\.\d{1,3}\.\d{1,3})(?!\.?\d)", text)
    code = match.group(1) if match else None
    if code:
        for pattern, category, kind, action in DSN_CATEGORIES:
            if re.fullmatch(pattern, code):
                if kind == "hard" and category == "other_permanent" and BLOCK_WORDS.search(text):
                    return {"code": code, "category": "policy_or_auth_block", "kind": "block",
                            "action": "check SPF, DKIM, DMARC and reputation; pause"}
                return {"code": code, "category": category, "kind": kind, "action": action}
    if BLOCK_WORDS.search(text):
        return {"code": code, "category": "policy_or_auth_block", "kind": "block",
                "action": "check SPF, DKIM, DMARC and reputation; pause"}
    return {"code": code, "category": "unknown", "kind": "soft", "action": "review by hand"}


def health_score(rates: dict) -> int:
    """100 = clean. Each metric costs up to its weight as it approaches its pause line."""
    penalty = 0.0
    for metric, (warn, pause, weight) in THRESHOLDS.items():
        ceiling = pause or warn * 3
        penalty += weight * min(1.0, rates.get(metric, 0.0) / ceiling)
    return round(100 - penalty)


class Monitor:
    def __init__(self, db_path: str = ":memory:"):
        self.db = sqlite3.connect(db_path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS daily (day TEXT, mailbox TEXT, domain TEXT, sent INTEGER,
                hard_bounce INTEGER, soft_bounce INTEGER, complaint INTEGER, reply INTEGER,
                unsubscribe INTEGER, PRIMARY KEY (day, mailbox));
            CREATE TABLE IF NOT EXISTS status (entity TEXT PRIMARY KEY, state TEXT, since TEXT, reasons TEXT);
            CREATE TABLE IF NOT EXISTS bounce_log (day TEXT, mailbox TEXT, domain TEXT, code TEXT,
                category TEXT, kind TEXT);
        """)

    def ingest(self, rows) -> None:
        for r in rows:
            self.db.execute("INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?,?,?,?,?)", (
                r["date"], r["mailbox"], r["mailbox"].split("@")[1], int(r["sent"]),
                *(int(r.get(m) or 0) for m in METRICS)))
        self.db.commit()

    def ingest_bounces(self, rows) -> dict:
        """Classify raw bounce messages ({date, mailbox, text}) and log them. Policy and auth blocks
        feed the pause decision directly; the counts in `daily` are left alone to avoid double counting."""
        seen: dict[str, int] = {}
        for r in rows:
            c = classify_dsn(r["text"])
            self.db.execute("INSERT INTO bounce_log VALUES (?,?,?,?,?,?)", (
                r["date"], r["mailbox"], r["mailbox"].split("@")[1], c["code"], c["category"], c["kind"]))
            seen[c["category"]] = seen.get(c["category"], 0) + 1
        self.db.commit()
        return seen

    def blocks(self, kind: str, entity: str, start: date, end: date) -> int:
        return self.db.execute(f"SELECT COUNT(*) FROM bounce_log WHERE {kind}=? AND kind='block' AND day BETWEEN ? AND ?",
                               (entity, start.isoformat(), end.isoformat())).fetchone()[0]

    def window(self, kind: str, entity: str, start: date, end: date) -> dict:
        """Totals and rates for a mailbox or domain between two dates, inclusive."""
        cols = ", ".join(f"COALESCE(SUM({m}), 0)" for m in ("sent",) + METRICS)
        row = self.db.execute(f"SELECT {cols} FROM daily WHERE {kind}=? AND day BETWEEN ? AND ?",
                              (entity, start.isoformat(), end.isoformat())).fetchone()
        totals = dict(zip(("sent",) + METRICS, row))
        rates = {m: (totals[m] / totals["sent"] if totals["sent"] else 0.0) for m in METRICS}
        return {"totals": totals, "rates": rates}

    def _state(self, entity: str) -> tuple[str, date | None]:
        row = self.db.execute("SELECT state, since FROM status WHERE entity=?", (entity,)).fetchone()
        return (row[0], date.fromisoformat(row[1])) if row else ("active", None)

    def _set(self, entity: str, state: str, since: date, reasons: list[str]) -> None:
        self.db.execute("INSERT OR REPLACE INTO status VALUES (?,?,?,?)",
                        (entity, state, since.isoformat(), "; ".join(reasons)))

    def _judge(self, kind: str, entity: str, today: date) -> dict:
        state, since = self._state(entity)
        start = today - timedelta(days=WINDOW_DAYS - 1)
        if state == "probation":  # only judge mail sent since the restart
            start = max(start, since)
        w = self.window(kind, entity, start, today)
        rates, sent = w["rates"], w["totals"]["sent"]
        warns, pauses, relapse = [], [], []   # relapse: warns on metrics that are able to pause
        if sent >= MIN_SENDS:
            for metric, (warn, pause, _) in THRESHOLDS.items():
                label = f"{metric} {rates[metric]:.2%} over {sent} sends"
                if pause is not None and rates[metric] >= pause:
                    pauses.append(f"{label} (pause at {pause:.1%})")
                elif rates[metric] >= warn:
                    warns.append(f"{label} (warn at {warn:.1%})")
                    if pause is not None:   # an unsubscribe spike never pauses, on probation either
                        relapse.append(warns[-1])
        blocked = self.blocks(kind, entity, start, today)
        if blocked:   # a count rule: receivers refusing mail on policy matters at any volume
            label = f"{blocked} policy/auth block bounce(s) in window"
            (pauses if blocked >= BLOCK_PAUSE else warns).append(f"{label} (pause at {BLOCK_PAUSE})")
            if blocked < BLOCK_PAUSE:
                relapse.append(warns[-1])

        if state == "paused":
            if (today - since).days >= COOLDOWN_DAYS:
                state, reasons = "probation", [f"cooldown served; resume at {PROBATION_FACTOR:.0%} volume"]
                self._set(entity, state, today, reasons)
            else:
                left = COOLDOWN_DAYS - (today - since).days
                reasons = [f"paused since {since}; {left} cooldown days left"]
        elif state == "probation":
            if pauses or relapse:  # stricter on probation: a warn on a pausable metric stops it again
                state, reasons = "paused", ["relapsed on probation: " + (pauses + relapse)[0]]
                self._set(entity, state, today, reasons)
            elif (today - since).days >= PROBATION_DAYS and sent >= MIN_SENDS:
                state, reasons = "active", ["clean probation; back to full volume"]
                self._set(entity, state, today, reasons)
            else:
                reasons = [f"on probation since {since}"] + warns
        elif pauses:
            state, reasons = "paused", pauses + warns
            self._set(entity, state, today, reasons)
        else:
            reasons = warns or (["not enough volume to judge"] if sent < MIN_SENDS else [])

        level = "pause" if state == "paused" else "warn" if (warns or state == "probation") else "ok"
        factor = {"paused": 0.0, "probation": PROBATION_FACTOR}.get(state, 1.0)
        return {"kind": kind, "entity": entity, "state": state, "level": level, "volume_factor": factor,
                "reasons": reasons, "sent": sent, "rates": rates,
                "score": health_score(rates) if sent >= MIN_SENDS else None}

    def evaluate(self, today: date) -> list[dict]:
        """Decide for every domain first, then every mailbox. A paused domain pauses its mailboxes."""
        out = []
        for (domain,) in self.db.execute("SELECT DISTINCT domain FROM daily ORDER BY domain").fetchall():
            parent = self._judge("domain", domain, today)
            out.append(parent)
            for (mailbox,) in self.db.execute(
                    "SELECT DISTINCT mailbox FROM daily WHERE domain=? ORDER BY mailbox", (domain,)).fetchall():
                decision = self._judge("mailbox", mailbox, today)
                if parent["volume_factor"] < decision["volume_factor"]:
                    decision.update(volume_factor=parent["volume_factor"], level=parent["level"],
                                    reasons=[f"domain {domain} is {parent['state']}"] + decision["reasons"])
                out.append(decision)
        self.db.commit()
        return out


def dashboard(decisions: list[dict], today: date) -> str:
    lines = [f"deliverability on {today} (last {WINDOW_DAYS} days)",
             f"{'entity':<26}{'state':<10}{'vol':>4} {'score':>5} {'sent':>5} {'hard':>6} {'cmpl':>6} {'reply':>6}"]
    for d in decisions:
        r = d["rates"]
        name = d["entity"] if d["kind"] == "domain" else "  " + d["entity"].split("@")[0]
        score = "-" if d["score"] is None else str(d["score"])
        lines.append(f"{name:<26}{d['state']:<10}{d['volume_factor']:>4.0%} {score:>5} {d['sent']:>5} "
                     f"{r['hard_bounce']:>6.1%} {r['complaint']:>6.2%} {r['reply']:>6.1%}")
        lines.extend(f"{'':<28}! {reason}" for reason in d["reasons"])
    return "\n".join(lines)


def load_csv(path: str) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def alert_payload(decisions: list[dict], today: date) -> dict | None:
    """Slack-shaped message for everything at warn or pause level. None when all is well."""
    lines = [f"{'PAUSED' if d['level'] == 'pause' else 'warn'} {d['entity']}: {'; '.join(d['reasons'])}"
             for d in decisions if d["level"] != "ok"]
    if not lines:
        return None
    return {"text": f"Deliverability {today}: {len(lines)} alert(s)\n" + "\n".join(lines)}


def slack_webhook_poster(url: str, send=urlopen):
    if not url.startswith("https://"):
        raise ValueError("Slack webhook URL must be https")
    return lambda payload: send(Request(url, data=json.dumps(payload).encode(),
                                        headers={"Content-Type": "application/json"}), timeout=10)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    c = sub.add_parser("check")
    c.add_argument("csv")
    c.add_argument("--today", required=True, help="YYYY-MM-DD; passed in so runs are reproducible")
    c.add_argument("--bounces", help="CSV of raw bounce messages: date,mailbox,text")
    c.add_argument("--slack", action="store_true", help="post alerts to the webhook in $SLACK_WEBHOOK_URL")
    args = parser.parse_args()
    data = Path(__file__).parent / "sample_data"
    monitor = Monitor()
    if args.cmd == "check":
        today = date.fromisoformat(args.today)
        monitor.ingest(load_csv(args.csv))
        if args.bounces:
            monitor.ingest_bounces(load_csv(args.bounces))
        decisions = monitor.evaluate(today)
        print(dashboard(decisions, today))
        payload = alert_payload(decisions, today)
        if args.slack and payload:   # explicit opt-in; the URL never lives in a file
            url = os.environ.get("SLACK_WEBHOOK_URL")
            if not url:
                raise SystemExit("--slack needs the SLACK_WEBHOOK_URL environment variable")
            slack_webhook_poster(url)(payload)
        return 1 if any(d["level"] == "pause" for d in decisions) else 0
    monitor.ingest(load_csv(str(data / "daily_stats.csv")))
    print("bounce log:", monitor.ingest_bounces(load_csv(str(data / "bounce_log.csv"))), end="\n\n")
    for day in ("2026-11-13", "2026-11-20"):
        print(dashboard(monitor.evaluate(date.fromisoformat(day)), date.fromisoformat(day)), end="\n\n")
    print("bounce classification:")
    for line in (data / "bounces.txt").read_text().splitlines():
        c = classify_dsn(line)
        print(f"  {c['code'] or '-':<7} {c['category']:<21} {c['kind']:<5} -> {c['action']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
