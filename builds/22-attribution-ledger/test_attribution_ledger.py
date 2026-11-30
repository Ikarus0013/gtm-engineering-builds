import sqlite3
import unittest
from datetime import datetime

from attribution_ledger import MODELS, Ledger, credit, paths, report, stitch

CONTACTS = {"ada@acme.example": "A1"}
DOMAINS = {"acme.example": "A1", "globex.example": "A3"}
OPP_AT = datetime(2026, 3, 20, 10, 0)


def touch(id, ts, channel="organic", kind="visit", anon_id=None, email=None):
    return {"id": id, "ts": ts, "channel": channel, "kind": kind, "anon_id": anon_id, "email": email}


PATH = [touch(1, "2026-02-10T09:00:00", "linkedin_ads", anon_id="v1"),
        touch(2, "2026-02-18T09:00:00", "organic", anon_id="v1"),
        touch(3, "2026-03-01T09:00:00", "webinar", "form_fill", "v1", "ada@acme.example"),
        touch(4, "2026-03-13T10:00:00", "outbound_email", "meeting_booked", email="ada@acme.example"),
        touch(5, "2026-03-20T10:00:00", "direct", anon_id="v1")]


class LedgerTest(unittest.TestCase):
    def test_append_only(self):
        ledger = Ledger()
        ledger.append("2026-03-01T09:00:00", "webinar", "form_fill", email="Ada@Acme.example ")
        self.assertEqual(ledger.touches()[0]["email"], "ada@acme.example")
        for sql in ("UPDATE touches SET channel='x'", "DELETE FROM touches"):
            with self.assertRaises(sqlite3.IntegrityError):
                ledger.db.execute(sql)
        self.assertEqual(len(ledger.touches()), 1)

    def test_event_id_makes_retries_idempotent(self):
        ledger = Ledger()
        self.assertTrue(ledger.append("2026-03-01T09:00:00", "webinar", "form_fill", event_id="evt-1"))
        self.assertFalse(ledger.append("2026-03-01T09:00:00", "webinar", "form_fill", event_id="evt-1"))
        self.assertEqual(len(ledger.touches()), 1)

    def test_touches_come_back_in_time_order(self):
        ledger = Ledger()
        ledger.append("2026-03-05T09:00:00", "b", "visit")
        ledger.append("2026-03-01T09:00:00", "a", "visit")
        self.assertEqual([t["channel"] for t in ledger.touches()], ["a", "b"])


class StitchTest(unittest.TestCase):
    def test_anonymous_touches_inherit_the_account_once_identified(self):
        self.assertEqual(stitch(PATH, CONTACTS, DOMAINS), {1: "A1", 2: "A1", 3: "A1", 4: "A1", 5: "A1"})

    def test_email_resolves_by_contact_then_domain_but_never_free_mail(self):
        ts = [touch(1, "t", email="new@globex.example"), touch(2, "t", email="someone@gmail.com"),
              touch(3, "t", email="x@unknown.example"), touch(4, "t", anon_id="never-identified")]
        self.assertEqual(stitch(ts, CONTACTS, DOMAINS), {1: "A3", 2: None, 3: None, 4: None})
        self.assertEqual(stitch(ts, {"someone@gmail.com": "A1"}, DOMAINS)[2], "A1")  # known contact wins

    def test_shared_device_is_not_guessed(self):
        ts = [touch(1, "t", anon_id="kiosk"), touch(2, "t", anon_id="kiosk", email="ada@acme.example"),
              touch(3, "t", anon_id="kiosk", email="dax@globex.example")]
        self.assertEqual(stitch(ts, CONTACTS, DOMAINS), {1: None, 2: "A1", 3: "A3"})


class ModelTest(unittest.TestCase):
    def shares(self, model, path=PATH):
        return [round(s, 3) for s in credit(path, model, OPP_AT)]

    def test_every_model_sums_to_one(self):
        for n in range(1, 6):
            for model in MODELS:
                self.assertAlmostEqual(sum(credit(PATH[:n], model, OPP_AT)), 1.0, msg=f"{model} n={n}")
        self.assertEqual(credit([], "linear", OPP_AT), [])

    def test_single_touch_models(self):
        self.assertEqual(self.shares("first_touch"), [1, 0, 0, 0, 0])
        self.assertEqual(self.shares("last_touch"), [0, 0, 0, 0, 1])
        self.assertEqual(self.shares("linear"), [0.2] * 5)

    def test_time_decay_halves_every_half_life(self):
        s = credit(PATH, "time_decay", OPP_AT, half_life_days=7)
        self.assertAlmostEqual(s[3] / s[4], 0.5)  # 7 days before the opportunity
        self.assertEqual(s, sorted(s))

    def test_position_gives_ninety_percent_to_first_known_and_last(self):
        self.assertEqual(self.shares("position"), [0.3, 0.05, 0.3, 0.05, 0.3])

    def test_position_with_overlapping_anchors(self):
        self.assertEqual(self.shares("position", PATH[2:]), [0.45, 0.1, 0.45])  # first touch is the known touch
        self.assertEqual(self.shares("position", PATH[:2]), [0.5, 0.5])
        self.assertEqual(self.shares("position", PATH[:1]), [1.0])


class ReportTest(unittest.TestCase):
    OPPS = [{"id": "O1", "account_id": "A1", "created_at": "2026-03-20T10:00:00", "amount": "60000"}]

    def test_lookback_window_excludes_old_and_later_touches(self):
        old = touch(0, "2025-10-01T09:00:00", "events", email="ada@acme.example")
        late = touch(9, "2026-03-25T09:00:00", "direct", email="ada@acme.example")
        ts = [old] + PATH + [late]
        p = paths(ts, stitch(ts, CONTACTS, DOMAINS), self.OPPS, lookback_days=90)
        self.assertEqual([t["id"] for t in p["O1"]], [1, 2, 3, 4, 5])
        p30 = paths(ts, stitch(ts, CONTACTS, DOMAINS), self.OPPS, lookback_days=30)
        self.assertEqual([t["id"] for t in p30["O1"]], [3, 4, 5])

    def test_pipeline_credit_meetings_and_unit_costs(self):
        out = report(PATH, CONTACTS, DOMAINS, self.OPPS, {"outbound_email": 3000, "events": 5000})
        ch = out["channels"]
        self.assertEqual(ch["linkedin_ads"]["first_touch_pipeline"], 60000)
        self.assertEqual(ch["direct"]["last_touch_pipeline"], 60000)
        self.assertAlmostEqual(ch["webinar"]["linear_pipeline"], 12000)
        for model in MODELS:  # every model hands out exactly the opportunity amount
            self.assertAlmostEqual(sum(c[f"{model}_pipeline"] for c in ch.values()), 60000)
        self.assertEqual(ch["outbound_email"]["meeting_sourced_pipeline"], 60000)
        self.assertEqual(ch["outbound_email"]["cost_per_meeting"], 3000)
        self.assertEqual(ch["outbound_email"]["cost_per_opp"], 15000)  # 3000 / 0.2 opps
        self.assertIsNone(ch["events"]["cost_per_opp"])  # spend with nothing to show for it

    def test_opportunity_without_touches_is_reported_not_dropped(self):
        opps = self.OPPS + [{"id": "O2", "account_id": "A3", "created_at": "2026-03-20T10:00:00", "amount": "1"}]
        out = report(PATH, CONTACTS, DOMAINS, opps, {})
        self.assertEqual(out["unattributed_opps"], ["O2"])
        self.assertEqual(out["stitching"], {"touches": 5, "resolved_to_account": 5, "unresolved": 0})


class RegressionTest(unittest.TestCase):
    def test_insert_or_replace_cannot_overwrite_a_touch(self):
        ledger = Ledger()
        ledger.append("2026-03-01T09:00:00", "webinar", "form_fill", email="ada@acme.example", event_id="e1")
        ledger.db.execute("INSERT OR REPLACE INTO touches (event_id, ts, channel, kind) VALUES ('e1','2020-01-01','x','y')")
        ledger.db.execute("INSERT OR REPLACE INTO touches (id, ts, channel, kind) VALUES (1,'2020-01-01','x','y')")
        self.assertEqual([(t["channel"], t["ts"]) for t in ledger.touches()], [("webinar", "2026-03-01T09:00:00")])
        self.assertFalse(ledger.append("2026-03-02T09:00:00", "other", "visit", event_id="e1"))
        self.assertTrue(ledger.append("2026-03-02T09:00:00", "other", "visit", event_id="e2"))

    def test_time_decay_with_tiny_half_life_does_not_underflow(self):
        shares = credit(PATH, "time_decay", OPP_AT, half_life_days=0.01)
        self.assertAlmostEqual(sum(shares), 1.0)
        self.assertAlmostEqual(shares[-1], 1.0)
        with self.assertRaises(ValueError):
            credit(PATH, "time_decay", OPP_AT, half_life_days=0)

    def test_offset_aware_timestamps_mix_with_naive_ones(self):
        ledger = Ledger()
        ledger.append("2026-03-13T12:00:00+02:00", "outbound_email", "meeting_booked", email="ada@acme.example")
        ledger.append("2026-03-13T09:00:00Z", "webinar", "form_fill", email="ada@acme.example")
        touches = ledger.touches()
        self.assertEqual([t["channel"] for t in touches], ["webinar", "outbound_email"])  # 09:00Z, then 10:00Z
        opps = [{"id": "O1", "account_id": "A1", "amount": "1000", "created_at": "2026-03-20T10:00:00"}]
        out = report(touches, CONTACTS, DOMAINS, opps, {})
        self.assertAlmostEqual(out["channels"]["webinar"]["first_touch_pipeline"], 1000.0)


if __name__ == "__main__":
    unittest.main()
