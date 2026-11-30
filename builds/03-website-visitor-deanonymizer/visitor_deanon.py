"""Website Visitor De-anonymizer.

Turn raw page views into "which companies are on the site right now": resolve
each IP to an organization, drop ISPs, clouds and bots, group views into
sessions, score accounts by the pages they read, match them to CRM owners and
alert the rep once per cooldown window.

    python3 visitor_deanon.py demo
"""
from __future__ import annotations

import argparse
import csv
import ipaddress
import json
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

SESSION_GAP = 30 * 60
BOT_UA = re.compile(r"bot|crawl|spider|slurp|headless|python-requests|curl|monitor|preview|uptime", re.I)
# First matching prefix wins. Negative weight = visitor is probably not a buyer.
PAGE_WEIGHTS = [("/pricing", 10), ("/demo", 15), ("/contact-sales", 15), ("/integrations", 6),
                ("/security", 6), ("/customers", 4), ("/docs", 3), ("/blog", 1), ("/careers", -8), ("/", 1)]
MULTI_VISITOR_BONUS = 5   # per extra distinct IP from the same company
NON_BUSINESS = {"isp", "cloud", "vpn", "bot", "education"}
ISP_HINTS = re.compile(r"telecom|broadband|cable|wireless|mobile|communications|hosting|cloud|"
                       r"datacenter|data center|vpn|amazon|google|microsoft|digitalocean|comcast|verizon", re.I)
# Not ipaddress.is_private: that also covers the documentation ranges the sample data uses.
INTERNAL = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                              "127.0.0.0/8", "169.254.0.0/16", "::1/128", "fc00::/7")]
Resolver = Callable[[str], Optional[dict]]  # ip -> {"org", "domain", "kind"} or None


def parse_ts(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def is_internal(ip: str) -> bool:
    """True for office VPN, localhost and health-check addresses, and for anything that is not an IP."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return any(addr.version == n.version and addr in n for n in INTERNAL)


def table_resolver(rows: list[dict]) -> Resolver:
    """Longest-prefix match against a CIDR -> org table (your own or a free IP-to-ASN dump)."""
    nets = sorted(((ipaddress.ip_network(r["cidr"]), r) for r in rows), key=lambda x: -x[0].prefixlen)

    def resolve(ip: str) -> Optional[dict]:
        if is_internal(ip):
            return None
        addr = ipaddress.ip_address(ip)
        for net, row in nets:
            if addr.version == net.version and addr in net:
                return {"org": row["org"], "domain": row.get("domain", ""), "kind": row.get("kind", "business")}
        return None
    return resolve


def http_get(url: str) -> str:
    req = urllib.request.Request(url, headers={"Accept": "application/rdap+json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.read().decode()


def rdap_resolver(fetch: Callable[[str], str] = http_get) -> Resolver:
    """Free registry lookup. Gives the network owner's name, no domain; cache it, RDAP is rate limited."""
    cache: dict[str, Optional[dict]] = {}

    def resolve(ip: str) -> Optional[dict]:
        if is_internal(ip):
            return None  # never send internal addresses to a third party
        if ip not in cache:
            try:
                data = json.loads(fetch(f"https://rdap.org/ip/{ip}"))
                org = data.get("name", "")
                for ent in data.get("entities", []):
                    for item in (ent.get("vcardArray") or [None, []])[1]:
                        if item[0] == "fn" and "registrant" in ent.get("roles", []):
                            org = item[3]
                cache[ip] = {"org": org, "domain": "", "kind": "isp" if ISP_HINTS.search(org) else "business"} if org else None
            except Exception:
                cache[ip] = None
        return cache[ip]
    return resolve


def page_weight(path: str) -> int:
    path = path.split("?")[0].rstrip("/") or "/"
    for prefix, weight in PAGE_WEIGHTS:
        if path == prefix or (prefix != "/" and path.startswith(prefix)):
            return weight
    return 1


def sessionize(views: list[dict]) -> list[dict]:
    """Group views by IP; a gap over 30 minutes starts a new session."""
    sessions, last = [], {}
    for v in sorted(views, key=lambda v: (v["ip"], v["ts"])):
        cur = last.get(v["ip"])
        if cur is None or v["ts"] - cur["end"] > SESSION_GAP:
            cur = {"ip": v["ip"], "start": v["ts"], "end": v["ts"], "paths": []}
            sessions.append(cur)
            last[v["ip"]] = cur
        cur["end"] = v["ts"]
        cur["paths"].append(v["path"])
    return sessions


def norm_name(name: str) -> str:
    return re.sub(r"\b(inc|llc|ltd|corp|corporation|gmbh|co|company)\b|[^a-z0-9]", "", name.lower())


def identify(views: list[dict], resolver: Resolver) -> tuple[dict, dict]:
    """Returns (companies, funnel). companies is keyed by domain, or org name when no domain is known."""
    funnel = {"views": len(views), "bot": 0, "unresolved": 0, "non_business": 0, "business": 0}
    kept, org_of = [], {}
    for v in views:
        v = {**v, "ts": parse_ts(v["ts"]), "path": v["path"].split("?")[0].rstrip("/") or "/"}
        if not v.get("user_agent") or BOT_UA.search(str(v["user_agent"])):
            funnel["bot"] += 1
            continue
        org = resolver(v["ip"])
        if org is None:
            funnel["unresolved"] += 1
        elif org["kind"] in NON_BUSINESS:
            funnel["non_business"] += 1
        else:
            funnel["business"] += 1
            org_of[v["ip"]] = org
            kept.append(v)
    companies: dict[str, dict] = {}
    for s in sessionize(kept):
        org = org_of[s["ip"]]
        key = org["domain"] or norm_name(org["org"])
        c = companies.setdefault(key, {"org": org["org"], "domain": org["domain"], "ips": set(),
                                       "sessions": 0, "paths": [], "last_seen": 0.0})
        c["ips"].add(s["ip"])
        c["sessions"] += 1
        c["paths"] += s["paths"]
        c["last_seen"] = max(c["last_seen"], s["end"])
    for c in companies.values():
        # Each distinct page counts once: ten refreshes of /pricing is one signal, not ten.
        c["score"] = (sum(page_weight(p) for p in set(c["paths"]))
                      + MULTI_VISITOR_BONUS * (len(c["ips"]) - 1))
        c["top_pages"] = sorted(set(c["paths"]), key=lambda p: (-page_weight(p), p))[:3]
    return companies, funnel


def match_crm(companies: dict, crm_accounts: list[dict]) -> None:
    by_domain = {a["domain"].lower(): a for a in crm_accounts}
    by_name = {norm_name(a["name"]): a for a in crm_accounts}
    for key, c in companies.items():
        account = by_domain.get(c["domain"].lower()) if c["domain"] else by_name.get(key)
        c["account"] = account


def alerts(companies: dict, last_alerted: dict[str, float], now: float,
           threshold: int = 15, cooldown_hours: int = 24, fresh_hours: float = 24) -> list[dict]:
    """last_alerted is mutated: persist it between runs (a JSON file or a table is enough).
    Companies whose last view is older than fresh_hours are skipped: a stale visit is not an alert."""
    out = []
    for key, c in sorted(companies.items(), key=lambda kv: -kv[1]["score"]):
        if c["score"] < threshold or now - c["last_seen"] > fresh_hours * 3600:
            continue
        acct = c.get("account")
        if acct and acct.get("status") == "customer" and not any(p.startswith("/pricing") for p in c["paths"]):
            continue  # customers reading docs is support traffic, not a sales alert
        if now - last_alerted.get(key, float("-inf")) < cooldown_hours * 3600:
            continue
        last_alerted[key] = now
        out.append({"key": key, "org": c["org"], "score": c["score"], "visitors": len(c["ips"]),
                    "sessions": c["sessions"], "top_pages": c["top_pages"],
                    "owner": acct["owner"] if acct else "unassigned (not in CRM)",
                    "status": acct["status"] if acct else "net new"})
    return out


def load_csv(path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def run(folder: Path, now: float, resolver: Optional[Resolver] = None, fresh_hours: float = 24) -> None:
    views = [json.loads(line) for line in (folder / "pageviews.jsonl").read_text().splitlines() if line.strip()]
    resolver = resolver or table_resolver(load_csv(folder / "ip_ranges.csv"))
    companies, funnel = identify(views, resolver)
    match_crm(companies, load_csv(folder / "crm_accounts.csv"))
    print("funnel:", ", ".join(f"{k}={v}" for k, v in funnel.items()),
          f"| identified {funnel['business'] / max(1, funnel['views']):.0%} of views\n")
    print(f"{'company':<20}{'score':>6}{'ips':>5}{'sess':>6}  top pages")
    for c in sorted(companies.values(), key=lambda c: -c["score"]):
        print(f"{c['org']:<20}{c['score']:>6}{len(c['ips']):>5}{c['sessions']:>6}  {', '.join(c['top_pages'])}")
    state: dict[str, float] = {}
    print()
    fired = alerts(companies, state, now, fresh_hours=fresh_hours)
    stale = sum(1 for c in companies.values() if now - c["last_seen"] > fresh_hours * 3600)
    if stale:
        print(f"{stale} company(ies) last seen more than {fresh_hours:g}h before now: no alert")
    for a in fired:
        print(f"ALERT -> {a['owner']}: {a['org']} ({a['status']}) score {a['score']}, "
              f"{a['visitors']} visitor(s), {a['sessions']} session(s), read {', '.join(a['top_pages'])}")
    print(f"re-running one hour later fires {len(alerts(companies, state, now + 3600, fresh_hours=fresh_hours))} alerts (cooldown)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    r = sub.add_parser("run", help="folder with pageviews.jsonl, ip_ranges.csv, crm_accounts.csv")
    r.add_argument("folder")
    r.add_argument("--live", action="store_true", help="resolve IPs through public RDAP instead of ip_ranges.csv")
    r.add_argument("--now", help="ISO time to evaluate at (default: current time)")
    r.add_argument("--fresh-hours", type=float, default=24, help="only alert on visits newer than this")
    args = parser.parse_args()
    if args.cmd == "demo":
        run(Path(__file__).parent / "sample_data", parse_ts("2026-11-30T18:00:00Z"))
    else:
        now = parse_ts(args.now) if args.now else datetime.now(timezone.utc).timestamp()
        run(Path(args.folder), now, rdap_resolver() if args.live else None, args.fresh_hours)


if __name__ == "__main__":
    main()
