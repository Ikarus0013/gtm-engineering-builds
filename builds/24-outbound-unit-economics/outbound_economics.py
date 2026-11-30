"""Outbound Unit Economics.

Model a cold outbound motion end to end: sending infrastructure, funnel rates,
tool, data and people costs. Get cost per lead, reply, meeting, opportunity and
customer, CAC payback, the break-even reply rate, a sensitivity table, and the
domains and mailboxes needed to hit a meeting target.

    python3 outbound_economics.py demo
    python3 outbound_economics.py run sample_data/assumptions.json --target-meetings 40
"""
from __future__ import annotations

import argparse
import copy
import json
import math
from pathlib import Path

DATA = Path(__file__).parent / "sample_data"
FUNNEL = ("reply", "positive_share", "positive_to_meeting", "show", "meeting_to_opp", "opp_to_win")


def model(a: dict) -> dict:
    """One month of the motion at steady state. Counts are expected values, so they can be fractional."""
    infra, costs, rates, deal = a["infrastructure"], a["costs"], a["rates"], a["deal"]
    domains = math.ceil(infra["mailboxes"] / infra["mailboxes_per_domain"])
    emails = infra["mailboxes"] * infra["sends_per_mailbox_per_day"] * infra["send_days_per_month"]
    leads = emails / infra["emails_per_lead"]
    replies = leads * rates["reply"]
    positives = replies * rates["positive_share"]
    booked = positives * rates["positive_to_meeting"]
    held = booked * rates["show"]
    opps = held * rates["meeting_to_opp"]
    wins = opps * rates["opp_to_win"]

    cost_infra = (domains * costs["domain_per_year"] / 12 + infra["mailboxes"] * costs["mailbox_per_month"]
                  + costs["sending_tool_per_month"] + costs["other_tools_per_month"])
    cost_data = leads * costs["data_per_lead"]
    hours = (costs["ops_hours_per_month"] + positives * costs["minutes_per_positive_reply"] / 60
             + held * costs["hours_per_meeting"])
    cost_people = hours * costs["hourly_rate"]
    total = cost_infra + cost_data + cost_people

    per = lambda n: total / n if n else math.inf
    monthly_margin = deal["acv"] * deal["gross_margin"] / 12
    first_year_margin = wins * deal["acv"] * deal["gross_margin"]
    return {
        "domains": domains, "mailboxes": infra["mailboxes"], "emails": emails, "leads": leads,
        "replies": replies, "positive_replies": positives, "meetings_booked": booked,
        "meetings_held": held, "opportunities": opps, "customers": wins,
        "cost_infrastructure": cost_infra, "cost_data": cost_data, "cost_people": cost_people,
        "people_hours": hours, "cost_total": total,
        "cost_per_lead": per(leads), "cost_per_reply": per(replies), "cost_per_positive_reply": per(positives),
        "cost_per_meeting_held": per(held), "cost_per_opportunity": per(opps), "cac": per(wins),
        "cac_payback_months": per(wins) / monthly_margin if monthly_margin else math.inf,
        "first_year_gross_margin": first_year_margin,
        "roi_first_year": first_year_margin / total if total else math.inf,
    }


def with_value(a: dict, path: str, value: float) -> dict:
    """Copy of the assumptions with one dotted-path value replaced, e.g. 'rates.reply'."""
    b = copy.deepcopy(a)
    section, key = path.split(".")
    b[section][key] = value
    return b


def breakeven_reply_rate(a: dict) -> float | None:
    """Reply rate at which first-year gross margin from a month's wins equals that month's cost.

    Bisection, because people cost also moves with reply rate. None if even 100% replies loses money.
    """
    profit = lambda r: (lambda m: m["first_year_gross_margin"] - m["cost_total"])(model(with_value(a, "rates.reply", r)))
    lo, hi = 0.0, 1.0
    if profit(hi) < 0:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if profit(mid) < 0 else (lo, mid)
    return hi


def sensitivity(a: dict, inputs: list[str], swing: float = 0.2) -> list[dict]:
    """Move one input down and up by `swing`, hold the rest, report the change in CAC."""
    base = model(a)["cac"]
    rows = []
    for path in inputs:
        section, key = path.split(".")
        value = a[section][key]
        cap = 1.0 if section == "rates" else float("inf")  # a 90% show rate cannot swing to 108%
        low = model(with_value(a, path, value * (1 - swing)))["cac"]
        high = model(with_value(a, path, min(value * (1 + swing), cap)))["cac"]
        rows.append({"input": path, "base_value": value, "cac_if_lower": low, "cac_if_higher": high,
                     "cac_range": abs(high - low), "cac_change_if_lower": low / base - 1,
                     "cac_change_if_higher": high / base - 1})
    return sorted(rows, key=lambda r: -r["cac_range"])


def reply_rate_table(a: dict, reply_rates: list[float]) -> list[dict]:
    rows = []
    for r in reply_rates:
        m = model(with_value(a, "rates.reply", r))
        rows.append({"reply_rate": r, "meetings_held": m["meetings_held"], "cost_per_meeting_held": m["cost_per_meeting_held"],
                     "cac": m["cac"], "cac_payback_months": m["cac_payback_months"], "roi_first_year": m["roi_first_year"]})
    return rows


def size_for_meetings(a: dict, target_meetings_held: float) -> dict:
    """Mailboxes and domains needed for a monthly held-meeting target at the safe per-mailbox volume."""
    infra, rates = a["infrastructure"], a["rates"]
    per_lead = rates["reply"] * rates["positive_share"] * rates["positive_to_meeting"] * rates["show"]
    if not per_lead:
        raise ValueError("funnel rates multiply to zero: no volume reaches the target")
    leads = target_meetings_held / per_lead
    emails = leads * infra["emails_per_lead"]
    mailboxes = math.ceil(emails / (infra["sends_per_mailbox_per_day"] * infra["send_days_per_month"]))
    sized = with_value(a, "infrastructure.mailboxes", mailboxes)
    m = model(sized)
    out = {"target_meetings_held": target_meetings_held, "leads_per_month": leads, "emails_per_month": emails,
           "mailboxes": mailboxes, "domains": m["domains"], "cost_total": m["cost_total"],
           "cost_per_meeting_held": m["cost_per_meeting_held"], "warmup_weeks": infra.get("warmup_weeks", 0)}
    if infra.get("tam_contacts"):
        out["months_until_tam_is_exhausted"] = infra["tam_contacts"] / leads
    return out


# --- CLI ----------------------------------------------------------------------
def money(x: float) -> str:
    return "n/a" if math.isinf(x) else f"${x:,.0f}" if abs(x) >= 100 else f"${x:,.2f}"


def report(a: dict, target: float | None) -> None:
    m = model(a)
    print(f"Infrastructure: {m['mailboxes']} mailboxes on {m['domains']} domains -> {m['emails']:,.0f} emails, "
          f"{m['leads']:,.0f} leads per month")
    print(f"Cost per month: {money(m['cost_total'])}  (infrastructure {money(m['cost_infrastructure'])}, "
          f"data {money(m['cost_data'])}, people {money(m['cost_people'])} for {m['people_hours']:.0f} hours)\n")
    print(f"{'stage':<20}{'per month':>10}{'cost per':>12}")
    for label, count, cost in (("leads contacted", "leads", "cost_per_lead"), ("replies", "replies", "cost_per_reply"),
                               ("positive replies", "positive_replies", "cost_per_positive_reply"),
                               ("meetings held", "meetings_held", "cost_per_meeting_held"),
                               ("opportunities", "opportunities", "cost_per_opportunity"), ("customers", "customers", "cac")):
        print(f"{label:<20}{m[count]:>10,.1f}{money(m[cost]):>12}")
    be = breakeven_reply_rate(a)
    print(f"\nCAC {money(m['cac'])}, payback {m['cac_payback_months']:.1f} months, "
          f"first-year gross margin per $1 spent: ${m['roi_first_year']:.2f}")
    print(f"Break-even reply rate: {'not reachable' if be is None else f'{be:.2%}'} "
          f"(current {a['rates']['reply']:.2%})")

    print(f"\n{'reply rate':<12}{'meetings':>9}{'cost/meeting':>14}{'CAC':>10}{'payback mo':>12}{'ROI':>7}")
    base = a["rates"]["reply"]
    for row in reply_rate_table(a, [base * f for f in (1 / 3, 2 / 3, 1, 4 / 3, 5 / 3, 2)]):
        print(f"{row['reply_rate']:<12.2%}{row['meetings_held']:>9.1f}{money(row['cost_per_meeting_held']):>14}"
              f"{money(row['cac']):>10}{row['cac_payback_months']:>12.1f}{row['roi_first_year']:>7.2f}")

    inputs = [f"rates.{r}" for r in FUNNEL] + ["infrastructure.sends_per_mailbox_per_day", "infrastructure.emails_per_lead",
                                               "costs.data_per_lead", "costs.hourly_rate", "costs.ops_hours_per_month"]
    print(f"\nCAC when one input moves -20% / +20% (largest effect first)")
    for row in sensitivity(a, inputs):
        print(f"  {row['input']:<42}{row['cac_change_if_lower']:>+8.1%}{row['cac_change_if_higher']:>+8.1%}")

    if target:
        s = size_for_meetings(a, target)
        print(f"\nTo hold {target:g} meetings a month: {s['leads_per_month']:,.0f} leads, {s['emails_per_month']:,.0f} emails, "
              f"{s['mailboxes']} mailboxes on {s['domains']} domains, {money(s['cost_total'])} per month "
              f"({money(s['cost_per_meeting_held'])} per meeting)")
        if s["warmup_weeks"]:
            print(f"  Buy and warm the new mailboxes {s['warmup_weeks']} weeks before you need the volume.")
        if "months_until_tam_is_exhausted" in s:
            print(f"  At that pace the {a['infrastructure']['tam_contacts']:,} contacts in your TAM last "
                  f"{s['months_until_tam_is_exhausted']:.1f} months.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    r = sub.add_parser("run")
    r.add_argument("assumptions")
    r.add_argument("--target-meetings", type=float)
    args = parser.parse_args()
    if args.cmd == "demo":
        report(json.loads((DATA / "assumptions.json").read_text()), target=40)
    else:
        report(json.loads(Path(args.assumptions).read_text()), args.target_meetings)


if __name__ == "__main__":
    main()
