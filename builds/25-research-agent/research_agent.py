"""Research Agent.

Build an account brief from public sources (annual report, podcast transcript,
careers page) where every statement is backed by a verbatim quote. Claims come
from a pluggable generator: a rule-based extractor by default, an LLM if you
pass one. Either way a verifier rejects anything whose quote is not in the
source, whose numbers do not match, or whose source is stale.

    python3 research_agent.py demo
"""
from __future__ import annotations

import argparse
import html
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

MAX_AGE_DAYS = {"10-K": 400, "podcast": 270, "careers": 45, "press": 180, "default": 365}
MIN_QUOTE_WORDS = 5
MIN_SUPPORT = 0.5          # share of the claim's content words that must appear in its quote
MAX_PER_CATEGORY_PER_SOURCE = 2
CATEGORIES = {  # checked in order; a sentence gets the first category it matches
    "priority": r"\b(we (plan|intend|expect|aim) to|we are (investing|building|expanding|focused)|"
                r"our (top )?(priority|priorities|strategy|focus) (is|are)|we will)\b",
    "pain": r"\b(challeng\w+|struggl\w+|manual(ly)?|bottleneck\w*|spreadsheets?|too slow|hard to|difficult\w*|"
            r"depend\w* on a (small|limited))\b",
    "hiring": r"\b(we('re| are) hiring|open roles?|join (our|the) team|you will (own|build|lead))\b",
    "metric": r"(\$\s?\d|\d\s?%|\b\d[\d,]*\s+(customers|employees|reps|countries|accounts)\b)",
}
TITLES = {"priority": "Stated priorities", "pain": "Admitted pains", "hiring": "Hiring signals", "metric": "Numbers"}
STOPWORDS = set("the a an and or of to in on for with is are was were be been it its their our we they that this "
                "as at by from has have had will not but into about over more than them which who what".split())
SENTENCE_END = re.compile(r"(?<!Mr\.)(?<!Ms\.)(?<!Dr\.)(?<!Inc\.)(?<=[.!?])\s+(?=[A-Z\"'])")


@dataclass
class Source:
    id: str
    type: str
    title: str
    url: str
    published: date
    text: str


@dataclass
class Claim:
    text: str
    quote: str
    source_id: str
    category: str = "priority"


def canon(text: str) -> str:
    """Normalize for quote matching: straight quotes, single spaces, case-insensitive."""
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().casefold()


def to_text(raw: str) -> str:
    """Strip markup but keep block boundaries as newlines, so a heading never fuses with a paragraph."""
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    raw = re.sub(r"(?i)</(p|div|li|h[1-6]|title|tr|section)>|<br\s*/?>", "\n", raw)
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s*\n\s*", "\n", re.sub(r"[ \t]+", " ", text)).strip()


def sentences(text: str) -> list[str]:
    out = []
    for block in text.split("\n"):
        for s in SENTENCE_END.split(block):
            s = re.sub(r"^[A-Z][\w .]{0,24}:\s+", "", s.strip())  # drop "Guest: " speaker labels
            if s:
                out.append(s)
    return out


def numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def content_words(text: str) -> set[str]:
    # crude stemming: the first six letters, so "expanding" supports "expansion"
    return {w[:6] for w in re.findall(r"[a-z][a-z'-]+", text.casefold()) if w not in STOPWORDS and len(w) > 2}


def gather(manifest: list[dict], fetch: Callable[[str], str]) -> tuple[list[Source], list[dict]]:
    sources, skipped = [], []
    for m in manifest:
        try:
            text = to_text(fetch(m["url"]))
        except Exception as exc:
            skipped.append({"id": m["id"], "reason": f"fetch failed: {type(exc).__name__}"})
            continue
        if len(text.split()) < 20:
            skipped.append({"id": m["id"], "reason": "too little text (blocked page or empty transcript?)"})
            continue
        sources.append(Source(m["id"], m["type"], m["title"], m["url"], date.fromisoformat(m["published"]), text))
    return sources, skipped


def rule_based_claims(sources: list[Source]) -> list[Claim]:
    """Extractive baseline: the claim is the sentence itself, so it cannot drift from its quote."""
    claims = []
    for src in sources:
        counts: dict[str, int] = {}
        for sentence in sentences(src.text):
            if not 6 <= len(sentence.split()) <= 60:
                continue
            category = next((c for c, pat in CATEGORIES.items() if re.search(pat, sentence, re.I)), None)
            if category and counts.get(category, 0) < MAX_PER_CATEGORY_PER_SOURCE:
                counts[category] = counts.get(category, 0) + 1
                claims.append(Claim(sentence, sentence, src.id, category))
    return claims


def verify(claim: Claim, sources: dict[str, Source], today: date) -> list[str]:
    """Returns the reasons to reject the claim. Empty list means it may enter the brief."""
    src = sources.get(claim.source_id)
    if src is None:
        return ["unknown_source"]
    reasons = []
    if len(claim.quote.split()) < MIN_QUOTE_WORDS:
        reasons.append("quote_too_short")
    if canon(claim.quote) not in canon(src.text):
        reasons.append("quote_not_in_source")
    missing = numbers(claim.text) - numbers(claim.quote)
    if missing:
        reasons.append("number_not_in_quote: " + ", ".join(sorted(missing)))
    words = content_words(claim.text)
    if words and len(words & content_words(claim.quote)) / len(words) < MIN_SUPPORT:
        reasons.append("claim_not_supported_by_quote")
    age = (today - src.published).days
    if age > MAX_AGE_DAYS.get(src.type, MAX_AGE_DAYS["default"]):
        reasons.append(f"stale_source: {age} days old")
    return reasons


def research(account: str, manifest: list[dict], fetch: Callable[[str], str], today: date,
             generate: Callable[[list[Source]], list[Claim]] = rule_based_claims) -> dict:
    sources, skipped = gather(manifest, fetch)
    by_id = {s.id: s for s in sources}
    accepted, rejected, seen = [], [], set()
    for claim in generate(sources):
        if isinstance(claim, dict):  # LLM output usually arrives as JSON
            claim = Claim(**{k: claim.get(k, "") for k in ("text", "quote", "source_id")},
                          category=claim.get("category", "priority"))
        reasons = verify(claim, by_id, today)
        key = canon(claim.quote)
        if reasons:
            rejected.append({"claim": claim, "reasons": reasons})
        elif key not in seen:
            seen.add(key)
            accepted.append(claim)
    return {"account": account, "today": today, "sources": sources, "skipped": skipped,
            "accepted": accepted, "rejected": rejected}


def render(result: dict) -> str:
    order = [s.id for s in result["sources"] if any(c.source_id == s.id for c in result["accepted"])]
    lines = [f"# Account brief: {result['account']}",
             f"_{result['today']} | {len(result['accepted'])} verified claims from {len(order)} sources, "
             f"{len(result['rejected'])} rejected_", ""]
    for category in [c for c in TITLES if any(a.category == c for a in result["accepted"])] + sorted(
            {a.category for a in result["accepted"]} - set(TITLES)):
        lines.append(f"## {TITLES.get(category, category.title())}")
        for c in (a for a in result["accepted"] if a.category == category):
            ref = order.index(c.source_id) + 1
            lines.append(f"- {c.text} [{ref}]")
            if canon(c.text) != canon(c.quote):
                lines.append(f"  > \"{c.quote}\"")
        lines.append("")
    lines.append("## Sources")
    by_id = {s.id: s for s in result["sources"]}
    lines += [f"[{i}] {by_id[sid].title} ({by_id[sid].type}, {by_id[sid].published}) {by_id[sid].url}"
              for i, sid in enumerate(order, 1)]
    if result["skipped"]:
        lines += ["", "## Not used"] + [f"- {s['id']}: {s['reason']}" for s in result["skipped"]]
    return "\n".join(lines)


def fixture_fetch(folder: Path, manifest: list[dict]) -> Callable[[str], str]:
    files = {m["url"]: folder / m["file"] for m in manifest}
    return lambda url: files[url].read_text()


def demo_llm(sources: list[Source]) -> list[dict]:
    """Stands in for a model call. Two honest claims and four of the ways models go wrong."""
    return [
        {"text": "Plans to double the outbound sales team next fiscal year", "category": "priority",
         "source_id": "10k", "quote": "we plan to double the size of our outbound sales team in fiscal 2027"},
        {"text": "RevOps still reconciles territories manually in spreadsheets", "category": "pain",
         "source_id": "podcast", "quote": "we still reconcile territories by hand in spreadsheets every quarter"},
        {"text": "Recently signed a strategic partnership with Globex", "category": "priority",
         "source_id": "10k", "quote": "we entered into a strategic partnership with Globex in the third quarter"},
        {"text": "Net revenue retention reached 135%", "category": "metric",
         "source_id": "10k", "quote": "Net revenue retention was 112% for the fiscal year"},
        {"text": "The CEO is frustrated with the current CRM vendor and wants to switch", "category": "pain",
         "source_id": "podcast", "quote": "we still reconcile territories by hand in spreadsheets every quarter"},
        {"text": "Opening a new office in Lisbon", "category": "priority",
         "source_id": "old_press", "quote": "Acme will open a new engineering office in Lisbon"},
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    b = sub.add_parser("brief", help="build a brief from a manifest of local source files")
    b.add_argument("manifest", help="JSON list of {id,type,title,url,published,file}")
    b.add_argument("--account", required=True)
    b.add_argument("--today", default=date.today().isoformat())
    args = parser.parse_args()
    if args.cmd == "demo":
        folder, account, today = Path(__file__).parent / "sample_data", "Acme (acme.example)", date(2026, 11, 30)
    else:
        folder, account, today = Path(args.manifest).parent, args.account, date.fromisoformat(args.today)
    manifest = json.loads((folder / "sources.json").read_text() if args.cmd == "demo" else Path(args.manifest).read_text())
    fetch = fixture_fetch(folder, manifest)
    print(render(research(account, manifest, fetch, today)))
    if args.cmd == "demo":
        print("\n--- same sources, claims written by a (simulated) LLM, then verified ---")
        result = research(account, manifest, fetch, today, generate=demo_llm)
        for c in result["accepted"]:
            print(f"  KEPT      {c.text}")
        for r in result["rejected"]:
            print(f"  REJECTED  {r['claim'].text}\n            {'; '.join(r['reasons'])}")


if __name__ == "__main__":
    main()
