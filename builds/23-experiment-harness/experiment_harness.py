"""Experiment Harness.

Run outbound and GTM experiments you can defend: deterministic assignment with
a global holdout, a sample-size calculator, a two-proportion z-test written
out by hand, a sample-ratio-mismatch check, a guard against peeking, and a
correction for testing several variants at once.

    python3 experiment_harness.py demo
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from datetime import date
from pathlib import Path


# --- assignment --------------------------------------------------------------
def _bucket(key: str) -> float:
    """Stable number in [0, 1) from a string. Same key, same bucket, forever."""
    return int(hashlib.sha256(key.encode()).hexdigest()[:15], 16) / 16 ** 15


def assign(unit_id: str, experiment: str, variants: dict[str, float], holdout: float = 0.10,
           holdout_salt: str = "global-holdout") -> str:
    """Variant for a unit. The holdout is decided first and does not depend on
    the experiment name, so the same units are held out of every experiment."""
    if _bucket(f"{holdout_salt}|{unit_id}") < holdout:
        return "holdout"
    x = _bucket(f"{experiment}|{unit_id}") * sum(variants.values())
    for name, weight in variants.items():
        x -= weight
        if x < 0:
            return name
    return name  # float rounding at the very top of the range


# --- statistics, standard library only ---------------------------------------
def phi(z: float) -> float:
    """Standard normal CDF."""
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def inv_phi(p: float) -> float:
    """Inverse normal CDF by bisection. Slow next to a closed form, but obviously correct."""
    lo, hi = -10.0, 10.0
    for _ in range(80):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if phi(mid) < p else (lo, mid)
    return (lo + hi) / 2


def sample_size(baseline: float, relative_lift: float, alpha: float = 0.05, power: float = 0.80) -> int:
    """Units needed per arm to detect `relative_lift` over `baseline` (two-sided)."""
    p1, p2 = baseline, baseline * (1 + relative_lift)
    if not (0 < p1 < 1 and 0 < p2 < 1) or p1 == p2:
        raise ValueError("baseline and baseline*(1+lift) must be rates strictly between 0 and 1, and the lift non-zero")
    pbar = (p1 + p2) / 2
    za, zb = inv_phi(1 - alpha / 2), inv_phi(power)
    n = (za * math.sqrt(2 * pbar * (1 - pbar)) + zb * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))) ** 2 / (p2 - p1) ** 2
    return math.ceil(n)


def two_proportion_test(x_control: int, n_control: int, x_variant: int, n_variant: int, alpha: float = 0.05) -> dict:
    if not n_control or not n_variant:  # an empty arm tests nothing; say so instead of dividing by zero
        return {"control_rate": 0.0, "variant_rate": 0.0, "diff": 0.0, "relative_lift": None,
                "z": 0.0, "p_value": 1.0, "ci": (0.0, 0.0)}
    p1, p2 = x_control / n_control, x_variant / n_variant
    pooled = (x_control + x_variant) / (n_control + n_variant)
    se_pooled = math.sqrt(pooled * (1 - pooled) * (1 / n_control + 1 / n_variant))
    z = (p2 - p1) / se_pooled if se_pooled else 0.0
    se = math.sqrt(p1 * (1 - p1) / n_control + p2 * (1 - p2) / n_variant)  # unpooled, for the interval
    half = inv_phi(1 - alpha / 2) * se
    return {"control_rate": p1, "variant_rate": p2, "diff": p2 - p1,
            "relative_lift": (p2 - p1) / p1 if p1 else None,
            "z": z, "p_value": 2 * (1 - phi(abs(z))), "ci": (p2 - p1 - half, p2 - p1 + half)}


def chi2_sf(x: float, df: int) -> float:
    """P(chi-square with `df` degrees of freedom > x): regularized upper incomplete gamma."""
    if x <= 0:
        return 1.0
    a, x = df / 2, x / 2
    scale = math.exp(-x + a * math.log(x) - math.lgamma(a))
    if x < a + 1:  # series for the lower tail
        term = total = 1 / a
        n = a
        for _ in range(1000):
            n += 1
            term *= x / n
            total += term
            if term < total * 1e-13:
                break
        return max(0.0, 1 - total * scale)
    tiny = 1e-300  # continued fraction (modified Lentz) for the upper tail
    b = x + 1 - a
    c, d = 1 / tiny, 1 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1 / d
        delta = d * c
        h *= delta
        if abs(delta - 1) < 1e-13:
            break
    return scale * h


def srm_check(counts: dict[str, int], weights: dict[str, float], threshold: float = 0.001) -> dict:
    """Sample ratio mismatch: do arm sizes match the split you asked for?"""
    total, wsum = sum(counts.values()), sum(weights.values())
    if not total:
        return {"chi2": 0.0, "p_value": 1.0, "ok": True}
    chi2 = sum((counts.get(k, 0) - total * w / wsum) ** 2 / (total * w / wsum) for k, w in weights.items())
    p = chi2_sf(chi2, len(weights) - 1)
    return {"chi2": chi2, "p_value": p, "ok": p >= threshold}


def holm(p_values: dict[str, float], alpha: float = 0.05) -> dict[str, dict]:
    """Holm-Bonferroni: controls the chance of any false winner across variants."""
    ordered = sorted(p_values.items(), key=lambda kv: kv[1])
    out, running, still_rejecting = {}, 0.0, True
    for i, (name, p) in enumerate(ordered):
        running = max(running, min(1.0, p * (len(ordered) - i)))  # adjusted p-values never decrease
        still_rejecting = still_rejecting and running < alpha
        out[name] = {"p_adjusted": running, "significant": still_rejecting}
    return out


# --- readout -----------------------------------------------------------------
def readout(exp: dict, outcomes: dict[str, bool], today: date) -> dict:
    """`outcomes` maps every enrolled unit id to whether it converted."""
    variants, control, alpha = exp["variants"], exp["control"], exp.get("alpha", 0.05)
    holdout = exp.get("holdout", 0.10)
    arms = {name: {"n": 0, "x": 0} for name in [*variants, "holdout"]}
    for unit, converted in outcomes.items():
        arm = arms[assign(unit, exp["name"], variants, holdout)]
        arm["n"] += 1
        arm["x"] += bool(converted)
    needed = exp.get("min_per_arm") or sample_size(exp["baseline"], exp["mde_relative"], alpha, exp.get("power", 0.8))
    days = (today - date.fromisoformat(exp["started"])).days
    smallest = min(arms[v]["n"] for v in variants)
    blockers = []
    srm = srm_check({v: arms[v]["n"] for v in variants}, variants)
    if not srm["ok"]:
        blockers.append(f"sample ratio mismatch (p={srm['p_value']:.2g}): assignment or tracking is broken")
    if days < exp["horizon_days"]:
        blockers.append(f"day {days} of {exp['horizon_days']}: the horizon was fixed in advance, do not stop early")
    if smallest < needed:
        blockers.append(f"smallest arm has {smallest} units, plan needs {needed}")

    c = arms[control]
    tests = {v: two_proportion_test(c["x"], c["n"], arms[v]["x"], arms[v]["n"], alpha) for v in variants if v != control}
    adjusted = holm({v: t["p_value"] for v, t in tests.items()}, alpha)
    for v, t in tests.items():
        t.update(adjusted[v])
        if not srm["ok"]:
            t["verdict"] = "invalid"
        elif blockers:
            t["verdict"] = "keep running"
        elif t["significant"]:
            t["verdict"] = "winner" if t["diff"] > 0 else "loser"
        else:
            t["verdict"] = "no detectable difference"

    treated = {"n": sum(arms[v]["n"] for v in variants), "x": sum(arms[v]["x"] for v in variants)}
    program = (two_proportion_test(arms["holdout"]["x"], arms["holdout"]["n"], treated["x"], treated["n"], alpha)
               if arms["holdout"]["n"] and treated["n"] else None)
    return {"experiment": exp["name"], "days_run": days, "needed_per_arm": needed, "arms": arms, "srm": srm,
            "blockers": blockers, "tests": tests, "program_vs_holdout": program}


def render(r: dict, control: str) -> str:
    lines = [f"experiment {r['experiment']}: day {r['days_run']}, plan needs {r['needed_per_arm']} units per arm", ""]
    lines.append(f"  {'arm':<9}{'units':>7}{'conv':>6}{'rate':>8}")
    for name, a in r["arms"].items():
        rate = f"{a['x'] / a['n']:.2%}" if a["n"] else "-"
        lines.append(f"  {name:<9}{a['n']:>7}{a['x']:>6}{rate:>8}" + ("   (control)" if name == control else ""))
    lines.append(f"\n  sample ratio check: chi2={r['srm']['chi2']:.2f}, p={r['srm']['p_value']:.3f} "
                 f"-> {'ok' if r['srm']['ok'] else 'MISMATCH'}")
    for b in r["blockers"]:
        lines.append(f"  blocker: {b}")
    lines.append("")
    for v, t in r["tests"].items():
        rel = "n/a" if t["relative_lift"] is None else f"{t['relative_lift']:+.0%}"  # control converted nothing
        lines.append(f"  {v} vs {control}: {t['diff']:+.2%} points ({rel} relative), "
                     f"95% CI [{t['ci'][0]:+.2%}, {t['ci'][1]:+.2%}], p={t['p_value']:.4f}, "
                     f"Holm-adjusted p={t['p_adjusted']:.4f} -> {t['verdict'].upper()}")
    p = r["program_vs_holdout"]
    if p:
        lines.append(f"\n  all treated vs holdout: {p['variant_rate']:.2%} vs {p['control_rate']:.2%} "
                     f"({p['diff']:+.2%} points, CI [{p['ci'][0]:+.2%}, {p['ci'][1]:+.2%}], p={p['p_value']:.2g})")
    return "\n".join(lines)


# --- CLI ---------------------------------------------------------------------
def load_outcomes(path) -> dict[str, bool]:
    with open(path, newline="") as fh:
        return {r["unit_id"]: r["converted"] in ("1", "true", "True") for r in csv.DictReader(fh)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    s = sub.add_parser("size", help="units needed per arm")
    s.add_argument("--baseline", type=float, required=True, help="control conversion rate, e.g. 0.04")
    s.add_argument("--lift", type=float, required=True, help="relative lift to detect, e.g. 0.25")
    s.add_argument("--power", type=float, default=0.80)
    a = sub.add_parser("assign", help="print the variant for each unit id")
    a.add_argument("experiment_json")
    a.add_argument("unit_ids", nargs="+")
    r = sub.add_parser("readout")
    r.add_argument("experiment_json")
    r.add_argument("outcomes_csv")
    r.add_argument("--today", default=date.today().isoformat())
    args = parser.parse_args()
    data = Path(__file__).parent / "sample_data"
    if args.cmd == "size":
        print(sample_size(args.baseline, args.lift, power=args.power))
        return
    exp = json.loads(Path(data / "experiment.json" if args.cmd == "demo" else args.experiment_json).read_text())
    if args.cmd == "assign":
        for unit in args.unit_ids:
            print(unit, assign(unit, exp["name"], exp["variants"], exp.get("holdout", 0.10)))
    elif args.cmd == "readout":
        print(render(readout(exp, load_outcomes(args.outcomes_csv), date.fromisoformat(args.today)), exp["control"]))
    else:
        outcomes = load_outcomes(data / "outcomes.csv")
        print(f"plan: baseline {exp['baseline']:.0%}, smallest lift worth detecting {exp['mde_relative']:+.0%} "
              f"-> {sample_size(exp['baseline'], exp['mde_relative'])} units per arm\n")
        print("--- peeking on day 6 " + "-" * 40)
        early = dict(list(outcomes.items())[:len(outcomes) * 2 // 5])  # what had come in by then
        print(render(readout(exp, early, date(2026, 4, 12)), exp["control"]))
        print("\n--- planned readout on day 15 " + "-" * 31)
        print(render(readout(exp, outcomes, date(2026, 4, 21)), exp["control"]))


if __name__ == "__main__":
    main()
