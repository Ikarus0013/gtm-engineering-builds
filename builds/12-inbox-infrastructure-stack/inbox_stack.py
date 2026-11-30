"""Inbox Infrastructure Stack.

Plan the sending setup for a target daily volume (domains, mailboxes, warmup
ramp, DNS records to create) and audit the authentication of domains you
already own (SPF, DKIM, DMARC, MX). Everything here is about being a sender
that mailbox providers can identify and trust: authenticated mail, low volume
per mailbox, gradual ramp.

    python3 inbox_stack.py demo
    python3 inbox_stack.py plan --volume 600 --domain acme.example
    python3 inbox_stack.py audit yourdomain.com --live
    python3 inbox_stack.py placement seeds.json --token plc-7f3a9c21 --live
"""
from __future__ import annotations

import argparse
import json
import math
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from _placement import FakeIMAP, check_placement, imap_connect, summarize

Resolver = Callable[[str, str], list]  # (name, "TXT" | "MX") -> list of record strings

SPF_LOOKUP_TERMS = {"include", "a", "mx", "exists", "redirect", "ptr"}
SPF_LOOKUP_LIMIT = 10
DKIM_SELECTORS = ("google", "selector1", "selector2", "s1", "s2", "k1", "default")
PROVIDERS = {
    "google": {"spf": "include:_spf.google.com", "mx": "1 smtp.google.com.", "selector": "google"},
    "microsoft": {"spf": "include:spf.protection.outlook.com",
                  "mx": "0 <tenant>.mail.protection.outlook.com.", "selector": "selector1"},
}
DMARC_STAGES = [  # (name, earliest week to enter it, policy tags)
    ("monitor", 0, "p=none"),
    ("quarantine-25", 4, "p=quarantine; pct=25"),
    ("quarantine", 6, "p=quarantine"),
    ("reject", 8, "p=reject"),
]
BRAND_PREFIXES = ("get", "try", "meet", "hello", "team", "with", "go", "use")


# --- planning -----------------------------------------------------------------
def plan(daily_volume: int, primary_domain: str, per_mailbox_cap: int = 30,
         mailboxes_per_domain: int = 3, headroom: float = 0.2) -> dict:
    """How many mailboxes and domains a daily volume needs at a conservative cap."""
    if daily_volume < 1 or per_mailbox_cap < 1 or mailboxes_per_domain < 1:
        raise ValueError("volume, per-mailbox cap and mailboxes per domain must all be at least 1")
    mailboxes = math.ceil(daily_volume * (1 + headroom) / per_mailbox_cap)
    domains = math.ceil(mailboxes / mailboxes_per_domain)
    brand, _, tld = primary_domain.partition(".")
    if domains > len(BRAND_PREFIXES):
        raise ValueError(f"{domains} domains needed: lower the volume or raise the caps deliberately")
    names = [f"{prefix}{brand}.{tld}" for prefix in BRAND_PREFIXES[:domains]]
    # Spread mailboxes evenly: 4 mailboxes on 2 domains is 2 + 2, not 3 + 1.
    layout = [{"domain": d, "mailboxes": [f"mailbox{i + 1}@{d}" for i in range(mailboxes // domains + (n < mailboxes % domains))]}
              for n, d in enumerate(names)]
    ramp = warmup_schedule(per_mailbox_cap)
    return {
        "daily_volume": daily_volume, "per_mailbox_cap": per_mailbox_cap,
        "mailboxes": mailboxes, "domains": names, "mailboxes_per_domain": mailboxes_per_domain, "layout": layout,
        "capacity_at_full_ramp": mailboxes * per_mailbox_cap,
        "business_days_to_full_volume": len(ramp), "warmup": ramp,
    }


def todays_caps(p: dict, business_day: int) -> list[dict]:
    """Each planned mailbox with its cap on a given business day of the warmup ramp (1-based)."""
    ramp = p["warmup"]
    cap = ramp[min(max(business_day, 1), len(ramp)) - 1]["sends"]
    return [{"address": m, "domain": row["domain"], "cap": cap} for row in p["layout"] for m in row["mailboxes"]]


def distribute(sends: int, mailboxes: list[dict], domain_cap: int | None = None, rotate: int = 0) -> dict:
    """Assign a day's sends across mailboxes and domains without exceeding any cap.

    mailboxes: [{address, domain, cap}] where cap is today's limit (ramp cap x the deliverability
    monitor's volume factor; 0 for a paused mailbox). Load is levelled, so no mailbox or domain
    carries the day alone, and what does not fit is returned as overflow instead of being squeezed in.
    `rotate` (for example the day number) changes which mailbox gets the odd extra send.
    """
    order = sorted(mailboxes, key=lambda m: m["address"])
    order = order[rotate % len(order):] + order[:rotate % len(order)] if order else []
    load = {m["address"]: 0 for m in order}
    per_domain: dict[str, int] = {}
    left = max(0, sends)
    while left:
        open_ = [m for m in order if load[m["address"]] < m["cap"]
                 and (domain_cap is None or per_domain.get(m["domain"], 0) < domain_cap)]
        if not open_:
            break
        pick = min(open_, key=lambda m: load[m["address"]] / m["cap"])   # least-loaded first; ties keep order
        load[pick["address"]] += 1
        per_domain[pick["domain"]] = per_domain.get(pick["domain"], 0) + 1
        left -= 1
    return {"assigned": load, "per_domain": per_domain, "overflow": left}


def warmup_schedule(cap: int, start: int = 5, step: int = 2) -> list[dict]:
    """Per-mailbox sends for each business day until the cap is reached."""
    days, sends = [], start
    while True:
        days.append({"business_day": len(days) + 1, "sends": min(sends, cap)})
        if sends >= cap:
            return days
        sends += step


def dmarc_stage(weeks_live: int) -> tuple[str, str]:
    name, tags = DMARC_STAGES[0][0], DMARC_STAGES[0][2]
    for stage, min_week, stage_tags in DMARC_STAGES:
        if weeks_live >= min_week:
            name, tags = stage, stage_tags
    return name, tags


def dns_records(domain: str, provider: str = "google", weeks_live: int = 0,
                tracking_target: str = "<tracking host from your sending tool>") -> list[dict]:
    p = PROVIDERS[provider]
    stage, tags = dmarc_stage(weeks_live)
    return [
        {"type": "MX", "host": "@", "value": p["mx"], "why": "replies and bounces must land somewhere"},
        {"type": "TXT", "host": "@", "value": f"v=spf1 {p['spf']} ~all",
         "why": "authorises your mail provider to send for this domain"},
        {"type": "TXT", "host": f"{p['selector']}._domainkey",
         "value": "v=DKIM1; k=rsa; p=<public key generated in your mail provider>",
         "why": "signs every message so receivers can verify it is yours"},
        {"type": "TXT", "host": "_dmarc",
         "value": f"v=DMARC1; {tags}; rua=mailto:dmarc@{domain}; adkim=r; aspf=r",
         "why": f"stage '{stage}': tells receivers what to do with mail that fails, and reports to you"},
        {"type": "CNAME", "host": "link", "value": tracking_target,
         "why": "tracked links use your own domain instead of a shared one"},
    ]


# --- auditing -----------------------------------------------------------------
def _txt(resolver: Resolver, name: str, prefix: str) -> list[str]:
    return [r.strip() for r in resolver(name, "TXT") if r.strip().lower().startswith(prefix)]


def spf_lookups(record: str, resolver: Resolver, stack: tuple = ()) -> int:
    """Count DNS lookups an SPF record triggers, following includes and redirects.
    A repeated include costs its lookups again (that is how receivers count); only a loop is cut."""
    total = 0
    for term in record.split()[1:]:
        term = term.lstrip("+-~?").lower()
        name = re.split(r"[:=/]", term, maxsplit=1)[0]          # "a/24" and "mx:host/24" are a and mx
        if name not in SPF_LOOKUP_TERMS:
            continue
        total += 1
        if name in ("include", "redirect") and re.search(r"[:=]", term):
            target = re.split(r"[:=]", term, maxsplit=1)[1]
            if target in stack:
                continue
            for nested in _txt(resolver, target, "v=spf1")[:1]:
                total += spf_lookups(nested, resolver, stack + (target,))
    return total


def audit(domain: str, resolver: Resolver, selectors=DKIM_SELECTORS) -> dict:
    findings: list[dict] = []

    def add(check: str, severity: str, detail: str) -> None:
        findings.append({"check": check, "severity": severity, "detail": detail})

    spf = _txt(resolver, domain, "v=spf1")
    if not spf:
        add("spf", "fail", "no SPF record")
    elif len(spf) > 1:
        add("spf", "fail", f"{len(spf)} SPF records: receivers treat this as a permanent error")
    for record in spf[:1] if len(spf) == 1 else spf:
        terms = record.lower().split()
        if "+all" in terms or "all" in terms:
            add("spf", "fail", "+all authorises the whole internet to send as you")
        elif "?all" in terms:
            add("spf", "warn", "?all is neutral: failures are not acted on")
        elif not any(t in ("~all", "-all") or t.startswith("redirect=") for t in terms):
            add("spf", "warn", "no terminating all mechanism")
        lookups = spf_lookups(record, resolver)
        if lookups > SPF_LOOKUP_LIMIT:
            add("spf", "fail", f"{lookups} DNS lookups, limit is {SPF_LOOKUP_LIMIT}: SPF fails for everyone")
        elif len(spf) == 1 and not any(f["check"] == "spf" for f in findings):
            add("spf", "ok", f"valid, {lookups} of {SPF_LOOKUP_LIMIT} lookups used")

    found = []
    for sel in selectors:
        for record in resolver(f"{sel}._domainkey.{domain}", "TXT"):
            key = re.search(r"p=([^;\s]*)", record)
            if key is not None:
                found.append((sel, bool(key.group(1))))
    if not found:
        add("dkim", "fail", f"no DKIM key at common selectors ({', '.join(selectors)})")
    for sel, has_key in found:
        add("dkim", "ok" if has_key else "fail",
            f"selector '{sel}' " + ("publishes a key" if has_key else "is revoked (empty p=)"))

    dmarc = _txt(resolver, f"_dmarc.{domain}", "v=dmarc1")
    if not dmarc:
        add("dmarc", "fail", "no DMARC record: Gmail and Yahoo require one for bulk senders")
    elif len(dmarc) > 1:
        add("dmarc", "fail", "multiple DMARC records")
    else:
        tags = dict(part.strip().split("=", 1) for part in dmarc[0].split(";")[1:] if "=" in part)
        tags = {k.strip().lower(): v.strip() for k, v in tags.items()}
        policy = tags.get("p", "").lower()
        if policy not in ("none", "quarantine", "reject"):
            add("dmarc", "fail", f"invalid policy p={policy or '(missing)'}")
        elif policy == "none":
            add("dmarc", "warn", "p=none only monitors: fine for the first weeks, then move to quarantine")
        else:
            add("dmarc", "ok", f"enforcing with p={policy}")
        if "rua" not in tags:
            add("dmarc", "warn", "no rua= address: you get no aggregate reports and cannot see failures")
        if tags.get("pct", "100") != "100":
            add("dmarc", "info", f"pct={tags['pct']}: policy applies to part of failing mail")
        if tags.get("sp", policy).lower() == "none" and policy != "none":
            add("dmarc", "warn", "sp=none leaves subdomains unprotected")
        add("dmarc", "info", f"alignment: dkim={'strict' if tags.get('adkim') == 's' else 'relaxed'}, "
                             f"spf={'strict' if tags.get('aspf') == 's' else 'relaxed'}")

    if resolver(domain, "MX"):
        add("mx", "ok", "domain can receive replies and bounces")
    else:
        add("mx", "warn", "no MX record: replies and bounces have nowhere to go")

    severities = {f["severity"] for f in findings}
    grade = "fail" if "fail" in severities else "warn" if "warn" in severities else "pass"
    return {"domain": domain, "grade": grade, "findings": findings}


# --- resolvers ------------------------------------------------------------------
def fixture_resolver(fixtures: dict) -> Resolver:
    return lambda name, rtype: fixtures.get(f"{name.lower()}|{rtype}", [])


def doh_resolver(name: str, rtype: str, fetch=None) -> list[str]:
    """Free DNS-over-HTTPS lookup (Cloudflare JSON API). No key needed."""
    url = "https://cloudflare-dns.com/dns-query?" + urllib.parse.urlencode({"name": name, "type": rtype})
    if fetch is None:
        def fetch(u):
            req = urllib.request.Request(u, headers={"accept": "application/dns-json"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.read().decode()
    code = {"TXT": 16, "MX": 15}[rtype]
    out = []
    for answer in json.loads(fetch(url)).get("Answer", []):
        if answer.get("type") != code:
            continue
        data = answer["data"]
        if rtype == "TXT":  # long TXT records arrive as several quoted chunks
            data = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', data)) or data
        out.append(data)
    return out


# --- output ---------------------------------------------------------------------
def print_plan(p: dict) -> None:
    print(f"target {p['daily_volume']}/day at {p['per_mailbox_cap']} per mailbox "
          f"-> {p['mailboxes']} mailboxes on {len(p['domains'])} domains "
          f"(capacity {p['capacity_at_full_ramp']}/day after ramp)")
    print("sending domains (redirect each to your main site):")
    for row in p["layout"]:
        print(f"  {row['domain']}  x{len(row['mailboxes'])} mailboxes")
    ramp = " ".join(str(d["sends"]) for d in p["warmup"])
    print(f"warmup per mailbox, by business day ({p['business_days_to_full_volume']} days): {ramp}")


def print_records(domain: str, records: list[dict]) -> None:
    print(f"\nDNS records for {domain}:")
    for r in records:
        print(f"  {r['type']:<5} {r['host']:<18} {r['value']}\n{'':<8}# {r['why']}")


def print_audit(result: dict) -> None:
    print(f"\n{result['domain']}: {result['grade'].upper()}")
    for f in result["findings"]:
        print(f"  [{f['severity']:<4}] {f['check']:<5} {f['detail']}")


def print_distribution(d: dict, sends: int) -> None:
    print(f"\ndistributing {sends} sends: " + ", ".join(f"{dom} {n}" for dom, n in sorted(d["per_domain"].items()))
          + (f"; {d['overflow']} held back (no capacity)" if d["overflow"] else ""))
    loads = sorted(set(d["assigned"].values()))
    print(f"  per mailbox: min {loads[0]}, max {loads[-1]}")


def print_placement(results: list[dict]) -> None:
    print("\nplacement test:")
    for provider, p in sorted(summarize(results).items()):
        rate = "-" if p["inbox_rate"] is None else f"{p['inbox_rate']:.0%}"
        print(f"  {provider:<10} inbox {p['inbox']}  spam {p['spam']}  missing {p['missing']}  "
              f"error {p['error']}  inbox rate {rate}")
    for r in results:
        if r["placement"] != "inbox":
            print(f"    {r['placement']:<8}{r['address']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    pl = sub.add_parser("plan")
    pl.add_argument("--volume", type=int, required=True)
    pl.add_argument("--domain", required=True)
    pl.add_argument("--cap", type=int, default=30)
    pl.add_argument("--provider", choices=sorted(PROVIDERS), default="google")
    au = sub.add_parser("audit")
    au.add_argument("domains", nargs="+")
    au.add_argument("--live", action="store_true", help="query real DNS over HTTPS")
    au.add_argument("--fixture", help="JSON file of saved DNS answers to audit offline")
    pt = sub.add_parser("placement", help="look for a test message in seed inboxes you own")
    pt.add_argument("seeds", help="JSON list of {provider, address, host, password_env}")
    pt.add_argument("--token", required=True, help="the unique string you put in the test subject")
    pt.add_argument("--live", action="store_true", help="log in over IMAP; passwords come from the environment")
    args = parser.parse_args()
    data = Path(__file__).parent / "sample_data"
    if args.cmd == "demo":
        p = plan(600, "acme.example")
        print_plan(p)
        print_records(p["domains"][0], dns_records(p["domains"][0]))
        day5 = todays_caps(p, business_day=5)
        day5[0]["cap"] = 0                      # one mailbox paused by the deliverability monitor
        print_distribution(distribute(280, day5, rotate=5), 280)
        fixtures = json.loads((data / "dns_fixtures.json").read_text())
        for domain in ("good.example", "messy.example", "sprawl.example"):
            print_audit(audit(domain, fixture_resolver(fixtures)))
        fx = json.loads((data / "placement_fixture.json").read_text())
        print_placement(check_placement(fx["seeds"], fx["token"], lambda seed: FakeIMAP(fx["landed"][seed["address"]])))
        return 0
    if args.cmd == "plan":
        try:
            p = plan(args.volume, args.domain, per_mailbox_cap=args.cap)
        except ValueError as exc:
            parser.error(str(exc))
        print_plan(p)
        print_records(p["domains"][0], dns_records(p["domains"][0], args.provider))
        return 0
    if args.cmd == "placement":
        if not args.live:
            parser.error("placement reads real inboxes: pass --live (the demo shows it offline)")
        results = check_placement(json.loads(Path(args.seeds).read_text()), args.token, imap_connect)
        print_placement(results)
        return 1 if any(r["placement"] in ("spam", "error") for r in results) else 0
    if not (args.live or args.fixture):   # never grade a real domain against sample data
        parser.error("pass --live to query real DNS, or --fixture FILE to audit saved answers")
    resolver = doh_resolver if args.live else fixture_resolver(json.loads(Path(args.fixture).read_text()))
    results = [audit(d, resolver) for d in args.domains]
    for r in results:
        print_audit(r)
    return 1 if any(r["grade"] == "fail" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
