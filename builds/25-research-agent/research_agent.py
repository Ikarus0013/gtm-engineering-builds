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
import urllib.request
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
SENTENCE_END = re.compile(r"(?<!Mr\.)(?<!Ms\.)(?<!Dr\.)(?<!Inc\.)(?<!U\.S\.)(?<!vs\.)(?<!Corp\.)(?<!Co\.)(?<!Ltd\.)"
                          r"(?<=[.!?])\s+(?=[A-Z\"'])")
UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
SCALES = {"hundred": 100, "thousand": 1000, "million": 10 ** 6, "billion": 10 ** 9}
NUMBER = r"(?<![\w.])(?:(?:-|minus |negative )(?=\d))?\d[\d,]*(?:\.\d+)?"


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
    raw = raw.replace("<![CDATA[", " ").replace("]]>", " ")
    if re.search(r"&lt;/?(p|div|br|li|h[1-6])\b", raw):  # feed bodies carry escaped HTML
        raw = html.unescape(raw)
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


def spell_out(text: str) -> str:
    """Rewrite number words as digits ("one hundred thirty-five" -> "135") so they cannot dodge the number check.
    A lone "one" is left alone: it is usually a pronoun, not a quantity."""
    words, out, run = re.split(r"(\W+)", text), [], []

    def flush():
        vals = [w.casefold() for w in run if w.strip(" -")]
        if vals and vals != ["one"]:
            total = cur = 0
            for w in vals:
                if w in SCALES and SCALES[w] >= 1000:
                    total, cur = total + max(cur, 1) * SCALES[w], 0
                elif w == "hundred":
                    cur = max(cur, 1) * 100
                else:
                    cur += UNITS.get(w, TENS.get(w, 0))
            out.append(str(total + cur) + (run[-1] if not run[-1].strip(" -") else ""))
        else:
            out.extend(run)
        run.clear()

    for tok in words:
        low = tok.casefold()
        is_num = low in UNITS or low in TENS or low in SCALES
        if is_num or (run and tok in (" ", "-")):
            run.append(tok)
        else:
            flush()
            out.append(tok)
    flush()
    return "".join(out)


def number_list(text: str) -> list[str]:
    """Numbers in reading order, sign kept: "-112%" and "minus 112" are not "112"."""
    text = spell_out(text.replace("\u2212", "-"))
    return [re.sub(r"^(minus |negative )", "-", n.casefold()).replace(",", "") for n in re.findall(NUMBER, text, re.I)]


def numbers(text: str) -> set[str]:
    return set(number_list(text))


def quote_in_source(quote: str, text: str) -> bool:
    """Verbatim match on whole tokens: a quote may not start or stop inside a word or a number."""
    q = canon(quote)
    return bool(q) and re.search(r"(?<![\w$-])" + re.escape(q) + r"(?![\w%]|[.,]\d)", canon(text)) is not None


def is_subsequence(needle: list[str], hay: list[str]) -> bool:
    it = iter(hay)
    return all(n in it for n in needle)


def content_words(text: str) -> set[str]:
    # crude stemming: the first six letters, so "expanding" supports "expansion"
    return {w[:6] for w in re.findall(r"[a-z][a-z'-]+", text.casefold()) if w not in STOPWORDS and len(w) > 2}


def gather(manifest: list[dict], fetch: Callable[[str], str]) -> tuple[list[Source], list[dict]]:
    sources, skipped = [], []
    for m in manifest:
        try:
            published = date.fromisoformat(m["published"])
        except (KeyError, TypeError, ValueError):
            skipped.append({"id": m["id"], "reason": "missing or invalid published date"})
            continue
        try:
            text = to_text(fetch(m["url"]))
        except Exception as exc:
            detail = f": {exc}" if isinstance(exc, FetchRefused) else ""
            skipped.append({"id": m["id"], "reason": f"fetch failed: {type(exc).__name__}{detail}"})
            continue
        if len(text.split()) < 20:
            skipped.append({"id": m["id"], "reason": "too little text (blocked page or empty transcript?)"})
            continue
        sources.append(Source(m["id"], m["type"], m["title"], m["url"], published, text))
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
    words = content_words(claim.text)
    if not words:
        reasons.append("empty_claim")
    if len(claim.quote.split()) < MIN_QUOTE_WORDS:
        reasons.append("quote_too_short")
    if not quote_in_source(claim.quote, src.text):
        reasons.append("quote_not_in_source")
    said, quoted = number_list(claim.text), number_list(claim.quote)
    missing = set(said) - set(quoted)
    if missing:
        reasons.append("number_not_in_quote: " + ", ".join(sorted(missing)))
    elif not is_subsequence(said, quoted):
        reasons.append("numbers_reordered")
    if words and len(words & content_words(claim.quote)) / len(words) < MIN_SUPPORT:
        reasons.append("claim_not_supported_by_quote")
    age = (today - src.published).days
    if age < 0:
        reasons.append("future_dated_source")
    elif age > MAX_AGE_DAYS.get(src.type, MAX_AGE_DAYS["default"]):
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
    silent = [s for s in result["sources"] if s.id not in order]
    if silent:
        lines += ["", "## Read, but no claim passed"] + [f"- {s.title} ({s.type}) {s.url}" for s in silent]
    if result["skipped"]:
        lines += ["", "## Not used"] + [f"- {s['id']}: {s['reason']}" for s in result["skipped"]]
    return "\n".join(lines)


class FetchRefused(Exception):
    """A source we chose not to fetch; the message is shown in the brief's "Not used" list."""


def http_get(url: str, user_agent: str | None, timeout: int = 20) -> str:
    if not url.startswith(("https://", "http://")):
        raise FetchRefused("not an http(s) url")
    if "sec.gov" in url.split("/")[2] and not user_agent:
        raise FetchRefused("sec.gov requires --user-agent with your own contact details")
    req = urllib.request.Request(url, headers={"User-Agent": user_agent or "research-agent-reference-build"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(2_000_000).decode(resp.headers.get_content_charset() or "utf-8", "replace")


def make_fetch(folder: Path, manifest: list[dict], live: bool = False, user_agent: str | None = None,
               get: Callable[[str, str | None], str] = http_get) -> Callable[[str], str]:
    """Local `file` entries are read from disk. Entries without one are fetched only when live=True."""
    files = {m["url"]: folder / m["file"] for m in manifest if m.get("file")}

    def fetch(url: str) -> str:
        if url in files:
            return files[url].read_text()
        if not live:
            raise FetchRefused("no local file; pass --live to fetch the url")
        return get(url, user_agent)
    return fetch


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
    b = sub.add_parser("brief", help="build a brief from a manifest of sources (local files, or urls with --live)")
    b.add_argument("manifest", help="JSON list of {id,type,title,url,published[,file]}")
    b.add_argument("--live", action="store_true", help="fetch manifest entries that have no local file")
    b.add_argument("--user-agent", help="sent with live requests; SEC requires your own name and contact here")
    b.add_argument("--account", required=True)
    b.add_argument("--today", default=date.today().isoformat())
    args = parser.parse_args()
    if args.cmd == "demo":
        folder, account, today = Path(__file__).parent / "sample_data", "Acme (acme.example)", date(2026, 11, 30)
    else:
        folder, account, today = Path(args.manifest).parent, args.account, date.fromisoformat(args.today)
    manifest = json.loads((folder / "sources.json").read_text() if args.cmd == "demo" else Path(args.manifest).read_text())
    fetch = make_fetch(folder, manifest, getattr(args, "live", False), getattr(args, "user_agent", None))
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
