import unittest
from datetime import date, timedelta

from deliverability_monitor import Monitor, classify_dsn, dashboard, health_score

DAY0 = date(2026, 11, 2)


def rows(mailbox, days, start=DAY0, sent=30, **counts):
    return [{"date": (start + timedelta(days=i)).isoformat(), "mailbox": mailbox, "sent": sent, **counts}
            for i in range(days)]


def find(decisions, entity):
    return next(d for d in decisions if d["entity"] == entity)


class MonitorTest(unittest.TestCase):
    def test_healthy_mailbox_is_ok_at_full_volume(self):
        m = Monitor()
        m.ingest(rows("ada@a.example", 5, reply=2))
        d = find(m.evaluate(DAY0 + timedelta(days=4)), "ada@a.example")
        self.assertEqual((d["state"], d["level"], d["volume_factor"]), ("active", "ok", 1.0))
        self.assertEqual(d["score"], 100)

    def test_warn_between_thresholds_keeps_sending(self):
        m = Monitor()
        m.ingest(rows("ada@a.example", 5, hard_bounce=1))  # 3.3%
        d = find(m.evaluate(DAY0 + timedelta(days=4)), "ada@a.example")
        self.assertEqual((d["state"], d["level"]), ("active", "warn"))
        self.assertIn("hard_bounce", d["reasons"][0])

    def test_bounce_over_pause_line_pauses(self):
        m = Monitor()
        m.ingest(rows("bram@a.example", 5, hard_bounce=2))  # 6.7%
        d = find(m.evaluate(DAY0 + timedelta(days=4)), "bram@a.example")
        self.assertEqual((d["state"], d["volume_factor"]), ("paused", 0.0))

    def test_single_complaint_at_low_volume_is_not_judged(self):
        m = Monitor()
        m.ingest(rows("new@a.example", 3, sent=5, complaint=1))
        d = find(m.evaluate(DAY0 + timedelta(days=2)), "new@a.example")
        self.assertEqual(d["state"], "active")
        self.assertIsNone(d["score"])
        self.assertEqual(d["reasons"], ["not enough volume to judge"])

    def test_paused_domain_pauses_its_healthy_mailboxes(self):
        m = Monitor()
        m.ingest(rows("bad@a.example", 5, complaint=1) + rows("good@a.example", 5))
        decisions = m.evaluate(DAY0 + timedelta(days=4))
        self.assertEqual(find(decisions, "a.example")["state"], "paused")
        good = find(decisions, "good@a.example")
        self.assertEqual((good["state"], good["volume_factor"]), ("active", 0.0))
        self.assertIn("domain a.example is paused", good["reasons"][0])

    def test_pause_then_cooldown_then_probation_then_release(self):
        m = Monitor()
        m.ingest(rows("bram@b.example", 5, hard_bounce=2) + rows("ok@b.example", 5, sent=200))
        pause_day = DAY0 + timedelta(days=4)
        self.assertEqual(find(m.evaluate(pause_day), "bram@b.example")["state"], "paused")
        mid = find(m.evaluate(pause_day + timedelta(days=3)), "bram@b.example")
        self.assertEqual(mid["state"], "paused")
        self.assertIn("4 cooldown days left", mid["reasons"][0])
        restart = pause_day + timedelta(days=7)
        d = find(m.evaluate(restart), "bram@b.example")
        self.assertEqual((d["state"], d["volume_factor"]), ("probation", 0.5))
        m.ingest(rows("bram@b.example", 8, start=restart, sent=15))
        d = find(m.evaluate(restart + timedelta(days=7)), "bram@b.example")
        self.assertEqual((d["state"], d["volume_factor"]), ("active", 1.0))

    def test_warn_level_rate_on_probation_pauses_again(self):
        m = Monitor()
        m.ingest(rows("bram@b.example", 5, hard_bounce=2) + rows("ok@b.example", 5, sent=200))
        pause_day = DAY0 + timedelta(days=4)
        m.evaluate(pause_day)
        restart = pause_day + timedelta(days=7)
        m.evaluate(restart)
        m.ingest(rows("bram@b.example", 4, start=restart, sent=15, hard_bounce=1))  # 6.7% of 60
        d = find(m.evaluate(restart + timedelta(days=3)), "bram@b.example")
        self.assertEqual(d["state"], "paused")
        self.assertIn("relapsed", d["reasons"][0])

    def test_old_data_falls_out_of_the_window(self):
        m = Monitor()
        m.ingest(rows("ada@a.example", 3, hard_bounce=3) + rows("ada@a.example", 7, start=DAY0 + timedelta(days=10)))
        d = find(m.evaluate(DAY0 + timedelta(days=16)), "ada@a.example")
        self.assertEqual(d["rates"]["hard_bounce"], 0.0)

    def test_dashboard_renders_every_entity(self):
        m = Monitor()
        m.ingest(rows("ada@a.example", 5))
        text = dashboard(m.evaluate(DAY0 + timedelta(days=4)), DAY0)
        self.assertIn("a.example", text)
        self.assertIn("  ada", text)


class HelpersTest(unittest.TestCase):
    def test_dsn_classification(self):
        self.assertEqual(classify_dsn("550 5.1.1 user unknown")["category"], "invalid_recipient")
        self.assertEqual(classify_dsn("452 4.2.2 mailbox full")["kind"], "soft")
        self.assertEqual(classify_dsn("550 5.7.26 unauthenticated")["kind"], "block")
        self.assertEqual(classify_dsn("421 4.7.0 try again later")["category"], "rate_limited")
        self.assertEqual(classify_dsn("554 5.0.0 listed on blocklist")["category"], "policy_or_auth_block")
        self.assertEqual(classify_dsn("something odd happened")["category"], "unknown")

    def test_health_score_drops_as_rates_approach_pause(self):
        self.assertEqual(health_score({}), 100)
        self.assertEqual(health_score({"hard_bounce": 0.025}), 80)
        self.assertEqual(health_score({"hard_bounce": 0.2, "complaint": 0.01}), 20)


if __name__ == "__main__":
    unittest.main()
