"""Technographic Detector.

Fingerprint a company's tech stack from what its domain exposes publicly:
homepage HTML, script URLs, response headers, cookie names and DNS records
(MX, TXT/SPF, CNAMEs). Signatures live in a JSON file. Diff two snapshots to
catch installs and removals.

    python3 tech_detector.py demo
    python3 tech_detector.py scan example.com --live --save snapshot.json
"""
from __future__ import annotations

import argparse
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable
from urllib.parse import quote
from urllib.request import Request, urlopen

HERE = Path(__file__).parent
SUBDOMAINS = ("www", "help", "support", "status", "go", "info", "docs", "careers", "jobs",
              "blog", "mail", "email", "click", "track")
DNS_TYPES = {"A": 1, "CNAME": 5, "MX": 15, "TXT": 16}
MAX_BODY = 1_000_000


# --- collecting evidence ---------------------------------------------------------
class _Resources(HTMLParser):
    """Collect every external resource URL: script src, link href, iframe src, img src, anchors."""

    def __init__(self):
        super().__init__()
        self.urls: list[str] = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if value and name in ("src", "href"):
                self.urls.append(value)


def collect(domain: str, fetch: Callable[[str], dict], resolver: Callable[[str, str], list[str]]) -> dict:
    """Gather raw evidence. Every source is optional: a failed fetch or lookup is recorded, not fatal."""
    ev = {"html": "", "script": [], "header": [], "cookie": [], "mx": [], "txt": [], "cname": [], "errors": []}
    try:
        page = fetch(f"https://{domain}/")
        ev["html"] = (page.get("body") or "")[:MAX_BODY]
        for name, value in page.get("headers", []):
            ev["header"].append(f"{name.lower()}: {value}")
            if name.lower() == "set-cookie":
                ev["cookie"].append(value.split("=", 1)[0].strip())   # names only, never values
        parser = _Resources()
        parser.feed(ev["html"])
        ev["script"] = parser.urls
    except Exception as exc:
        ev["errors"].append(f"http: {type(exc).__name__}")

    def lookup(name: str, rtype: str) -> list[str]:
        try:
            return [r.strip().strip('"') for r in resolver(name, rtype)]
        except Exception as exc:
            ev["errors"].append(f"dns {rtype} {name}: {type(exc).__name__}")
            return []

    ev["mx"] = [r.split()[-1].rstrip(".").lower() for r in lookup(domain, "MX")]
    ev["txt"] = lookup(domain, "TXT")
    for sub in SUBDOMAINS:
        for target in lookup(f"{sub}.{domain}", "CNAME"):
            ev["cname"].append(f"{sub} -> {target.rstrip('.').lower()}")
    return ev


# --- matching --------------------------------------------------------------------
def _matches(check: dict, evidence: dict) -> str | None:
    """Return the matched text for one signature check, or None."""
    pattern = re.compile(check["pattern"], re.IGNORECASE)
    where = check["where"]
    if where == "html":
        m = pattern.search(evidence["html"])
        return m.group(0) if m else None
    for item in evidence.get(where, []):
        # CNAME patterns are written against the target host, evidence shows "sub -> target"
        haystack = item.split(" -> ")[-1] if where == "cname" else item
        if pattern.search(haystack):
            return item
    return None


def detect(evidence: dict, signatures: list[dict]) -> list[dict]:
    """Technologies found, each with category, combined confidence and the evidence behind it."""
    found = []
    for sig in signatures:
        hits, by_family = [], {}
        for check in sig["checks"]:
            matched = _matches(check, evidence)
            if matched:
                hits.append({"where": check["where"], "match": matched[:80]})
                # A script URL is part of the HTML, so html + script are one piece of evidence, not two.
                family = "page" if check["where"] in ("html", "script") else check["where"]
                by_family[family] = max(by_family.get(family, 0), check["confidence"])
        if hits:
            miss = 1.0
            for conf in by_family.values():                # independent families combine as noisy-OR
                miss *= 1 - conf
            found.append({"name": sig["name"], "category": sig["category"],
                          "confidence": round(1 - miss, 3), "evidence": hits})
    return sorted(found, key=lambda t: (t["category"], t["name"]))


def scan(domain: str, fetch, resolver, signatures: list[dict], min_confidence: float = 0.5) -> dict:
    evidence = collect(domain, fetch, resolver)
    techs = [t for t in detect(evidence, signatures) if t["confidence"] >= min_confidence]
    return {"domain": domain, "technologies": techs, "errors": evidence["errors"]}


def _blind(snapshot: dict) -> set[str]:
    """Evidence sources a snapshot could not see because the fetch or lookup failed."""
    blind = set()
    for err in snapshot.get("errors", []):
        if err.startswith("http"):
            blind |= {"html", "script", "header", "cookie"}
        elif err.startswith("dns "):
            blind.add(err.split()[1].lower())
    return blind


def diff(old: dict, new: dict) -> dict:
    """Installs and removals between two snapshots. A change that rests on a source one snapshot
    failed to read is reported as unverified, not as an install or removal."""
    before = {t["name"]: t for t in old["technologies"]}
    after = {t["name"]: t for t in new["technologies"]}

    def split(techs: list[dict], blind: set[str]) -> tuple[list, list]:
        unsure = [t for t in techs if blind & {e["where"] for e in t["evidence"]}]
        return [t for t in techs if t not in unsure], unsure

    added, unsure_added = split([after[n] for n in after if n not in before], _blind(old))
    removed, unsure_removed = split([before[n] for n in before if n not in after], _blind(new))
    replaced = []
    for category in sorted({t["category"] for t in added} & {t["category"] for t in removed}):
        a = [t for t in added if t["category"] == category]
        r = [t for t in removed if t["category"] == category]
        if len(a) == 1 and len(r) == 1:                    # only a clean one-for-one swap is a replacement
            replaced.append({"category": category, "from": r[0]["name"], "to": a[0]["name"]})
    return {"added": added, "removed": removed, "replaced": replaced,
            "unverified": unsure_added + unsure_removed}


# --- I/O: live and fixture ---------------------------------------------------------
def http_fetch(url: str) -> dict:
    """One GET of the homepage. Only used with --live."""
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; tech-detector/0.1)"})
    with urlopen(req, timeout=15) as resp:
        body = resp.read(MAX_BODY).decode("utf-8", errors="replace")
        return {"status": resp.status, "headers": list(resp.headers.items()), "body": body}


def doh_resolver(name: str, rtype: str, endpoint: str = "https://cloudflare-dns.com/dns-query") -> list[str]:
    """Resolve over DNS-over-HTTPS (free, no key). Only used with --live."""
    req = Request(f"{endpoint}?name={quote(name)}&type={rtype}", headers={"accept": "application/dns-json"})
    with urlopen(req, timeout=10) as resp:
        answers = json.load(resp).get("Answer", [])
    return [a["data"] for a in answers if a.get("type") == DNS_TYPES[rtype]]


def fixture_io(path) -> tuple[Callable, Callable]:
    """Build fetch and resolver functions from a saved snapshot file, for offline runs and tests."""
    fx = json.loads(Path(path).read_text())
    return (lambda url: fx["http"]), (lambda name, rtype: fx["dns"].get(name, {}).get(rtype, []))


def load_signatures(path=HERE / "signatures.json") -> list[dict]:
    return json.loads(Path(path).read_text())


# --- CLI ----------------------------------------------------------------------
def show(result: dict) -> None:
    print(f"{result['domain']}: {len(result['technologies'])} technologies")
    for t in result["technologies"]:
        where = ", ".join(sorted({e["where"] for e in t["evidence"]}))
        print(f"  {t['category']:<22}{t['name']:<40}{t['confidence']:<6} via {where}")
    for err in result["errors"]:
        print(f"  ! {err}")


def show_diff(d: dict) -> None:
    for r in d["replaced"]:
        print(f"  REPLACED  {r['category']}: {r['from']} -> {r['to']}")
    swapped = {r["from"] for r in d["replaced"]} | {r["to"] for r in d["replaced"]}
    for t in d["added"]:
        if t["name"] not in swapped:
            print(f"  INSTALLED {t['category']}: {t['name']}")
    for t in d["removed"]:
        if t["name"] not in swapped:
            print(f"  REMOVED   {t['category']}: {t['name']}")
    for t in d.get("unverified", []):
        print(f"  UNVERIFIED {t['category']}: {t['name']} (a snapshot could not read this source)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    s = sub.add_parser("scan")
    s.add_argument("domain")
    s.add_argument("--live", action="store_true", help="fetch the homepage and query DNS-over-HTTPS")
    s.add_argument("--fixture", help="offline snapshot file to scan instead")
    s.add_argument("--save", help="write the result JSON here, for a later diff")
    d = sub.add_parser("diff")
    d.add_argument("old")
    d.add_argument("new")
    args = parser.parse_args()
    signatures = load_signatures()
    if args.cmd == "demo":
        folder = HERE / "sample_data" / "acme.example"
        jan = scan("acme.example", *fixture_io(folder / "2026-01.json"), signatures)
        apr = scan("acme.example", *fixture_io(folder / "2026-04.json"), signatures)
        print("January snapshot")
        show(jan)
        print("\nApril snapshot")
        show(apr)
        print("\nChanges January -> April")
        show_diff(diff(jan, apr))
    elif args.cmd == "scan":
        if not (args.live or args.fixture):
            parser.error("pass --live or --fixture FILE")
        io = (http_fetch, doh_resolver) if args.live else fixture_io(args.fixture)
        result = scan(args.domain, *io, signatures)
        show(result)
        if args.save:
            Path(args.save).write_text(json.dumps(result, indent=1))
    else:
        show_diff(diff(json.loads(Path(args.old).read_text()), json.loads(Path(args.new).read_text())))


if __name__ == "__main__":
    main()
