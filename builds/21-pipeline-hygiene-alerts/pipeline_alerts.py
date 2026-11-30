"""Pipeline Hygiene Alerts.

Scan open opportunities for the signs that a deal is slipping: no recent
activity, no next step, a close date in the past or pushed again and again,
too long in one stage compared with deals you actually won, a single contact,
a shrinking amount. Each deal gets a risk score with reasons; each rep and
manager gets a digest with pipeline coverage against remaining quota.

    python3 pipeline_alerts.py demo
"""
from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path


@dataclass
class Config:
    stale_days: dict = field(default_factory=lambda: {"Discovery": 14, "Demo": 10, "Proposal": 7, "Negotiation": 5})
    default_stale_days: int = 14
    early_stages: tuple = ("Discovery",)      # single-threading is normal this early
    push_limit: int = 2                       # close date moved out this many times = finding
    amount_cut: float = 0.20                  # amount dropped by this share = finding
    high: int = 50
    medium: int = 25
    coverage_target: float = 3.0


def percentile(values: list[float], q: float) -> float:
    """Linear-interpolated percentile, q in 0..1."""
    xs = sorted(values)
    pos = (len(xs) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def stage_baselines(rows: list[dict], q: float = 0.75, min_deals: int = 5) -> dict:
    """p75 days per stage from won deals. Stages with too little history are skipped."""
    by_stage = defaultdict(list)
    for r in rows:
        by_stage[r["stage"]].append(float(r["days"]))
    return {s: round(percentile(v, q), 1) for s, v in by_stage.items() if len(v) >= min_deals}


def _days(today: date, iso: str | None) -> int | None:
    return (today - date.fromisoformat(iso[:10])).days if iso else None


def assess(opp: dict, today: date, baselines: dict, cfg: Config | None = None) -> dict:
    cfg = cfg or Config()
    findings = []

    def add(code: str, points: int, detail: str) -> None:
        findings.append({"code": code, "points": points, "detail": detail})

    stage, history = opp["stage"], opp.get("history", [])
    idle = _days(today, opp.get("last_activity_at"))
    limit = cfg.stale_days.get(stage, cfg.default_stale_days)
    if idle is None:
        add("no_activity", 30, "no activity logged at all")
    elif idle > limit:
        add("stale", 25, f"no activity for {idle}d ({stage} limit {limit}d)")

    if not (opp.get("next_step") or "").strip():
        add("no_next_step", 15, "no next step")

    close_date = opp.get("close_date") or None
    amount, contacts = float(opp.get("amount") or 0), int(opp.get("contacts") or 0)
    overdue = _days(today, close_date)
    if overdue is None:
        add("no_close_date", 20, "no close date")
    elif overdue > 0:
        add("close_date_past", 25, f"close date passed {overdue}d ago")

    pushes = sum(1 for h in history if h["field"] == "close_date" and h["new"] > h["old"])
    if pushes >= cfg.push_limit:
        add("close_date_pushed", min(20, 10 + 5 * (pushes - cfg.push_limit)), f"close date pushed {pushes} times")

    in_stage = _days(today, opp.get("stage_entered_at"))
    if in_stage is not None and stage in baselines and in_stage > baselines[stage]:
        add("stuck_in_stage", 20, f"{in_stage}d in {stage}, won deals p75 is {baselines[stage]:g}d")

    if stage not in cfg.early_stages and contacts < 2:
        add("single_threaded", 15, f"{contacts} contact on the deal")

    amounts = [h for h in history if h["field"] == "amount"]
    if amounts:
        first, now = float(amounts[0]["old"] or 0), amount
        if first and (first - now) / first >= cfg.amount_cut:
            add("amount_cut", 10, f"amount down {(first - now) / first:.0%} from {first:,.0f}")

    risk = min(100, sum(f["points"] for f in findings))
    band = "high" if risk >= cfg.high else "medium" if risk >= cfg.medium else "low"
    return {"id": opp["id"], "name": opp["name"], "owner": opp["owner"], "stage": stage,
            "amount": amount, "close_date": close_date,
            "risk": risk, "band": band, "findings": findings}


def digests(assessed: list[dict], team: dict, cfg: Config | None = None) -> dict:
    """Roll deals up per rep and per manager, with coverage for the quarter."""
    cfg = cfg or Config()
    quarter_end, reps, managers = team["quarter_end"], {}, defaultdict(lambda: defaultdict(float))
    for rep, info in team["reps"].items():
        deals = sorted((a for a in assessed if a["owner"] == rep), key=lambda a: (-a["risk"], -a["amount"]))
        in_quarter = [d for d in deals if d["close_date"] and d["close_date"] <= quarter_end]
        gap = max(info["quota"] - info.get("closed_won", 0), 0)
        pipeline = sum(d["amount"] for d in in_quarter)
        healthy = sum(d["amount"] for d in in_quarter if d["band"] != "high")
        at_risk = sum(d["amount"] for d in deals if d["band"] == "high")
        coverage = round(pipeline / gap, 2) if gap else None
        healthy_cov = round(healthy / gap, 2) if gap else None
        reps[rep] = {"manager": info.get("manager"), "open_deals": len(deals), "pipeline_in_quarter": pipeline,
                     "at_risk_amount": at_risk, "quota_gap": gap, "coverage": coverage,
                     "healthy_coverage": healthy_cov,
                     "coverage_ok": healthy_cov is None or healthy_cov >= cfg.coverage_target,
                     "deals": deals}
        m = managers[info.get("manager") or "unassigned"]
        for key, value in (("pipeline_in_quarter", pipeline), ("healthy_pipeline", healthy),
                           ("at_risk_amount", at_risk), ("quota_gap", gap)):
            m[key] += value
    for m in managers.values():
        m["healthy_coverage"] = round(m["healthy_pipeline"] / m["quota_gap"], 2) if m["quota_gap"] else None
    # Deals whose owner is not in the team file (left the company, typo) must not vanish from the report.
    unowned = sorted((a for a in assessed if a["owner"] not in team["reps"]), key=lambda a: (-a["risk"], -a["amount"]))
    return {"reps": reps, "managers": {k: dict(v) for k, v in managers.items()}, "unowned": unowned}


# --- rendering ---------------------------------------------------------------
def _x(value) -> str:
    return "n/a" if value is None else f"{value:.1f}x"


def render_rep(rep: str, d: dict, cfg: Config) -> str:
    lines = [f"*{rep}*: {d['open_deals']} open deals, ${d['pipeline_in_quarter']:,.0f} closing this quarter, "
             f"${d['at_risk_amount']:,.0f} at high risk",
             f"  coverage {_x(d['coverage'])} of remaining quota ${d['quota_gap']:,.0f}; "
             f"{_x(d['healthy_coverage'])} without high-risk deals"
             + ("" if d["coverage_ok"] else f"  << below {cfg.coverage_target:g}x")]
    for deal in d["deals"]:
        if deal["band"] == "low":
            continue
        lines.append(f"  [{deal['band'].upper():<6} {deal['risk']:>3}] {deal['name']} "
                     f"(${deal['amount']:,.0f}, {deal['stage']}, closes {deal['close_date']})")
        lines += [f"        - {f['detail']}" for f in deal["findings"]]
    clean = sum(1 for deal in d["deals"] if deal["band"] == "low")
    lines.append(f"  {clean} deal(s) look healthy")
    return "\n".join(lines)


def render_manager(manager: str, out: dict) -> str:
    m = out["managers"][manager]
    lines = [f"*Team {manager}*: ${m['pipeline_in_quarter']:,.0f} closing this quarter, "
             f"${m['at_risk_amount']:,.0f} at high risk, healthy coverage {_x(m['healthy_coverage'])}",
             f"  {'rep':<6}{'deals':>6}{'pipeline':>12}{'at risk':>11}{'coverage':>10}{'healthy':>9}"]
    for rep, d in out["reps"].items():
        if d["manager"] == manager:
            lines.append(f"  {rep:<6}{d['open_deals']:>6}{d['pipeline_in_quarter']:>12,.0f}{d['at_risk_amount']:>11,.0f}"
                         f"{_x(d['coverage']):>10}{_x(d['healthy_coverage']):>9}")
    return "\n".join(lines)


def run(opps_path, durations_path, team_path, today: date, as_json: bool = False) -> None:
    cfg = Config()
    with open(durations_path, newline="") as fh:
        baselines = stage_baselines(list(csv.DictReader(fh)))
    opps = json.loads(Path(opps_path).read_text())
    team = json.loads(Path(team_path).read_text())
    out = digests([assess(o, today, baselines, cfg) for o in opps], team, cfg)
    if as_json:
        print(json.dumps(out, indent=2))
        return
    print(f"stage p75 from won deals: {baselines}\n")
    for manager in out["managers"]:
        print(render_manager(manager, out), "\n")
    for rep, d in out["reps"].items():
        print(render_rep(rep, d, cfg), "\n")
    if out["unowned"]:
        print(f"WARNING: {len(out['unowned'])} deal(s) owned by someone not in the team file, in no digest above:")
        for d in out["unowned"]:
            print(f"  {d['name']} (owner {d['owner']!r}, ${d['amount']:,.0f}, risk {d['risk']})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    s = sub.add_parser("scan")
    s.add_argument("opportunities_json")
    s.add_argument("won_stage_durations_csv")
    s.add_argument("team_json")
    s.add_argument("--today", default=date.today().isoformat())
    s.add_argument("--json", action="store_true")
    args = parser.parse_args()
    data = Path(__file__).parent / "sample_data"
    if args.cmd == "demo":
        run(data / "opportunities.json", data / "won_stage_durations.csv", data / "team.json", date(2026, 5, 18))
    else:
        run(args.opportunities_json, args.won_stage_durations_csv, args.team_json,
            date.fromisoformat(args.today), args.json)


if __name__ == "__main__":
    main()
