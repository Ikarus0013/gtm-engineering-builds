import unittest

from signal_engine import DAY, SignalEngine, fingerprint, normalize_event, parse_ts

T0 = parse_ts("2026-11-30T00:00:00Z")


def ev(etype, domain="acme.example", days_ago=0.0, **payload):
    return {"type": etype, "account_domain": domain, "occurred_at": T0 - days_ago * DAY,
            "source": "test", "payload": payload}


class SignalEngineTest(unittest.TestCase):
    def setUp(self):
        self.clock = [T0]
        self.engine = SignalEngine(threshold=50, cooldown_days=7, now=lambda: self.clock[0])

    def test_fresh_signal_scores_its_weight_and_halves_at_half_life(self):
        self.engine.ingest(ev("funding", round="A"))
        self.assertAlmostEqual(self.engine.score("acme.example")["score"], 30.0)
        self.clock[0] = T0 + 45 * DAY
        self.assertAlmostEqual(self.engine.score("acme.example")["score"], 15.0)

    def test_distinct_types_stack_and_cap(self):
        self.engine.ingest(ev("funding", round="A"))
        self.engine.ingest(ev("job_change", person="Ada"))
        s = self.engine.score("acme.example")
        self.assertEqual(s["multiplier"], 1.2)
        self.assertAlmostEqual(s["score"], (30 + 25) * 1.2)
        for t, p in (("hiring_spike", {"function": "sales"}), ("tech_install", {"tech": "x"}),
                     ("pricing_page_visit", {"visitor": "v"})):
            self.engine.ingest(ev(t, **p))
        self.assertEqual(self.engine.score("acme.example")["multiplier"], 1.6)

    def test_repeats_of_one_type_have_diminishing_returns(self):
        for i in range(3):
            self.engine.ingest(ev("pricing_page_visit", visitor=f"v{i}"))
        self.assertAlmostEqual(self.engine.score("acme.example")["score"], 10 + 5 + 2.5)

    def test_same_event_from_two_vendors_is_deduped(self):
        a = {"id": "a1", "type": "funding", "account_domain": "acme.example",
             "occurred_at": T0 - DAY, "source": "feed", "payload": {"round": "Series B"}}
        b = {"id": "zz", "event": "funding", "domain": "https://www.ACME.example/",
             "timestamp": T0, "source": "news", "data": {"round": "series b"}}
        self.assertEqual(self.engine.ingest(a), "stored")
        self.assertEqual(self.engine.ingest(b), "duplicate")
        self.assertEqual(self.engine.ingest(a), "duplicate")  # webhook retry

    def test_different_identity_is_not_a_duplicate(self):
        self.assertEqual(self.engine.ingest(ev("job_change", person="Ada")), "stored")
        self.assertEqual(self.engine.ingest(ev("job_change", person="Bram")), "stored")

    def test_bad_events_are_rejected_not_raised(self):
        self.assertTrue(self.engine.ingest({"type": "nope", "domain": "a.example", "ts": T0}).startswith("rejected"))
        self.assertTrue(self.engine.ingest({"type": "funding", "ts": T0}).startswith("rejected"))
        self.assertTrue(self.engine.ingest(ev("funding", days_ago=-5)).startswith("rejected"))
        self.assertTrue(self.engine.ingest({"type": "funding", "domain": "a.example", "ts": "garbage"}).startswith("rejected"))

    def test_alert_fires_once_per_cooldown(self):
        self.engine.ingest(ev("funding", round="A"))
        self.engine.ingest(ev("job_change", person="Ada"))
        self.assertEqual([a["domain"] for a in self.engine.check_alerts()], ["acme.example"])
        self.assertEqual(self.engine.check_alerts(), [])
        self.clock[0] = T0 + 8 * DAY
        self.assertEqual(len(self.engine.check_alerts()), 1)

    def test_below_threshold_never_alerts(self):
        self.engine.ingest(ev("pricing_page_visit", visitor="v"))
        self.assertEqual(self.engine.check_alerts(), [])

    def test_decayed_type_stops_counting_toward_stack(self):
        self.engine.ingest(ev("pricing_page_visit", days_ago=60, visitor="v"))
        self.engine.ingest(ev("funding", round="A"))
        self.assertEqual(self.engine.score("acme.example")["multiplier"], 1.0)

    def test_normalize_and_fingerprint(self):
        e = normalize_event({"event": "Tech-Install", "website": "www.Acme.example/path",
                             "ts": "2026-11-30T00:00:00Z", "data": {"tech": "HubSpot"}})
        self.assertEqual((e["type"], e["domain"], e["occurred_at"]), ("tech_install", "acme.example", T0))
        self.assertEqual(len(fingerprint(e)), 40)


if __name__ == "__main__":
    unittest.main()
