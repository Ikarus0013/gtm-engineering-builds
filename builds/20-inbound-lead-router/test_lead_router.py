import os
import tempfile
import unittest
from collections import Counter
from datetime import datetime

from lead_router import Router, add_business_minutes, matches

HOURS = {"start": 9, "end": 18, "weekdays": [0, 1, 2, 3, 4], "utc_offset": 0}
MON_10 = datetime(2026, 3, 2, 10, 0)


def config(**overrides):
    cfg = {
        "sla_minutes": 15, "max_reassignments": 1, "fallback_owner": "mia", "business_hours": HOURS,
        "disqualify": [{"name": "competitor", "when": [{"field": "email_domain", "op": "in", "value": ["rival.example"]}]}],
        "account_owners": {"acme.example": "ben"},
        "rules": [
            {"name": "EMEA enterprise", "pool": "ent",
             "when": [{"field": "region", "op": "eq", "value": "EMEA"}, {"field": "employees", "op": "gte", "value": 1000}]},
            {"name": "catch-all", "pool": "smb", "when": []}],
        "pools": {"ent": ["ana"], "smb": ["dee", "eli"]},
        "reps": {"ana": {"manager": "mia"}, "ben": {"manager": "mia"}, "dee": {"weight": 2, "manager": "mia"},
                 "eli": {"weight": 1, "manager": "mia"}, "mia": {}},
    }
    cfg.update(overrides)
    return cfg


def lead(i, email=None, **kw):
    return {"id": f"L{i}", "email": email or f"p{i}@co{i}.example", "company": "Co", **kw}


class RulesTest(unittest.TestCase):
    def test_operators(self):
        row = {"region": "EMEA", "employees": "1200", "company": ""}
        self.assertTrue(matches(row, [{"field": "region", "op": "eq", "value": "emea"},
                                      {"field": "employees", "op": "gte", "value": 1000},
                                      {"field": "company", "op": "missing"}]))
        self.assertFalse(matches({"employees": ""}, [{"field": "employees", "op": "lt", "value": 10}]))
        self.assertTrue(matches(row, []))

    def test_disqualified_before_anything_else(self):
        res = Router(config()).route(lead(1, "spy@rival.example"), MON_10)
        self.assertEqual((res["status"], res["rep"], res["why"]), ("disqualified", None, "competitor"))

    def test_existing_account_owner_wins_over_territory(self):
        res = Router(config()).route(lead(1, "new@acme.example", region="EMEA", employees="5000"), MON_10)
        self.assertEqual(res["rep"], "ben")
        self.assertIn("owns existing account", res["why"])

    def test_owner_out_of_office_falls_back_to_rules(self):
        cfg = config()
        cfg["reps"]["ben"]["ooo"] = [["2026-03-01", "2026-03-05"]]
        res = Router(cfg).route(lead(1, "new@acme.example", region="EMEA", employees="5000"), MON_10)
        self.assertEqual(res["rep"], "ana")

    def test_first_matching_rule_wins(self):
        r = Router(config())
        self.assertEqual(r.route(lead(1, region="EMEA", employees="2000"), MON_10)["pool"], "ent")
        self.assertEqual(r.route(lead(2, region="EMEA", employees="50"), MON_10)["pool"], "smb")


class RoundRobinTest(unittest.TestCase):
    def test_weights_are_respected_and_interleaved(self):
        r = Router(config())
        reps = [r.route(lead(i), MON_10)["rep"] for i in range(9)]
        self.assertEqual(Counter(reps), {"dee": 6, "eli": 3})
        self.assertNotIn(["dee"] * 3, [reps[i:i + 3] for i in range(7)])  # never three in a row

    def test_rotation_survives_a_restart(self):
        path = os.path.join(tempfile.mkdtemp(), "router.db")
        one_process = Router(config())
        expected = [one_process.route(lead(i), MON_10)["rep"] for i in range(6)]
        got = [Router(config(), path).route(lead(i), MON_10)["rep"] for i in range(6)]  # new Router per lead
        self.assertEqual(got, expected)

    def test_daily_cap_and_out_of_office_are_skipped(self):
        cfg = config()
        cfg["reps"]["dee"]["daily_cap"] = 1
        r = Router(cfg)
        self.assertEqual([r.route(lead(i), MON_10)["rep"] for i in range(3)], ["dee", "eli", "eli"])
        tue = datetime(2026, 3, 3, 10, 0)  # cap resets next day
        self.assertIn("dee", [r.route(lead(i), tue)["rep"] for i in (7, 8)])
        cfg["reps"]["eli"]["ooo"] = [["2026-03-04", "2026-03-04"]]
        wed = datetime(2026, 3, 4, 10, 0)
        self.assertEqual([Router(cfg).route(lead(i), wed)["rep"] for i in (1, 2)], ["dee", "dee"])

    def test_nobody_available_goes_to_fallback_owner(self):
        cfg = config()
        cfg["reps"]["ana"]["ooo"] = [["2026-03-02", "2026-03-02"]]
        res = Router(cfg).route(lead(1, region="EMEA", employees="2000"), MON_10)
        self.assertEqual(res["rep"], "mia")


class SlaTest(unittest.TestCase):
    def test_business_minutes(self):
        self.assertEqual(add_business_minutes(datetime(2026, 3, 2, 10, 0), 15, HOURS), datetime(2026, 3, 2, 10, 15))
        self.assertEqual(add_business_minutes(datetime(2026, 3, 6, 17, 55), 15, HOURS), datetime(2026, 3, 9, 9, 10))
        self.assertEqual(add_business_minutes(datetime(2026, 3, 7, 3, 0), 15, HOURS), datetime(2026, 3, 9, 9, 15))
        ny = {**HOURS, "utc_offset": -5}
        self.assertEqual(add_business_minutes(datetime(2026, 3, 2, 12, 0), 15, ny), datetime(2026, 3, 2, 14, 15))

    def test_response_inside_sla_closes_the_timer(self):
        r = Router(config())
        r.route(lead(1), MON_10)
        self.assertTrue(r.touch("L1", datetime(2026, 3, 2, 10, 5)))
        self.assertEqual(r.check_sla(datetime(2026, 3, 2, 12, 0)), [])

    def test_breach_reassigns_once_then_escalates(self):
        r = Router(config())
        first = r.route(lead(1), MON_10)["rep"]
        a = r.check_sla(datetime(2026, 3, 2, 10, 16))
        self.assertEqual((a[0]["action"], a[0]["from"], a[0]["notify"]), ("reassigned", first, "mia"))
        self.assertNotEqual(a[0]["to"], first)
        self.assertEqual(r.check_sla(datetime(2026, 3, 2, 10, 20)), [])  # new owner has a fresh timer
        b = r.check_sla(datetime(2026, 3, 2, 10, 40))
        self.assertEqual((b[0]["action"], b[0]["to"]), ("escalated", "mia"))
        self.assertEqual(r.check_sla(datetime(2026, 3, 2, 11, 0)), [])  # escalated leads stop bouncing

    def test_audit_trail_explains_the_decision(self):
        cfg = config()
        cfg["reps"]["dee"]["ooo"] = [["2026-03-02", "2026-03-02"]]
        r = Router(cfg)
        r.route(lead(1), MON_10)
        steps = [(step, detail) for _, step, detail in r.audit_trail("L1")]
        self.assertEqual([s for s, _ in steps], ["received", "rule", "skip", "assigned"])
        self.assertEqual(steps[2][1], "dee: out of office")
        self.assertIn("eli (rule 'catch-all', round-robin)", steps[3][1])


class RegressionTest(unittest.TestCase):
    def test_routing_the_same_lead_twice_changes_nothing(self):
        r = Router(config())
        first = r.route(lead(1), MON_10)
        r.touch("L1", datetime(2026, 3, 2, 10, 5))
        again = r.route(lead(1), datetime(2026, 3, 2, 10, 6))  # webhook retry
        self.assertEqual((again["status"], again["rep"], again["due_at"]), ("duplicate", first["rep"], first["due_at"]))
        self.assertEqual(r.db.execute("SELECT status FROM assignments WHERE lead_id='L1'").fetchone()[0], "responded")
        fresh = Router(config())
        fresh.route(lead(1), MON_10)
        # the retry did not consume a rotation turn: lead 2 lands where it would have without it
        self.assertEqual(r.route(lead(2), MON_10)["rep"], fresh.route(lead(2), MON_10)["rep"])

    def test_manager_response_after_escalation_is_recorded(self):
        r = Router(config())
        r.route(lead(1), MON_10)
        r.check_sla(datetime(2026, 3, 2, 10, 16))
        r.check_sla(datetime(2026, 3, 2, 10, 40))  # escalated to mia
        self.assertFalse(r.touch("L1", datetime(2026, 3, 2, 11, 0)))  # recorded, but late
        status, responded = r.db.execute("SELECT status, responded_at FROM assignments WHERE lead_id='L1'").fetchone()
        self.assertEqual((status, responded), ("responded", "2026-03-02T11:00:00"))

    def test_daily_cap_counts_leads_received_not_leads_held(self):
        cfg = config()
        cfg["reps"]["dee"]["daily_cap"] = 1
        r = Router(cfg)
        self.assertEqual(r.route(lead(1), MON_10)["rep"], "dee")
        r.check_sla(datetime(2026, 3, 2, 10, 16))  # dee loses L1 to eli
        self.assertEqual(r.route(lead(2), datetime(2026, 3, 2, 10, 17))["rep"], "eli")

    def test_thousands_separator_and_unknown_account_owner(self):
        self.assertTrue(matches({"employees": "1,200"}, [{"field": "employees", "op": "gte", "value": 1000}]))
        res = Router(config(account_owners={"acme.example": "zed"})).route(lead(1, "new@acme.example"), MON_10)
        self.assertEqual(res["rep"], "dee")


if __name__ == "__main__":
    unittest.main()
