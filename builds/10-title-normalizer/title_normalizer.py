"""Title Normalizer.

Turn free-text job titles into {seniority, function, persona} with rules:
abbreviations, basic multilingual titles, compound titles, and the traps that
break naive keyword matching ("Assistant to the VP", "Sales Engineer").

    python3 title_normalizer.py demo
    python3 title_normalizer.py classify "Sr. Dir, Rev Ops (EMEA)"
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

DATA = Path(__file__).parent / "sample_data"

ABBREV = {
    "vp": "vice president", "svp": "senior vice president", "evp": "executive vice president",
    "avp": "assistant vice president", "sr": "senior", "snr": "senior", "jr": "junior", "mgr": "manager",
    "dir": "director", "ceo": "chief executive officer", "cro": "chief revenue officer",
    "cmo": "chief marketing officer", "cfo": "chief financial officer", "coo": "chief operating officer",
    "cto": "chief technology officer", "cio": "chief information officer", "cso": "chief sales officer",
    "cco": "chief commercial officer", "cpo": "chief product officer", "chro": "chief human resources officer",
    "ciso": "chief information security officer", "md": "managing director", "gm": "general manager",
    "sdr": "sales development representative", "bdr": "business development representative",
    "ae": "account executive", "csm": "customer success manager", "se": "sales engineer",
    "revops": "revenue operations", "rev": "revenue", "ops": "operations", "mktg": "marketing",
    "bd": "business development", "bizdev": "business development", "gtm": "go to market",
    "eng": "engineering", "hr": "human resources", "it": "information technology", "pr": "public relations",
    "cx": "customer experience", "qa": "quality assurance", "ml": "machine learning", "bi": "business intelligence",
}
# Basic non-English titles, matched after accents are folded. Longest phrases first.
TRANSLATE = [
    (r"directeur general|directrice generale|director general|directora general|diretor geral|"
     r"amministratore delegato|geschaftsfuhrer(in)?|geschaeftsfuehrer(in)?|pdg", "chief executive officer"),
    (r"vertriebsleiter(in)?", "head of sales"), (r"marketingleiter(in)?", "head of marketing"),
    (r"personalleiter(in)?", "head of human resources"), (r"leiter(in)?|chef de|jefe de|jefa de|hoofd", "head of"),
    (r"directeur|directrice|directora|diretora?|direttore|direktor(in)?", "director"),
    (r"responsable|responsabile|gerente", "manager"),
    (r"vertrieb|ventes|ventas|vendas|vendite|verkoop|commerciale?|comercial", "sales"),
    (r"mercadeo|mercadotecnia", "marketing"), (r"einkauf|achats|compras|inkoop|acquisti", "procurement"),
    (r"ingenieur|ingenier[oa]|engenheiro", "engineer"), (r"entwickler(in)?", "developer"),
    (r"werkstudent(in)?", "working student"), (r"praktikant(in)?|stagiaire|becari[oa]", "intern"),
]
NOISE = (r"\b(emea|apac|amer|americas|latam|dach|benelux|nordics|uk|usa|us|europe|north america|asia|"
         r"global|worldwide|international|regional|interim|acting)\b")

SENTENCE_WORDS = {"is", "was", "what", "that", "this", "be", "its", "does", "do", "makes", "make"}

# phrase -> function. Longer phrases are matched first and mask their words, so "sales engineer"
# never also counts as "sales". None = mask only (the phrase carries no function).
FUNCTIONS = {
    "admin": ["assistant to", "executive assistant", "personal assistant", "administrative assistant",
              "office manager", "receptionist"],
    "revops": ["revenue operations", "sales operations", "marketing operations", "go to market operations",
               "go to market engineer", "growth engineer", "sales enablement", "revenue enablement",
               "sales strategy", "deal desk", "crm", "salesforce administrator", "revenue systems"],
    "sales_engineering": ["sales engineer", "sales engineering", "solutions engineer", "solution engineer",
                          "solutions consultant", "solutions architect", "presales", "pre sales"],
    "sales": ["sales", "account executive", "business development", "sales development", "revenue",
              "inside sales", "go to market", "account director"],
    "partnerships": ["partnerships", "partnership", "partner", "alliances", "channel"],
    "marketing": ["marketing", "product marketing", "demand generation", "demand gen", "lead generation",
                  "growth", "brand", "content", "communications", "public relations", "seo"],
    "customer_success": ["customer success", "customer experience", "account management", "account manager",
                         "customer support", "customer service", "support", "implementation", "onboarding",
                         "renewals", "professional services"],
    "product": ["product", "product management", "product owner", "user experience", "ux", "design", "designer"],
    "engineering": ["engineering", "engineer", "developer", "software", "devops", "technology", "architect",
                    "quality assurance", "technical"],
    "data": ["data", "analytics", "business intelligence", "data science", "machine learning"],
    "it": ["information technology", "information security", "information", "security", "systems administrator"],
    "finance": ["finance", "financial", "accounting", "accountant", "controller", "treasury"],
    "procurement": ["procurement", "purchasing", "sourcing"],
    "hr": ["human resources", "people operations", "people", "talent", "recruiting", "recruiter", "recruitment"],
    "operations": ["operations", "operating", "supply chain", "logistics", "project manager", "program manager"],
    "legal": ["legal", "counsel", "compliance"],
    "executive": ["chief executive officer", "founder", "owner", "president", "managing director",
                  "general manager", "chief of staff"],
    None: ["vice president"],
}
PHRASES = sorted(((p, fn) for fn, ps in FUNCTIONS.items() for p in ps), key=lambda x: -len(x[0]))

# Roles with "manager"/"executive"/"lead"/"owner" in the name that are individual contributors.
IC_ROLES = ["key account manager", "account manager", "customer success manager", "product marketing manager",
            "product manager", "project manager", "program manager", "partner manager", "community manager",
            "territory manager", "relationship manager", "product owner", "office manager",
            "account executive", "lead generation"]
SENIORITY = [  # first match wins
    (r"\b(assistant to|executive assistant|personal assistant|administrative assistant)\b", "ic"),
    (r"\b(intern|internship|trainee|apprentice|working student|student)\b", "entry"),
    (r"\b(co ?founder|founder|owner|managing partner|proprietor)\b", "founder"),
    (r"\bchief of staff\b", "director"),
    (r"\bchief\b.*\bofficer\b|(?<!vice )\bpresident\b|\bmanaging director\b", "c_level"),
    (r"\b(assistant|associate) vice president\b", "director"),
    (r"\bvice president\b", "vp"),
    (r"\bdirector\b|\bgeneral manager\b", "director"),
    (r"\bhead\b", "head"),
    (r"\blead (engineer|developer|designer|analyst|architect|scientist)\b", "ic"),
    (r"\b(manager|team lead|team leader|lead|supervisor)\b", "manager"),
    (r"\b(ic_role|senior|junior|principal|staff|specialist|representative|executive|engineer|analyst|associate|"
     r"coordinator|consultant|developer|designer|recruiter|administrator|architect|scientist|strategist|"
     r"advisor|accountant|controller|counsel|receptionist)\b", "ic"),
]
DEFAULT_PERSONAS = json.loads((DATA / "personas.json").read_text()) if (DATA / "personas.json").exists() else []


def clean_title(title: str) -> tuple[str, bool]:
    """Lowercase, fold accents, drop noise, expand abbreviations, translate. Returns (text, was_translated)."""
    t = unicodedata.normalize("NFKD", str(title or "").lower().replace("ß", "ss"))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t)                    # (he/him), [contract]
    t = re.split(r"\s(?:@|at)\s", t)[0]                        # "Head of Sales at Acme Engineering"
    t = re.sub(r"\b([a-z])\.", r"\1", t)                       # v.p. -> vp
    t = re.sub(r"[&+/]", " and ", t)
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    toks = t.split()
    # "it" is a pronoun far more often than a department: expand it only when the raw title wrote "IT"
    # or nothing else in the title reads like a sentence.
    keep_it = not re.search(r"\bIT\b", str(title or "")) and bool(set(toks) & SENTENCE_WORDS)
    t = " ".join(tok if (tok == "it" and keep_it) else ABBREV.get(tok, tok) for tok in toks)
    translated = False
    for pattern, english in TRANSLATE:
        t, n = re.subn(rf"\b({pattern})\b", english, t)
        translated = translated or bool(n)
    t = re.sub(NOISE, " ", t)
    return re.sub(r"\s+", " ", t).strip(), translated


def find_functions(text: str) -> list[str]:
    """Functions in order of appearance. Matched phrases are masked so shorter ones cannot re-match."""
    found, work = [], text
    for phrase, fn in PHRASES:
        for m in re.finditer(rf"\b{re.escape(phrase)}\b", work):
            if fn:
                found.append((m.start(), fn))
            work = work[:m.start()] + " " * len(phrase) + work[m.end():]
    ordered = list(dict.fromkeys(fn for _, fn in sorted(found)))
    if "admin" in ordered:                       # "Assistant to the VP of Sales" is not in sales
        return ["admin"]
    if len(ordered) > 1 and "executive" in ordered:   # "Founder and CTO": keep the concrete function too
        ordered.remove("executive")
        ordered.append("executive")
    return ordered


def find_seniority(text: str) -> str | None:
    for role in IC_ROLES:
        text = re.sub(rf"\b{role}\b", "ic_role", text)
    return next((level for pattern, level in SENIORITY if re.search(pattern, text)), None)


def persona_for(seniority: str, functions: list[str], personas: list[dict]) -> str:
    for rule in personas:                        # first matching rule wins
        if (not rule.get("functions") or set(rule["functions"]) & set(functions)) and \
           (not rule.get("seniority") or seniority in rule["seniority"]):
            return rule["persona"]
    return "not_relevant"


def classify(title: str, personas: list[dict] | None = None) -> dict:
    personas = DEFAULT_PERSONAS if personas is None else personas
    clean, translated = clean_title(title)
    functions, seniority = find_functions(clean), find_seniority(clean)
    if functions and seniority:
        confidence = 0.9 if len(functions) == 1 else 0.8
    elif functions:
        seniority, confidence = "ic", 0.6        # "Marketing": a function with no rank is usually an IC
    elif seniority:
        confidence = 0.5
    else:
        confidence = 0.0
    if translated:
        confidence = round(confidence * 0.9, 2)
    return {"raw": title, "clean": clean, "seniority": seniority or "unknown",
            "function": functions[0] if functions else "unknown", "functions": functions,
            "persona": persona_for(seniority, functions, personas) if confidence else "unknown",
            "confidence": confidence}


def coverage_report(results: list[dict]) -> dict:
    n = len(results) or 1
    unmatched = Counter(r["raw"] for r in results if r["confidence"] == 0)
    partial = Counter(r["raw"] for r in results if 0 < r["confidence"] < 0.8)
    return {"titles": len(results),
            "fully_matched": round(sum(r["confidence"] >= 0.8 for r in results) / n, 3),
            "partially_matched": round(sum(0 < r["confidence"] < 0.8 for r in results) / n, 3),
            "unmatched": round(sum(unmatched.values()) / n, 3),
            "by_persona": dict(Counter(r["persona"] for r in results).most_common()),
            "by_seniority": dict(Counter(r["seniority"] for r in results).most_common()),
            "by_function": dict(Counter(r["function"] for r in results).most_common()),
            "top_unmatched": unmatched.most_common(10), "top_partial": partial.most_common(10)}


# --- CLI ----------------------------------------------------------------------
def run_batch(path, column: str, personas: list[dict], out: str | None = None, show: bool = True) -> None:
    with open(path, newline="") as fh:
        reader = csv.DictReader(fh)
        rows, header = list(reader), list(reader.fieldnames or [])
    results = [classify(r[column], personas) for r in rows]
    if show:
        print(f"{'title':<44}{'seniority':<10}{'function':<26}{'persona':<20}conf")
        for r in results:
            extra = f" (+{','.join(r['functions'][1:])})" if len(r["functions"]) > 1 else ""
            print(f"{r['raw'][:42]:<44}{r['seniority']:<10}{r['function'] + extra:<26}{r['persona']:<20}{r['confidence']}")
    rep = coverage_report(results)
    print(f"\n{rep['titles']} titles: {rep['fully_matched']:.0%} fully matched, "
          f"{rep['partially_matched']:.0%} partial, {rep['unmatched']:.0%} unmatched")
    print(f"personas:  {rep['by_persona']}\nseniority: {rep['by_seniority']}")
    print(f"unmatched (add rules for these first): {[t for t, _ in rep['top_unmatched']]}")
    if out:
        with open(out, "w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header + ["seniority", "function", "functions", "persona", "title_confidence"])
            for row, r in zip(rows, results):
                writer.writerow([row.get(h, "") for h in header] + [r["seniority"], r["function"], "|".join(r["functions"]),
                                                      r["persona"], r["confidence"]])
        print(f"wrote {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    c = sub.add_parser("classify")
    c.add_argument("title")
    b = sub.add_parser("batch")
    b.add_argument("csv")
    b.add_argument("--column", default="title")
    b.add_argument("--personas", default=str(DATA / "personas.json"))
    b.add_argument("--out")
    args = parser.parse_args()
    if args.cmd == "demo":
        run_batch(DATA / "titles.csv", "title", DEFAULT_PERSONAS)
    elif args.cmd == "classify":
        print(json.dumps(classify(args.title), indent=2))
    else:
        run_batch(args.csv, args.column, json.loads(Path(args.personas).read_text()), args.out, show=False)


if __name__ == "__main__":
    main()
