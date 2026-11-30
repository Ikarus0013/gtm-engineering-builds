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


if __name__ == "__main__":
    unittest.main()
