"""TAM Builder.

Turn a raw company universe into a ranked target account list: dedupe, apply
ICP filters, remove exclusions with a reason for each, rank what is left by
similarity to your best customers, and do the coverage math (contacts, rep
capacity, months of sending runway).

    python3 tam_builder.py demo
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
from collections import Counter
from pathlib import Path

DATA = Path(__file__).parent / "sample_data"


def norm_domain(value: str) -> str:
    """'https://www.Acme.example/about' -> 'acme.example'."""
    d = re.sub(r"^[a-z]+://", "", str(value or "").strip().lower())
    d = re.split(r"[/?#:]", d)[0]
    return re.sub(r"^www\.", "", d)


def load_csv(path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def employees(company: dict) -> int:
    try:
        return int(float(company.get("employees") or 0))
    except ValueError:
        return 0


def tech_set(company: dict) -> set[str]:
    return {t for t in str(company.get("tech") or "").lower().split("|") if t}


# --- steps ---------------------------------------------------------------------
def to_int(value) -> int:
    try:
        return int(float(str(value or 0).replace(",", "")))
    except ValueError:
        return 0


def dedupe(rows: list[dict]) -> tuple[list[dict], int, int]:
    """Returns (unique rows, duplicates removed, rows dropped for having no domain)."""
    seen, out, blank = set(), [], 0
    for row in rows:
        row = {**row, "domain": norm_domain(row.get("domain"))}
        if not row["domain"]:
            blank += 1
        elif row["domain"] not in seen:
            seen.add(row["domain"])
            out.append(row)
    return out, len(rows) - len(out) - blank, blank


def icp_fail_reason(company: dict, icp: dict) -> str | None:
    """First failed filter, or None if the company passes. Order = cheapest check first."""
    if icp.get("industries") and str(company.get("industry", "")).lower() not in icp["industries"]:
        return "industry"
    n = employees(company)
    if n < icp.get("employees_min", 0) or n > icp.get("employees_max", math.inf):
        return "employees"
    if icp.get("regions") and str(company.get("region", "")).lower() not in icp["regions"]:
        return "region"
    return None


def similarity(a: dict, b: dict, weights: dict) -> float:
    """0..1 similarity between two companies on industry, size, tech and region."""
    ea, eb = max(employees(a), 1), max(employees(b), 1)
    ta, tb = tech_set(a), tech_set(b)
    parts = {
        "industry": float(str(a.get("industry", "")).lower() == str(b.get("industry", "")).lower()),
        # one order of magnitude apart in headcount = no size similarity
        "size": max(0.0, 1 - abs(math.log10(ea) - math.log10(eb))),
        "tech": len(ta & tb) / len(ta | tb) if ta | tb else 0.0,
        "region": float(str(a.get("region", "")).lower() == str(b.get("region", "")).lower()),
    }
    total = sum(weights.values()) or 1
    return sum(weights.get(k, 0) * v for k, v in parts.items()) / total


def lookalike(company: dict, best: list[dict], cfg: dict) -> tuple[float, str]:
    """Mean similarity to the top-k nearest best customers (0-100) and the nearest one."""
    sims = sorted(((similarity(company, b, cfg["weights"]), b["domain"]) for b in best), reverse=True)
    if not sims:
        return 0.0, ""
    top = sims[: max(1, int(cfg.get("top_k", 3)))]
    return round(100 * sum(s for s, _ in top) / len(top), 1), top[0][1]


def coverage(accounts: list[dict], cfg: dict) -> dict:
    personas = cfg["personas_per_account"]
    needed = len(accounts) * personas
    found = sum(min(to_int(a.get("contacts_found")), personas) for a in accounts)
    monthly_capacity = cfg["reps"] * cfg["accounts_per_rep_per_month"]
    monthly_sends = cfg["daily_sends"] * cfg["send_days_per_month"]
    months = lambda x, per_month: round(x / per_month, 1) if per_month else math.inf
    return {
        "accounts": len(accounts),
        "contacts_needed": needed,
        "contacts_found": found,
        "contact_coverage": round(found / needed, 3) if needed else 0.0,
        "accounts_with_no_contact": sum(1 for a in accounts if not to_int(a.get("contacts_found"))),
        "rep_capacity_per_month": monthly_capacity,
        "months_to_work_every_account": months(len(accounts), monthly_capacity),
        "emails_to_sequence_found_contacts": found * cfg["steps_per_contact"],
        "months_of_sending_runway": months(found * cfg["steps_per_contact"], monthly_sends),
        "months_of_runway_at_full_coverage": months(needed * cfg["steps_per_contact"], monthly_sends),
    }


def build(universe: list[dict], customers: list[dict], exclusions: list[dict], config: dict) -> dict:
    companies, duplicates, no_domain = dedupe(universe)
    by_domain = {c["domain"]: c for c in companies}

    excluded_by = {norm_domain(e["domain"]): e["reason"] for e in exclusions}
    customer_arr = {norm_domain(c["domain"]): float(c.get("arr") or 0) for c in customers}
    excluded_by.update({d: "customer" for d in customer_arr})  # customer wins over any other reason

    ranked = sorted(customer_arr, key=lambda d: -customer_arr[d])
    # A customer missing from the universe can still seed the model if its own row carries the attributes.
    rows = {norm_domain(c["domain"]): {**c, "domain": norm_domain(c["domain"])} for c in customers}
    seeds = [by_domain.get(d) or (rows[d] if rows[d].get("industry") else None) for d in ranked]
    best = [b for b in seeds if b][: config["lookalike"]["best_customers"]]
    warnings = []
    if not best:
        warnings.append("no lookalike seed: none of the customers are in the universe (or carry attributes), "
                        "so every lookalike score is 0 and every account lands in tier 3")

    icp_fails, exclusion_hits, tam = Counter(), Counter(), []
    for company in companies:
        reason = icp_fail_reason(company, config["icp"])
        if reason:
            icp_fails[reason] += 1
            continue
        if company["domain"] in excluded_by:
            exclusion_hits[excluded_by[company["domain"]]] += 1
            continue
        score, nearest = lookalike(company, best, config["lookalike"])
        tier = 1 if score >= config["lookalike"]["tier_1"] else 2 if score >= config["lookalike"]["tier_2"] else 3
        tam.append({**company, "lookalike_score": score, "looks_like": nearest, "tier": tier})
    tam.sort(key=lambda a: (-a["lookalike_score"], a["domain"]))
    return {
        "funnel": {"universe_rows": len(universe), "duplicates_removed": duplicates, "no_domain": no_domain,
                   "failed_icp": dict(icp_fails), "excluded": dict(exclusion_hits), "tam": len(tam)},
        "best_customers": [b["domain"] for b in best],
        "warnings": warnings,
        "accounts": tam,
        "coverage": coverage(tam, config["coverage"]),
        "coverage_tier_1": coverage([a for a in tam if a["tier"] == 1], config["coverage"]),
    }


# --- CLI ----------------------------------------------------------------------
def report(result: dict, top: int = 10) -> None:
    f = result["funnel"]
    print(f"universe {f['universe_rows']} rows  -{f['duplicates_removed']} duplicates  "
          f"-{sum(f['failed_icp'].values())} outside ICP {f['failed_icp']}  "
          f"-{sum(f['excluded'].values())} excluded {f['excluded']}  = TAM {f['tam']} accounts")
    if f["no_domain"]:
        print(f"  ({f['no_domain']} more rows dropped for having no domain)")
    for w in result["warnings"]:
        print(f"WARNING: {w}")
    print(f"lookalike seed (best customers by ARR): {', '.join(result['best_customers']) or '-'}\n")
    print(f"{'domain':<22}{'score':>6}  tier  {'looks like':<20} industry    emp   tech")
    for a in result["accounts"][:top]:
        print(f"{a['domain']:<22}{a['lookalike_score']:>6}  {a['tier']:<4}  {a['looks_like']:<20} "
              f"{a['industry']:<10} {a['employees']:>5}  {a['tech']}")
    for label, key in (("Whole TAM", "coverage"), ("Tier 1 only", "coverage_tier_1")):
        c = result[key]
        print(f"\n{label}: {c['accounts']} accounts, {c['contacts_found']}/{c['contacts_needed']} contacts "
              f"({c['contact_coverage']:.0%} coverage), {c['accounts_with_no_contact']} accounts with none")
        print(f"  rep capacity {c['rep_capacity_per_month']} accounts/month -> "
              f"{c['months_to_work_every_account']} months to work every account once")
        print(f"  sending runway {c['months_of_sending_runway']} months on found contacts, "
              f"{c['months_of_runway_at_full_coverage']} at full coverage")


def write_csv(accounts: list[dict], path: str) -> None:
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(accounts[0]))
        writer.writeheader()
        writer.writerows(accounts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    b = sub.add_parser("build")
    b.add_argument("universe")
    b.add_argument("--customers", required=True)
    b.add_argument("--exclusions", required=True)
    b.add_argument("--config", default=str(DATA / "tam_config.json"))
    b.add_argument("--out", help="write the ranked TAM to this CSV")
    args = parser.parse_args()
    if args.cmd == "demo":
        args = argparse.Namespace(universe=DATA / "universe.csv", customers=DATA / "customers.csv",
                                  exclusions=DATA / "exclusions.csv", config=DATA / "tam_config.json", out=None)
    result = build(load_csv(args.universe), load_csv(args.customers), load_csv(args.exclusions),
                   json.loads(Path(args.config).read_text()))
    report(result)
    if args.out and result["accounts"]:
        write_csv(result["accounts"], args.out)
        print(f"\nwrote {len(result['accounts'])} accounts to {args.out}")


if __name__ == "__main__":
    main()
