"""Placement test: where did a test message land in seed inboxes you own?

Send your real template from each sending mailbox to seed inboxes with a unique
token in the subject, then run this to look for the token over IMAP. It reads
only mailboxes you control and reports inbox / spam / missing per provider.
"""
from __future__ import annotations

import imaplib
import os
import re
from typing import Callable

SPAM_FOLDERS = ("[Gmail]/Spam", "[Google Mail]/Spam", "Junk", "Junk Email", "Junk E-mail", "Spam", "Bulk Mail", "Bulk")


def _has_token(client, folder: str, token: str) -> bool:
    try:
        status, _ = client.select(f'"{folder}"', readonly=True)
        if status != "OK":
            return False                       # this provider has no folder by that name
        status, data = client.search(None, "SUBJECT", f'"{token}"')
    except imaplib.IMAP4.error:
        return False
    return status == "OK" and bool(data and data[0] and data[0].split())


def check_placement(seeds: list[dict], token: str, connect: Callable[[dict], object]) -> list[dict]:
    """One result per seed: inbox, spam, missing, or error (login or connection failed)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", token):
        raise ValueError("token must be 6-64 letters, digits, - or _")
    results = []
    for seed in seeds:
        row = {"provider": seed["provider"], "address": seed["address"]}
        try:
            client = connect(seed)
        except Exception as exc:               # one broken seed must not hide the others
            results.append({**row, "placement": "error", "detail": type(exc).__name__})
            continue
        try:
            if _has_token(client, "INBOX", token):
                row["placement"] = "inbox"
            elif any(_has_token(client, folder, token) for folder in SPAM_FOLDERS):
                row["placement"] = "spam"
            else:
                row["placement"] = "missing"   # not delivered yet, blocked, or filed by a user rule
        finally:
            try:
                client.logout()
            except Exception:
                pass
        results.append(row)
    return results


def summarize(results: list[dict]) -> dict:
    """Per provider: counts and inbox rate over the seeds that could be read."""
    out: dict[str, dict] = {}
    for r in results:
        p = out.setdefault(r["provider"], {"inbox": 0, "spam": 0, "missing": 0, "error": 0})
        p[r["placement"]] += 1
    for p in out.values():
        readable = p["inbox"] + p["spam"] + p["missing"]
        p["inbox_rate"] = round(p["inbox"] / readable, 2) if readable else None
    return out


def imap_connect(seed: dict):
    """Live connection. The password comes from the environment variable the seed names
    (an app password for that seed inbox); it is never read from a file."""
    password = os.environ.get(seed["password_env"])
    if not password:
        raise KeyError(f"environment variable {seed['password_env']} is not set")
    client = imaplib.IMAP4_SSL(seed["host"], timeout=20)
    client.login(seed.get("user", seed["address"]), password)
    return client


class FakeIMAP:
    """Offline stand-in for demo and tests: `landed` maps folder name -> subjects in it."""

    def __init__(self, landed: dict):
        self.landed, self.folder = landed, None

    def select(self, folder, readonly=True):
        self.folder = folder.strip('"')
        return ("OK", [b"1"]) if self.folder == "INBOX" or self.folder in self.landed else ("NO", [b"no such folder"])

    def search(self, charset, key, value):
        hits = [str(i + 1) for i, subject in enumerate(self.landed.get(self.folder, [])) if value.strip('"') in subject]
        return "OK", [" ".join(hits).encode()]

    def logout(self):
        return "BYE", []
