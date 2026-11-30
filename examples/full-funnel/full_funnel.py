"""Full funnel: thirteen builds chained on one dataset.

Universe -> TAM -> ICP tiers -> signals -> personas -> enrichment -> suppression
-> copy lint -> sequence + send schedule -> replies -> lead routing -> attribution
and unit economics. Every stage calls the real library code in ../../builds;
this file is only the glue between them.

    python3 full_funnel.py demo
"""
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
BUILDS = HERE.parent.parent / "builds"
ENTRYPOINTS = {
    "tam": "08-tam-builder/tam_builder.py",
    "icp": "07-icp-scoring-model/icp_scoring.py",
    "signals": "01-signal-detection-engine/signal_engine.py",
    "titles": "10-title-normalizer/title_normalizer.py",
    "enrich": "06-waterfall-enrichment-router/waterfall_router.py",
    "suppress": "17-suppression-service/suppression.py",
    "lint": "16-copy-qa-linter/copy_linter.py",
    "orch": "14-multi-channel-orchestrator/orchestrator.py",
    "sched": "18-send-scheduler/send_scheduler.py",
    "replies": "15-reply-classifier/reply_classifier.py",
    "router": "20-inbound-lead-router/lead_router.py",
    "ledger": "22-attribution-ledger/attribution_ledger.py",
    "econ": "24-outbound-unit-economics/outbound_economics.py",
}


def load_builds() -> dict:
    """Import each build's entrypoint by file path. Builds never import each other; only this example does."""
    mods = {}
    for key, rel in ENTRYPOINTS.items():
        name = f"gtm_build_{key}"
        if name not in sys.modules:
            spec = importlib.util.spec_from_file_location(name, BUILDS / rel)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module  # dataclasses look their module up here while it loads
            spec.loader.exec_module(module)
        mods[key] = sys.modules[name]
    return mods


def read_csv(path: Path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def read_json(path: Path):
    return json.loads(path.read_text())


def utc_offset_hours(tz: str, now: datetime) -> int:
    """Glue: build 18 wants an IANA zone, build 14 wants whole hours from UTC."""
    return int(now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).utcoffset().total_seconds() // 3600)


def run(data: Path, now: datetime, say=print) -> dict:
    """Run the whole funnel as of `now` (naive UTC). Returns every stage's result."""
    b, cfg = load_builds(), read_json(data / "funnel_config.json")
    stages: list[tuple[str, int, int, str]] = []

    def stage(name: str, unit: str, n_in: int, n_out: int, why: str = "") -> None:
        stages.append((name, unit, n_in, n_out, why))
        say(f"{name:<22} {n_in:>3} -> {n_out:<3} {unit:<22} {why}")

    # 08 TAM builder: universe -> target accounts -------------------------------------------
    universe = read_csv(data / "universe.csv")
    tam = b["tam"].build(universe, read_csv(data / "customers.csv"), read_csv(data / "exclusions.csv"),
                         read_json(data / "tam_config.json"))
    f = tam["funnel"]
    stage("08 TAM builder", "companies -> accounts", len(universe), f["tam"],
          f"-{f['duplicates_removed']} duplicate, -{f['no_domain']} no domain, "
          f"-{sum(f['failed_icp'].values())} outside ICP, -{sum(f['excluded'].values())} excluded {f['excluded']}")
    accounts = {a["domain"]: a for a in tam["accounts"]}

    # 07 ICP scoring: fit tiers ---------------------------------------------------------------
    icp_cfg = read_json(data / "icp_config.json")
    for a in accounts.values():
        a["icp"] = b["icp"].score_account(a, icp_cfg)
    tiers = {t: sum(a["icp"]["tier"] == t for a in accounts.values()) for t in "ABCD"}

    # 01 signal engine: timing ----------------------------------------------------------------
    engine = b["signals"].SignalEngine(threshold=cfg["signal_alert_threshold"], now=lambda: now.replace(
        tzinfo=timezone.utc).timestamp())
    ingest = [engine.ingest(e) for e in read_json(data / "events.json")]
    alerts = {s["domain"]: s for s in engine.check_alerts()}
    for a in accounts.values():
        a["signal_score"] = engine.score(a["domain"])["score"]
    # An account is worked when it fits (tier) or when it is moving right now (alert).
    worked = {d: a for d, a in accounts.items() if a["icp"]["tier"] in cfg["work_tiers"] or d in alerts}
    by_signal = sum(1 for d, a in worked.items() if a["icp"]["tier"] not in cfg["work_tiers"])
    stage("07 ICP scoring", "accounts -> worked", len(accounts), len(worked) - by_signal,
          f"tiers {tiers}; working {'/'.join(cfg['work_tiers'])}")
    stage("01 signal engine", "events -> stored", len(ingest), sum(r == "stored" for r in ingest),
          f"-{sum(r == 'duplicate' for r in ingest)} duplicate, -{sum(r.startswith('rejected') for r in ingest)} "
          f"rejected; {len(alerts)} alerts, +{by_signal} lower-tier account pulled in by signals")

    # 10 title normalizer: pick the people ------------------------------------------------------
    people = [c for c in read_csv(data / "contacts.csv") if c["domain"] in worked]
    for c in people:
        c["role"] = b["titles"].classify(c["title"])
    targets = [c for c in people if c["role"]["persona"] in cfg["target_personas"]
               and c["role"]["confidence"] >= cfg["min_title_confidence"]]
    off = sorted({c["role"]["persona"] for c in people} - set(cfg["target_personas"]))
    stage("10 title normalizer", "people -> targets", len(people), len(targets), f"kept {cfg['target_personas']}; dropped {off}")

    # 06 enrichment router: find an email within budget -----------------------------------------
    waterfall = b["enrich"].Router(b["enrich"].demo_providers(), min_confidence=cfg["min_email_confidence"],
                                   max_cost_per_record=cfg["enrichment_budget_per_contact"],
                                   now=lambda: now.replace(tzinfo=timezone.utc).timestamp())
    reachable, enrich_spend = [], 0.0
    for c in targets:
        res = waterfall.enrich({"full_name": c["full_name"], "domain": c["domain"]}, ["email"])
        enrich_spend += res.spent
        found = res.fields.get("email", {})
        if found.get("confidence", 0) >= cfg["min_email_confidence"]:
            reachable.append({**c, "email": found["value"], "email_confidence": found["confidence"]})
    stage("06 enrichment router", "targets -> reachable", len(targets), len(reachable),
          f"email at >= {cfg['min_email_confidence']} confidence; spent ${enrich_spend:.2f}")

    # 17 suppression: who must not be contacted ---------------------------------------------------
    sup = b["suppress"].SuppressionList(now=lambda: now.replace(tzinfo=timezone.utc).timestamp())
    sup.load_csv(str(data / "suppressions.csv"), actor="import-job")
    sendable, blocked = sup.check_list(reachable, "email", actor="full-funnel")
    reasons = sorted({blk["reason"] for _, blocks in blocked for blk in blocks})
    stage("17 suppression", "reachable -> sendable", len(reachable), len(sendable), f"blocked for {reasons}")

    # 16 copy linter: is the sequence safe to send ------------------------------------------------
    sequence = read_json(data / "sequence.json")
    merge_rows = [{"first_name": c["full_name"].split()[0], "company": accounts[c["domain"]]["company"],
                   "title": c["title"]} for c in sendable]
    issues = b["lint"].lint(sequence, merge_rows)
    errors = [i for i in issues if i.severity == "error"]
    stage("16 copy linter", "steps -> clean steps", len(sequence["steps"]), len(sequence["steps"]) if not errors else 0,
          f"{len(errors)} errors, {sum(i.severity == 'warn' for i in issues)} warnings")
    if errors:
        for i in errors:
            say(f"  step {i.step} {i.field}: {i.code} {i.message}")
        for store in (engine, waterfall, sup):
            store.db.close()
        raise SystemExit("copy lint failed: nothing is sent until the sequence is clean")

    # 14 orchestrator: enroll, emit what is due today ---------------------------------------------
    orch = b["orch"].Orchestrator(
        window=(0, 24),  # the orchestrator picks the day, the scheduler below picks the minute
        confirm_sends=True,  # an email only counts once the scheduled send has actually happened
        is_suppressed=lambda contact: bool(sup.check({"email": contact.get("email")}, "email")),
        on_opt_out=lambda contact: contact.get("email") and sup.add(
            "email", contact["email"], "unsubscribed", actor="orchestrator", source="reply"))
    by_id = {}
    for c in sendable:
        account = accounts[c["domain"]]
        by_id[c["id"]] = c
        orch.enroll({"id": c["id"], "name": c["full_name"], "account": c["domain"],
                     "rep": cfg["outbound_reps"][account["region"]], "email": c["email"], "phone": c["phone"],
                     "linkedin_url": c["linkedin_url"], "utc_offset": utc_offset_hours(c["tz"], now)}, now)
    due = [t for t in orch.tick(now) if t["channel"] == "email"]

    # 18 send scheduler: exact minute and mailbox ---------------------------------------------------
    S = b["sched"]
    mailboxes = S.load_mailboxes(str(data / "mailboxes.json"))
    timeline = []  # (when, tie-break, kind, payload): sends and replies, handled in the order they happen

    def plan_sends(tasks: list[dict], at: datetime):
        """Glue: an orchestrator task becomes a scheduler Send; a follow-up keeps its thread's mailbox."""
        sends = [S.Send(t["contact_id"], by_id[t["contact_id"]]["email"], by_id[t["contact_id"]]["tz"],
                        priority=int(accounts[by_id[t["contact_id"]]["domain"]]["signal_score"]),
                        mailbox=t["mailbox"]) for t in tasks]
        step = {t["contact_id"]: t["step"] for t in tasks}
        planned = S.schedule(sends, mailboxes, at.replace(tzinfo=timezone.utc))
        timeline.extend((s["at"].replace(tzinfo=None), 0, "send", (s, step[s["id"]])) for s in planned.slots)
        return planned

    plan = plan_sends(due, now)
    today_slots = [s for s in plan.slots  # "today" on the recipient's calendar, not ours
                   if s["local"].date() == now.replace(tzinfo=timezone.utc).astimezone(s["local"].tzinfo).date()]
    carry = dict(S.capacity_report(plan, mailboxes)["carry_reasons"])
    stage("14 orchestrator", "sendable -> due today", len(sendable), len(due), "enrolled; step 1 (email) due today")
    stage("18 send scheduler", "due -> sent today", len(due), len(today_slots),
          f"on the recipient's calendar; {len(plan.slots) - len(today_slots)} pushed to a later day, {len(plan.carry)} carried over {carry or ''}")

    # 22 attribution ledger: record every touch as it happens --------------------------------------
    ledger = b["ledger"].Ledger()
    for i, t in enumerate(read_csv(data / "prior_touches.csv")):
        ledger.append(t["ts"], t["channel"], t["kind"], t["anon_id"], t["email"], t["campaign"], event_id=f"prior-{i}")

    # The days that follow: sends leave, replies come in, the orchestrator ticks every morning ------
    inbox = [json.loads(line) for line in (data / "replies.jsonl").read_text().splitlines() if line.strip()]
    timeline.extend((datetime.fromisoformat(m["received_at"]), 1, "reply", (n, m)) for n, m in enumerate(inbox))
    sent_to, sent, cancelled, labels, positives, slack = {}, [], [], {}, [], []
    followups, human_tasks, snoozed = [], [], []

    def on_send(when: datetime, slot: dict, step: int) -> None:
        if not orch.should_send(slot["id"], step):  # a stop reached the orchestrator before the minute came
            cancelled.append({**slot, "step": step})
            return
        orch.confirm_sent(slot["id"], step, when, mailbox=slot["mailbox"])
        sent_to[slot["to"].lower()] = slot["id"]
        sent.append({**slot, "step": step})
        ledger.append(when.isoformat(), "outbound_email", "email_sent", email=slot["to"],
                      campaign=cfg["campaign"], event_id=f"send-{slot['id']}-{step}")

    def on_reply(at: datetime, n: int, msg: dict) -> None:
        contact_id = sent_to.get(msg["from"].lower())
        if not contact_id:  # a reply from someone we never emailed is not ours to act on
            labels[msg["from"]] = "ignored_unknown_sender"
            return
        result = b["replies"].classify(msg, at.date())
        action = b["replies"].route(msg, result, post=slack.append)
        labels[msg["from"]] = result["label"]
        ledger.append(at.isoformat(), "outbound_email", "reply", email=msg["from"], campaign=cfg["campaign"],
                      event_id=f"reply-{n}")
        if action["event"]:  # opt-outs reach build 17 through on_opt_out; an out-of-office carries its date
            until = date.fromisoformat(action["resume_on"]) if action.get("resume_on") else None
            orch.record_event(contact_id, action["event"], at, until=until)
            if action["event"] == "ooo":
                snoozed.append((by_id[contact_id]["full_name"], action.get("resume_on")))
        if result["label"] == "not_now":
            days = (date.fromisoformat(action["snooze_until"]) - at.date()).days
            sup.add("email", msg["from"], "not_now", actor="reply-classifier", source="reply", expires_days=days)
        elif result["label"] == "positive":
            positives.append((contact_id, at))

    def play(until: datetime | None) -> None:
        timeline.sort(key=lambda e: e[:2])
        while timeline and (until is None or timeline[0][0] < until):
            when, _, kind, payload = timeline.pop(0)
            on_send(when, *payload) if kind == "send" else on_reply(when, *payload)

    for day in range(1, cfg.get("simulate_days", 10) + 1):
        morning = now + timedelta(days=day)
        play(morning)
        tasks = orch.tick(morning)
        human_tasks += [t for t in tasks if t["kind"] == "task"]
        emails = [t for t in tasks if t["channel"] == "email"]
        if emails:
            later = plan_sends(emails, morning)
            followups += [{**s, "thread_mailbox": t["mailbox"]} for s in later.slots
                          for t in emails if t["contact_id"] == s["id"]]
    play(None)
    counts = {lab: list(labels.values()).count(lab) for lab in sorted(set(labels.values()))}
    stage("15 reply classifier", "replies -> positive", len(inbox), len(positives), f"labels {counts}; {len(slack)} Slack posts")
    in_thread = sum(1 for f in followups if f["mailbox"] == f["thread_mailbox"])
    by_channel = {ch: sum(t["channel"] == ch for t in human_tasks) for ch in sorted({t["channel"] for t in human_tasks})}
    stage("follow-ups (14+18)", "emails -> in thread", len(followups), in_thread,
          f"over {cfg.get('simulate_days', 10)} days, each from the mailbox that sent step 1; human tasks {by_channel}; "
          f"{len(cancelled)} sends cancelled by a stop; snoozed {[f'{n} until {d}' for n, d in snoozed]}")

    # 20 lead router: positive replies go to an AE --------------------------------------------------
    router, routed = b["router"].Router(read_json(data / "routing.json")), []
    for contact_id, at in positives:
        c = by_id[contact_id]
        account = accounts[c["domain"]]
        res = router.route({"id": contact_id, "email": c["email"], "company": account["company"],
                            "region": account["region"], "employees": account["employees"]}, at)
        in_sla = router.touch(contact_id, at + timedelta(minutes=6))
        routed.append({"contact": c["full_name"], "account": c["domain"], "rep": res["rep"], "why": res["why"],
                       "in_sla": in_sla})
        ledger.append((at + timedelta(minutes=6)).isoformat(), "outbound_email", "meeting_booked",
                      email=c["email"], campaign=cfg["campaign"], event_id=f"meeting-{contact_id}")
    stage("20 lead router", "positives -> routed", len(positives), len(routed), ", ".join(f"{r['account']} -> {r['rep']}" for r in routed))

    # 22 attribution + 24 unit economics ---------------------------------------------------------------
    met = {r["account"] for r in routed}
    opps = [{"id": f"O-{o['domain']}", "account_id": o["domain"], "created_at": o["created_at"], "amount": o["amount"]}
            for o in read_csv(data / "outcomes.csv") if o["domain"] in met]
    costs = {r["channel"]: float(r["cost"]) for r in read_csv(data / "costs.csv")}
    costs["outbound_email"] = cfg["outbound_fixed_cost"] + enrich_spend
    attribution = b["ledger"].report(ledger.touches(), {c["email"].lower(): c["domain"] for c in sendable},
                                     {d: d for d in accounts}, opps, costs, cfg["lookback_days"])
    out_row = attribution["channels"]["outbound_email"]
    stage("22 attribution ledger", "touches -> opps", len(ledger.touches()), len(opps),
          f"outbound linear credit ${out_row['linear_pipeline']:,.0f}, "
          f"meeting-sourced ${out_row['meeting_sourced_pipeline']:,.0f}")

    assumptions = read_json(data / "economics_assumptions.json")
    replied = sum(1 for lab in labels.values() if lab not in ("ignored_unknown_sender", "bounce", "ooo"))
    first_sends = [x for x in sent if x["step"] == 1]
    observed = {"reply": replied / len(first_sends) if first_sends else 0.0,
                "positive_share": len(positives) / replied if replied else 0.0}
    economics = b["econ"].model({**assumptions, "rates": {**assumptions["rates"], **observed}})
    stage("24 unit economics", "sends -> meetings", len(first_sends), len(routed),
          f"this run ${out_row['cost'] / len(routed):,.0f} per meeting" if routed else "no meetings")

    for store in (engine, waterfall, router, ledger):  # sup and orch stay open: callers may keep using them
        store.db.close()
    return {"stages": stages, "tam": tam, "accounts": accounts, "worked": worked, "alerts": alerts,
            "targets": targets, "reachable": reachable, "sendable": sendable, "blocked": blocked,
            "enrich_spend": round(enrich_spend, 2), "issues": issues, "due": due, "plan": plan, "labels": labels,
            "slack": slack, "routed": routed, "opps": opps, "attribution": attribution, "observed_rates": observed,
            "economics": economics, "states": orch.states(), "suppression": sup, "orchestrator": orch,
            "sent": sent, "cancelled": cancelled, "followups": followups, "human_tasks": human_tasks,
            "snoozed": snoozed, "pending": orch.pending_sends(), "open_tasks": orch.open_tasks(),
            "by_signal": by_signal, "people": people, "positives": positives}


def money(x: float) -> str:
    return "n/a" if x == float("inf") else f"${x:,.0f}"


def where(s: dict) -> str:
    if s["snooze_until"]:
        return f"snoozed until {s['snooze_until']}, then step {s['step'] + 1}"
    return s["reason"] or f"waiting for step {s['step'] + 1}"


def summary(r: dict) -> str:
    plan, ch, econ = r["plan"], r["attribution"]["channels"], r["economics"]
    lines = ["", "=" * 78, "FUNNEL SUMMARY", "=" * 78]
    for name, unit, n_in, n_out, _ in r["stages"]:
        lines.append(f"  {name:<22} {n_in:>3} -> {n_out:<3} {unit}")
    lines += ["", "Sends (UTC -> recipient local, mailbox):"]
    lines += [f"  {s['at']:%a %H:%M} -> {s['local']:%a %H:%M}  {s['mailbox']:<24} {s['to']}" for s in plan.slots]
    lines += [f"  carried over: {c['to']} ({c['reason']})" for c in plan.carry]
    lines += ["", "Follow-up emails (same mailbox as step 1):"]
    lines += [f"  {s['at']:%a %d %b %H:%M} -> {s['local']:%a %H:%M}  {s['mailbox']:<24} {s['to']}" for s in r["followups"]] or ["  none"]
    lines += ["", "Where each enrolled contact ended up:"]
    lines += [f"  {s['name']:<16} {s['account']:<20} {s['status']:<9} {where(s)}"
              for s in r["states"]]
    lines += ["", "Meetings routed:"]
    lines += [f"  {m['contact']} ({m['account']}) -> {m['rep']}: {m['why']}; first touch "
              f"{'inside' if m['in_sla'] else 'outside'} SLA" for m in r["routed"]] or ["  none"]
    lines += ["", "Pipeline credit by channel (first touch / linear / last touch):"]
    for name in sorted(ch):
        c = ch[name]
        cpm = f"${c['cost_per_meeting']:,.0f}" if c["cost_per_meeting"] else "-"
        lines.append(f"  {name:<15} ${c['first_touch_pipeline']:>7,.0f} / ${c['linear_pipeline']:>7,.0f} / "
                     f"${c['last_touch_pipeline']:>7,.0f}   cost ${c['cost']:>6,.0f}   per meeting {cpm}")
    o = r["observed_rates"]
    lines += ["", f"Unit economics at this run's rates (reply {o['reply']:.0%}, positive share "
                  f"{o['positive_share']:.0%}; a sample this small is an illustration, not a forecast):",
              f"  modelled month: {econ['emails']:,.0f} emails -> {econ['meetings_held']:.0f} meetings held at "
              f"{money(econ['cost_per_meeting_held'])} each, CAC {money(econ['cac'])}",
              f"  suppression list now holds {r['suppression'].stats()}"]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    p = sub.add_parser("run", help="run the funnel on your own folder of inputs")
    p.add_argument("folder")
    p.add_argument("--now", required=True, help="naive UTC time the run happens at, e.g. 2026-11-30T09:00:00")
    args = parser.parse_args()
    if args.cmd == "demo":
        folder, now = HERE / "sample_data", datetime(2026, 11, 30, 9, 0)  # a Monday
    else:
        folder, now = Path(args.folder), datetime.fromisoformat(args.now)
    result = run(folder, now)
    print(summary(result))
    result["suppression"].db.close()
    result["orchestrator"].db.close()


if __name__ == "__main__":
    main()
