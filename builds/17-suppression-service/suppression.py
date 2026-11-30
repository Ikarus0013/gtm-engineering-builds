"""Suppression Service.

One source of truth for who must not be contacted. Entries exist at email,
domain and account level, each with a reason, a channel scope and an optional
expiry. Values are normalised and stored as SHA-256 hashes, so the list can be
kept after a deletion request and shared without handing over addresses.
Every change is written to an audit log.

    python3 suppression.py demo
    python3 suppression.py check send_list.csv --db suppression.db --channel email
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
from pathlib import Path

# reason -> (default scope, default expiry in days or None for permanent, removable without force)
REASONS = {
    "unsubscribed": ("all", None, False),
    "complaint": ("all", None, False),
    "legal_dnc": ("all", None, False),
    "gdpr_erasure": ("all", None, False),
    "bounced": ("email", None, True),
    "customer": ("all", None, True),
    "competitor": ("all", None, True),
    "not_now": ("all", 90, True),
    "manual": ("all", None, True),
}
SCOPES = ("all", "email", "call", "linkedin")
KINDS = ("email", "domain", "account")
FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com",
             "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "gmx.de", "web.de"}
# A short built-in list. Production should load the full Public Suffix List (publicsuffix.org).
PUBLIC_SUFFIXES = {"co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "com.au", "net.au", "org.au", "co.nz", "co.jp",
                   "co.in", "co.za", "co.kr", "com.br", "com.mx", "com.ar", "com.sg", "com.cn", "com.tr", "com.hk",
                   "github.io", "herokuapp.com", "vercel.app", "netlify.app", "pages.dev", "web.app"}
DAY = 86400


def normalize(kind: str, value: str) -> str:
    """Canonical form, so Ada.Quill+news@Acme.example and ada.quill@acme.example are one person."""
    value = str(value).strip().lower()
    if kind == "email":
        local, _, domain = value.rpartition("@")
        local = local.split("+", 1)[0]
        domain = "gmail.com" if domain == "googlemail.com" else domain
        if domain == "gmail.com":
            local = local.replace(".", "")
        return f"{local}@{domain}"
    if kind == "domain":
        value = value.rpartition("@")[2]
        value = re.sub(r"^[a-z]+://", "", value).split("/")[0].split(":")[0]
        return value.removeprefix("www.").rstrip(".")
    return value


def digest(kind: str, value: str, pepper: str = "") -> str:
    message = f"{kind}:{normalize(kind, value)}".encode()
    if pepper:  # a shared secret makes the hashes useless to anyone without it
        return hmac.new(pepper.encode(), message, hashlib.sha256).hexdigest()
    return hashlib.sha256(message).hexdigest()


def hint(kind: str, value: str, reason: str) -> str:
    """A masked reminder for humans reading the list. Nothing at all for erasure requests."""
    if reason == "gdpr_erasure":
        return ""
    norm = normalize(kind, value)
    if kind == "email":
        local, _, domain = norm.partition("@")
        return f"{local[:1] if len(local) > 2 else ''}***@{domain}"   # never the whole local part
    return norm


def parent_domains(domain: str) -> list[str]:
    """mail.eu.acme.example -> itself, eu.acme.example, acme.example."""
    labels = domain.split(".")
    return [".".join(labels[i:]) for i in range(max(1, len(labels) - 1))]


class SuppressionList:
    def __init__(self, db_path: str = ":memory:", pepper: str = "", now=time.time):
        self.pepper, self.now = pepper, now
        self.db = sqlite3.connect(db_path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS entries (kind TEXT, hash TEXT, reason TEXT, scope TEXT, source TEXT,
                created_at REAL, expires_at REAL, hint TEXT, PRIMARY KEY (kind, hash, reason));
            CREATE TABLE IF NOT EXISTS audit (ts REAL, actor TEXT, action TEXT, kind TEXT, hash TEXT,
                reason TEXT, detail TEXT);
        """)

    def _audit(self, actor: str, action: str, kind: str = "", hash_: str = "", reason: str = "", detail: str = "") -> None:
        self.db.execute("INSERT INTO audit VALUES (?,?,?,?,?,?,?)",
                        (self.now(), actor, action, kind, hash_, reason, detail))

    def add(self, kind: str, value: str, reason: str, actor: str, source: str = "",
            scope: str | None = None, expires_days: float | None = None, force: bool = False) -> str:
        if kind not in KINDS or reason not in REASONS:
            raise ValueError(f"unknown kind or reason: {kind}, {reason}")
        default_scope, default_days, removable = REASONS[reason]
        scope = scope or default_scope
        if scope not in SCOPES:
            raise ValueError(f"unknown scope: {scope}")
        if not removable and not force and (scope != default_scope or expires_days is not None):
            raise PermissionError(f"'{reason}' entries are permanent and cover every channel; "
                                  "narrowing the scope or adding an expiry needs force=True")
        if kind == "domain":
            domain = normalize(kind, value)
            if domain in FREE_MAIL:
                raise ValueError(f"refusing to suppress the free-mail domain {domain}: "
                                 "it would block every address there. Suppress the email instead")
            if "." not in domain or domain in PUBLIC_SUFFIXES:
                raise ValueError(f"refusing to suppress {domain!r}: it is a public suffix, not one organisation")
        days = expires_days if expires_days is not None else default_days
        expires = self.now() + days * DAY if days else None
        h = digest(kind, value, self.pepper)
        old = self.db.execute("SELECT scope, expires_at, created_at FROM entries WHERE kind=? AND hash=? AND reason=?",
                              (kind, h, reason)).fetchone()
        created = self.now()
        if old and not force:      # re-adding may only widen an entry, never weaken it
            scope = scope if scope == old[0] else "all"
            expires = None if (expires is None or old[1] is None) else max(expires, old[1])
            created = old[2]
        erased = reason == "gdpr_erasure" or self.db.execute(
            "SELECT 1 FROM entries WHERE kind=? AND hash=? AND reason='gdpr_erasure'", (kind, h)).fetchone()
        self.db.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?,?,?)",
                        (kind, h, reason, scope, source, created, expires, "" if erased else hint(kind, value, reason)))
        if erased:                 # an erasure request also wipes the masked hint on every other entry
            self.db.execute("UPDATE entries SET hint='' WHERE kind=? AND hash=?", (kind, h))
        self._audit(actor, "add_forced" if force else "add", kind, h, reason,
                    f"scope={scope} expires_days={days} source={source}")
        self.db.commit()
        return h

    def remove(self, kind: str, value: str, reason: str, actor: str, force: bool = False) -> bool:
        if reason not in REASONS:
            raise ValueError(f"unknown reason: {reason}")
        if not REASONS[reason][2] and not force:
            raise PermissionError(f"'{reason}' entries are permanent; removing one needs force=True and a named actor")
        h = digest(kind, value, self.pepper)
        removed = self.db.execute("DELETE FROM entries WHERE kind=? AND hash=? AND reason=?",
                                  (kind, h, reason)).rowcount > 0
        self._audit(actor, "remove_forced" if force else "remove", kind, h, reason, f"removed={removed}")
        self.db.commit()
        return removed

    def check(self, contact: dict, channel: str = "email") -> list[dict]:
        """Every live entry that blocks this contact on this channel. Empty list = clear to contact."""
        channel = str(channel).strip().lower()
        if channel not in SCOPES[1:]:      # a typo here would silently skip channel-scoped entries
            raise ValueError(f"unknown channel: {channel}; use one of {SCOPES[1:]}")
        keys = []
        domains = set()
        if contact.get("email"):
            keys.append(("email", digest("email", contact["email"], self.pepper)))
            domains.add(normalize("domain", contact["email"]))
        if contact.get("domain"):
            domains.add(normalize("domain", contact["domain"]))
        for d in sorted(domains):
            keys += [("domain", digest("domain", parent, self.pepper)) for parent in parent_domains(d)]
        if contact.get("account_id"):
            keys.append(("account", digest("account", contact["account_id"], self.pepper)))
        blocks = []
        for kind, h in dict.fromkeys(keys):
            for reason, scope, expires in self.db.execute(
                    "SELECT reason, scope, expires_at FROM entries WHERE kind=? AND hash=? "
                    "AND (expires_at IS NULL OR expires_at > ?) AND scope IN ('all', ?)",
                    (kind, h, self.now(), channel)):
                blocks.append({"level": kind, "reason": reason, "scope": scope, "expires_at": expires})
        return blocks

    def check_list(self, rows: list[dict], channel: str = "email", actor: str = "system"):
        """Split a send list into (sendable rows, [(row, blocks)])."""
        sendable, blocked = [], []
        for row in rows:
            blocks = self.check(row, channel)
            if blocks:
                blocked.append((row, blocks))
            else:
                sendable.append(row)
        self._audit(actor, "bulk_check", detail=f"channel={channel} rows={len(rows)} blocked={len(blocked)}")
        self.db.commit()
        return sendable, blocked

    def export(self, actor: str) -> list[dict]:
        """Hash-only export of live entries: safe to hand to an agency or another tool."""
        rows = self.db.execute("SELECT kind, hash, reason, scope, expires_at FROM entries "
                               "WHERE expires_at IS NULL OR expires_at > ? ORDER BY kind, hash", (self.now(),))
        out = [dict(zip(("kind", "hash", "reason", "scope", "expires_at"), r)) for r in rows]
        self._audit(actor, "export", detail=f"entries={len(out)}")
        self.db.commit()
        return out

    def import_hashed(self, entries: list[dict], actor: str, source: str) -> int:
        """Merge someone else's hashed export. Only matches if both sides use the same pepper."""
        added = 0
        for e in entries:
            if e.get("kind") not in KINDS or e.get("reason") not in REASONS or e.get("scope", "all") not in SCOPES \
                    or not re.fullmatch(r"[0-9a-f]{64}", str(e.get("hash", ""))):
                continue
            added += self.db.execute("INSERT OR IGNORE INTO entries VALUES (?,?,?,?,?,?,?,?)", (
                e["kind"], e["hash"], e["reason"], e.get("scope", "all"), source, self.now(),
                e.get("expires_at"), "")).rowcount
        self._audit(actor, "import", detail=f"source={source} offered={len(entries)} added={added}")
        self.db.commit()
        return added

    def purge_expired(self, actor: str = "system") -> int:
        n = self.db.execute("DELETE FROM entries WHERE expires_at IS NOT NULL AND expires_at <= ?",
                            (self.now(),)).rowcount
        self._audit(actor, "purge_expired", detail=f"deleted={n}")
        self.db.commit()
        return n

    def load_csv(self, path: str, actor: str) -> int:
        """Columns: kind,value,reason,source[,scope,expires_days]."""
        with open(path, newline="") as fh:
            rows = list(csv.DictReader(fh))
        for r in rows:
            self.add(r["kind"], r["value"], r["reason"], actor, r.get("source", ""), r.get("scope") or None,
                     float(r["expires_days"]) if r.get("expires_days") else None)
        return len(rows)

    def stats(self) -> dict:
        return dict(self.db.execute("SELECT reason, COUNT(*) FROM entries GROUP BY reason ORDER BY reason"))


def read_rows(path: str) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def print_check(sup: SuppressionList, rows: list[dict], channel: str) -> int:
    sendable, blocked = sup.check_list(rows, channel)
    print(f"channel={channel}: {len(sendable)} clear, {len(blocked)} blocked of {len(rows)}")
    for row, blocks in blocked:
        why = ", ".join(f"{b['reason']} ({b['level']})" for b in blocks)
        print(f"  blocked {row.get('email') or row.get('domain'):<34} {why}")
    return len(blocked)


def demo() -> None:
    data = Path(__file__).parent / "sample_data"
    clock = [1796000000.0]  # fixed start time so the demo is reproducible
    sup = SuppressionList(now=lambda: clock[0])
    print(f"loaded {sup.load_csv(str(data / 'suppressions.csv'), actor='import-job')} entries: {sup.stats()}\n")
    rows = read_rows(str(data / "send_list.csv"))
    print_check(sup, rows, "email")
    print()
    print_check(sup, rows, "call")
    clock[0] += 91 * DAY
    print("\n91 days later ('not_now' entries have expired):")
    print_check(sup, rows, "email")
    print("\nguards:")
    for label, action in (
            ("remove an unsubscribe", lambda: sup.remove("email", "quinn.adler@pied.example", "unsubscribed", "maya")),
            ("suppress gmail.com", lambda: sup.add("domain", "gmail.com", "competitor", "maya"))):
        try:
            action()
        except (PermissionError, ValueError) as exc:
            print(f"  {label}: refused. {exc}")
    exported = sup.export(actor="maya")
    print(f"\nexport ({len(exported)} entries, hashes only), first entry:\n  {json.dumps(exported[0])}")
    print("\naudit log (last 5):")
    for ts, actor, action, kind, h, reason, detail in sup.db.execute(
            "SELECT * FROM audit ORDER BY rowid DESC LIMIT 5").fetchall()[::-1]:
        print(f"  {time.strftime('%Y-%m-%d', time.gmtime(ts))} {actor:<10} {action:<13} {kind:<7} {h[:10]:<10} {reason} {detail}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    for name in ("add", "check", "export"):
        p = sub.add_parser(name)
        p.add_argument("--db", required=True)
        p.add_argument("--actor", default="cli")
        p.add_argument("--pepper-env", default="SUPPRESSION_PEPPER",
                       help="environment variable holding the hashing secret (default: SUPPRESSION_PEPPER)")
        if name == "add":
            p.add_argument("kind", choices=KINDS)
            p.add_argument("value")
            p.add_argument("reason", choices=sorted(REASONS))
            p.add_argument("--scope", choices=SCOPES)
            p.add_argument("--expires-days", type=float)
            p.add_argument("--force", action="store_true", help="allow weakening a permanent entry; audited")
        if name == "check":
            p.add_argument("csv")
            p.add_argument("--channel", default="email", choices=SCOPES[1:])
    args = parser.parse_args()
    if args.cmd == "demo":
        demo()
        return 0
    sup = SuppressionList(args.db, pepper=os.environ.get(args.pepper_env, ""))
    if args.cmd == "add":
        try:
            h = sup.add(args.kind, args.value, args.reason, args.actor, source="cli", scope=args.scope,
                        expires_days=args.expires_days, force=args.force)
        except (PermissionError, ValueError) as exc:
            print(f"refused: {exc}")
            return 2
        print("added", h[:12])
    elif args.cmd == "check":
        return 1 if print_check(sup, read_rows(args.csv), args.channel) else 0
    else:
        print("\n".join(json.dumps(e) for e in sup.export(args.actor)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
