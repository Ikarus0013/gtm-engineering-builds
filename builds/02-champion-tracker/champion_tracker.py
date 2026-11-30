"""Champion Tracker.

Diff two snapshots of your past-customer contacts to find who changed jobs,
classify where they landed (open prospect, new ICP account, existing customer,
out of ICP, left the workforce), find a warm path in, and queue a prioritized
re-engagement task that will not fire twice for the same move.

    python3 champion_tracker.py demo
"""
from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path

ICP = {"min_employees": 50, "max_employees": 5000,
       "industries": {"software", "fintech", "ecommerce", "healthtech"}}
BASE_PRIORITY = {"prospect_open_opp": 90, "prospect_in_crm": 75, "new_icp_account": 70,
                 "existing_customer": 40, "left_workforce": 35, "promoted": 30, "non_icp": 10}
STRENGTH_BONUS = {"exec_sponsor": 15, "power_user": 10, "admin": 5}
SENIOR = re.compile(r"\b(chief|c[a-z]o|vp|vice president|head|director|founder)\b", re.I)
RAMP_DAYS = 30  # let them settle into the new job before reaching out
PLAYS = {
    "prospect_open_opp": "Tell the opp owner today: a past champion just joined the buying account",
    "prospect_in_crm": "Congratulate, then ask what they inherited; loop in the account owner",
    "new_icp_account": "Create the account, congratulate, offer a 'first 90 days' teardown",
    "existing_customer": "Tell the CSM: second champion inside a customer, expansion or reference",
    "promoted": "Congratulate; ask whether the new scope opens another team",
    "non_icp": "Congratulate only; keep the relationship, no sequence",
    "left_workforce": "Flag the old account: champion gone, churn risk",
}


def load(path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def norm(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def to_int(value) -> int:
    """'1,200', '1200.0' and '' all come out of CRM exports."""
    digits = re.sub(r"[^\d.]", "", str(value or ""))
    try:
        return int(float(digits)) if digits else 0
    except ValueError:
        return 0


def detect_moves(prev: list[dict], curr: list[dict]) -> list[dict]:
    """Compare snapshots by contact_id. Returns one dict per contact whose job changed."""
    current = {r["contact_id"]: r for r in curr}
    moves = []
    for old in prev:
        new = current.get(old["contact_id"])
        if new is None:
            continue  # missing from the snapshot is a data gap, not a job change
        if not norm(new.get("domain")):
            kind = "left"
        elif norm(new["domain"]) != norm(old["domain"]):
            kind = "moved"
        elif norm(new["title"]) != norm(old["title"]):
            kind = "retitled"
        else:
            continue
        moves.append({"contact_id": old["contact_id"], "full_name": old["full_name"], "kind": kind,
                      "old_domain": norm(old["domain"]), "old_title": old["title"],
                      "new_domain": norm(new.get("domain")), "new_title": new.get("title", ""),
                      "new_company": new.get("company", ""),
                      "employees": to_int(new.get("company_employees")),
                      "industry": norm(new.get("company_industry")),
                      "as_of": new.get("as_of", "")})
    return moves


def is_icp(move: dict, icp: dict = ICP) -> bool:
    return (icp["min_employees"] <= move["employees"] <= icp["max_employees"]
            and move["industry"] in icp["industries"])


def classify(move: dict, crm: dict[str, dict], icp: dict = ICP) -> str:
    if move["kind"] == "left":
        return "left_workforce"
    if move["kind"] == "retitled":
        return "promoted" if SENIOR.search(move["new_title"]) and not SENIOR.search(move["old_title"]) else ""
    account = crm.get(move["new_domain"])
    if account:
        if norm(account.get("status")) == "customer":
            return "existing_customer"
        return "prospect_open_opp" if norm(account.get("open_opp")) in ("1", "true", "yes") else "prospect_in_crm"
    return "new_icp_account" if is_icp(move, icp) else "non_icp"


def warm_paths(move: dict, champion: dict, team_history: list[dict]) -> list[str]:
    """Who on our side can open the door: the relationship owner, then ex-colleagues at the new company."""
    paths = []
    if champion.get("relationship_owner"):
        paths.append(f"{champion['relationship_owner']} ({champion.get('relationship', 'knew them')} at {move['old_domain']})")
    for row in team_history:
        if move["new_domain"] and norm(row["past_domain"]) == move["new_domain"]:
            paths.append(f"{row['employee']} (worked at {move['new_domain']} {row['from_year']}-{row['to_year']})")
    return paths


def priority(category: str, move: dict, champion: dict, paths: list[str]) -> int:
    score = BASE_PRIORITY[category]
    if category in ("non_icp", "left_workforce"):
        return score
    score += STRENGTH_BONUS.get(champion.get("strength", ""), 0)
    score += 10 if SENIOR.search(move["new_title"]) else 0
    score += 5 if paths else 0
    return score


class Tracker:
    def __init__(self, db_path=":memory:"):
        self.db = sqlite3.connect(db_path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS queue (contact_id TEXT, new_domain TEXT,
            new_title TEXT, category TEXT, priority INTEGER, act_on TEXT, play TEXT, paths TEXT,
            status TEXT DEFAULT 'open')""")

    def process(self, prev, curr, champions, crm_accounts, team_history, today: date) -> list[dict]:
        """Returns only the triggers that are new in this run, highest priority first."""
        crm = {norm(a["domain"]): a for a in crm_accounts}
        champs = {c["contact_id"]: c for c in champions}
        new_triggers = []
        for move in detect_moves(prev, curr):
            champion = champs.get(move["contact_id"])
            if champion is None:
                continue  # we only track people with a recorded relationship
            category = classify(move, crm)
            if not category:
                continue
            paths = warm_paths(move, champion, team_history)
            urgent = category in ("prospect_open_opp", "left_workforce", "existing_customer")
            act_on = today if urgent else today + timedelta(days=RAMP_DAYS)
            # Whoever they were at a customer of ours, that account just lost its champion.
            churn_risk = move["kind"] != "retitled" and norm((crm.get(move["old_domain"]) or {}).get("status")) == "customer"
            trig = {**move, "category": category, "priority": priority(category, move, champion, paths),
                    "act_on": act_on.isoformat(), "play": PLAYS[category], "paths": paths,
                    "churn_risk": churn_risk,
                    "owner": (crm.get(move["new_domain"]) or {}).get("owner", "")}
            # Idempotent against the contact's *latest* trigger only, so a re-run adds nothing
            # but leaving, rejoining and leaving again is three separate triggers.
            key = (move["new_domain"], norm(move["new_title"]))
            last = self.db.execute("""SELECT new_domain, new_title FROM queue WHERE contact_id=?
                ORDER BY rowid DESC LIMIT 1""", (move["contact_id"],)).fetchone()
            if last == key:
                continue
            self.db.execute("INSERT OR REPLACE INTO queue VALUES (?,?,?,?,?,?,?,?, 'open')",
                            (move["contact_id"], *key, category,
                             trig["priority"], trig["act_on"], trig["play"], "; ".join(paths)))
            new_triggers.append(trig)
        self.db.commit()
        return sorted(new_triggers, key=lambda t: -t["priority"])

    def close(self, contact_id: str, status: str = "done") -> int:
        """Mark a contact's open triggers as handled ('done', 'skipped', ...). Returns rows closed."""
        cur = self.db.execute("UPDATE queue SET status=? WHERE contact_id=? AND status='open'",
                              (status, contact_id))
        self.db.commit()
        return cur.rowcount

    def due(self, today: date) -> list[tuple]:
        return self.db.execute("""SELECT contact_id, new_domain, category, priority, act_on FROM queue
            WHERE status='open' AND act_on<=? ORDER BY priority DESC""",
                               (today.isoformat(),)).fetchall()


def run(folder: Path, today: date) -> None:
    data = {name: load(folder / f"{name}.csv") for name in
            ("snapshot_prev", "snapshot_curr", "champions", "crm_accounts", "team_history")}
    tracker = Tracker()
    args = (data["snapshot_prev"], data["snapshot_curr"], data["champions"],
            data["crm_accounts"], data["team_history"], today)
    triggers = tracker.process(*args)
    print(f"{len(data['snapshot_prev'])} tracked contacts, {len(triggers)} new triggers\n")
    for t in triggers:
        dest = t["new_company"] or "(no current employer)"
        print(f"[{t['priority']:>3}] {t['full_name']:<14} {t['category']:<18} -> {dest}, {t['new_title'] or '-'}")
        print(f"      act on {t['act_on']}" + (f" | owner {t['owner']}" if t["owner"] else ""))
        print(f"      play: {t['play']}")
        for p in t["paths"]:
            print(f"      warm path: {p}")
        if t["churn_risk"]:
            print(f"      churn risk: {t['old_domain']} is a customer and just lost this champion")
    print(f"\nre-running the same snapshots creates {len(tracker.process(*args))} new triggers")
    print(f"due today: {len(tracker.due(today))}, due after the {RAMP_DAYS}-day ramp: "
          f"{len(tracker.due(today + timedelta(days=RAMP_DAYS)))}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    d = sub.add_parser("diff", help="run on a folder holding the five CSVs")
    d.add_argument("folder")
    d.add_argument("--today", default=date.today().isoformat())
    args = parser.parse_args()
    if args.cmd == "demo":
        run(Path(__file__).parent / "sample_data", date(2026, 11, 30))
    else:
        run(Path(args.folder), date.fromisoformat(args.today))


if __name__ == "__main__":
    main()
