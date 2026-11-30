"""Email Pattern Finder.

Learn a company's email pattern from addresses you already know, generate
ranked guesses for a new name (accents, hyphens, particles and multi-part
names handled), and sanity-check the domain's mail setup over DNS.

    python3 email_pattern_finder.py demo
    python3 email_pattern_finder.py guess "Zoë van der Berg" acme.example --live
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Callable
from urllib.parse import quote
from urllib.request import Request, urlopen

DATA = Path(__file__).parent / "sample_data"

# Rough starting priors for B2B domains. They are assumptions, not measurements:
# two or three known addresses at a domain override them (see PRIOR_STRENGTH).
PATTERNS = {
    "{first}.{last}": 0.40, "{f}{last}": 0.18, "{first}": 0.13, "{first}{last}": 0.07,
    "{first}{l}": 0.05, "{f}.{last}": 0.04, "{first}_{last}": 0.03, "{last}": 0.03,
    "{last}.{first}": 0.02, "{last}{f}": 0.02, "{first}-{last}": 0.02, "{f}{l}": 0.01,
}
PRIOR_STRENGTH = 2   # the prior counts as this many observed addresses
ALT_WEIGHT = 0.35    # weight of an alternate spelling relative to the primary one
ROLE_LOCALPARTS = {"info", "sales", "hello", "contact", "support", "admin", "team", "office", "hr",
                   "jobs", "careers", "press", "billing", "marketing", "help", "noreply", "no-reply"}
DISPOSABLE = {"mailinator.com", "guerrillamail.com", "10minutemail.com", "yopmail.com", "trashmail.com",
              "tempmail.com", "sharklasers.com", "getnada.com", "throwawaymail.com"}
FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com",
             "proton.me", "protonmail.com", "aol.com", "gmx.de", "gmx.net", "web.de"}
MX_PROVIDERS = [("google", ("google.com", "googlemail.com")), ("microsoft", ("outlook.com",)),
                ("proofpoint", ("pphosted.com", "ppe-hosted.com")), ("mimecast", ("mimecast.com",)),
                ("barracuda", ("barracudanetworks.com",)), ("symantec", ("messagelabs.com",)),
                ("zoho", ("zoho.com", "zoho.eu"))]
GATEWAYS = {"proofpoint", "mimecast", "barracuda", "symantec"}  # usually accept any recipient, bounce later
HONORIFICS = {"dr", "prof", "mr", "mrs", "ms", "miss", "sir", "jr", "sr", "ii", "iii", "iv",
              "phd", "mba", "md", "cpa", "esq"}
PARTICLES = {"van", "von", "de", "der", "den", "del", "della", "da", "di", "du", "la", "le",
             "bin", "ibn", "al", "el", "st", "ten", "ter", "dos", "das"}
SPECIAL = str.maketrans({"ß": "ss", "ø": "o", "æ": "ae", "œ": "oe", "ł": "l", "đ": "d", "ð": "d", "þ": "th"})
UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})


# --- names ---------------------------------------------------------------------
def ascii_fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower().translate(SPECIAL))
    return "".join(c for c in text if not unicodedata.combining(c))


def _variants(tokens: list[str]) -> list[str]:
    """Spellings of one name part, most likely first. Input tokens are lowercase, may hold accents."""
    out = []
    for fold in (ascii_fold, lambda t: ascii_fold(t.translate(UMLAUTS))):  # müller -> muller, mueller
        parts = [re.sub(r"[^a-z-]", "", fold(t)) for t in tokens]
        pieces = [p for part in parts for p in part.split("-") if p]
        if not pieces:
            continue
        out.append("".join(pieces))                       # annemarie, vanderberg
        if len(tokens) > 1:
            out.append(pieces[-1])                        # van der berg -> berg
        elif len(pieces) > 1:
            out += ["-".join(pieces), pieces[0], pieces[-1]]   # anne-marie, anne, marie
    return list(dict.fromkeys(out))


def parse_name(full_name: str) -> dict:
    """Split a display name into first and last, each with alternate spellings."""
    name = re.sub(r"\(.*?\)|\".*?\"", " ", full_name)            # nicknames
    head, _, tail = name.partition(",")
    tail_tokens = [t for t in re.split(r"[\s,]+", tail.lower()) if t.strip(".") and t.strip(".") not in HONORIFICS]
    name = f"{' '.join(tail_tokens)} {head}" if tail_tokens else head   # "Berg, Zoë" -> "zoë berg"; ", PhD" dropped
    tokens = [t for t in re.split(r"\s+", name.lower().strip()) if t]
    tokens = [t for t in tokens if t.strip(".") not in HONORIFICS]
    # Drop middle initials only: "J. R. Smith" keeps the leading initial as the first name.
    tokens = [t for i, t in enumerate(tokens) if len(t.strip(".")) > 1 or i in (0, len(tokens) - 1)]
    if not tokens:
        return {"first": [], "last": []}
    first, rest = tokens[:1], tokens[1:]
    if not rest:
        return {"first": _variants(first), "last": []}
    particle_at = next((i for i, t in enumerate(rest) if t in PARTICLES), None)
    if particle_at is not None:
        last = _variants(rest[particle_at:])                       # van der berg -> vanderberg, berg
    else:
        last = _variants(rest[-1:])
        if len(rest) > 1:                                          # garcia lopez: either may be used
            last += [v for v in _variants(rest[-2:-1]) + _variants(rest) if v not in last]
    return {"first": _variants(first), "last": last}


def render(pattern: str, first: str, last: str) -> str:
    return pattern.format(first=first, last=last, f=first[:1], l=last[:1])


# --- pattern inference ---------------------------------------------------------------
def infer_pattern(known: list[tuple[str, str]], domain: str) -> tuple[dict, int]:
    """Posterior probability per pattern from (full_name, email) pairs at this domain."""
    counts, n = Counter(), 0
    for full_name, email in known:
        local, _, dom = email.strip().lower().rpartition("@")
        if dom != domain.lower() or local in ROLE_LOCALPARTS:
            continue
        name = parse_name(full_name)
        matched = [p for p in PATTERNS
                   if any(render(p, f, l) == local for f in name["first"] for l in (name["last"] or [""]))
                   and (name["last"] or p == "{first}")]
        if matched:
            n += 1
            for p in matched:                    # "j.doe" for "J Doe" fits two patterns: split the credit
                counts[p] += 1 / len(matched)
    probs = {p: (counts[p] + prior * PRIOR_STRENGTH) / (n + PRIOR_STRENGTH) for p, prior in PATTERNS.items()}
    return probs, n


def permutations(full_name: str, domain: str, probs: dict | None = None, top: int = 5) -> list[dict]:
    """Ranked candidate addresses for a name. Score = pattern probability x spelling weight."""
    probs = probs or PATTERNS
    name = parse_name(full_name)
    best: dict[str, dict] = {}
    for pattern, p in probs.items():
        needs_last = "{last}" in pattern or "{l}" in pattern
        if not name["first"] or (needs_last and not name["last"]):
            continue
        for i, first in enumerate(name["first"]):
            for j, last in enumerate(name["last"] if needs_last else [""]):
                score = p * (1 if i == 0 else ALT_WEIGHT) * (1 if j == 0 else ALT_WEIGHT)
                email = f"{render(pattern, first, last)}@{domain.lower()}"
                if score > best.get(email, {"score": 0})["score"]:
                    best[email] = {"email": email, "pattern": pattern, "score": round(score, 4)}
    return sorted(best.values(), key=lambda c: (-c["score"], c["email"]))[:top]


# --- domain checks -----------------------------------------------------------------
def doh_resolver(name: str, rtype: str, endpoint: str = "https://cloudflare-dns.com/dns-query") -> list[str]:
    """Resolve over DNS-over-HTTPS (free, no key). Only used with --live."""
    req = Request(f"{endpoint}?name={quote(name)}&type={rtype}", headers={"accept": "application/dns-json"})
    with urlopen(req, timeout=10) as resp:
        answers = json.load(resp).get("Answer", [])
    return [a["data"] for a in answers if a.get("type") == {"A": 1, "MX": 15, "TXT": 16}[rtype]]


def check_domain(domain: str, resolver: Callable[[str, str], list[str]]) -> dict:
    """What DNS can tell us about whether mail to this domain can work, and how checkable it is."""
    domain = domain.lower()
    out = {"domain": domain, "mx": [], "provider": None, "accepts_mail": None,
           "catch_all_risk": "unknown", "flags": [], "factor": 0.7}
    if domain in DISPOSABLE:
        out["flags"].append("disposable")
    if domain in FREE_MAIL:
        out["flags"].append("free_mail")       # personal mailbox provider: company patterns do not apply
    try:
        records = resolver(domain, "MX")
    except Exception as exc:                   # DNS trouble is "unknown", never "invalid"
        out["flags"].append(f"dns_error:{type(exc).__name__}")
        return out
    hosts = [(r.split() or [""])[-1].rstrip(".").lower() for r in records]
    out["mx"] = [h for h in hosts if h]
    if not records:
        out.update(accepts_mail=False, factor=0.05, flags=out["flags"] + ["no_mx"])
    elif not out["mx"]:                        # "0 ." is a null MX: the domain says it takes no mail
        out.update(accepts_mail=False, factor=0.0, flags=out["flags"] + ["null_mx"])
    else:
        out.update(accepts_mail=True, factor=1.0)
        out["provider"] = next((name for name, suffixes in MX_PROVIDERS
                                if any(h == s or h.endswith("." + s) for h in out["mx"] for s in suffixes)), "other")
        if out["provider"] in GATEWAYS:
            out["catch_all_risk"] = "high"
    return out


def find(full_name: str, domain: str, known: list[tuple[str, str]], resolver, top: int = 5) -> dict:
    probs, evidence = infer_pattern(known, domain)
    dom = check_domain(domain, resolver)
    # Without a delivered email nothing is certain. Evidence at the domain raises the ceiling.
    ceiling = 0.95 if evidence >= 3 else 0.85 if evidence else 0.6
    if {"free_mail", "disposable"} & set(dom["flags"]):
        return {"name": full_name, "domain": dom, "evidence": evidence, "candidates": []}
    candidates = permutations(full_name, domain, probs, top)
    for c in candidates:
        c["confidence"] = round(min(ceiling, c["score"]) * dom["factor"], 2)
    return {"name": full_name, "domain": dom, "evidence": evidence, "candidates": candidates}


# --- CLI ----------------------------------------------------------------------
def load_known(path) -> list[tuple[str, str]]:
    with open(path, newline="") as fh:
        return [(r["full_name"], r["email"]) for r in csv.DictReader(fh)]


def fixture_resolver(path) -> Callable[[str, str], list[str]]:
    zones = json.loads(Path(path).read_text())
    return lambda name, rtype: zones.get(name, {}).get(rtype, [])


def show(result: dict) -> None:
    d = result["domain"]
    flags = f" flags={','.join(d['flags'])}" if d["flags"] else ""
    print(f"{result['name']}  @{d['domain']}  mx={d['provider'] or '-'}  "
          f"catch_all_risk={d['catch_all_risk']}  known_addresses={result['evidence']}{flags}")
    for c in result["candidates"]:
        print(f"    {c['confidence']:.2f}  {c['email']:<38} {c['pattern']}")
    if not result["candidates"]:
        print("    no guesses: company patterns do not apply to this domain")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    g = sub.add_parser("guess")
    g.add_argument("name")
    g.add_argument("domain")
    g.add_argument("--known", help="CSV with full_name,email columns")
    g.add_argument("--live", action="store_true", help="look up MX records over DNS-over-HTTPS")
    args = parser.parse_args()
    if args.cmd == "demo":
        known, resolver = load_known(DATA / "known_emails.csv"), fixture_resolver(DATA / "dns_fixture.json")
        with open(DATA / "prospects.csv", newline="") as fh:
            for row in csv.DictReader(fh):
                show(find(row["full_name"], row["domain"], known, resolver, top=3))
        return
    known = load_known(args.known) if args.known else []
    resolver = doh_resolver if args.live else (lambda name, rtype: (_ for _ in ()).throw(LookupError("offline")))
    show(find(args.name, args.domain, known, resolver))


if __name__ == "__main__":
    main()
