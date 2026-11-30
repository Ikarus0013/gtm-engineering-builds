import json
import unittest

from visitor_deanon import (alerts, identify, match_crm, page_weight, rdap_resolver,
                            sessionize, table_resolver)

UA = "Mozilla/5.0 Chrome/131.0"
RANGES = [{"cidr": "203.0.113.0/24", "org": "Coastal Broadband", "domain": "", "kind": "isp"},
          {"cidr": "203.0.113.64/26", "org": "Acme Inc", "domain": "acme.example", "kind": "business"},
          {"cidr": "198.51.100.0/24", "org": "Globex Corp", "domain": "globex.example", "kind": "business"}]
T = 1_800_000_000


def view(ip, path, ts=T, ua=UA):
    return {"ts": ts, "ip": ip, "path": path, "user_agent": ua}


class VisitorTest(unittest.TestCase):
    def setUp(self):
        self.resolve = table_resolver(RANGES)

    def test_longest_prefix_wins_and_internal_or_bad_ips_are_unresolved(self):
        self.assertEqual(self.resolve("203.0.113.70")["org"], "Acme Inc")
        self.assertEqual(self.resolve("203.0.113.5")["kind"], "isp")
        self.assertIsNone(self.resolve("10.1.2.3"))
        self.assertIsNone(self.resolve("not-an-ip"))
        self.assertIsNone(self.resolve("192.0.2.1"))

    def test_funnel_filters_bots_isps_and_unknowns(self):
        views = [view("203.0.113.70", "/pricing"), view("203.0.113.70", "/pricing", ua="Googlebot/2.1"),
                 view("203.0.113.70", "/pricing", ua=""), view("203.0.113.5", "/pricing"),
                 view("192.0.2.1", "/pricing")]
        companies, funnel = identify(views, self.resolve)
        self.assertEqual(funnel, {"views": 5, "bot": 2, "unresolved": 1, "non_business": 1, "business": 1})
        self.assertEqual(list(companies), ["acme.example"])

    def test_sessions_split_on_30_minute_gap(self):
        views = [view("1.1.1.1", "/a", T), view("1.1.1.1", "/b", T + 600), view("1.1.1.1", "/c", T + 600 + 1801)]
        self.assertEqual([len(s["paths"]) for s in sessionize(views)], [2, 1])

    def test_score_counts_distinct_pages_once_and_rewards_multiple_visitors(self):
        views = [view("203.0.113.70", "/pricing"), view("203.0.113.70", "/pricing?plan=team"),
                 view("203.0.113.70", "/pricing/"), view("203.0.113.71", "/demo")]
        companies, _ = identify(views, self.resolve)
        self.assertEqual(companies["acme.example"]["score"], 10 + 15 + 5)

    def test_page_weights(self):
        self.assertEqual(page_weight("/pricing/enterprise"), 10)
        self.assertEqual(page_weight("/careers/ae"), -8)
        self.assertEqual(page_weight("/"), 1)
        self.assertEqual(page_weight("/unknown-page"), 1)

    def test_alert_routes_to_owner_and_respects_cooldown(self):
        companies, _ = identify([view("203.0.113.70", "/pricing"), view("203.0.113.70", "/demo")], self.resolve)
        match_crm(companies, [{"domain": "acme.example", "name": "Acme", "status": "prospect", "owner": "Priya"}])
        state = {}
        first = alerts(companies, state, T)
        self.assertEqual((first[0]["owner"], first[0]["score"]), ("Priya", 25))
        self.assertEqual(alerts(companies, state, T + 3600), [])
        self.assertEqual(len(alerts(companies, state, T + 25 * 3600, fresh_hours=48)), 1)

    def test_customer_docs_traffic_does_not_alert_but_net_new_does(self):
        views = [view("203.0.113.70", p) for p in ("/docs/a", "/docs/b", "/docs/c", "/integrations/x", "/security")]
        views += [view("198.51.100.9", "/demo")]
        companies, _ = identify(views, self.resolve)
        match_crm(companies, [{"domain": "acme.example", "name": "Acme", "status": "customer", "owner": "Mara"}])
        out = alerts(companies, {}, T)
        self.assertEqual([(a["org"], a["status"]) for a in out], [("Globex Corp", "net new")])

    def test_rdap_resolver_parses_caches_flags_isps_and_survives_errors(self):
        calls = []

        def fetch(url):
            calls.append(url)
            if url.endswith("9.9.9.9"):
                raise TimeoutError
            name = "Coastal Broadband" if url.endswith("5.5.5.5") else "ACME-NET"
            return json.dumps({"name": name, "entities": [
                {"roles": ["registrant"], "vcardArray": ["vcard", [["fn", {}, "text", "Acme, Inc." if name == "ACME-NET" else name]]]}]})
        resolve = rdap_resolver(fetch)
        self.assertEqual(resolve("8.8.4.4"), {"org": "Acme, Inc.", "domain": "", "kind": "business"})
        resolve("8.8.4.4")
        self.assertEqual(len(calls), 1)
        self.assertEqual(resolve("5.5.5.5")["kind"], "isp")
        self.assertIsNone(resolve("9.9.9.9"))

    def test_crm_match_falls_back_to_normalized_name_without_domain(self):
        companies = {"acme": {"org": "Acme, Inc.", "domain": ""}}
        match_crm(companies, [{"domain": "acme.example", "name": "ACME", "status": "prospect", "owner": "P"}])
        self.assertEqual(companies["acme"]["account"]["owner"], "P")

    def test_top_pages_tie_break_is_stable(self):
        views = [view("203.0.113.70", p) for p in ("/security", "/integrations/b", "/integrations/a", "/demo")]
        companies, _ = identify(views, self.resolve)
        self.assertEqual(companies["acme.example"]["top_pages"], ["/demo", "/integrations/a", "/integrations/b"])

    def test_stale_visits_do_not_alert(self):
        companies, _ = identify([view("203.0.113.70", "/demo"), view("203.0.113.70", "/pricing")], self.resolve)
        match_crm(companies, [])
        self.assertEqual(alerts(companies, {}, now=T + 30 * 86400), [])
        self.assertEqual(len(alerts(companies, {}, now=T + 3600)), 1)
        self.assertEqual(len(alerts(companies, {}, now=T + 30 * 86400, fresh_hours=31 * 24)), 1)

    def test_rdap_never_sees_internal_ips(self):
        asked = []
        def fetch(url):
            asked.append(url)
            return json.dumps({"name": "PRIVATE-ADDRESS-ABLK-RFC1918-IANA-RESERVED"})
        resolve = rdap_resolver(fetch)
        self.assertIsNone(resolve("10.0.0.5"))
        self.assertIsNone(resolve("not-an-ip"))
        self.assertEqual(asked, [])

    def test_null_user_agent_counts_as_bot(self):
        _, funnel = identify([{"ts": T, "ip": "203.0.113.70", "path": "/pricing", "user_agent": None}], self.resolve)
        self.assertEqual(funnel["bot"], 1)


if __name__ == "__main__":
    unittest.main()
