"""Multi-Channel Orchestrator.

One sequence across email, LinkedIn and phone, with one stop rule for all of
them. A state machine per contact decides what is due today in the contact's
own business hours, skips channels it has no data for, respects daily caps
per rep, and stops everything the moment anyone replies, books a meeting or
opts out. An out-of-office snoozes one contact until the return date, and a
reply nobody could read puts one contact on hold for a human. It emits sends
and human tasks; it does not log in to anything.

    python3 orchestrator.py demo
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class Step:
    channel: str      # email | linkedin | call
    delay_days: int   # business days after the previous touch
    template: str


DEFAULT_SEQUENCE = (
    Step("email", 0, "intro"),
    Step("linkedin", 1, "connection_note"),
    Step("call", 2, "first_call"),
    Step("email", 2, "follow_up"),
    Step("call", 3, "second_call"),
    Step("email", 4, "closing_note"),
)
REQUIRES = {"email": "email", "linkedin": "linkedin_url", "call": "phone"}
AUTOMATED = {"email"}  # everything else becomes a task a human does
DEFAULT_CAPS = {"email": 40, "linkedin": 20, "call": 40}  # per rep per day
# event -> (reason for the contact, reason for colleagues at the same account or None)
STOP_RULES = {
    "replied": ("replied", "colleague_replied"),
    "meeting_booked": ("meeting_booked", "account_meeting_booked"),
    "opted_out": ("opted_out", None),
    "not_interested": ("not_interested", None),
    "wrong_person": ("wrong_person", None),
}
OOO_DEFAULT_DAYS = 3  # business days to wait when an out-of-office gives no return date


def add_business_days(day: date, n: int) -> date:
    while day.weekday() >= 5:  # land on a weekday first
        day += timedelta(days=1)
    while n > 0:
        day += timedelta(days=1)
        if day.weekday() < 5:
            n -= 1
    return day


class Orchestrator:
    def __init__(self, sequence=DEFAULT_SEQUENCE, db_path: str = ":memory:", window=(9, 17),
                 daily_caps: dict | None = None,
                 is_suppressed: Callable[[dict], bool] = lambda contact: False,
                 on_opt_out: Callable[[dict], None] = lambda contact: None,
                 confirm_sends: bool = False):
        self.sequence = tuple(sequence)
        # False: an emitted email counts as sent (this process is the sender).
        # True: it stays 'emitted' until confirm_sent(), and the contact waits for that.
        self.confirm_sends = confirm_sends
        self.window = window
        self.caps = daily_caps or DEFAULT_CAPS
        self.is_suppressed = is_suppressed
        self.on_opt_out = on_opt_out
        self.db = sqlite3.connect(db_path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS contacts (id TEXT PRIMARY KEY, name TEXT, account TEXT, rep TEXT,
                email TEXT, phone TEXT, linkedin_url TEXT, utc_offset INTEGER, email_valid INTEGER DEFAULT 1);
            CREATE TABLE IF NOT EXISTS enrollments (contact_id TEXT PRIMARY KEY, step INTEGER, due TEXT,
                status TEXT, reason TEXT, mailbox TEXT, snooze_until TEXT);
            CREATE TABLE IF NOT EXISTS tasks (day TEXT, rep TEXT, contact_id TEXT, channel TEXT, kind TEXT,
                template TEXT, step INTEGER, status TEXT DEFAULT 'open', mailbox TEXT, sent_at TEXT);
            CREATE TABLE IF NOT EXISTS opt_outs (key TEXT PRIMARY KEY, ts TEXT);
            CREATE TABLE IF NOT EXISTS log (ts TEXT, contact_id TEXT, event TEXT, detail TEXT);
        """)
        for table, column in (("tasks", "status TEXT DEFAULT 'open'"), ("tasks", "mailbox TEXT"),
                              ("tasks", "sent_at TEXT"), ("enrollments", "mailbox TEXT"),
                              ("enrollments", "snooze_until TEXT")):
            try:  # a database file written by an older version of this build
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
            except sqlite3.OperationalError:
                pass

    def _log(self, now: datetime, contact_id: str, event: str, detail: str = "") -> None:
        self.db.execute("INSERT INTO log VALUES (?,?,?,?)", (now.isoformat(), contact_id, event, detail))

    def _local(self, now: datetime, contact) -> datetime:
        return now + timedelta(hours=int(contact["utc_offset"] or 0))

    def _opted_out(self, contact) -> bool:
        """Built-in memory of opt-outs, by contact id and by email. Survives re-enrollment."""
        keys = [f"id:{contact['id']}"] + ([f"email:{contact['email'].strip().lower()}"] if contact["email"] else [])
        marks = ",".join("?" * len(keys))
        return self.db.execute(f"SELECT 1 FROM opt_outs WHERE key IN ({marks})", keys).fetchone() is not None

    def _blocked(self, contact) -> bool:
        return self._opted_out(contact) or self.is_suppressed(dict(contact))

    def enroll(self, contact: dict, now: datetime, restart: bool = False) -> str:
        """Add a contact to the sequence. Enrolling someone who is already in it changes nothing:
        a stopped or finished contact only starts again with restart=True, and never after an opt-out."""
        c = {k: contact.get(k) or (0 if k == "utc_offset" else "") for k in
             ("id", "name", "account", "rep", "email", "phone", "linkedin_url", "utc_offset")}
        old = self.db.execute("SELECT c.email, c.email_valid, e.status, e.reason FROM contacts c "
                              "LEFT JOIN enrollments e ON e.contact_id = c.id WHERE c.id=?", (c["id"],)).fetchone()
        # A bounce stays on record unless the address itself changed.
        valid = 0 if old and not old["email_valid"] and old["email"].lower() == str(c["email"]).lower() else 1
        self.db.execute("INSERT OR REPLACE INTO contacts VALUES (?,?,?,?,?,?,?,?,?)", (*c.values(), valid))
        if self._blocked(c):
            status, reason = "stopped", "suppressed"
        elif old and old["status"] and not (restart and old["status"] != "active"):
            self._log(now, c["id"], "enroll_ignored", f"already {old['status']}")
            self.db.commit()
            return old["status"]
        else:
            status, reason = "active", ""
        due = add_business_days(self._local(now, c).date(), self.sequence[0].delay_days)
        self.db.execute("INSERT OR REPLACE INTO enrollments (contact_id, step, due, status, reason) "
                        "VALUES (?,?,?,?,?)", (c["id"], 0, due.isoformat(), status, reason))
        self._log(now, c["id"], "enrolled", reason)
        self.db.commit()
        return status

    def _can_run(self, contact, channel: str) -> bool:
        if not contact[REQUIRES[channel]]:
            return False
        return channel != "email" or bool(contact["email_valid"])

    def tick(self, now: datetime) -> list[dict]:
        """Emit everything due right now. Safe to call as often as you like."""
        emitted = []
        today = now.date().isoformat()
        rows = self.db.execute("""SELECT e.*, c.* FROM enrollments e JOIN contacts c ON c.id = e.contact_id
                                  WHERE e.status = 'active' ORDER BY e.due, c.id""").fetchall()
        for row in rows:
            local = self._local(now, row)
            if local.weekday() >= 5 or not (self.window[0] <= local.hour < self.window[1]):
                continue
            if self._blocked(row):
                self._stop(now, row["id"], "suppressed")
                continue
            if self.db.execute("SELECT 1 FROM tasks WHERE contact_id=? AND status='emitted'",
                               (row["id"],)).fetchone():
                continue  # the previous email has not been confirmed as sent: nothing new goes out
            if row["snooze_until"] and row["snooze_until"] <= local.date().isoformat():
                self.db.execute("UPDATE enrollments SET snooze_until=NULL WHERE contact_id=?", (row["id"],))
            idx, due = row["step"], date.fromisoformat(row["due"])
            while idx < len(self.sequence) and due <= local.date():
                step = self.sequence[idx]
                if not self._can_run(row, step.channel):
                    # The skipped step keeps its slot: the next one is timed from where it would have been.
                    self._log(now, row["id"], "skipped", f"{step.channel}: no usable {REQUIRES[step.channel]}")
                    idx += 1
                    if idx < len(self.sequence):
                        due = add_business_days(due, self.sequence[idx].delay_days)
                    continue
                used = self.db.execute("SELECT COUNT(*) FROM tasks WHERE day=? AND rep=? AND channel=?",
                                       (today, row["rep"], step.channel)).fetchone()[0]
                if used >= self.caps.get(step.channel, 10 ** 9):
                    break  # over the rep's cap: stays due and goes out on a later tick
                task = {"day": today, "rep": row["rep"], "contact_id": row["id"], "name": row["name"],
                        "channel": step.channel, "kind": "send" if step.channel in AUTOMATED else "task",
                        "template": step.template, "step": idx + 1,
                        # Follow-ups go out from the mailbox that started the thread (None until one is known).
                        "mailbox": row["mailbox"] if step.channel == "email" else None}
                status = "open" if task["kind"] == "task" else "emitted" if self.confirm_sends else "sent"
                self.db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?)", (
                    today, task["rep"], task["contact_id"], task["channel"], task["kind"], task["template"], idx + 1,
                    status, task["mailbox"], now.isoformat() if status == "sent" else None))
                emitted.append(task)
                idx += 1
                if idx < len(self.sequence):  # never two touches on the same day
                    due = add_business_days(local.date(), max(1, self.sequence[idx].delay_days))
                break
            if idx >= len(self.sequence):
                self.db.execute("UPDATE enrollments SET step=?, status='finished', reason='sequence_complete' "
                                "WHERE contact_id=?", (idx, row["id"]))
            else:
                self.db.execute("UPDATE enrollments SET step=?, due=? WHERE contact_id=?",
                                (idx, due.isoformat(), row["id"]))
        self.db.commit()
        return emitted

    def _stop(self, now: datetime, contact_id: str, reason: str) -> None:
        changed = self.db.execute("UPDATE enrollments SET status='stopped', reason=?, snooze_until=NULL "
                                  "WHERE contact_id=? AND status IN ('active', 'paused')",
                                  (reason, contact_id)).rowcount
        # A call task in a rep's queue, or an email not yet sent, must not go out after the stop.
        cancelled = self.db.execute("UPDATE tasks SET status='cancelled' WHERE contact_id=? "
                                    "AND status IN ('open', 'emitted')", (contact_id,)).rowcount
        if changed or cancelled:
            self._log(now, contact_id, "stopped", f"{reason}; cancelled_tasks={cancelled}")

    def complete_task(self, contact_id: str, step: int, channel: str | None = None) -> bool:
        """A rep did the LinkedIn, call or review task. Returns False if it was already done or cancelled."""
        done = self.db.execute("UPDATE tasks SET status='done' WHERE contact_id=? AND step=? AND status='open' "
                               "AND (? IS NULL OR channel=?)", (contact_id, step, channel, channel)).rowcount > 0
        self.db.commit()
        return done

    # --- emitted is not sent ------------------------------------------------------
    def should_send(self, contact_id: str, step: int) -> bool:
        """Ask this right before the email leaves: False once a stop cancelled it."""
        return self.db.execute("SELECT 1 FROM tasks WHERE contact_id=? AND step=? AND kind='send' "
                               "AND status='emitted'", (contact_id, step)).fetchone() is not None

    def pending_sends(self) -> list[dict]:
        """Emails handed to the sender that nobody has confirmed yet."""
        return [dict(r) for r in self.db.execute("SELECT * FROM tasks WHERE status='emitted' ORDER BY day, rowid")]

    def confirm_sent(self, contact_id: str, step: int, sent_at: datetime, mailbox: str | None = None) -> bool:
        """The sender reports that an email really went out, when, and from which mailbox.
        The next step is timed from that moment and the thread's mailbox is remembered.
        Returns False if the send was cancelled or already confirmed."""
        row = self.db.execute("""SELECT t.rowid AS task_row, c.*, e.step AS at_step, e.status AS e_status,
                                        e.mailbox AS thread_mailbox
                                 FROM tasks t JOIN contacts c ON c.id = t.contact_id
                                 JOIN enrollments e ON e.contact_id = t.contact_id
                                 WHERE t.contact_id=? AND t.step=? AND t.kind='send' AND t.status='emitted'""",
                              (contact_id, step)).fetchone()
        if row is None:
            return False
        self.db.execute("UPDATE tasks SET status='sent', sent_at=?, mailbox=COALESCE(?, mailbox) WHERE rowid=?",
                        (sent_at.isoformat(), mailbox, row["task_row"]))
        if mailbox and not row["thread_mailbox"]:
            self.db.execute("UPDATE enrollments SET mailbox=? WHERE contact_id=?", (mailbox, contact_id))
        if row["e_status"] == "active" and row["at_step"] == step and step < len(self.sequence):
            due = add_business_days(self._local(sent_at, row).date(), max(1, self.sequence[step].delay_days))
            self.db.execute("UPDATE enrollments SET due=MAX(due, ?) WHERE contact_id=?", (due.isoformat(), contact_id))
        self._log(sent_at, contact_id, "sent", f"step {step} from {mailbox or 'unknown mailbox'}")
        self.db.commit()
        return True

    def thread_mailbox(self, contact_id: str) -> str | None:
        row = self.db.execute("SELECT mailbox FROM enrollments WHERE contact_id=?", (contact_id,)).fetchone()
        return row["mailbox"] if row else None

    # --- pauses that are not stops ------------------------------------------------
    def snooze(self, contact_id: str, until: date, now: datetime, why: str = "ooo") -> bool:
        """Hold one contact until `until` (their first day back), then carry on where they were.
        Colleagues are not affected. Returns False if the contact is not active."""
        row = self.db.execute("SELECT due FROM enrollments WHERE contact_id=? AND status='active'",
                              (contact_id,)).fetchone()
        if row is None:
            return False
        back = add_business_days(until, 0)
        due = max(date.fromisoformat(row["due"]), back)
        self.db.execute("UPDATE enrollments SET due=?, snooze_until=? WHERE contact_id=?",
                        (due.isoformat(), back.isoformat(), contact_id))
        self._log(now, contact_id, "snoozed", f"{why} until {back.isoformat()}")
        self.db.commit()
        return True

    def open_tasks(self, rep: str | None = None) -> list[dict]:
        rows = self.db.execute("SELECT * FROM tasks WHERE status='open' AND (? IS NULL OR rep=?) ORDER BY day, rowid",
                               (rep, rep))
        return [dict(r) for r in rows]

    def record_event(self, contact_id: str, event: str, now: datetime, until: date | None = None) -> bool:
        """Feed in anything that happened on any channel: a reply, a booking, an opt-out, a bounce,
        an out-of-office ("ooo", with `until` = first day back) or a reply nobody could read
        ("needs_review"). Returns False for a contact this orchestrator has never seen; an opt-out
        is still remembered."""
        contact = self.db.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
        self._log(now, contact_id, event, "" if contact else "unknown contact")
        if event == "opted_out":
            keys = [f"id:{contact_id}"] + ([f"email:{contact['email'].strip().lower()}"]
                                           if contact and contact["email"] else [])
            self.db.executemany("INSERT OR IGNORE INTO opt_outs VALUES (?,?)", [(k, now.isoformat()) for k in keys])
            self.on_opt_out(dict(contact) if contact else {"id": contact_id})
        if contact is None:
            self.db.commit()
            return False
        if event == "bounced":  # the address is dead, the person is not: other channels continue
            self.db.execute("UPDATE contacts SET email_valid=0 WHERE id=?", (contact_id,))
        elif event == "ooo":  # away, not uninterested: wait for them, keep working their colleagues
            local_today = self._local(now, contact).date()
            self.snooze(contact_id, until if until and until > local_today
                        else add_business_days(local_today, OOO_DEFAULT_DAYS), now)
        elif event == "needs_review":
            self._hold_for_review(now, contact)
        elif event in STOP_RULES:
            own_reason, account_reason = STOP_RULES[event]
            self._stop(now, contact_id, own_reason)
            if account_reason and (contact["account"] or "").strip():  # no account is not a shared account
                for (other,) in self.db.execute("SELECT id FROM contacts WHERE account=? AND id<>?",
                                                (contact["account"], contact_id)).fetchall():
                    self._stop(now, other, account_reason)
        self.db.commit()
        return True

    def _hold_for_review(self, now: datetime, contact) -> None:
        """A reply we could not read might be an opt-out or a yes. Stop writing to this one person
        until a human has looked, and do not treat it as a reply for the rest of the account."""
        held = self.db.execute("UPDATE enrollments SET status='paused', reason='needs_review' "
                               "WHERE contact_id=? AND status='active'", (contact["id"],)).rowcount
        if not held:
            return
        self.db.execute("UPDATE tasks SET status='cancelled' WHERE contact_id=? AND status='emitted'",
                        (contact["id"],))
        step = self.db.execute("SELECT step FROM enrollments WHERE contact_id=?", (contact["id"],)).fetchone()[0]
        self.db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?)", (
            now.date().isoformat(), contact["rep"], contact["id"], "review", "task", "review_reply", step,
            "open", None, None))

    def resume(self, contact_id: str, now: datetime) -> bool:
        """A rep decides a contact should continue after all: one stopped because a colleague
        replied, or one held for review whose reply turned out to be nothing."""
        contact = self.db.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
        if contact is None:
            return False
        due = add_business_days(self._local(now, contact).date(), 1)
        changed = self.db.execute(
            "UPDATE enrollments SET status='active', reason='', due=MAX(due, ?) WHERE contact_id=? AND "
            "((status='stopped' AND reason IN ('colleague_replied', 'account_meeting_booked')) "
            " OR (status='paused' AND reason='needs_review'))", (due.isoformat(), contact_id)).rowcount > 0
        if changed:
            self.db.execute("UPDATE tasks SET status='done' WHERE contact_id=? AND channel='review' "
                            "AND status='open'", (contact_id,))
            self._log(now, contact_id, "resumed")
        self.db.commit()
        return changed

    def states(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            """SELECT c.id, c.name, c.account, e.step, e.status, e.reason, e.mailbox, e.snooze_until
               FROM enrollments e JOIN contacts c ON c.id = e.contact_id ORDER BY c.account, c.id""")]


def load_csv(path: str) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def demo() -> None:
    orch = Orchestrator()
    start = datetime(2026, 11, 2, 0, 0)  # a Monday, UTC
    for contact in load_csv(str(Path(__file__).parent / "sample_data" / "contacts.csv")):
        orch.enroll(contact, start)
    events = {  # (day offset, hour UTC) -> things that happen in the outside world
        (1, 20): ("c7", "opted_out"), (2, 12): ("c6", "bounced"), (3, 18): ("c1", "replied"),
        (8, 22): ("c4", "meeting_booked"),
    }
    for hour in range(24 * 19):
        now = start + timedelta(hours=hour)
        if (hour // 24, hour % 24) in events:
            contact_id, event = events[(hour // 24, hour % 24)]
            orch.record_event(contact_id, event, now)
            print(f"{now:%a %d %b %H:%M}  EVENT  {contact_id} {event}")
        for t in orch.tick(now):
            print(f"{now:%a %d %b %H:%M}  {t['rep']:<5} {t['kind']:<4} {t['channel']:<8} "
                  f"step {t['step']} {t['template']:<16} -> {t['name']}")
    print("\nfinal state:")
    for s in orch.states():
        print(f"  {s['account']:<18} {s['name']:<14} {s['status']:<9} {s['reason']:<24} "
              f"reached step {s['step']}/{len(orch.sequence)}")
    skipped = orch.db.execute("SELECT contact_id, detail FROM log WHERE event='skipped'").fetchall()
    print("\nskipped steps:", ", ".join(f"{c} ({d})" for c, d in skipped))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_subparsers(dest="cmd", required=True).add_parser("demo")
    parser.parse_args()
    demo()


if __name__ == "__main__":
    main()
