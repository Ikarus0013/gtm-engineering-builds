import json
import unittest
from pathlib import Path

from inbox_stack import (audit, dmarc_stage, dns_records, doh_resolver, fixture_resolver, plan,
                         spf_lookups, warmup_schedule)

FIXTURES = json.loads((Path(__file__).parent / "sample_data" / "dns_fixtures.json").read_text())
RESOLVE = fixture_resolver(FIXTURES)


def details(result, check, severity):
    return [f["detail"] for f in result["findings"] if f["check"] == check and f["severity"] == severity]


class PlanTest(unittest.TestCase):
    def test_volume_maps_to_mailboxes_and_domains_with_headroom(self):
        p = plan(600, "acme.example", per_mailbox_cap=30, mailboxes_per_domain=3)
        self.assertEqual(p["mailboxes"], 24)  # 600 * 1.2 / 30
        self.assertEqual(len(p["domains"]), 8)
        self.assertEqual(p["domains"][0], "getacme.example")
        self.assertGreaterEqual(p["capacity_at_full_ramp"], 600)

    def test_refuses_plans_that_need_too_many_domains(self):
        with self.assertRaises(ValueError):
            plan(5000, "acme.example")

    def test_warmup_ramps_gradually_and_ends_at_cap(self):
        ramp = warmup_schedule(30, start=5, step=2)
        sends = [d["sends"] for d in ramp]
        self.assertEqual(sends[0], 5)
        self.assertEqual(sends[-1], 30)
        self.assertEqual(sends, sorted(sends))
        self.assertTrue(all(b - a <= 2 for a, b in zip(sends, sends[1:])))

    def test_dmarc_policy_is_staged_over_time(self):
        self.assertEqual(dmarc_stage(0)[1], "p=none")
        self.assertEqual(dmarc_stage(5)[1], "p=quarantine; pct=25")
        self.assertEqual(dmarc_stage(52)[1], "p=reject")

    def test_dns_records_cover_all_five_pieces(self):
        records = dns_records("getacme.example", "google", weeks_live=8)
        self.assertEqual([r["type"] for r in records], ["MX", "TXT", "TXT", "TXT", "CNAME"])
        self.assertIn("p=reject", records[3]["value"])
        self.assertIn("rua=mailto:dmarc@getacme.example", records[3]["value"])


class AuditTest(unittest.TestCase):
    def test_clean_domain_passes(self):
        result = audit("good.example", RESOLVE)
        self.assertEqual(result["grade"], "pass")
        self.assertIn("valid, 3 of 10 lookups used", details(result, "spf", "ok"))

    def test_multiple_spf_records_and_plus_all_fail(self):
        result = audit("messy.example", RESOLVE)
        fails = " | ".join(details(result, "spf", "fail"))
        self.assertIn("2 SPF records", fails)
        self.assertIn("+all", fails)
        self.assertTrue(details(result, "dkim", "fail"))
        self.assertTrue(any("p=none" in d for d in details(result, "dmarc", "warn")))
        self.assertTrue(any("rua" in d for d in details(result, "dmarc", "warn")))

    def test_spf_lookup_limit_counts_nested_includes(self):
        record = FIXTURES["sprawl.example|TXT"][0]
        self.assertEqual(spf_lookups(record, RESOLVE), 15)
        result = audit("sprawl.example", RESOLVE)
        self.assertTrue(any("15 DNS lookups" in d for d in details(result, "spf", "fail")))

    def test_revoked_dkim_weak_subdomain_policy_and_missing_mx(self):
        result = audit("sprawl.example", RESOLVE)
        self.assertTrue(any("revoked" in d for d in details(result, "dkim", "fail")))
        self.assertTrue(any("sp=none" in d for d in details(result, "dmarc", "warn")))
        self.assertTrue(any("pct=25" in d for d in details(result, "dmarc", "info")))
        self.assertTrue(details(result, "mx", "warn"))

    def test_include_loops_do_not_recurse_forever(self):
        loop = fixture_resolver({"a.example|TXT": ["v=spf1 include:b.example ~all"],
                                 "b.example|TXT": ["v=spf1 include:a.example ~all"]})
        self.assertEqual(spf_lookups("v=spf1 include:b.example ~all", loop), 3)

    def test_doh_resolver_joins_chunked_txt_and_filters_types(self):
        body = json.dumps({"Answer": [
            {"type": 5, "data": "alias.example."},
            {"type": 16, "data": '"v=spf1 include:_spf.mailhost.example" " ~all"'}]})
        self.assertEqual(doh_resolver("x.example", "TXT", fetch=lambda url: body),
                         ["v=spf1 include:_spf.mailhost.example ~all"])



class AuditRegressionTest(unittest.TestCase):
    def test_spf_counts_cidr_terms_and_repeated_includes(self):
        resolver = fixture_resolver({"n.example|TXT": ["v=spf1 a mx ~all"], "loop.example|TXT": ["v=spf1 include:loop.example ~all"]})
        self.assertEqual(spf_lookups("v=spf1 a/24 mx/24 ip4:192.0.2.0/24 ~all", resolver), 2)
        self.assertEqual(spf_lookups("v=spf1 include:n.example include:n.example ~all", resolver), 6)
        self.assertEqual(spf_lookups("v=spf1 include:loop.example ~all", resolver), 2)   # loop is cut, not followed

    def test_plan_rejects_nonsense_and_spreads_mailboxes_evenly(self):
        for kwargs in ({"daily_volume": 0}, {"daily_volume": 100, "per_mailbox_cap": 0}):
            with self.assertRaises(ValueError):
                plan(**{"primary_domain": "acme.example", **kwargs})
        p = plan(100, "acme.example")
        self.assertEqual([len(row["mailboxes"]) for row in p["layout"]], [2, 2])
        self.assertEqual(sum(len(row["mailboxes"]) for row in p["layout"]), p["mailboxes"])

    def test_cli_audit_refuses_to_grade_a_real_domain_against_sample_data(self):
        import contextlib, io, sys
        from unittest import mock
        import inbox_stack
        with mock.patch.object(sys, "argv", ["inbox_stack.py", "audit", "yourbrand.example"]), \
                contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as exit_:
            inbox_stack.main()
        self.assertEqual(exit_.exception.code, 2)
        self.assertIn("--live", err.getvalue())
        with mock.patch.object(sys, "argv", ["inbox_stack.py", "plan", "--volume", "0", "--domain", "acme.example"]), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit_:
            inbox_stack.main()
        self.assertEqual(exit_.exception.code, 2)


class DistributeTest(unittest.TestCase):
    def setUp(self):
        from inbox_stack import todays_caps
        self.plan = plan(600, "acme.example")
        self.caps = todays_caps(self.plan, business_day=5)       # 13 per mailbox on day 5

    def test_ramp_caps(self):
        from inbox_stack import todays_caps
        self.assertEqual({m["cap"] for m in self.caps}, {13})
        self.assertEqual({m["cap"] for m in todays_caps(self.plan, 99)}, {30})

    def test_load_is_level_and_never_exceeds_a_cap(self):
        from inbox_stack import distribute
        d = distribute(240, self.caps)
        self.assertEqual(set(d["assigned"].values()), {10})
        self.assertEqual(set(d["per_domain"].values()), {30})
        self.assertEqual(d["overflow"], 0)

    def test_paused_mailbox_gets_nothing_and_overflow_is_reported_not_squeezed_in(self):
        from inbox_stack import distribute
        self.caps[0]["cap"] = 0
        d = distribute(1000, self.caps)
        self.assertEqual(d["assigned"][self.caps[0]["address"]], 0)
        self.assertEqual(max(d["assigned"].values()), 13)
        self.assertEqual(d["overflow"], 1000 - 23 * 13)

    def test_domain_cap_and_rotation(self):
        from inbox_stack import distribute
        d = distribute(1000, self.caps, domain_cap=20)
        self.assertEqual(set(d["per_domain"].values()), {20})
        first = lambda rotate: max(distribute(1, self.caps, rotate=rotate)["assigned"].items(), key=lambda kv: kv[1])[0]
        self.assertNotEqual(first(0), first(1))
        self.assertEqual(distribute(5, []), {"assigned": {}, "per_domain": {}, "overflow": 5})


class PlacementTest(unittest.TestCase):
    SEEDS = [{"provider": "gmail", "address": "a@gmail.example", "host": "h", "password_env": "X"},
             {"provider": "gmail", "address": "b@gmail.example", "host": "h", "password_env": "X"},
             {"provider": "outlook", "address": "c@outlook.example", "host": "h", "password_env": "X"},
             {"provider": "outlook", "address": "d@outlook.example", "host": "h", "password_env": "X"}]
    LANDED = {"a@gmail.example": {"INBOX": ["Hi [tok-123456]"]},
              "b@gmail.example": {"[Gmail]/Spam": ["Hi [tok-123456]"]},
              "c@outlook.example": {"INBOX": ["Hi [other-token]"], "Junk Email": []}}

    def connect(self, seed):
        from _placement import FakeIMAP
        if seed["address"] not in self.LANDED:
            raise ConnectionError("login failed")
        return FakeIMAP(self.LANDED[seed["address"]])

    def test_finds_inbox_spam_missing_and_survives_a_broken_seed(self):
        from _placement import check_placement, summarize
        results = check_placement(self.SEEDS, "tok-123456", self.connect)
        self.assertEqual([r["placement"] for r in results], ["inbox", "spam", "missing", "error"])
        summary = summarize(results)
        self.assertEqual(summary["gmail"]["inbox_rate"], 0.5)
        self.assertEqual((summary["outlook"]["missing"], summary["outlook"]["error"], summary["outlook"]["inbox_rate"]), (1, 1, 0.0))

    def test_token_is_validated_and_live_password_comes_only_from_the_environment(self):
        import os
        from _placement import check_placement, imap_connect
        with self.assertRaises(ValueError):
            check_placement(self.SEEDS, 'x" OR ALL "', self.connect)
        os.environ.pop("SEED_TEST_MISSING", None)
        with self.assertRaises(KeyError):                          # raised before any connection is opened
            imap_connect({"address": "a@gmail.example", "host": "imap.invalid", "password_env": "SEED_TEST_MISSING"})


if __name__ == "__main__":
    unittest.main()
