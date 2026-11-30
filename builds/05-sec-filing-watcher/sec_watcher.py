"""SEC Filing Watcher.

Watch a list of public companies on SEC EDGAR (free, no key), pick up new 8-K,
10-K and 10-Q filings, translate 8-K item codes into GTM triggers (executive
change, acquisition, restructuring, material agreement, ...) and scan the
filing text for the initiatives you sell into.

    python3 sec_watcher.py demo
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sqlite3
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
DOC_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
FORMS = {"8-K", "10-K", "10-Q"}
# 8-K item -> (trigger, priority 1-3, what a rep should do with it)
ITEMS = {
    "1.01": ("material_agreement", 2, "New partnership or major contract: ask what it changes for their team"),
    "1.02": ("agreement_terminated", 2, "A vendor or partner relationship ended: possible replacement cycle"),
    "1.03": ("bankruptcy", 3, "Suppress outbound and flag open deals"),
    "1.05": ("cyber_incident", 3, "Security incident disclosed: relevant only if you sell security or compliance"),
    "2.01": ("acquisition_completed", 3, "Systems and teams are about to be merged: consolidation play"),
    "2.02": ("earnings", 1, "Read the release for stated priorities; use as a timing hook"),
    "2.03": ("new_debt", 1, "New financing: budget may open up"),
    "2.05": ("restructuring", 3, "Cost cutting or layoffs: lead with efficiency, expect frozen headcount"),
    "2.06": ("impairment", 1, "Write-down: a business line is under pressure"),
    "3.01": ("delisting_notice", 3, "Distress: deprioritize"),
    "5.01": ("change_in_control", 3, "New owner: priorities and vendors get reviewed"),
    "5.02": ("exec_change", 3, "Leadership change: new executives re-evaluate tools in their first 90 days"),
    "7.01": ("reg_fd_disclosure", 1, "Investor presentation or guidance: mine it for initiatives"),
    "8.01": ("other_event", 1, "Voluntary disclosure: skim the headline"),
}
PERIODIC = {"10-K": ("annual_report", 2, "Mine 'Risk Factors' and 'Strategy' for priorities in their own words"),
            "10-Q": ("quarterly_report", 1, "Check MD&A for spending and headcount direction")}
INITIATIVES = {
    "ai": r"artificial intelligence|generative ai|machine learning",
    "cost_reduction": r"cost[- ]reduction|reduce (operating )?costs|restructuring plan|workforce reduction|efficienc(y|ies)",
    "expansion": r"expand(ing)? into|new markets?|international expansion|geographic expansion",
    "go_to_market": r"go-to-market|sales capacity|sales force|sales and marketing|pipeline",
    "consolidation": r"consolidat|integrat(e|ion) of|vendor rationalization",
    "digital": r"digital transformation|moderniz|cloud migration",
}
ARRIVE = re.compile(r"\bappoint|\bnamed\b|\belected\b|\bjoin(ed|s)?\b|\bhired\b", re.I)
DEPART = re.compile(r"\bresign|\bretire|\bdepart(ed|s|ure|ing)?\b|\bstep(ped|s|ping)? down|\bwas terminated\b|"
                    r"\btermination of (his|her|their) employment|\bceased to serve|\bseparation (agreement|from)", re.I)
# Boilerplate that contains the trigger words without describing a move.
NOT_A_MOVE = re.compile(r"named executive officers?", re.I)
MAX_DOC_ATTEMPTS = 3


def parse_submissions(raw: str) -> tuple[str, list[dict]]:
    """EDGAR returns filings as parallel arrays. Zip them into one dict per filing."""
    data = json.loads(raw)
    recent = data.get("filings", {}).get("recent", {})
    keys = ("accessionNumber", "filingDate", "form", "items", "primaryDocument")
    cols = [recent.get(k, []) for k in keys]
    n = len(cols[0])
    filings = [dict(zip(("accession", "filed", "form", "items", "doc"),
                        (c[i] if i < len(c) else "" for c in cols))) for i in range(n)]
    return data.get("name", ""), filings


def to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


SENTENCE_END = re.compile(r"(?<!Mr\.)(?<!Ms\.)(?<!Mrs\.)(?<!Dr\.)(?<!Inc\.)(?<!Corp\.)(?<!No\.)(?<=[.!?])\s+(?=[A-Z])")
ITEM_HEADING = re.compile(r"Departure of Directors or Certain Officers;.*?Appointment of Certain Officers"
                          r"(; Compensatory Arrangements of Certain Officers)?", re.I)


def scan_initiatives(text: str, patterns: dict = INITIATIVES, max_per_theme: int = 1) -> list[dict]:
    """Return the sentences that mention a theme, so the rep can quote the filing."""
    by_sentence: dict[str, list[str]] = {}
    sentences = SENTENCE_END.split(text)
    for theme, pat in patterns.items():
        hits = [s for s in sentences if re.search(pat, s, re.I)]
        for s in hits[:max_per_theme]:
            by_sentence.setdefault(s, []).append(theme)
    return [{"themes": themes, "excerpt": s if len(s) <= 300 else s[:297] + "..."}
            for s, themes in sorted(by_sentence.items(), key=lambda kv: sentences.index(kv[0]))]


def exec_direction(text: str) -> str:
    text = NOT_A_MOVE.sub(" ", ITEM_HEADING.sub(" ", text))  # the standard 5.02 heading contains both words
    arrive, depart = bool(ARRIVE.search(text)), bool(DEPART.search(text))
    return {(True, True): "departure and appointment", (True, False): "appointment",
            (False, True): "departure"}.get((arrive, depart), "")


class Watcher:
    def __init__(self, fetch: Callable[[str], str], db_path=":memory:", lookback_days=7,
                 read_documents=True, pause: Callable[[], None] = lambda: None):
        self.fetch, self.lookback, self.read_documents, self.pause = fetch, lookback_days, read_documents, pause
        self.db = sqlite3.connect(db_path)
        self.db.execute("CREATE TABLE IF NOT EXISTS seen (accession TEXT PRIMARY KEY, cik INTEGER, seen_on TEXT)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS doc_retry (accession TEXT PRIMARY KEY, cik INTEGER,
            url TEXT, form TEXT, filed TEXT, attempts INTEGER)""")

    def check(self, company: dict, today: date) -> list[dict]:
        cik = int(company["cik"])
        _, filings = parse_submissions(self.fetch(SUBMISSIONS_URL.format(cik=cik)))
        self.pause()
        cutoff = (today - timedelta(days=self.lookback)).isoformat()
        triggers = self._retry_documents(company, cik)
        for f in filings:
            base_form = f["form"].split("/")[0]  # 8-K/A is an amendment to an 8-K
            if base_form not in FORMS or f["filed"] < cutoff:
                continue
            if self.db.execute("SELECT 1 FROM seen WHERE accession=?", (f["accession"],)).fetchone():
                continue
            self.db.execute("INSERT INTO seen VALUES (?,?,?)", (f["accession"], cik, today.isoformat()))
            url = DOC_URL.format(cik=cik, acc=f["accession"].replace("-", ""), doc=f["doc"])
            text = ""
            if self.read_documents and f["doc"]:
                try:
                    text = to_text(self.fetch(url))
                    self.pause()
                except Exception:
                    text = ""  # the index entry alone still yields item-code triggers; excerpts come on retry
                    self.db.execute("INSERT OR IGNORE INTO doc_retry VALUES (?,?,?,?,?,1)",
                                    (f["accession"], cik, url, f["form"], f["filed"]))
            found = []
            if base_form == "8-K":
                codes = [c.strip() for c in f["items"].split(",") if c.strip()]
                found = [ITEMS[c] + (c,) for c in codes if c in ITEMS]
            else:
                found = [PERIODIC[base_form] + ("",)]
            found.sort(key=lambda x: -x[1])
            excerpts = scan_initiatives(text) if text else []
            for n, (trigger, priority, play, code) in enumerate(found):
                detail = exec_direction(text) if trigger == "exec_change" else ""
                triggers.append({"company": company.get("name", ""), "domain": company.get("domain", ""),
                                 "cik": cik, "form": f["form"], "item": code, "filed": f["filed"],
                                 "trigger": trigger, "detail": detail, "priority": priority, "play": play,
                                 "amendment": "/A" in f["form"], "url": url,
                                 "excerpts": excerpts if n == 0 else []})  # quote a filing once
        self.db.commit()
        return triggers

    def _retry_documents(self, company: dict, cik: int) -> list[dict]:
        """Documents that failed to download earlier: try again, and send the excerpts as a follow-up."""
        out = []
        for acc, url, form, filed, attempts in self.db.execute(
                "SELECT accession, url, form, filed, attempts FROM doc_retry WHERE cik=?", (cik,)).fetchall():
            try:
                excerpts = scan_initiatives(to_text(self.fetch(url)))
                self.pause()
            except Exception:
                if attempts + 1 >= MAX_DOC_ATTEMPTS:
                    self.db.execute("DELETE FROM doc_retry WHERE accession=?", (acc,))
                else:
                    self.db.execute("UPDATE doc_retry SET attempts=attempts+1 WHERE accession=?", (acc,))
                continue
            self.db.execute("DELETE FROM doc_retry WHERE accession=?", (acc,))
            if excerpts:
                out.append({"company": company.get("name", ""), "domain": company.get("domain", ""), "cik": cik,
                            "form": form, "item": "", "filed": filed, "trigger": "filing_excerpts",
                            "detail": "document fetched on retry", "priority": 1,
                            "play": "Follow-up to an earlier trigger: quotes from the filing", "amendment": "/A" in form,
                            "url": url, "excerpts": excerpts})
        return out

    def run(self, watchlist: list[dict], today: date) -> list[dict]:
        triggers, errors = [], []
        for company in watchlist:
            try:
                triggers += self.check(company, today)
            except Exception as exc:
                errors.append({"company": company.get("name", ""), "trigger": "fetch_failed",
                               "detail": type(exc).__name__, "priority": 0})
        triggers.sort(key=lambda t: t["filed"], reverse=True)
        return sorted(triggers, key=lambda t: -t["priority"]) + errors  # stable: newest first within a priority


def live_fetch(user_agent: str) -> Callable[[str], str]:
    def fetch(url: str) -> str:
        req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8", "replace")
    return fetch


def fixture_fetch(folder: Path) -> Callable[[str], str]:
    def fetch(url: str) -> str:
        if "/submissions/" in url:
            return (folder / url.rsplit("/", 1)[1]).read_text()
        acc, doc = url.split("/")[-2:]
        return (folder / "docs" / f"{acc}_{doc}").read_text()
    return fetch


def load_watchlist(path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def show(triggers: list[dict]) -> None:
    for t in triggers:
        if t["trigger"] == "fetch_failed":
            print(f"[!] {t['company']}: fetch failed ({t['detail']})")
            continue
        detail = f" ({t['detail']})" if t["detail"] else ""
        item = f" item {t['item']}" if t["item"] else ""
        print(f"[P{t['priority']}] {t['company']:<18} {t['filed']}  {t['form']}{item}  {t['trigger']}{detail}")
        print(f"     play: {t['play']}")
        for e in t["excerpts"]:
            print(f"     {'+'.join(e['themes'])}: \"{e['excerpt']}\"")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    w = sub.add_parser("watch", help="check a watchlist CSV (cik,name,domain)")
    w.add_argument("watchlist")
    w.add_argument("--db", default="sec_seen.db")
    w.add_argument("--lookback", type=int, default=7)
    w.add_argument("--live", action="store_true", help="call EDGAR; requires --user-agent")
    w.add_argument("--user-agent", help='SEC requires one that identifies you, e.g. "Your Company you@yourdomain"')
    w.add_argument("--fixtures", help="folder of saved EDGAR responses to read instead")
    args = parser.parse_args()
    if args.cmd == "demo":
        root = Path(__file__).parent / "sample_data"
        watcher = Watcher(fixture_fetch(root))
        watchlist = load_watchlist(root / "watchlist.csv")
        triggers = watcher.run(watchlist, date(2026, 11, 30))
        show(triggers)
        print(f"\n{len(triggers)} triggers; running again finds {len(watcher.run(watchlist, date(2026, 11, 30)))}")
        return
    if args.live and not args.user_agent:
        parser.error("--live needs --user-agent with your own contact details (SEC fair-access policy)")
    if not args.live and not args.fixtures:
        parser.error("pass --live --user-agent '...', or --fixtures FOLDER")
    fetch = live_fetch(args.user_agent) if args.live else fixture_fetch(Path(args.fixtures))
    pause = (lambda: time.sleep(0.2)) if args.live else (lambda: None)  # SEC limit is 10 requests/second
    show(Watcher(fetch, args.db, args.lookback, pause=pause).run(load_watchlist(args.watchlist), date.today()))


if __name__ == "__main__":
    main()
