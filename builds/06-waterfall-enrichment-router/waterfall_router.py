"""Waterfall Enrichment Router.

Fill missing fields on a record by calling data providers in order of expected
cost per hit, stopping as soon as every wanted field is filled with enough
confidence. Results are cached so no lookup is ever paid for twice, and hit
rates are learned from real calls so the ordering improves over time.

    python3 waterfall_router.py demo
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

PRIOR_STRENGTH = 10  # pseudo-calls behind each provider's prior hit rate
ROLE_LOCALPARTS = {"info", "sales", "hello", "contact", "support", "admin", "team"}


@dataclass
class Provider:
    name: str
    fields: tuple[str, ...]
    cost_per_call: float
    lookup: Callable[[dict], dict]  # record -> {field: value}; {} means miss
    base_confidence: float = 0.8
    bill_on_miss: bool = True  # False for vendors that only charge for hits
    prior_hit_rate: float = 0.5


@dataclass
class Result:
    record: dict
    fields: dict = field(default_factory=dict)  # name -> {value, confidence, sources}
    spent: float = 0.0
    trace: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)


def validate(field_name: str, value: str, record: dict) -> float:
    """Score 0..1 for how plausible a returned value is. Cheap sanity, not truth."""
    value = str(value).strip()
    if not value:
        return 0.0
    if field_name == "email":
        m = re.fullmatch(r"([\w.+-]+)@([\w-]+(?:\.[\w-]+)+)", value)
        if not m:
            return 0.0
        if m.group(1).lower() in ROLE_LOCALPARTS:
            return 0.4
        domain = str(record.get("domain", "")).lower()
        return 1.0 if not domain or m.group(2).lower() == domain else 0.6
    if field_name == "phone":
        return 1.0 if 10 <= len(re.sub(r"\D", "", value)) <= 15 else 0.3
    if field_name == "linkedin_url":
        return 1.0 if "linkedin.com/in/" in value else 0.3
    return 1.0


def normalize(value) -> str:
    return re.sub(r"\s+", " ", str(value)).strip().lower()


class Router:
    def __init__(self, providers, db_path=":memory:", min_confidence=0.7,
                 max_cost_per_record=0.50, key_fields=("full_name", "domain"),
                 cache_ttl_days=90, now=time.time):
        self.providers = list(providers)
        self.min_confidence = min_confidence
        self.max_cost_per_record = max_cost_per_record
        self.key_fields = key_fields
        self.cache_ttl = cache_ttl_days * 86400
        self.now = now
        self.db = sqlite3.connect(db_path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS cache (provider TEXT, key TEXT, payload TEXT,
                fetched_at REAL, PRIMARY KEY (provider, key));
            CREATE TABLE IF NOT EXISTS stats (provider TEXT, field TEXT,
                calls INTEGER DEFAULT 0, hits INTEGER DEFAULT 0, PRIMARY KEY (provider, field));
            CREATE TABLE IF NOT EXISTS spend (provider TEXT PRIMARY KEY,
                calls INTEGER DEFAULT 0, billed REAL DEFAULT 0);
        """)

    # --- learning -----------------------------------------------------------
    def hit_rate(self, provider: Provider, field_name: str) -> float:
        row = self.db.execute("SELECT calls, hits FROM stats WHERE provider=? AND field=?",
                              (provider.name, field_name)).fetchone()
        calls, hits = row or (0, 0)
        return (hits + provider.prior_hit_rate * PRIOR_STRENGTH) / (calls + PRIOR_STRENGTH)

    def cost_per_expected_hit(self, provider: Provider, missing: list[str]) -> float:
        rates = [self.hit_rate(provider, f) for f in missing if f in provider.fields]
        expected = sum(rates)
        if not expected:
            return float("inf")
        cost = provider.cost_per_call
        if not provider.bill_on_miss:  # only billed when at least one field comes back
            p_miss_all = 1.0
            for r in rates:
                p_miss_all *= 1 - r
            cost *= 1 - p_miss_all
        return cost / expected

    # --- calling ------------------------------------------------------------
    def _key(self, record: dict) -> str:
        parts = [normalize(record.get(k, "")) for k in self.key_fields]
        if not any(parts):  # no key columns: fall back to the whole record so strangers never share a cache row
            parts = sorted((str(k), normalize(v)) for k, v in record.items())
        return json.dumps(parts)

    def _call(self, provider: Provider, record: dict) -> tuple[dict, bool]:
        key = self._key(record)
        row = self.db.execute("SELECT payload, fetched_at FROM cache WHERE provider=? AND key=?",
                              (provider.name, key)).fetchone()
        if row and self.now() - row[1] < self.cache_ttl:
            return json.loads(row[0]), True
        try:
            payload = {k: v for k, v in (provider.lookup(record) or {}).items() if v}
        except Exception as exc:  # a broken vendor must not break the run
            return {"_error": str(exc)}, False
        # Misses are cached too: paying twice for "not found" is the classic leak.
        self.db.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?,?)",
                        (provider.name, key, json.dumps(payload), self.now()))
        return payload, False

    def enrich(self, record: dict, want: list[str]) -> Result:
        res = Result(record=record)
        for f in want:  # values already on the record count as filled
            if record.get(f):
                res.fields[f] = {"value": record[f], "confidence": 1.0, "sources": ["input"]}
        untried = list(self.providers)
        while True:
            missing = [f for f in want
                       if res.fields.get(f, {}).get("confidence", 0) < self.min_confidence]
            usable = [p for p in untried if set(p.fields) & set(missing)]
            if not missing or not usable:
                break
            provider = min(usable, key=lambda p: self.cost_per_expected_hit(p, missing))
            untried.remove(provider)
            if res.spent + provider.cost_per_call > self.max_cost_per_record:
                res.trace.append({"provider": provider.name, "skipped": "budget"})
                continue
            payload, cached = self._call(provider, record)
            if "_error" in payload:
                res.trace.append({"provider": provider.name, "error": payload["_error"]})
                continue
            cost = 0.0
            if not cached:
                if payload or provider.bill_on_miss:
                    cost = provider.cost_per_call
                for f in missing:
                    if f in provider.fields:
                        self.db.execute("""INSERT INTO stats VALUES (?,?,1,?) ON CONFLICT(provider, field)
                            DO UPDATE SET calls=calls+1, hits=hits+excluded.hits""",
                                        (provider.name, f, int(f in payload)))
                self.db.execute("""INSERT INTO spend VALUES (?,1,?) ON CONFLICT(provider)
                    DO UPDATE SET calls=calls+1, billed=billed+excluded.billed""",
                                (provider.name, cost))
            res.spent += cost
            got = [f for f in payload if f in want]
            res.trace.append({"provider": provider.name, "cost": cost, "cached": cached, "got": got})
            for f in got:
                self._merge(res, f, payload[f], provider)
        self.db.commit()
        return res

    def _merge(self, res: Result, f: str, value, provider: Provider) -> None:
        conf = provider.base_confidence * validate(f, value, res.record)
        cur = res.fields.get(f)
        if cur is None:
            res.fields[f] = {"value": value, "confidence": round(conf, 3), "sources": [provider.name]}
        elif normalize(cur["value"]) == normalize(value):
            # Independent agreement: combine as noisy-OR.
            cur["confidence"] = round(1 - (1 - cur["confidence"]) * (1 - conf), 3)
            cur["sources"].append(provider.name)
        else:
            res.conflicts.append({"field": f, "kept": cur["value"], "other": value,
                                  "other_source": provider.name})
            if conf > cur["confidence"]:
                res.conflicts[-1].update(kept=value, other=cur["value"], other_source=cur["sources"][0])
                res.fields[f] = {"value": value, "confidence": round(conf, 3), "sources": [provider.name]}

    def report(self) -> list[dict]:
        rows = []
        for name, calls, billed in self.db.execute("SELECT provider, calls, billed FROM spend ORDER BY provider"):
            hits = self.db.execute("SELECT field, calls, hits FROM stats WHERE provider=?", (name,)).fetchall()
            rows.append({"provider": name, "calls": calls, "billed": round(billed, 4),
                         "hit_rates": {f: round(h / c, 2) for f, c, h in hits if c}})
        return rows


# --- demo providers: deterministic fakes standing in for real vendors --------
def _covered(provider: str, record: dict, pct: int) -> bool:
    digest = hashlib.sha1(f"{provider}|{record['full_name']}|{record['domain']}".encode()).hexdigest()
    return int(digest, 16) % 100 < pct


def _fake(name: str, coverage: dict[str, int]) -> Callable[[dict], dict]:
    def lookup(record: dict) -> dict:
        first, last = record["full_name"].lower().split()[0], record["full_name"].lower().split()[-1]
        values = {
            "email": f"{first}.{last}@{record['domain']}",
            "phone": "+1 415 555 01" + str(int(hashlib.sha1(record["full_name"].encode()).hexdigest(), 16) % 100).zfill(2),
            "linkedin_url": f"https://www.linkedin.com/in/{first}-{last}",
        }
        return {f: values[f] for f, pct in coverage.items() if _covered(name + f, record, pct)}
    return lookup


def demo_providers() -> list[Provider]:
    return [
        Provider("pattern_guess", ("email",), 0.0, _fake("pattern_guess", {"email": 100}), base_confidence=0.45),
        Provider("cheapdata", ("email", "linkedin_url"), 0.01,
                 _fake("cheapdata", {"email": 55, "linkedin_url": 60}), base_confidence=0.75),
        Provider("midgraph", ("email", "phone", "linkedin_url"), 0.04,
                 _fake("midgraph", {"email": 70, "phone": 35, "linkedin_url": 80}), base_confidence=0.85),
        Provider("premium_dials", ("phone", "email"), 0.25,
                 _fake("premium_dials", {"phone": 75, "email": 85}), base_confidence=0.95, bill_on_miss=False),
    ]


def load_csv(path: str) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def run(path: str, want: list[str], budget: float) -> None:
    records = load_csv(path)
    router = Router(demo_providers(), max_cost_per_record=budget)
    total = 0.0
    for rec in records:
        res = router.enrich(rec, want)
        total += res.spent
        path_taken = " > ".join(t["provider"] + ("(skip)" if "skipped" in t else "") for t in res.trace)
        filled = ", ".join(f"{f}={v['confidence']:.2f}" for f, v in res.fields.items()
                           if v["confidence"] >= router.min_confidence)
        print(f"{rec['full_name']:<18} ${res.spent:.2f}  {path_taken}\n{'':<18} filled: {filled or '-'}")
    if not records:
        print("no records in", path)
        return
    naive = len(records) * sum(p.cost_per_call for p in router.providers)
    saved = f"{(1 - total / naive) * 100:.0f}% saved" if naive else "nothing to save"
    print(f"\nwaterfall spend ${total:.2f} vs calling every provider ${naive:.2f} ({saved})")
    for row in router.report():
        print(f"  {row['provider']:<14} calls={row['calls']:<3} billed=${row['billed']:<6} hit_rates={row['hit_rates']}")
    again = sum(router.enrich(rec, want).spent for rec in records)
    print(f"second run over the same list (cache): ${again:.2f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    e = sub.add_parser("enrich")
    e.add_argument("csv")
    e.add_argument("--want", default="email,phone,linkedin_url")
    e.add_argument("--budget", type=float, default=0.50)
    args = parser.parse_args()
    if args.cmd == "demo":
        run(str(Path(__file__).parent / "sample_data" / "contacts.csv"), ["email", "phone", "linkedin_url"], 0.50)
    else:
        run(args.csv, args.want.split(","), args.budget)


if __name__ == "__main__":
    main()
