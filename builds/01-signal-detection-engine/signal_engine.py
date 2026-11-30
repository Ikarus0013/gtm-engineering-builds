"""Signal Detection Engine.

Ingest buying signals (job changes, funding, hiring spikes, tech installs,
pricing-page visits) from webhook JSON (a file, or live POSTs with `serve`), drop duplicates, and keep a
per-account intent score that decays over time and rewards several different
kinds of signal landing together. Accounts that cross a threshold raise an alert.

    python3 signal_engine.py demo
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

DAY = 86400
# weight = points on day zero; half_life = days until worth half;
# bucket = days within which the "same" event from another vendor is a duplicate;
# identity = payload keys (first one present wins) that make two events of this
# type the same event. With none present, the whole payload is the identity.
SIGNALS = {
    "funding":            {"weight": 30, "half_life": 45, "bucket": 30, "identity": ("round", "series", "stage")},
    "job_change":         {"weight": 25, "half_life": 60, "bucket": 30, "identity": ("person", "name", "full_name", "email")},
    "hiring_spike":       {"weight": 20, "half_life": 30, "bucket": 7,  "identity": ("function", "department", "team")},
    "tech_install":       {"weight": 15, "half_life": 30, "bucket": 30, "identity": ("tech", "technology", "tool")},
    "pricing_page_visit": {"weight": 10, "half_life": 7,  "bucket": 1,  "identity": ("visitor", "visitor_id", "ip")},
}
CLOCK_SKEW = DAY        # events stamped up to a day ahead of "now" are accepted and scored
REPEAT_DISCOUNT = 0.5   # 2nd event of a type counts half, 3rd a quarter, ...
STACK_BONUS = 0.2       # +20% per extra distinct signal type
STACK_CAP = 1.6
ACTIVE_FLOOR = 1.0      # a type only counts toward stacking while worth >= 1 point
ALIASES = {
    "type": ("type", "event", "event_type", "signal"),
    "domain": ("account_domain", "domain", "company_domain", "website"),
    "occurred_at": ("occurred_at", "timestamp", "ts", "created_at"),
}


def parse_ts(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def clean_domain(value: str) -> str:
    d = str(value).strip().lower().split("//")[-1].split("/")[0]
    return d[4:] if d.startswith("www.") else d


def normalize_event(raw: dict) -> dict:
    """Map a vendor webhook body onto the canonical shape, or raise ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("body is not a JSON object")

    def pick(name):
        for key in ALIASES[name]:
            if raw.get(key) not in (None, ""):
                return raw[key]
        raise ValueError(f"missing {name}")
    etype = str(pick("type")).strip().lower().replace("-", "_").replace(" ", "_")
    if etype not in SIGNALS:
        raise ValueError(f"unknown signal type {etype!r}")
    payload = raw.get("payload") or raw.get("data") or {}
    if not isinstance(payload, dict):
        raise ValueError("payload is not a JSON object")
    return {"id": raw.get("id"), "type": etype, "domain": clean_domain(pick("domain")),
            "occurred_at": parse_ts(pick("occurred_at")), "source": raw.get("source", "unknown"),
            "payload": payload}


def fingerprint(event: dict) -> str:
    """Same account + type + identity within the bucket window = same real-world event."""
    cfg = SIGNALS[event["type"]]
    payload = event["payload"]
    ident = next((str(payload[k]).strip().lower() for k in cfg["identity"]
                  if payload.get(k) not in (None, "")), None)
    if ident is None:  # unknown shape: only byte-identical payloads are the same event
        ident = json.dumps(payload, sort_keys=True, default=str)
    bucket = int(event["occurred_at"] // (cfg["bucket"] * DAY))
    raw = json.dumps([event["domain"], event["type"], ident, bucket])
    return hashlib.sha1(raw.encode()).hexdigest()


class SignalEngine:
    def __init__(self, db_path=":memory:", threshold=50.0, cooldown_days=7, now=time.time):
        self.threshold = threshold
        self.cooldown = cooldown_days * DAY
        self.now = now
        self.db = sqlite3.connect(db_path, check_same_thread=False)  # serve() may run in a thread
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS events (fingerprint TEXT PRIMARY KEY, vendor_id TEXT,
                type TEXT, domain TEXT, occurred_at REAL, source TEXT, payload TEXT);
            CREATE INDEX IF NOT EXISTS events_domain ON events (domain);
            CREATE TABLE IF NOT EXISTS alerts (domain TEXT, fired_at REAL, score REAL, reasons TEXT);
        """)

    def ingest(self, raw: dict) -> str:
        """Returns 'stored', 'duplicate' or 'rejected: <why>'. Never raises on bad input."""
        try:
            ev = normalize_event(raw)
        except (ValueError, TypeError) as exc:
            return f"rejected: {exc}"
        if ev["occurred_at"] > self.now() + CLOCK_SKEW:
            return "rejected: timestamp in the future"
        if ev["id"] and self.db.execute("SELECT 1 FROM events WHERE vendor_id=? AND source=?",
                                        (ev["id"], ev["source"])).fetchone():
            return "duplicate"  # webhook retry
        cur = self.db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?)",
                              (fingerprint(ev), ev["id"], ev["type"], ev["domain"], ev["occurred_at"],
                               ev["source"], json.dumps(ev["payload"])))
        self.db.commit()
        return "stored" if cur.rowcount else "duplicate"

    def score(self, domain: str) -> dict:
        now = self.now()
        by_type: dict[str, list[float]] = {}
        for etype, ts in self.db.execute("SELECT type, occurred_at FROM events WHERE domain=?", (domain,)):
            if ts > now + CLOCK_SKEW:
                continue  # scoring a past moment: this event had not happened yet
            cfg = SIGNALS[etype]
            age_days = max(0.0, (now - ts) / DAY)
            by_type.setdefault(etype, []).append(cfg["weight"] * 0.5 ** (age_days / cfg["half_life"]))
        parts = {}
        for etype, values in by_type.items():
            values.sort(reverse=True)
            parts[etype] = round(sum(v * REPEAT_DISCOUNT ** i for i, v in enumerate(values)), 2)
        active = [t for t, v in parts.items() if v >= ACTIVE_FLOOR]
        multiplier = min(STACK_CAP, 1 + STACK_BONUS * max(0, len(active) - 1))
        return {"domain": domain, "score": round(sum(parts.values()) * multiplier, 1),
                "multiplier": round(multiplier, 2), "parts": dict(sorted(parts.items(), key=lambda kv: -kv[1]))}

    def leaderboard(self) -> list[dict]:
        domains = [r[0] for r in self.db.execute("SELECT DISTINCT domain FROM events")]
        return sorted((self.score(d) for d in domains), key=lambda s: -s["score"])

    def check_alerts(self) -> list[dict]:
        """Fire once per account per cooldown window when the score is over threshold."""
        fired = []
        for s in self.leaderboard():
            if s["score"] < self.threshold:
                continue
            last = self.db.execute("SELECT MAX(fired_at) FROM alerts WHERE domain=?", (s["domain"],)).fetchone()[0]
            if last is not None and self.now() - last < self.cooldown:
                continue
            self.db.execute("INSERT INTO alerts VALUES (?,?,?,?)",
                            (s["domain"], self.now(), s["score"], json.dumps(s["parts"])))
            fired.append(s)
        self.db.commit()
        return fired


def format_alert(s: dict) -> str:
    why = ", ".join(f"{t} {v:g}" for t, v in s["parts"].items())
    return f"ALERT {s['domain']} score {s['score']:g} (x{s['multiplier']:g} stack): {why}"


def handle_webhook(engine: SignalEngine, body: bytes, headers, secret: str = "") -> tuple[int, dict]:
    """Pure request handler: (status, json). 200 for anything we will never accept, so senders stop retrying."""
    if secret and not hmac.compare_digest(str(headers.get("X-Webhook-Secret", "")), secret):
        return 401, {"error": "bad or missing X-Webhook-Secret"}
    try:
        data = json.loads(body or b"null")
    except ValueError:
        return 400, {"error": "body is not JSON"}
    outcomes = [engine.ingest(raw) for raw in (data if isinstance(data, list) else [data])]
    alerts = [format_alert(s) for s in engine.check_alerts()] if "stored" in outcomes else []
    return 200, {"outcomes": outcomes, "alerts": alerts}


def serve(engine: SignalEngine, host: str, port: int, secret: str = ""):
    """Blocking webhook receiver: POST one event or a list of events as JSON to any path."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
            status, out = handle_webhook(engine, self.rfile.read(length), self.headers, secret)
            for line in out.get("alerts", []):
                print(line, flush=True)
            data = json.dumps(out).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # keep stdout for alerts
            pass

    server = HTTPServer((host, port), Handler)  # single-threaded: one SQLite connection is enough
    print(f"listening on http://{host}:{server.server_port}  (secret {'on' if secret else 'off'})", flush=True)
    return server


def run(path: str, now_ts: float, threshold: float) -> None:
    engine = SignalEngine(threshold=threshold, now=lambda: now_ts)
    counts: dict[str, int] = {}
    for raw in json.loads(Path(path).read_text()):
        outcome = engine.ingest(raw)
        counts[outcome.split(":")[0]] = counts.get(outcome.split(":")[0], 0) + 1
        if outcome.startswith("rejected"):
            print(f"  {outcome}  <- {json.dumps(raw)[:70]}")
    print("ingest:", ", ".join(f"{k}={v}" for k, v in sorted(counts.items())), "\n")
    print(f"{'account':<22}{'score':>7}  {'stack':>5}  breakdown")
    for s in engine.leaderboard():
        parts = ", ".join(f"{t}={v:g}" for t, v in s["parts"].items())
        print(f"{s['domain']:<22}{s['score']:>7g}  x{s['multiplier']:<4g}  {parts}")
    print()
    for s in engine.check_alerts():
        print(format_alert(s))
    print(f"second check inside cooldown fires {len(engine.check_alerts())} alerts")
    engine.now = lambda: now_ts + 30 * DAY
    top = engine.leaderboard()[0]
    print(f"30 days later with no new signals, {top['domain']} leads at {top['score']:g}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    s = sub.add_parser("score", help="score a JSON file of webhook events")
    s.add_argument("events_json")
    s.add_argument("--now", help="ISO time to score at (default: current time)")
    s.add_argument("--threshold", type=float, default=50.0)
    w = sub.add_parser("serve", help="receive webhook POSTs and score as they land")
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--port", type=int, default=8787)
    w.add_argument("--db", default="signals.db")
    w.add_argument("--threshold", type=float, default=50.0)
    args = parser.parse_args()
    if args.cmd == "serve":
        secret = os.environ.get("SIGNAL_WEBHOOK_SECRET", "")
        serve(SignalEngine(args.db, threshold=args.threshold), args.host, args.port, secret).serve_forever()
    elif args.cmd == "demo":
        run(str(Path(__file__).parent / "sample_data" / "events.json"), parse_ts("2026-11-30T12:00:00Z"), 50.0)
    else:
        run(args.events_json, parse_ts(args.now) if args.now else time.time(), args.threshold)


if __name__ == "__main__":
    main()
