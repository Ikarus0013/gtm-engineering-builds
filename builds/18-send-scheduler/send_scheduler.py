"""Send Scheduler.

Turn a queue of pending emails into a concrete send plan: which mailbox sends
which message at which second. Respects per-mailbox daily caps (with a warmup
ramp), per-recipient-domain throttles, the recipient's local business hours,
weekends and holidays, and spacing that avoids bursts. Whatever does not fit is
carried over with a reason instead of being silently dropped.

    python3 send_scheduler.py demo
"""
from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc


@dataclass
class Mailbox:
    address: str
    daily_cap: int = 40
    warmup_started: date | None = None  # None means fully warmed
    ramp_start: int = 5                 # sends allowed on warmup day 0
    ramp_step: int = 3                  # extra sends allowed per day after that

    def cap_on(self, day: date) -> int:
        if self.warmup_started is None:
            return self.daily_cap
        age = (day - self.warmup_started).days
        return 0 if age < 0 else min(self.daily_cap, self.ramp_start + self.ramp_step * age)


@dataclass
class Send:
    id: str
    to: str
    tz: str = "UTC"            # recipient's IANA timezone
    priority: int = 0          # higher goes first
    mailbox: str | None = None  # sticky sender, e.g. a follow-up in an existing thread


@dataclass
class Config:
    window: tuple[int, int] = (9, 17)           # recipient-local hours, [start, end)
    weekdays: frozenset = frozenset(range(5))   # Mon..Fri
    holidays: frozenset = frozenset()           # recipient-local dates to skip
    min_gap_s: int = 240                        # per-mailbox spacing floor
    jitter_s: int = 180                         # extra random spacing on top
    spread_s: int = 5400                        # each send starts looking this far into the window, at random
    per_domain_daily: int = 3                   # max sends per recipient domain per day
    horizon_days: int = 5                       # how many recipient-local days to try
    seed: int = 7


@dataclass
class Plan:
    slots: list = field(default_factory=list)   # {id, to, mailbox, at (UTC), local}
    carry: list = field(default_factory=list)   # {id, to, reason}
    usage: Counter = field(default_factory=Counter)  # (mailbox, utc date) -> sends


def _fit(mb: Mailbox, booked: list, usage: Counter, earliest: datetime,
         close: datetime, gap: int) -> datetime | None:
    """Earliest time in [earliest, close) that keeps `gap` from every booked send
    and lands on a UTC day where the mailbox still has cap left."""
    t = earliest
    while t < close:
        for b in booked:  # sorted ascending, so one pass is enough
            if abs((b - t).total_seconds()) < gap:
                t = b + timedelta(seconds=gap)
        if t >= close:
            return None
        day = t.astimezone(UTC).date()
        if usage[(mb.address, day)] < mb.cap_on(day):
            return t
        # Cap for this UTC day is used up; the window may still reach into the next one.
        t = datetime.combine(day + timedelta(days=1), time(0), UTC) + timedelta(seconds=gap)
    return None


def schedule(sends: list[Send], mailboxes: list[Mailbox], start: datetime,
             cfg: Config | None = None) -> Plan:
    cfg = cfg or Config()
    rng = random.Random(cfg.seed)
    by_addr = {m.address: m for m in mailboxes}
    booked: dict[str, list] = {m.address: [] for m in mailboxes}
    domain_used: Counter = Counter()  # (recipient domain, recipient-local date)
    plan = Plan()

    for s in sorted(sends, key=lambda s: -s.priority):  # stable: queue order breaks ties
        if s.mailbox and s.mailbox not in by_addr:
            plan.carry.append({"id": s.id, "to": s.to, "reason": "unknown mailbox"})
            continue
        try:
            tz = ZoneInfo(s.tz)
        except (KeyError, ValueError, OSError):  # one bad row must not sink the whole plan
            plan.carry.append({"id": s.id, "to": s.to, "reason": f"unknown timezone {s.tz!r}"})
            continue
        domain = s.to.rsplit("@", 1)[-1].lower()
        gap = cfg.min_gap_s + rng.randint(0, cfg.jitter_s)
        lead_in = rng.randint(0, cfg.spread_s)  # so the whole queue does not fire at 09:00:00
        reason, placed = "no business day in horizon", None
        for offset in range(cfg.horizon_days):
            local_day = (start.astimezone(tz) + timedelta(days=offset)).date()
            if local_day.weekday() not in cfg.weekdays or local_day in cfg.holidays:
                continue
            open_ = datetime.combine(local_day, time(cfg.window[0]), tz)
            close = datetime.combine(local_day, time(cfg.window[1]), tz)
            earliest = max(open_, start)
            if earliest >= close:
                continue
            if earliest + timedelta(seconds=lead_in) < close:
                earliest += timedelta(seconds=lead_in)
            if domain_used[(domain, local_day)] >= cfg.per_domain_daily:
                reason = "recipient domain throttle"
                continue
            utc_day = earliest.astimezone(UTC).date()

            def load(m: Mailbox) -> float:  # least-loaded first keeps mailboxes even
                cap = m.cap_on(utc_day)
                return plan.usage[(m.address, utc_day)] / cap if cap else float("inf")

            candidates = [by_addr[s.mailbox]] if s.mailbox else sorted(mailboxes, key=load)
            reason = "mailbox capacity"
            for mb in candidates:
                t = _fit(mb, booked[mb.address], plan.usage, earliest, close, gap)
                if t is not None:
                    placed = (mb, t, local_day)
                    break
            if placed:
                break
        if not placed:
            plan.carry.append({"id": s.id, "to": s.to, "reason": reason})
            continue
        mb, t, local_day = placed
        booked[mb.address].append(t)
        booked[mb.address].sort()
        plan.usage[(mb.address, t.astimezone(UTC).date())] += 1
        domain_used[(domain, local_day)] += 1
        plan.slots.append({"id": s.id, "to": s.to, "mailbox": mb.address,
                           "at": t.astimezone(UTC), "local": t.astimezone(tz)})
    plan.slots.sort(key=lambda x: x["at"])
    return plan


def capacity_report(plan: Plan, mailboxes: list[Mailbox]) -> dict:
    days = sorted({day for _, day in plan.usage})
    rows = [{"day": d.isoformat(), "mailbox": m.address, "used": plan.usage[(m.address, d)],
             "cap": m.cap_on(d)} for d in days for m in mailboxes]
    return {"scheduled": len(plan.slots), "carried_over": len(plan.carry),
            "carry_reasons": dict(Counter(c["reason"] for c in plan.carry)), "by_day": rows}


# --- loading and CLI ---------------------------------------------------------
def load_mailboxes(path: str) -> list[Mailbox]:
    out = []
    for m in json.loads(Path(path).read_text()):
        if m.get("warmup_started"):
            m["warmup_started"] = date.fromisoformat(m["warmup_started"])
        out.append(Mailbox(**m))
    return out


def load_queue(path: str) -> list[Send]:
    with open(path, newline="") as fh:
        return [Send(r["id"], r["to"], r["tz"] or "UTC", int(r["priority"] or 0), r["mailbox"] or None)
                for r in csv.DictReader(fh)]


def run(queue: str, mailboxes_path: str, start: datetime, cfg: Config) -> None:
    mailboxes = load_mailboxes(mailboxes_path)
    plan = schedule(load_queue(queue), mailboxes, start, cfg)
    print(f"{'utc':<17}{'recipient local':<22}{'mailbox':<26}to")
    for s in plan.slots:
        print(f"{s['at']:%a %d %H:%M:%S}  {s['local']:%a %H:%M} {s['local'].tzname():<8}  "
              f"{s['mailbox']:<24}  {s['to']}")
    rep = capacity_report(plan, mailboxes)
    print(f"\nscheduled {rep['scheduled']}, carried over {rep['carried_over']} {rep['carry_reasons'] or ''}")
    for row in rep["by_day"]:
        bar = "#" * row["used"] + "." * max(0, row["cap"] - row["used"])
        print(f"  {row['day']}  {row['mailbox']:<24} {row['used']:>2}/{row['cap']:<2} {bar}")
    for c in plan.carry:
        print(f"  carry {c['id']:<5} {c['to']:<28} {c['reason']}")


def parse_start(value: str) -> datetime:
    """A time with an offset is converted to UTC; a bare time is taken as UTC."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    p = sub.add_parser("plan")
    p.add_argument("queue_csv")
    p.add_argument("mailboxes_json")
    p.add_argument("--start", required=True, help="ISO time, UTC unless it carries an offset, e.g. 2026-03-02T07:00:00")
    p.add_argument("--horizon-days", type=int, default=5)
    p.add_argument("--per-domain-daily", type=int, default=3)
    args = parser.parse_args()
    data = Path(__file__).parent / "sample_data"
    if args.cmd == "demo":
        # Monday 2 March 2026, 07:00 UTC. Tuesday is a (made-up) holiday, so a two-day
        # horizon only has Monday to work with and carries over whatever does not fit.
        cfg = Config(horizon_days=2, holidays=frozenset({date(2026, 3, 3)}))
        run(str(data / "queue.csv"), str(data / "mailboxes.json"),
            datetime(2026, 3, 2, 7, 0, tzinfo=UTC), cfg)
    else:
        start = parse_start(args.start)
        run(args.queue_csv, args.mailboxes_json, start,
            Config(horizon_days=args.horizon_days, per_domain_daily=args.per_domain_daily))


if __name__ == "__main__":
    main()
