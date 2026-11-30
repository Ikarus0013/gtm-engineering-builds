"""ICP Scoring Model.

Score accounts 0-100 with a weighted scorecard defined in JSON, explain every
score, backtest the scorecard against closed-won/closed-lost history, and fit
data-derived weights (weight of evidence) to compare with the hand-set ones.

    python3 icp_scoring.py demo
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import math
import re
from pathlib import Path

DATA = Path(__file__).parent / "sample_data"
SMOOTHING = 0.5  # pseudo-count per bucket so empty buckets do not produce infinite WoE


# --- scoring -----------------------------------------------------------------
def tokens(raw) -> list[str]:
    """'Salesforce | HubSpot' and 'salesforce,hubspot' are the same set."""
    return [t.strip() for t in re.split(r"[|,;]", str(raw or "").lower()) if t.strip()]


def bucket(cfg: dict, raw) -> str:
    """Map a raw value to the bucket label the scorecard is keyed on."""
    raw = str(raw if raw is not None else "").strip().lower()
    if cfg["type"] == "band":
        try:
            n = math.floor(float(raw.replace(",", "").replace(" ", "")))  # "1,200" and 10.5 are real CRM values
        except ValueError:
            return "unknown"
        for band in cfg["bands"]:
            if n >= band["min"] and (band["max"] is None or n <= band["max"]):
                return band["label"]
        return "unknown"
    return raw or "unknown"


def attr_score(cfg: dict, raw) -> tuple[float, str]:
    """Return (score 0..1, human-readable bucket) for one attribute."""
    if cfg["type"] == "set":
        items = tokens(raw)
        hits = [t for t in items if cfg["scores"].get(t, 0) > 0]
        return min(1.0, sum(cfg["scores"][t] for t in hits)), "+".join(hits) or "none"
    label = bucket(cfg, raw)
    return cfg["scores"].get(label, cfg.get("default", 0.0)), label


def tier_for(score: float, tiers: dict) -> str:
    for name, floor in sorted(tiers.items(), key=lambda kv: -kv[1]):
        if score >= floor:
            return name
    return "D"


def score_account(account: dict, config: dict) -> dict:
    total_weight = sum(a["weight"] for a in config["attributes"].values()) or 1
    why, points = [], 0.0
    for name, cfg in config["attributes"].items():
        s, label = attr_score(cfg, account.get(name))
        earned = 100 * cfg["weight"] * s / total_weight
        points += earned
        why.append({"attribute": name, "value": label, "points": round(earned, 1),
                    "max": round(100 * cfg["weight"] / total_weight, 1)})
    score = round(points, 1)
    return {"score": score, "tier": tier_for(score, config["tiers"]), "why": why}


# --- backtesting ---------------------------------------------------------------
def auc(scores: list[float], labels: list[bool]) -> float:
    """P(random won deal outscores random lost deal); ties count half. 0.5 = coin flip."""
    pos = [s for s, y in zip(scores, labels) if y]
    neg = [s for s, y in zip(scores, labels) if not y]
    if not pos or not neg:
        return float("nan")
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def backtest(deals: list[dict], config: dict) -> dict:
    scored = [(score_account(d, config), d["outcome"] == "won") for d in deals]
    base = sum(w for _, w in scored) / len(scored) if scored else 0.0
    tiers = []
    for tier in ("A", "B", "C", "D"):
        outcomes = [w for s, w in scored if s["tier"] == tier]
        rate = sum(outcomes) / len(outcomes) if outcomes else 0.0
        tiers.append({"tier": tier, "deals": len(outcomes), "won": sum(outcomes),
                      "win_rate": round(rate, 3), "lift": round(rate / base, 2) if base else 0.0})
    return {"deals": len(scored), "base_win_rate": round(base, 3), "tiers": tiers,
            "auc": round(auc([s["score"] for s, _ in scored], [w for _, w in scored]), 3)}


# --- weight fitting (weight of evidence) -------------------------------------------
def _woe_table(deals: list[dict], label_of) -> tuple[dict, float]:
    """WoE per bucket and the attribute's information value (IV)."""
    won = [label_of(d) for d in deals if d["outcome"] == "won"]
    lost = [label_of(d) for d in deals if d["outcome"] != "won"]
    labels = sorted(set(won) | set(lost))
    k = len(labels)
    table, iv = {}, 0.0
    for label in labels:
        pw = (won.count(label) + SMOOTHING) / (len(won) + SMOOTHING * k)
        pl = (lost.count(label) + SMOOTHING) / (len(lost) + SMOOTHING * k)
        table[label] = math.log(pw / pl)
        iv += (pw - pl) * table[label]
    return table, iv


def fit(deals: list[dict], config: dict) -> dict:
    """Propose a config whose weights and bucket scores come from win/loss history.

    Score    = the bucket's WoE rescaled to 0..1 inside its attribute.
    Weight   = the attribute's WoE spread (best bucket minus worst), as a share of 100.
    Together the weighted sum is a naive-Bayes log-odds score on a 0-100 scale.
    Information value (IV) is reported per attribute as a diagnostic.
    """
    outcomes = {d["outcome"] == "won" for d in deals}
    if outcomes != {True, False}:
        raise ValueError("fit needs at least one won and one lost deal")
    fitted = copy.deepcopy(config)
    ivs, spreads = {}, {}
    for name, cfg in fitted["attributes"].items():
        if cfg["type"] == "set":
            seen = {t for d in deals for t in tokens(d.get(name))}
            gains, ivs[name] = {}, 0.0
            for item in sorted(seen | set(cfg["scores"])):
                table, iv = _woe_table(deals, lambda d, i=item: i in tokens(d.get(name)))
                gains[item] = max(0.0, table.get(True, 0.0) - table.get(False, 0.0))
                ivs[name] += iv
            spreads[name] = sum(gains.values())
            total = spreads[name] or 1.0
            cfg["scores"] = {i: round(g / total, 2) for i, g in gains.items()}
            continue
        table, ivs[name] = _woe_table(deals, lambda d, c=cfg, n=name: bucket(c, d.get(n)))
        lo, hi = min(table.values()), max(table.values())
        spreads[name] = hi - lo
        span = (hi - lo) or 1.0
        cfg["scores"] = {label: round((w - lo) / span, 2) for label, w in table.items()}
        cfg["default"] = round(min(1.0, max(0.0, (0 - lo) / span)), 2)  # unseen bucket = neutral evidence
    total_spread = sum(spreads.values()) or 1.0
    for name, cfg in fitted["attributes"].items():
        cfg["weight"] = round(100 * spreads[name] / total_spread, 1)
        cfg["iv"] = round(ivs[name], 3)
    # Fitted scores live on a different scale, so the hand-set cut-offs no longer mean the same thing.
    # Keep each tier the same share of deals it had before: the cut-off moves, the tier size does not.
    old = sorted((score_account(d, config)["score"] for d in deals), reverse=True)
    new = sorted((score_account(d, fitted)["score"] for d in deals), reverse=True)
    for tier, floor in config["tiers"].items():
        share = sum(1 for s in old if s >= floor)
        fitted["tiers"][tier] = new[share - 1] if share else round(new[0] + 0.1, 1)
    return fitted


def split(deals: list[dict], train_share: float = 0.7, key: str = "domain") -> tuple[list, list]:
    """Stable train/holdout split: hash the key so a deal never changes side between runs."""
    train, hold = [], []
    for d in deals:
        h = int(hashlib.sha1(str(d[key]).encode()).hexdigest(), 16) % 100
        (train if h < train_share * 100 else hold).append(d)
    return train, hold


# --- CLI ----------------------------------------------------------------------
def load_csv(path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def print_backtest(title: str, bt: dict) -> None:
    print(f"\n{title}: {bt['deals']} deals, base win rate {bt['base_win_rate']:.1%}, AUC {bt['auc']}")
    print("  tier  deals  won  win_rate  lift")
    for t in bt["tiers"]:
        print(f"  {t['tier']:<5} {t['deals']:<6} {t['won']:<4} {t['win_rate']:<9.1%} {t['lift']}x")


def cmd_score(accounts_path, config: dict, top: int = 5) -> None:
    rows = sorted(((score_account(a, config), a) for a in load_csv(accounts_path)),
                  key=lambda r: -r[0]["score"])
    for res, acct in rows[:top]:
        print(f"{acct['domain']:<22} {res['score']:>5}  tier {res['tier']}")
        for w in sorted(res["why"], key=lambda w: -w["points"]):
            print(f"    {w['attribute']:<14} {w['value']:<22} {w['points']:>5} / {w['max']}")


def cmd_backtest(deals_path, config: dict) -> None:
    deals = load_csv(deals_path)
    train, hold = split(deals)
    print_backtest("Hand-set scorecard, all history", backtest(deals, config))
    fitted = fit(train, config)
    print(f"\nWeights: hand-set vs fitted on {len(train)} training deals")
    print("  attribute       hand   fitted  IV")
    for name, cfg in config["attributes"].items():
        f = fitted["attributes"][name]
        print(f"  {name:<14} {cfg['weight']:>5}  {f['weight']:>6}  {f['iv']}")
    hand_auc = backtest(hold, config)["auc"]
    fit_auc = backtest(hold, fitted)["auc"]
    print(f"\nHoldout ({len(hold)} deals the fit never saw): hand-set AUC {hand_auc}, fitted AUC {fit_auc}")
    print("  Adopt fitted weights only if the holdout gain survives a second, later sample.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    for name in ("score", "backtest", "fit"):
        p = sub.add_parser(name)
        p.add_argument("csv")
        p.add_argument("--config", default=str(DATA / "icp_config.json"))
    args = parser.parse_args()
    if args.cmd == "demo":
        config = json.loads((DATA / "icp_config.json").read_text())
        print("Top accounts with the reason for every point")
        cmd_score(DATA / "accounts.csv", config, top=3)
        cmd_backtest(DATA / "historical_deals.csv", config)
        return
    config = json.loads(Path(args.config).read_text())
    if args.cmd == "score":
        cmd_score(args.csv, config, top=10**9)
    elif args.cmd == "backtest":
        cmd_backtest(args.csv, config)
    else:
        print(json.dumps(fit(load_csv(args.csv), config), indent=2))


if __name__ == "__main__":
    main()
