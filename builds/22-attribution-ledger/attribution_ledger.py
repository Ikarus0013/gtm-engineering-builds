"""Attribution Ledger.

An append-only log of marketing and sales touchpoints, stitched from anonymous
visitor to email to account, then credited to opportunities under five
attribution models side by side. Joins channel cost to get cost per meeting
and cost per opportunity.

    python3 attribution_ledger.py demo
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

MODELS = ("first_touch", "last_touch", "linear", "time_decay", "position")
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "freemail.example"}


class Ledger:
    """Touchpoints can be added, never changed. Corrections are new rows."""

    def __init__(self, db_path: str = ":memory:"):
        self.db = sqlite3.connect(db_path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS touches (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE,
                ts TEXT NOT NULL, anon_id TEXT, email TEXT, channel TEXT NOT NULL, campaign TEXT, kind TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS touches_no_update BEFORE UPDATE ON touches
                BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS touches_no_delete BEFORE DELETE ON touches
                BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
            -- INSERT OR REPLACE deletes the old row without firing the delete trigger, so stop it here.
            CREATE TRIGGER IF NOT EXISTS touches_no_replace BEFORE INSERT ON touches
                WHEN EXISTS (SELECT 1 FROM touches WHERE event_id = NEW.event_id OR id = NEW.id)
                BEGIN SELECT RAISE(IGNORE); END;
        """)

    def append(self, ts: str, channel: str, kind: str, anon_id: str = "", email: str = "",
               campaign: str = "", event_id: str | None = None) -> bool:
        """Returns False when `event_id` was already recorded (safe webhook retries)."""
        cur = self.db.execute(
            "INSERT OR IGNORE INTO touches (event_id, ts, anon_id, email, channel, campaign, kind) VALUES (?,?,?,?,?,?,?)",
            (event_id, parse_ts(ts).isoformat(), anon_id or None, (email or "").strip().lower() or None, channel, campaign or None, kind))
        self.db.commit()
        return cur.rowcount == 1

    def touches(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM touches ORDER BY ts, id")]


def parse_ts(value: str) -> datetime:
    """ISO timestamp -> naive UTC, so offset-aware and naive inputs can be compared."""
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


# --- identity stitching ------------------------------------------------------
def stitch(touches: list[dict], contacts: dict, domains: dict) -> dict:
    """touch id -> account id (or None). An email resolves through the contact
    table, then its domain. An anonymous id inherits the account of the emails
    it was ever seen with, unless those emails span several accounts."""
    def account_of(email: str) -> str | None:
        domain = email.rsplit("@", 1)[-1]
        return contacts.get(email) or (None if domain in FREE_MAIL else domains.get(domain))

    anon_accounts = defaultdict(set)
    for t in touches:
        if t["anon_id"] and t["email"] and account_of(t["email"]):
            anon_accounts[t["anon_id"]].add(account_of(t["email"]))
    out = {}
    for t in touches:
        if t["email"]:
            out[t["id"]] = account_of(t["email"])
        else:
            accounts = anon_accounts.get(t["anon_id"], set())
            out[t["id"]] = next(iter(accounts)) if len(accounts) == 1 else None  # shared device: do not guess
    return out


# --- attribution models ------------------------------------------------------
def credit(path: list[dict], model: str, opp_at: datetime, half_life_days: float = 7.0) -> list[float]:
    """Share of one opportunity for each touch in `path` (oldest first). Sums to 1."""
    n = len(path)
    if n == 0:
        return []
    if model == "first_touch":
        return [1.0] + [0.0] * (n - 1)
    if model == "last_touch":
        return [0.0] * (n - 1) + [1.0]
    if model == "linear":
        return [1 / n] * n
    if model == "time_decay":
        if half_life_days <= 0:
            raise ValueError("half_life_days must be positive")
        ages = [(opp_at - parse_ts(t["ts"])).total_seconds() / 86400 for t in path]
        # Measure age from the newest touch: its weight is 1, so the sum can never underflow to zero.
        raw = [0.5 ** min((a - min(ages)) / half_life_days, 1000) for a in ages]
        return [w / sum(raw) for w in raw]
    if model == "position":
        # W-shaped: first touch, the touch where the person became known, and the
        # last touch before the opportunity share 90%; everything else shares 10%.
        known = next((i for i, t in enumerate(path) if t["email"]), 0)
        anchors = sorted({0, known, n - 1})
        others = n - len(anchors)
        anchor_share = (0.9 if others else 1.0) / len(anchors)
        return [anchor_share if i in anchors else 0.1 / others for i in range(n)]
    raise ValueError(f"unknown model {model}")


def paths(touches: list[dict], accounts: dict, opps: list[dict], lookback_days: int = 90) -> dict:
    """opp id -> touches on its account inside the lookback window, oldest first."""
    by_account = defaultdict(list)
    for t in touches:
        if accounts.get(t["id"]):
            by_account[accounts[t["id"]]].append(t)
    out = {}
    for o in opps:
        end = parse_ts(o["created_at"])
        start = end - timedelta(days=lookback_days)
        out[o["id"]] = [t for t in by_account[o["account_id"]] if start <= parse_ts(t["ts"]) <= end]
    return out


def report(touches: list[dict], contacts: dict, domains: dict, opps: list[dict], costs: dict,
           lookback_days: int = 90, half_life_days: float = 7.0) -> dict:
    accounts = stitch(touches, contacts, domains)
    opp_paths = paths(touches, accounts, opps, lookback_days)
    rows = defaultdict(lambda: {"touches": 0, "meetings": 0, "meeting_sourced_pipeline": 0.0, "cost": 0.0,
                                **{f"{m}_pipeline": 0.0 for m in MODELS}, **{f"{m}_opps": 0.0 for m in MODELS}})
    for t in touches:
        rows[t["channel"]]["touches"] += 1
        rows[t["channel"]]["meetings"] += t["kind"] == "meeting_booked"
    for channel, cost in costs.items():
        rows[channel]["cost"] = cost
    unattributed = []
    for o in opps:
        path, at = opp_paths[o["id"]], parse_ts(o["created_at"])
        if not path:
            unattributed.append(o["id"])
            continue
        for model in MODELS:
            for t, share in zip(path, credit(path, model, at, half_life_days)):
                rows[t["channel"]][f"{model}_pipeline"] += share * float(o["amount"])
                rows[t["channel"]][f"{model}_opps"] += share
        meeting = next((t for t in path if t["kind"] == "meeting_booked"), None)
        if meeting:  # the channel that booked the first meeting gets the whole opportunity
            rows[meeting["channel"]]["meeting_sourced_pipeline"] += float(o["amount"])
    for r in rows.values():
        r["cost_per_meeting"] = round(r["cost"] / r["meetings"], 2) if r["meetings"] else None
        r["cost_per_opp"] = round(r["cost"] / r["linear_opps"], 2) if r["linear_opps"] > 1e-9 else None
    resolved = sum(1 for a in accounts.values() if a)
    return {"channels": dict(rows), "paths": opp_paths, "unattributed_opps": unattributed,
            "stitching": {"touches": len(touches), "resolved_to_account": resolved,
                          "unresolved": len(touches) - resolved}}


# --- loading and CLI ---------------------------------------------------------
def load_csv(path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def load_dir(folder: Path) -> tuple:
    ledger = Ledger()
    for i, r in enumerate(load_csv(folder / "touches.csv")):
        ledger.append(r["ts"], r["channel"], r["kind"], r["anon_id"], r["email"], r["campaign"], event_id=f"csv-{i}")
    contacts = {r["email"].lower(): r["account_id"] for r in load_csv(folder / "contacts.csv")}
    domains = {r["domain"].lower(): r["account_id"] for r in load_csv(folder / "accounts.csv")}
    costs = {r["channel"]: float(r["cost"]) for r in load_csv(folder / "costs.csv")}
    return ledger, contacts, domains, load_csv(folder / "opportunities.csv"), costs


def _money(x) -> str:
    return "-" if x is None else f"{x:,.0f}"


def run(folder: Path, lookback_days: int, half_life_days: float, show_opp: str | None) -> None:
    ledger, contacts, domains, opps, costs = load_dir(folder)
    out = report(ledger.touches(), contacts, domains, opps, costs, lookback_days, half_life_days)
    s = out["stitching"]
    print(f"{s['touches']} touches, {s['resolved_to_account']} stitched to an account, {s['unresolved']} unresolved; "
          f"{len(opps)} opportunities, lookback {lookback_days}d\n")
    channels = sorted(out["channels"].items(), key=lambda kv: -kv[1]["linear_pipeline"])
    print("pipeline credited per channel, by model")
    print(f"  {'channel':<15}" + "".join(f"{m.replace('_touch', ''):>12}" for m in MODELS) + f"{'mtg-sourced':>13}")
    for name, r in channels:
        print(f"  {name:<15}" + "".join(f"{r[m + '_pipeline']:>12,.0f}" for m in MODELS)
              + f"{r['meeting_sourced_pipeline']:>13,.0f}")
    print("\nunit costs (cost per opp uses linear credit)")
    print(f"  {'channel':<15}{'cost':>9}{'touches':>9}{'meetings':>10}{'cost/mtg':>10}{'opps':>7}{'cost/opp':>10}")
    for name, r in channels:
        print(f"  {name:<15}{r['cost']:>9,.0f}{r['touches']:>9}{r['meetings']:>10}{_money(r['cost_per_meeting']):>10}"
              f"{r['linear_opps']:>7.2f}{_money(r['cost_per_opp']):>10}")
    opp = next(o for o in opps if o["id"] == (show_opp or opps[0]["id"]))
    path, at = out["paths"][opp["id"]], parse_ts(opp["created_at"])
    shares = {m: credit(path, m, at, half_life_days) for m in MODELS}
    print(f"\npath to {opp['id']} (${float(opp['amount']):,.0f}), credit share per model")
    print(f"  {'date':<12}{'channel':<15}{'kind':<18}" + "".join(f"{m.replace('_touch', ''):>11}" for m in MODELS))
    for i, t in enumerate(path):
        print(f"  {t['ts'][:10]:<12}{t['channel']:<15}{t['kind']:<18}" + "".join(f"{shares[m][i]:>11.0%}" for m in MODELS))
    if out["unattributed_opps"]:
        print("\nopportunities with no touches in the window:", ", ".join(out["unattributed_opps"]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    r = sub.add_parser("report")
    r.add_argument("folder", help="folder with touches, contacts, accounts, opportunities and costs CSVs")
    r.add_argument("--lookback-days", type=int, default=90)
    r.add_argument("--half-life-days", type=float, default=7.0)
    r.add_argument("--opp", help="opportunity id whose path to print")
    args = parser.parse_args()
    if args.cmd == "demo":
        run(Path(__file__).parent / "sample_data", 90, 7.0, None)
    else:
        run(Path(args.folder), args.lookback_days, args.half_life_days, args.opp)


if __name__ == "__main__":
    main()
