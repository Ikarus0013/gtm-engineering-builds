"""Hiring Signal Scraper.

Read the public job-board JSON that Greenhouse, Lever and Ashby expose for
every customer, classify each role by function and seniority, pull out the
tools named in the description, and diff against the last snapshot to emit
signals: new requisitions, hiring spikes, first hires in a function, leadership
hires and tool mentions.

    python3 hiring_signals.py demo
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sqlite3
import urllib.request
from datetime import date
from pathlib import Path
from typing import Callable

URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{token}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{token}",
}
# First match wins, so order matters: "sales operations" must hit revops before sales.
FUNCTIONS = [
    ("revops", r"rev(enue)?[\s-]?op|sales op|marketing op|gtm (engineer|op|system)|go[\s-]to[\s-]market (engineer|op)|crm|salesforce admin|business systems"),
    ("sales", r"revenue officer|account executive|\bae\b|\bsdr\b|\bbdr\b|sales|business development|account manager|partnerships"),
    ("marketing", r"marketing|demand gen|growth|content|brand|seo|community|events"),
    ("customer_success", r"customer success|\bcsm\b|support|implementation|onboarding|solutions (engineer|consultant)"),
    ("data", r"data (engineer|scien|analy)|analytics|machine learning|\bml\b|\bai\b"),
    ("engineering", r"engineer|developer|\bsre\b|devops|architect|\bqa\b"),
    ("product", r"product (manager|design|owner)|designer|\bux\b"),
    ("finance", r"financ|account(ing|ant)|controller|fp&a|payroll"),
    ("people", r"recruit|talent|people|\bhr\b"),
]
SENIORITY = [
    ("c_level", r"\bchief\b|\bc[a-z]o\b"),
    ("vp", r"\bvp\b|vice president|\bsvp\b|\bevp\b"),
    ("director", r"director|head of"),
    ("manager", r"manager|\blead\b|team lead"),
    ("senior", r"senior|\bsr\b|staff|principal"),
    ("intern", r"\bintern(ship)?\b|apprentice|working student"),
]
# "Executive Assistant to the CRO" names a leader but is not a leadership hire.
SUPPORT_ROLE = re.compile(r"\b(executive|administrative|personal) assistant\b|\bassistant to\b|\boffice of the\b")
LEADERSHIP = {"c_level", "vp", "director"}
TOOLS = ["Salesforce", "HubSpot", "Outreach", "Salesloft", "Apollo", "ZoomInfo", "Clay", "Gong",
         "Marketo", "Pardot", "6sense", "Clearbit", "Segment", "Snowflake", "BigQuery", "dbt",
         "Looker", "Tableau", "Zendesk", "Intercom", "Gainsight", "Stripe", "NetSuite", "Workato", "Zapier"]
# Tool names that are also ordinary words: matched case-sensitively and not as a sentence opener.
AMBIGUOUS_TOOLS = {"Outreach", "Clay", "Segment", "Apollo", "Gong", "Looker", "Stripe", "Intercom"}
SPIKE_MIN_NEW = 3  # new reqs in one function within one diff


def classify(title: str) -> tuple[str, str]:
    t = title.lower()
    function = next((name for name, pat in FUNCTIONS if re.search(pat, t)), "other")
    seniority = "ic" if SUPPORT_ROLE.search(t) else next(
        (name for name, pat in SENIORITY if re.search(pat, t)), "ic")
    return function, seniority


def strip_html(text: str) -> str:
    text = html.unescape(html.unescape(text or ""))  # Greenhouse double-escapes content
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()


def extract_tools(text: str, tools: list[str] = TOOLS) -> list[str]:
    found = []
    for t in tools:
        if t in AMBIGUOUS_TOOLS:  # "cold outreach", "Segment the list." are not the products
            pat, flags = rf"(?<![\w-])(?<![.!?:] )(?<!^){re.escape(t)}(?![\w-])", 0
        else:
            pat, flags = rf"(?<![\w-]){re.escape(t)}(?![\w-])", re.I
        if re.search(pat, text, flags):
            found.append(t)
    return found


def parse_board(ats: str, raw: str) -> list[dict]:
    """Normalize one ATS payload into [{id, title, department, location, description}]."""
    data = json.loads(raw)
    jobs = []
    if ats == "greenhouse":
        for j in data.get("jobs", []):
            jobs.append({"id": str(j["id"]), "title": j["title"],
                         "department": ", ".join(d["name"] for d in j.get("departments", [])),
                         "location": (j.get("location") or {}).get("name", ""),
                         "description": strip_html(j.get("content", ""))})
    elif ats == "lever":
        for j in data:
            cats = j.get("categories") or {}
            jobs.append({"id": str(j["id"]), "title": j["text"], "department": cats.get("team", ""),
                         "location": cats.get("location", ""),
                         "description": j.get("descriptionPlain") or strip_html(j.get("description", ""))})
    elif ats == "ashby":
        for j in data.get("jobs", []):
            if j.get("isListed") is False:
                continue
            jobs.append({"id": str(j["id"]), "title": j["title"], "department": j.get("department", ""),
                         "location": j.get("location", ""),
                         "description": j.get("descriptionPlain") or strip_html(j.get("descriptionHtml", ""))})
    else:
        raise ValueError(f"unsupported ATS {ats!r}")
    for job in jobs:
        job["function"], job["seniority"] = classify(job["title"])
        job["tools"] = extract_tools(job["title"] + " " + job["description"])
    return jobs


class HiringTracker:
    def __init__(self, db_path=":memory:", watch_tools: tuple[str, ...] = ()):
        self.watch_tools = {t.lower() for t in watch_tools}
        self.db = sqlite3.connect(db_path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs (domain TEXT, job_id TEXT, title TEXT,
            function TEXT, seniority TEXT, tools TEXT, first_seen TEXT, last_seen TEXT, closed_on TEXT,
            PRIMARY KEY (domain, job_id))""")
        self.db.execute("CREATE TABLE IF NOT EXISTS scans (domain TEXT PRIMARY KEY, first_scan TEXT)")

    def update(self, domain: str, jobs: list[dict], today: date) -> list[dict]:
        """Store the snapshot and return the signals it produced versus what was known."""
        day = today.isoformat()
        rows = self.db.execute("SELECT job_id, function, closed_on FROM jobs WHERE domain=?", (domain,)).fetchall()
        known = {r[0]: r[1] for r in rows}
        was_open = {r[0] for r in rows if r[2] is None}
        # An empty board is still a baseline: the next scan's reqs are news.
        first_run = not known and not self.db.execute("SELECT 1 FROM scans WHERE domain=?", (domain,)).fetchone()
        self.db.execute("INSERT OR IGNORE INTO scans VALUES (?,?)", (domain, day))
        ever_hired = set(known.values())
        new = [j for j in jobs if j["id"] not in known]
        for j in jobs:
            self.db.execute("""INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,NULL) ON CONFLICT(domain, job_id)
                DO UPDATE SET last_seen=excluded.last_seen, closed_on=NULL""",
                            (domain, j["id"], j["title"], j["function"], j["seniority"],
                             ",".join(j["tools"]), day, day))
        open_ids = {j["id"] for j in jobs}
        closed = [jid for jid in was_open if jid not in open_ids]  # only reqs open at the last scan
        self.db.executemany("UPDATE jobs SET closed_on=? WHERE domain=? AND job_id=? AND closed_on IS NULL",
                            [(day, domain, jid) for jid in closed])
        self.db.commit()
        if first_run:  # a baseline is not news: every req would look new
            return [{"domain": domain, "signal": "baseline", "detail": f"{len(jobs)} open reqs recorded"}]
        signals, by_fn = [], {}
        for j in new:
            by_fn.setdefault(j["function"], []).append(j)
            if j["seniority"] in LEADERSHIP:
                signals.append({"domain": domain, "signal": "leadership_hire", "function": j["function"],
                                "detail": j["title"]})
            for tool in j["tools"]:
                if tool.lower() in self.watch_tools:
                    signals.append({"domain": domain, "signal": "tool_mentioned", "function": j["function"],
                                    "detail": f"{tool} in '{j['title']}'"})
        for fn, items in by_fn.items():
            titles = "; ".join(j["title"] for j in items)
            if fn not in ever_hired and fn != "other":
                signals.append({"domain": domain, "signal": "first_hire_in_function", "function": fn, "detail": titles})
            if len(items) >= SPIKE_MIN_NEW:
                signals.append({"domain": domain, "signal": "hiring_spike", "function": fn,
                                "detail": f"{len(items)} new reqs: {titles}"})
            else:
                signals.append({"domain": domain, "signal": "new_reqs", "function": fn,
                                "detail": f"{len(items)} new: {titles}"})
        if len(closed) >= SPIKE_MIN_NEW and len(closed) >= len(was_open) / 2:
            signals.append({"domain": domain, "signal": "reqs_pulled",
                            "detail": f"{len(closed)} of {len(was_open)} reqs closed at once (filled, or a freeze)"})
        return signals

    def open_by_function(self, domain: str) -> dict[str, int]:
        return dict(self.db.execute("""SELECT function, COUNT(*) FROM jobs WHERE domain=? AND closed_on IS NULL
            GROUP BY function ORDER BY 2 DESC""", (domain,)))


def http_fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "hiring-signals/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode()


def fixture_fetch(folder: Path, watchlist: list[dict]) -> Callable[[str], str]:
    by_url = {URLS[w["ats"]].format(token=w["token"]): folder / f"{w['ats']}_{w['token']}.json" for w in watchlist}
    return lambda url: by_url[url].read_text()


def scan(tracker: HiringTracker, watchlist: list[dict], fetch: Callable[[str], str], today: date) -> list[dict]:
    signals = []
    for w in watchlist:
        try:
            jobs = parse_board(w["ats"], fetch(URLS[w["ats"]].format(token=w["token"])))
        except Exception as exc:  # a renamed board must not stop the run or look like a mass closure
            signals.append({"domain": w["domain"], "signal": "fetch_failed", "detail": type(exc).__name__})
            continue
        signals += tracker.update(w["domain"], jobs, today)
    return signals


def load_watchlist(path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def show(signals: list[dict]) -> None:
    for s in signals:
        print(f"  {s['domain']:<20}{s['signal']:<24}{s.get('function', ''):<18}{s['detail']}")


def demo() -> None:
    root = Path(__file__).parent / "sample_data"
    watchlist = load_watchlist(root / "watchlist.csv")
    tracker = HiringTracker(watch_tools=("Salesforce", "Outreach", "Clay"))
    for label, day in (("week1", date(2026, 11, 23)), ("week2", date(2026, 11, 30))):
        print(f"{label} ({day})")
        show(scan(tracker, watchlist, fixture_fetch(root / label, watchlist), day))
    print("\nopen reqs by function")
    for w in watchlist:
        print(f"  {w['domain']:<20}{tracker.open_by_function(w['domain'])}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    s = sub.add_parser("scan", help="scan a watchlist CSV (domain,ats,token)")
    s.add_argument("watchlist")
    s.add_argument("--db", default="hiring.db", help="SQLite file that remembers earlier scans")
    s.add_argument("--live", action="store_true", help="fetch the real public job-board APIs")
    s.add_argument("--fixtures", help="folder of <ats>_<token>.json files to read instead")
    s.add_argument("--watch-tools", default="", help="comma-separated tools to flag")
    args = parser.parse_args()
    if args.cmd == "demo":
        return demo()
    watchlist = load_watchlist(args.watchlist)
    if not args.live and not args.fixtures:
        parser.error("pass --live to call the public APIs, or --fixtures FOLDER")
    fetch = http_fetch if args.live else fixture_fetch(Path(args.fixtures), watchlist)
    tracker = HiringTracker(args.db, tuple(t for t in args.watch_tools.split(",") if t))
    show(scan(tracker, watchlist, fetch, date.today()))


if __name__ == "__main__":
    main()
