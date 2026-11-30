"""Inbound Lead Router.

Decide who gets each inbound lead and hold them to a response-time SLA.
Rules live in a JSON file: disqualify junk, send existing accounts to their
owner, match territories top to bottom, then rotate fairly inside the matched
pool with weights, daily caps and out-of-office handling. Rotation state and
SLA timers persist in SQLite, and every decision is written to an audit trail.

    python3 lead_router.py demo
"""
from __future__ import annotations

import argparse
import csv
import heapq
import json
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path


def _num(x):
    try:
        return float(x.replace(",", "") if isinstance(x, str) else x)  # "1,200" is a number
    except (TypeError, ValueError):
        return None


def _cmp(fn):
    return lambda a, b: _num(a) is not None and fn(_num(a), float(b))


OPS = {
    "eq": lambda a, b: str(a).lower() == str(b).lower(),
    "ne": lambda a, b: str(a).lower() != str(b).lower(),
    "in": lambda a, b: str(a).lower() in [str(x).lower() for x in b],
    "not_in": lambda a, b: str(a).lower() not in [str(x).lower() for x in b],
    "contains": lambda a, b: str(b).lower() in str(a or "").lower(),
    "missing": lambda a, b: not a,
    "lt": _cmp(lambda a, b: a < b), "lte": _cmp(lambda a, b: a <= b),
    "gt": _cmp(lambda a, b: a > b), "gte": _cmp(lambda a, b: a >= b),
}


def matches(lead: dict, conditions: list[dict]) -> bool:
    """All conditions must hold. An empty list matches everything (catch-all)."""
    return all(OPS[c["op"]](lead.get(c["field"]), c.get("value")) for c in conditions)


def add_business_minutes(start: datetime, minutes: float, hours: dict) -> datetime:
    """`start` plus `minutes` of open time. Times are naive UTC; `hours` holds
    the team's start/end hour, weekdays and UTC offset."""
    offset = timedelta(hours=hours.get("utc_offset", 0))
    t, remaining = start + offset, float(minutes)
    while True:
        open_ = t.replace(hour=hours["start"], minute=0, second=0, microsecond=0)
        close = t.replace(hour=hours["end"], minute=0, second=0, microsecond=0)
        if t.weekday() not in hours["weekdays"] or t >= close:
            t = open_ + timedelta(days=1)
            continue
        t = max(t, open_)
        available = (close - t).total_seconds() / 60
        if remaining <= available:
            return t + timedelta(minutes=remaining) - offset
        remaining -= available
        t = open_ + timedelta(days=1)


class Router:
    def __init__(self, config: dict, db_path: str = ":memory:"):
        self.cfg = config
        self.db = sqlite3.connect(db_path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS rr_state (pool TEXT, rep TEXT, credit REAL, PRIMARY KEY (pool, rep));
            CREATE TABLE IF NOT EXISTS assignments (lead_id TEXT PRIMARY KEY, rep TEXT, pool TEXT,
                assigned_at TEXT, due_at TEXT, status TEXT, reassignments INTEGER DEFAULT 0, responded_at TEXT);
            CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, lead_id TEXT,
                at TEXT, step TEXT, detail TEXT);
            CREATE TABLE IF NOT EXISTS daily_load (rep TEXT, day TEXT, n INTEGER, PRIMARY KEY (rep, day));
        """)

    # --- helpers ------------------------------------------------------------
    def _log(self, lead_id: str, now: datetime, step: str, detail: str) -> None:
        self.db.execute("INSERT INTO audit (lead_id, at, step, detail) VALUES (?,?,?,?)",
                        (lead_id, now.isoformat(), step, detail))

    def _unavailable(self, rep: str, now: datetime, ignore_cap: bool = False) -> str | None:
        info = self.cfg["reps"][rep]
        for start, end in info.get("ooo", []):
            if date.fromisoformat(start) <= now.date() <= date.fromisoformat(end):
                return "out of office"
        if not ignore_cap and "daily_cap" in info:
            # Leads received today, not leads still held: losing one to reassignment does not free a slot.
            today = (self.db.execute("SELECT n FROM daily_load WHERE rep=? AND day=?",
                                     (rep, now.date().isoformat())).fetchone() or (0,))[0]
            if today >= info["daily_cap"]:
                return f"daily cap {info['daily_cap']} reached"
        return None

    def _pick(self, lead_id: str, pool: str, now: datetime, exclude=()) -> str | None:
        """Smooth weighted round-robin: everyone available earns their weight in
        credit, the richest rep takes the lead and pays the pool's total weight."""
        members = []
        for rep in self.cfg["pools"][pool]:
            why = "already had this lead" if rep in exclude else self._unavailable(rep, now)
            if why:
                self._log(lead_id, now, "skip", f"{rep}: {why}")
            else:
                members.append(rep)
        if not members:
            return None
        weight = {r: self.cfg["reps"][r].get("weight", 1) for r in members}
        credit = {r: (self.db.execute("SELECT credit FROM rr_state WHERE pool=? AND rep=?",
                                      (pool, r)).fetchone() or (0.0,))[0] + weight[r] for r in members}
        chosen = max(members, key=lambda r: credit[r])  # ties go to config order
        credit[chosen] -= sum(weight.values())
        self.db.executemany("INSERT OR REPLACE INTO rr_state VALUES (?,?,?)",
                            [(pool, r, c) for r, c in credit.items()])
        return chosen

    def _assign(self, lead_id: str, rep: str, pool: str | None, now: datetime, why: str, reassignments=0) -> dict:
        due = add_business_minutes(now, self.cfg["sla_minutes"], self.cfg["business_hours"])
        self.db.execute("INSERT OR REPLACE INTO assignments VALUES (?,?,?,?,?, 'open', ?, NULL)",
                        (lead_id, rep, pool, now.isoformat(), due.isoformat(), reassignments))
        self.db.execute("INSERT INTO daily_load VALUES (?,?,1) ON CONFLICT(rep, day) DO UPDATE SET n=n+1",
                        (rep, now.date().isoformat()))
        self._log(lead_id, now, "assigned", f"{rep} ({why}); first touch due {due:%a %Y-%m-%d %H:%M} UTC")
        self.db.commit()
        return {"lead": lead_id, "status": "assigned", "rep": rep, "pool": pool, "why": why, "due_at": due}

    # --- public API ---------------------------------------------------------
    def route(self, lead: dict, now: datetime) -> dict:
        lead_id = lead["id"]
        domain = lead.get("email", "").rsplit("@", 1)[-1].lower()
        lead = {**lead, "email_domain": domain}
        prior = self.db.execute("SELECT rep, pool, due_at, status FROM assignments WHERE lead_id=?", (lead_id,)).fetchone()
        if prior:  # webhook retry or a re-run: never overwrite an assignment or spend a rotation turn
            self._log(lead_id, now, "duplicate", f"already routed to {prior[0]} ({prior[3]}); ignored")
            self.db.commit()
            return {"lead": lead_id, "status": "duplicate", "rep": prior[0], "pool": prior[1],
                    "why": f"already routed ({prior[3]})", "due_at": datetime.fromisoformat(prior[2])}
        self._log(lead_id, now, "received", f"{lead.get('email')} from {lead.get('company') or 'unknown company'}")
        for rule in self.cfg.get("disqualify", []):
            if matches(lead, rule["when"]):
                self._log(lead_id, now, "disqualified", rule["name"])
                self.db.commit()
                return {"lead": lead_id, "status": "disqualified", "rep": None, "why": rule["name"]}
        owner = self.cfg.get("account_owners", {}).get(domain)
        if owner:
            why = "not in reps config" if owner not in self.cfg["reps"] else self._unavailable(owner, now, ignore_cap=True)
            if not why:
                return self._assign(lead_id, owner, None, now, f"owns existing account {domain}")
            self._log(lead_id, now, "skip", f"account owner {owner}: {why}; falling back to territory rules")
        for rule in self.cfg["rules"]:
            if matches(lead, rule["when"]):
                self._log(lead_id, now, "rule", f"matched '{rule['name']}' -> pool {rule['pool']}")
                rep = self._pick(lead_id, rule["pool"], now)
                if rep:
                    return self._assign(lead_id, rep, rule["pool"], now, f"rule '{rule['name']}', round-robin")
                break
        fallback = self.cfg["fallback_owner"]
        return self._assign(lead_id, fallback, None, now, "no rule or no available rep; fallback owner")

    def touch(self, lead_id: str, now: datetime) -> bool:
        """Record the first response, from the rep or from the manager after escalation.
        Returns True when inside the SLA."""
        row = self.db.execute("SELECT rep, due_at FROM assignments WHERE lead_id=? AND status IN ('open','escalated')",
                              (lead_id,)).fetchone()
        if not row:
            return False
        in_sla = now <= datetime.fromisoformat(row[1])
        self.db.execute("UPDATE assignments SET status='responded', responded_at=? WHERE lead_id=?",
                        (now.isoformat(), lead_id))
        self._log(lead_id, now, "responded", f"{row[0]} responded {'within' if in_sla else 'after'} SLA")
        self.db.commit()
        return in_sla

    def check_sla(self, now: datetime) -> list[dict]:
        """Run every minute. Breached leads move to the next rep in the pool;
        after `max_reassignments` they are escalated to the manager and stay put."""
        actions = []
        rows = self.db.execute("SELECT lead_id, rep, pool, reassignments FROM assignments "
                               "WHERE status='open' AND due_at < ?", (now.isoformat(),)).fetchall()
        for lead_id, rep, pool, n in rows:
            manager = self.cfg["reps"][rep].get("manager", self.cfg["fallback_owner"])
            self._log(lead_id, now, "sla_breach", f"{rep} did not respond in time; notifying {manager}")
            nxt = self._pick(lead_id, pool, now, exclude=(rep,)) if pool and n < self.cfg.get("max_reassignments", 1) else None
            if nxt:
                self._assign(lead_id, nxt, pool, now, f"reassigned from {rep} after SLA breach", n + 1)
                actions.append({"lead": lead_id, "action": "reassigned", "from": rep, "to": nxt, "notify": manager})
            else:
                self.db.execute("UPDATE assignments SET status='escalated', rep=? WHERE lead_id=?", (manager, lead_id))
                self._log(lead_id, now, "escalated", f"handed to {manager}")
                actions.append({"lead": lead_id, "action": "escalated", "from": rep, "to": manager, "notify": manager})
        self.db.commit()
        return actions

    def audit_trail(self, lead_id: str) -> list[tuple]:
        return self.db.execute("SELECT at, step, detail FROM audit WHERE lead_id=? ORDER BY seq", (lead_id,)).fetchall()


# --- CLI ---------------------------------------------------------------------
def load_leads(path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def _show(lead: dict, res: dict) -> None:
    due = f"due {res['due_at']:%a %H:%M}" if res.get("due_at") else ""
    print(f"{lead['id']:<4} {lead['email']:<28} -> {res['rep'] or res['status']:<13} {due:<14} {res['why']}")


def run(config_path, leads_path, db_path=":memory:") -> None:
    router = Router(json.loads(Path(config_path).read_text()), db_path)
    results = []
    for lead in load_leads(leads_path):
        results.append(router.route(lead, datetime.fromisoformat(lead["created_at"])))
        _show(lead, results[-1])
    load = Counter(r["rep"] for r in results if r["rep"])
    print("\nload:", ", ".join(f"{rep}={n}" for rep, n in sorted(load.items())))


def demo(config_path, leads_path) -> None:
    """Replay a day: leads arrive, reps answer after 4 minutes, except that the
    first owners of L06 and L09 never do. SLAs are checked at every event."""
    router = Router(json.loads(Path(config_path).read_text()))
    slow, events = {"L06", "L09"}, []
    for lead in load_leads(leads_path):
        heapq.heappush(events, (datetime.fromisoformat(lead["created_at"]), 0, lead["id"], lead))
    end_of_day = max(e[0] for e in events).replace(hour=18, minute=0)
    heapq.heappush(events, (end_of_day, 2, "", None))
    actions = []
    while events:
        now, kind, lead_id, lead = heapq.heappop(events)
        for a in router.check_sla(now):
            actions.append((now, a))
            if a["action"] == "reassigned" and a["lead"] == "L09":  # the second rep does answer
                heapq.heappush(events, (now + timedelta(minutes=5), 1, a["lead"], None))
        if kind == 0:
            res = router.route(lead, now)
            _show(lead, res)
            if res["rep"] and lead_id not in slow:
                heapq.heappush(events, (now + timedelta(minutes=4), 1, lead_id, None))
        elif kind == 1:
            router.touch(lead_id, now)
    print("\nSLA actions")
    for now, a in actions:
        print(f"  {now:%H:%M}  {a['lead']} {a['action']}: {a['from']} -> {a['to']} (notify {a['notify']})")
    load = Counter(rep for (rep,) in router.db.execute("SELECT rep FROM assignments"))
    print("\nfinal load:", ", ".join(f"{rep}={n}" for rep, n in sorted(load.items())))
    print("\naudit trail for L06")
    for at, step, detail in router.audit_trail("L06"):
        print(f"  {at[11:16]}  {step:<12} {detail}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    r = sub.add_parser("route")
    r.add_argument("config_json")
    r.add_argument("leads_csv")
    r.add_argument("--db", default=":memory:", help="SQLite file, so rotation persists across runs")
    args = parser.parse_args()
    data = Path(__file__).parent / "sample_data"
    if args.cmd == "demo":
        demo(data / "routing.json", data / "leads.csv")
    else:
        run(args.config_json, args.leads_csv, args.db)


if __name__ == "__main__":
    main()
