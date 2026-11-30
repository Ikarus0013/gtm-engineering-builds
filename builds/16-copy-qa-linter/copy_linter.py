"""Copy QA Linter.

Lint an outbound sequence before anyone receives it: broken or empty merge
tags, spintax syntax, length and reading level, links, hype phrasing, and the
compliance basics (a way to opt out, a postal address, an honest subject).
Exit code 1 on errors, so it can gate a send in CI.

    python3 copy_linter.py demo
    python3 copy_linter.py lint sequence.json --contacts contacts.csv [--strict]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

MERGE_RE = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*(?:\|([^{}]*))?\}\}")
FOREIGN_TAG_RE = re.compile(r"\[\[?\s*(?:first|last|full|company|your|insert|name)[^\]\n]{0,25}\]\]?|"
                            r"%[A-Z_]{3,30}%|<<[^>\n]{2,30}>>|\*\|[A-Z_]+\|\*", re.I)
URL_RE = re.compile(r"https?://[^\s<>\"')]+")
SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "rebrand.ly", "is.gd", "buff.ly"}
HYPE = ["act now", "limited time", "100% free", "risk-free", "risk free", "guarantee", "no obligation",
        "click here", "once in a lifetime", "double your", "earn money", "winner", "urgent",
        "don't miss out", "last chance", "special promotion", "no cost", "$$$"]
OPT_OUT_RE = re.compile(r"unsubscribe|opt[ -]?out|stop (hearing|receiving)|(don'?t|do not|no longer) want to "
                        r"(hear|receive)|reply (with )?[\"']?(stop|no)\b|won'?t (e-?mail|contact|write) (you )?again", re.I)
# A street address: number, one to four capitalised name words, a street type. The capitals matter:
# "worth 15 minutes to see if there is a better way" is not an address.
ADDRESS_RE = re.compile(r"\b(?i:p\.?o\.? box) \d+|"
                        r"\b\d{1,5}[A-Za-z]?,? (?:[A-Z0-9][\w.'-]*,? ){1,4}(?i:street|st|avenue|ave|road|rd|boulevard|"
                        r"blvd|drive|dr|lane|ln|way|square|plaza|parkway|pkwy|court|ct|place|pl|highway|hwy)\b|"
                        r"\b[A-Z][\w.'-]*(?i:straat|laan|weg|straße|strasse|platz|gracht|plein|kade|singel|allee|gasse)"
                        r" \d{1,5}|"
                        r"\b\d{1,5},? (?i:rue|avenue|boulevard|chemin|via|calle|avenida|rua|piazza) [A-Za-z]")
VARIANT_CAP = 50  # spintax variants checked per step; beyond this the linter says so
LIMITS = {"subject_chars": 60, "body_words": 150, "body_words_min": 20, "grade": 10, "links": 2, "exclaims": 2}
SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}


@dataclass
class Issue:
    step: int        # 1-based step number
    field: str       # subject | body
    severity: str    # error | warn | info
    code: str
    message: str


# --- spintax and merge tags ----------------------------------------------------
def _expand(text: str, limit: int) -> list[str]:
    m = re.search(r"\{([^{}]*\|[^{}]*)\}", text)  # an innermost group
    if not m:
        return [text]
    out: list[str] = []
    for option in m.group(1).split("|"):
        for variant in _expand(text[:m.start()] + option + text[m.end():], limit):
            if variant not in out:
                out.append(variant)
            if len(out) >= limit:
                return out
    return out


def expand(text: str, limit: int = 200) -> list[str]:
    """Every variant of a spintax string, capped at `limit`. Merge tags are left untouched."""
    tags: list[str] = []

    def stash(m: re.Match) -> str:
        tags.append(m.group(0))
        return f"\x00{len(tags) - 1}\x00"

    variants = _expand(MERGE_RE.sub(stash, text), limit)
    return [re.sub(r"\x00(\d+)\x00", lambda m: tags[int(m.group(1))], v) for v in variants]


def render(text: str, values: dict, variant: int = 0) -> str:
    """Fill merge tags from `values` (fallback when empty) and pick one spintax variant."""
    filled = MERGE_RE.sub(lambda m: str(values.get(m.group(1)) or m.group(2) or "").strip(), text)
    variants = expand(filled)
    return variants[variant % len(variants)]


def check_tags(step: int, fld: str, text: str, contacts: list[dict], sender: dict) -> list[Issue]:
    issues = []

    def add(severity: str, code: str, message: str) -> None:
        issues.append(Issue(step, fld, severity, code, message))

    known = set(sender) | (set(contacts[0]) if contacts else set())
    for m in MERGE_RE.finditer(text):
        name, fallback = m.group(1), m.group(2)
        if name not in known:
            add("error", "merge-unknown", f"{m.group(0)} is not a column in the contact data")
            continue
        empty = sum(1 for c in contacts if not str({**sender, **c}.get(name) or "").strip())
        if empty and fallback is None:
            sample = next(c for c in contacts if not str({**sender, **c}.get(name) or "").strip())
            start = max(0, m.start() - 12)
            shown = " ".join(render(text[start:m.end() + 12], {**sender, **sample}).split())
            add("error", "merge-empty", f"{{{{{name}}}}} is empty for {empty} of {len(contacts)} contacts and "
                                        f"has no fallback; they would see \"{shown}\"")
        elif fallback is not None and not fallback.strip():
            add("warn", "merge-blank-fallback", f"{m.group(0)} has an empty fallback")
    rest = MERGE_RE.sub("", text)
    if "{{" in rest or "}}" in rest:
        snippet = re.search(r".{0,15}(\{\{|\}\}).{0,15}", rest, re.S).group(0).strip()
        add("error", "merge-malformed", f"malformed merge tag near \"{snippet}\"")
        return issues  # brace checks below would only repeat the same mistake
    for m in FOREIGN_TAG_RE.finditer(rest):
        add("error", "merge-foreign", f"{m.group(0)} looks like a placeholder from another tool and will be sent as is")
    depth = 0
    for ch in rest:
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            break
    if depth != 0:
        add("error", "spintax-unbalanced", "unbalanced { } in spintax")
    else:
        for m in re.finditer(r"\{([^{}]*)\}", rest):
            options = m.group(1).split("|")
            if len(options) == 1:
                kind = "error" if re.fullmatch(r"\s*[A-Za-z_]\w*\s*", options[0]) else "warn"
                add(kind, "spintax-single", f"{m.group(0)} has one option: a merge tag needs double braces")
            elif any(not o.strip() for o in options):
                add("warn", "spintax-empty-option", f"{m.group(0)} has an empty option")
    return issues


# --- content -------------------------------------------------------------------
def syllables(word: str) -> int:
    word = re.sub(r"[^a-z]", "", word.lower())
    count = len(re.findall(r"[aeiouy]+", word))
    if word.endswith("e") and not word.endswith(("le", "ee")) and count > 1:
        count -= 1
    return max(1, count)


def reading_grade(text: str) -> float:
    """Flesch-Kincaid grade level. Rough, but it catches long sentences and long words."""
    words = re.findall(r"[A-Za-z']+", text)
    sentences = max(1, len(re.findall(r"[.!?]+(\s|$)", text)))
    if not words:
        return 0.0
    return round(0.39 * len(words) / sentences + 11.8 * sum(map(syllables, words)) / len(words) - 15.59, 1)


def check_content(step: int, subject: str, body: str, footer: str) -> list[Issue]:
    issues = []

    def add(fld: str, severity: str, code: str, message: str) -> None:
        issues.append(Issue(step, fld, severity, code, message))

    if not subject.strip():
        add("subject", "error", "subject-empty", "subject is empty")
    if len(subject) > LIMITS["subject_chars"]:
        add("subject", "warn", "subject-long", f"{len(subject)} characters; most clients cut off after {LIMITS['subject_chars']}")
    if step == 1 and re.match(r"\s*(re|fwd?)\s*:", subject, re.I):
        add("subject", "error", "subject-fake-thread", "first email pretends to be a reply or forward: deceptive subject line")
    if len(re.sub(r"[^A-Za-z]", "", subject)) > 3 and subject.upper() == subject:
        add("subject", "warn", "subject-caps", "subject is all capitals")
    if "!" in subject:
        add("subject", "warn", "subject-exclaim", "exclamation mark in subject")

    words = len(re.findall(r"\S+", re.sub(r"<[^>]+>", " ", body)))
    if words > LIMITS["body_words"]:
        add("body", "warn", "body-long", f"{words} words; aim for under {LIMITS['body_words']}")
    elif words < LIMITS["body_words_min"]:
        add("body", "info", "body-short", f"only {words} words")
    grade = reading_grade(re.sub(r"<[^>]+>|https?://\S+", " ", body))
    if grade > LIMITS["grade"]:
        add("body", "warn", "reading-level", f"reading grade {grade}; aim for {LIMITS['grade']} or lower (shorter sentences, plainer words)")

    urls = URL_RE.findall(body)
    if len(urls) > LIMITS["links"]:
        add("body", "warn", "links-many", f"{len(urls)} links; keep it to {LIMITS['links']} or fewer")
    for url in urls:
        if urlparse(url).netloc.lower().removeprefix("www.") in SHORTENERS:
            add("body", "warn", "link-shortener", f"{url} hides its destination; link to the real page")
    for href, shown in re.findall(r"<a[^>]+href=[\"']([^\"']+)[\"'][^>]*>\s*(https?://[^<\s]+|www\.[^<\s]+)\s*</a>", body, re.I):
        shown_host = urlparse(shown if "//" in shown else "//" + shown).netloc.lower().removeprefix("www.")
        if shown_host != urlparse(href).netloc.lower().removeprefix("www."):
            add("body", "error", "link-mismatch", f"link text shows {shown_host} but goes to {urlparse(href).netloc}")
    if re.search(r"<img[^>]*\b(width|height)=[\"']?1[\"']?[\s/>]", body, re.I):
        add("body", "info", "tracking-pixel", "open-tracking pixel: opens are unreliable and tracking may need disclosure")

    text = f"{subject}\n{body}".lower()
    hits = [p for p in HYPE if p in text]
    if hits:
        add("body", "warn", "hype", "pressure or hype phrasing: " + ", ".join(hits))
    shouting = re.findall(r"\b[A-Z]{4,}\b", body)
    if len(shouting) >= 2:
        add("body", "warn", "caps", "words in capitals: " + ", ".join(sorted(set(shouting))))
    if "!!" in body or body.count("!") > LIMITS["exclaims"]:
        add("body", "warn", "exclaim", f"{body.count('!')} exclamation marks")

    full = f"{body}\n{footer}"
    if not OPT_OUT_RE.search(full):
        add("body", "error", "no-opt-out", "no way to opt out: add an unsubscribe link or a plain 'reply and I won't write again'")
    if not ADDRESS_RE.search(full):
        add("body", "error", "no-postal-address", "no physical postal address in body or footer (required by CAN-SPAM)")
    return issues


def lint(sequence: dict, contacts: list[dict]) -> list[Issue]:
    steps = sequence.get("steps") or []
    if not steps:
        return [Issue(0, "body", "error", "no-steps", "sequence has no steps")]
    sender = sequence.get("sender", {})
    footer_raw = sequence.get("footer", "")
    sample = {**sender, **(contacts[0] if contacts else {})}
    fill = lambda text: MERGE_RE.sub(lambda m: str(sample.get(m.group(1)) or m.group(2) or "").strip(), text)
    issues: list[Issue] = []
    for i, step in enumerate(steps, start=1):
        for fld in ("subject", "body"):
            issues += check_tags(i, fld, step.get(fld, ""), contacts, sender)
        issues += [Issue(i, "body", x.severity, x.code, "footer: " + x.message)
                   for x in check_tags(i, "body", footer_raw, contacts, sender)]
        # Every spintax variant is a different email: a clean first option must not hide a bad second one.
        subjects = expand(fill(step.get("subject", "")), VARIANT_CAP + 1)
        bodies = expand(fill(step.get("body", "")), VARIANT_CAP + 1)
        footers = expand(fill(footer_raw), VARIANT_CAP + 1)
        total = max(len(subjects), len(bodies), len(footers))
        checked = min(total, VARIANT_CAP)
        seen: dict[tuple, list] = {}
        for v in range(checked):
            for x in check_content(i, subjects[v % len(subjects)], bodies[v % len(bodies)], footers[v % len(footers)]):
                seen.setdefault((x.field, x.code), [x, 0])[1] += 1
        for x, count in seen.values():
            if count < checked:
                x.message += f" (in {count} of {checked} variants)"
            issues.append(x)
        if total > VARIANT_CAP:
            issues.append(Issue(i, "body", "info", "variants-capped",
                                f"more than {VARIANT_CAP} spintax variants; only the first {VARIANT_CAP} were checked"))
    return sorted(issues, key=lambda x: (x.step, SEVERITY_ORDER[x.severity]))


def report(name: str, sequence: dict, issues: list[Issue]) -> str:
    lines = [f"{name}: {sum(i.severity == 'error' for i in issues)} errors, "
             f"{sum(i.severity == 'warn' for i in issues)} warnings"]
    lines += [f"  [{i.severity:<5}] {i.code:<20} {i.message}" for i in issues if i.step == 0]
    for n, step in enumerate(sequence.get("steps") or [], start=1):
        variants = len(expand(MERGE_RE.sub("x", step.get("body", ""))))
        lines.append(f"  step {n}: {variants} body variant{'s' if variants != 1 else ''}")
        lines += [f"    [{i.severity:<5}] {i.field:<7} {i.code:<20} {i.message}" for i in issues if i.step == n]
    return "\n".join(lines)


def load(seq_path: str, contacts_path: str) -> tuple[dict, list[dict]]:
    with open(contacts_path, newline="") as fh:
        return json.loads(Path(seq_path).read_text()), list(csv.DictReader(fh))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    li = sub.add_parser("lint")
    li.add_argument("sequence")
    li.add_argument("--contacts", required=True)
    li.add_argument("--strict", action="store_true", help="warnings also fail")
    args = parser.parse_args()
    data = Path(__file__).parent / "sample_data"
    if args.cmd == "demo":
        for name in ("bad_sequence.json", "good_sequence.json"):
            sequence, contacts = load(str(data / name), str(data / "contacts.csv"))
            print(report(name, sequence, lint(sequence, contacts)), end="\n\n")
        step = sequence["steps"][0]
        values = {**sequence.get("sender", {}), **contacts[1]}
        print("preview of good_sequence step 1 for a contact with no first name:\n")
        print("Subject:", render(step["subject"], values))
        print(render(step["body"] + "\n\n" + sequence["footer"], values))
        return 0
    sequence, contacts = load(args.sequence, args.contacts)
    issues = lint(sequence, contacts)
    print(report(args.sequence, sequence, issues))
    failing = {"error", "warn"} if args.strict else {"error"}
    return 1 if any(i.severity in failing for i in issues) else 0


if __name__ == "__main__":
    raise SystemExit(main())
