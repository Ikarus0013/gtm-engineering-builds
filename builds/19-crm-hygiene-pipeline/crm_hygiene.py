"""CRM Hygiene Pipeline.

Three jobs every CRM needs and nobody enjoys: find duplicate accounts and
contacts, match leads to the account they belong to, and score how stale each
record is. Everything is a dry run: the output is a merge plan and a report
for a human or a sync job to apply. Nothing here deletes or overwrites data.

    python3 crm_hygiene.py demo
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import defaultdict
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

LEGAL_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co",
                  "company", "gmbh", "ag", "bv", "nv", "sa", "sas", "srl", "plc", "pty", "ab", "oy",
                  "holdings", "group"}
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "proton.me",
             "aol.com", "gmx.de", "freemail.example"}


# --- normalization -----------------------------------------------------------
def norm_company(name: str) -> str:
    tokens = re.sub(r"[^\w\s]", " ", name.lower().replace("&", " and ")).split()
    if tokens[:1] == ["the"]:
        tokens = tokens[1:]
    while len(tokens) > 1 and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def norm_domain(value: str) -> str:
    value = (value or "").strip().lower()
    value = re.sub(r"^[a-z]+://", "", value).split("/")[0].split("@")[-1]
    return re.sub(r"^www\.", "", value)


def norm_email(value: str) -> str:
    value = (value or "").strip().lower()
    if "@" not in value:
        return ""
    local, domain = value.rsplit("@", 1)
    return f"{local.split('+')[0]}@{domain}"  # plus-tags are the same inbox


def norm_person(name: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (name or "").lower()).split())


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


# --- generic clustering: block, compare, union -------------------------------
def cluster(records: list[dict], block_keys, score, threshold: float, id_field="id") -> list[dict]:
    """Group records that match. `block_keys(rec)` yields cheap keys; only records
    sharing a key are compared. `score(a, b)` returns (0..1, reason)."""
    blocks = defaultdict(list)
    for rec in records:
        for key in block_keys(rec):
            if key:
                blocks[key].append(rec)
    parent = {rec[id_field]: rec[id_field] for rec in records}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    evidence, seen = defaultdict(list), set()
    for members in blocks.values():
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                pair = tuple(sorted((a[id_field], b[id_field])))
                if pair in seen:
                    continue
                seen.add(pair)
                s, reason = score(a, b)
                if s >= threshold:
                    ra, rb = find(pair[0]), find(pair[1])
                    parent[max(ra, rb)] = min(ra, rb)
                    evidence[pair] = [round(s, 2), reason]
    groups = defaultdict(list)
    for rec in records:
        groups[find(rec[id_field])].append(rec)
    out = []
    for members in groups.values():
        if len(members) > 1:
            ids = {m[id_field] for m in members}
            out.append({"records": members,
                        "evidence": {f"{a}~{b}": e for (a, b), e in evidence.items() if a in ids}})
    return out


def account_score(a: dict, b: dict) -> tuple[float, str]:
    da, db = norm_domain(a.get("domain", "")), norm_domain(b.get("domain", ""))
    da, db = ("" if da in FREE_MAIL else da), ("" if db in FREE_MAIL else db)  # gmail.com identifies nobody
    if da and da == db:
        return 1.0, "same domain"
    s = similarity(norm_company(a["name"]), norm_company(b["name"]))
    # Different known domains are evidence against a match, so demand more.
    return (s - 0.08 if da and db else s), "similar name"


def contact_score(a: dict, b: dict) -> tuple[float, str]:
    ea, eb = norm_email(a.get("email", "")), norm_email(b.get("email", ""))
    if ea and ea == eb:
        return 1.0, "same email"
    da, db = norm_domain(ea), norm_domain(eb)
    same_company = (da and da == db and da not in FREE_MAIL) or \
                   (a.get("account_id") and a.get("account_id") == b.get("account_id"))
    if not same_company:  # two people called Ines on freemail are two people
        return 0.0, ""
    return similarity(norm_person(a["name"]), norm_person(b["name"])), "same company, similar name"


def find_duplicate_accounts(accounts: list[dict], threshold=0.88) -> list[dict]:
    def keys(r):
        domain = norm_domain(r.get("domain", ""))
        return ("" if domain in FREE_MAIL else domain, "n:" + norm_company(r["name"])[:4])
    return cluster(accounts, keys, account_score, threshold)


def find_duplicate_contacts(contacts: list[dict], threshold=0.9) -> list[dict]:
    def keys(r):
        email = norm_email(r.get("email", ""))
        domain = norm_domain(email)
        yield email
        yield "" if domain in FREE_MAIL else "d:" + domain
        yield "a:" + r["account_id"] if r.get("account_id") else ""
    return cluster(contacts, keys, contact_score, threshold)


# --- survivorship ------------------------------------------------------------
def merge_plan(group: dict, id_field="id") -> dict:
    """Master = oldest record (integrations point at its id). Each field takes
    the value from the most recently updated record that has one; timestamps
    take the latest. Every choice is listed so a human can veto it."""
    records = group["records"]
    # A blank created_at sorts last: an undated record must not become master by accident.
    master = min(records, key=lambda r: (r.get("created_at") or "9999", r[id_field]))
    newest_first = sorted(records, key=lambda r: r.get("updated_at", ""), reverse=True)
    fields = {}
    for name in records[0]:
        if name in (id_field, "created_at"):
            continue
        if name.endswith("_at"):  # timestamps: the latest one is the truth
            source = max(records, key=lambda r: r.get(name) or "")
        else:
            source = next((r for r in newest_first if r.get(name)), None)
        source = source if source and source.get(name) else None
        if source:
            fields[name] = {"value": source[name], "from": source[id_field]}
    return {"master": master[id_field],
            "merge": sorted(r[id_field] for r in records if r is not master),
            "fields": fields, "evidence": group["evidence"]}


# --- lead-to-account matching ------------------------------------------------
def match_lead(lead: dict, accounts: list[dict], threshold=0.85, margin=0.03, master_of=None) -> dict:
    """Pass every account, including ones about to be merged away, plus `master_of` (merged id -> master id).
    A merged account's domain and name still identify the company; the lead is attached to its master."""
    master_of = master_of or {}
    domain = norm_domain(lead.get("email", ""))
    free = domain in FREE_MAIL
    if domain and not free:
        hits = sorted({master_of.get(a["id"], a["id"]) for a in accounts
                       if norm_domain(a.get("domain", "")) == domain})
        if len(hits) == 1:
            return {"lead": lead["id"], "account": hits[0], "method": "domain", "score": 1.0}
        if len(hits) > 1:  # duplicates upstream: do not guess
            return {"lead": lead["id"], "account": None, "method": "review", "score": 1.0, "candidates": hits}
    name = norm_company(lead.get("company", ""))
    best: dict[str, float] = {}
    for a in accounts:  # keep the best-scoring alias per surviving account
        target = master_of.get(a["id"], a["id"])
        best[target] = max(best.get(target, 0.0), similarity(name, norm_company(a["name"])))
    scored = sorted(((s, i) for i, s in best.items()), reverse=True)
    if scored and scored[0][0] >= threshold:
        if len(scored) > 1 and scored[0][0] - scored[1][0] < margin:
            return {"lead": lead["id"], "account": None, "method": "review", "score": round(scored[0][0], 2),
                    "candidates": [scored[0][1], scored[1][1]]}
        return {"lead": lead["id"], "account": scored[0][1], "score": round(scored[0][0], 2),
                "method": "fuzzy_name_freemail" if free else "fuzzy_name"}
    return {"lead": lead["id"], "account": None, "method": "unmatched",
            "score": round(scored[0][0], 2) if scored else 0.0}


# --- staleness ---------------------------------------------------------------
def decay(record: dict, today: date, half_life_days=180) -> dict:
    """Freshness 0..100. Halves every `half_life_days` without activity; hard
    signals (bounce, job change, opt-out) cut it regardless of recency."""
    last = record.get("last_activity_at") or record.get("updated_at") or record.get("created_at")
    days = (today - date.fromisoformat(last[:10])).days if last else 10 * half_life_days
    score, reasons = 100 * 0.5 ** (max(days, 0) / half_life_days), [f"{days}d since activity"]
    for flag, factor in (("bounced", 0.3), ("job_changed", 0.3), ("opted_out", 0.0)):
        if str(record.get(flag, "")).lower() in ("1", "true", "yes"):
            score *= factor
            reasons.append(flag)
    action = "keep" if score >= 50 else "reverify" if score >= 20 else "archive"
    return {"id": record["id"], "freshness": round(score), "action": action, "reasons": reasons}


# --- pipeline ----------------------------------------------------------------
def run_pipeline(accounts, contacts, leads, today: date) -> dict:
    account_plans = [merge_plan(g) for g in find_duplicate_accounts(accounts)]
    contact_plans = [merge_plan(g) for g in find_duplicate_contacts(contacts)]
    # Contacts of a merged-away account must end up on its master.
    master_of = {i: p["master"] for p in account_plans for i in p["merge"]}
    for plan in contact_plans:
        ref = plan["fields"].get("account_id")
        if ref and ref["value"] in master_of:
            ref["value"] = master_of[ref["value"]]
    # ...including contacts that are not duplicates themselves. Without this the plan orphans them.
    contact_merged = {i for p in contact_plans for i in p["merge"]}
    repoints = [{"contact": c["id"], "from": c["account_id"], "to": master_of[c["account_id"]]}
                for c in contacts if c.get("account_id") in master_of and c["id"] not in contact_merged]
    # Leads attach to masters, but merged-away domains and names still count as evidence.
    merged_away = set(master_of)
    matches = [match_lead(lead, accounts, master_of=master_of) for lead in leads]
    staleness = [decay(c, today) for c in contacts]
    by_method, by_action = defaultdict(int), defaultdict(int)
    for m in matches:
        by_method[m["method"]] += 1
    for s in staleness:
        by_action[s["action"]] += 1
    return {"account_merges": account_plans, "contact_merges": contact_plans, "contact_repoints": repoints,
            "lead_matches": matches, "staleness": staleness,
            "summary": {"accounts": len(accounts), "duplicate_accounts": len(merged_away),
                        "contacts": len(contacts),
                        "duplicate_contacts": sum(len(p["merge"]) for p in contact_plans),
                        "lead_matches": dict(by_method), "contact_actions": dict(by_action)}}


def load_csv(path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def print_report(out: dict) -> None:
    for label, plans in (("ACCOUNT", out["account_merges"]), ("CONTACT", out["contact_merges"])):
        for p in plans:
            why = "; ".join(f"{pair} {e[1]} ({e[0]})" for pair, e in p["evidence"].items())
            print(f"{label} merge {', '.join(p['merge'])} -> {p['master']}   [{why}]")
            for name, f in p["fields"].items():
                if f["from"] != p["master"]:
                    print(f"    {name} = {f['value']!r} (from {f['from']})")
    for r in out["contact_repoints"]:
        print(f"CONTACT repoint {r['contact']}: account {r['from']} -> {r['to']}")
    print()
    for m in out["lead_matches"]:
        target = m["account"] or ("? " + "/".join(m.get("candidates", [])) if m["method"] == "review" else "-")
        print(f"LEAD {m['lead']:<4} -> {target:<10} {m['method']:<20} {m['score']}")
    print()
    for s in sorted(out["staleness"], key=lambda s: s["freshness"]):
        if s["action"] != "keep":
            print(f"STALE {s['id']:<4} freshness={s['freshness']:<3} {s['action']:<9} {', '.join(s['reasons'])}")
    print("\nsummary:", json.dumps(out["summary"]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    r = sub.add_parser("run")
    for name in ("accounts_csv", "contacts_csv", "leads_csv"):
        r.add_argument(name)
    r.add_argument("--today", default=date.today().isoformat())
    r.add_argument("--json", action="store_true", help="print the full plan as JSON")
    args = parser.parse_args()
    data = Path(__file__).parent / "sample_data"
    if args.cmd == "demo":
        paths, today, as_json = [data / f"{n}.csv" for n in ("accounts", "contacts", "leads")], "2026-06-01", False
    else:
        paths, today, as_json = [args.accounts_csv, args.contacts_csv, args.leads_csv], args.today, args.json
    out = run_pipeline(*[load_csv(p) for p in paths], today=date.fromisoformat(today))
    print(json.dumps(out, indent=2)) if as_json else print_report(out)


if __name__ == "__main__":
    main()
