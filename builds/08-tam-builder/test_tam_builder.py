import json
import unittest
from pathlib import Path

from tam_builder import build, coverage, dedupe, icp_fail_reason, load_csv, lookalike, norm_domain, similarity

DATA = Path(__file__).parent / "sample_data"
CONFIG = json.loads((DATA / "tam_config.json").read_text())
W = CONFIG["lookalike"]["weights"]


def co(domain, industry="saas", employees=100, region="na", tech="salesforce", contacts=3):
    return {"domain": domain, "industry": industry, "employees": employees, "region": region,
            "tech": tech, "contacts_found": contacts}


class TamTest(unittest.TestCase):
    def test_domain_normalisation_and_dedupe(self):
        self.assertEqual(norm_domain("https://www.Acme.example/about?x=1"), "acme.example")
        rows, removed, blank = dedupe([co("acme.example"), co("WWW.acme.example"), co(""), co(" ")])
        self.assertEqual([r["domain"] for r in rows], ["acme.example"])
        self.assertEqual((removed, blank), (1, 2))  # blank domains are not duplicates of each other

    def test_icp_filter_reports_first_failed_reason(self):
        icp = CONFIG["icp"]
        self.assertIsNone(icp_fail_reason(co("a.example"), icp))
        self.assertEqual(icp_fail_reason(co("a.example", industry="mining"), icp), "industry")
        self.assertEqual(icp_fail_reason(co("a.example", employees=5), icp), "employees")
        self.assertEqual(icp_fail_reason(co("a.example", region="apac"), icp), "region")

    def test_similarity_bounds_and_ordering(self):
        seed = co("seed.example", tech="salesforce|gong")
        self.assertAlmostEqual(similarity(seed, seed, W), 1.0)
        twin = co("twin.example", employees=120, tech="salesforce|gong")
        far = co("far.example", industry="fintech", employees=2500, region="emea", tech="hubspot")
        self.assertGreater(similarity(twin, seed, W), 0.9)
        self.assertLess(similarity(far, seed, W), 0.2)

    def test_lookalike_uses_top_k_nearest_customers(self):
        best = [co("b1.example"), co("b2.example", industry="fintech", employees=2000, tech="hubspot")]
        score, nearest = lookalike(co("x.example"), best, {"weights": W, "top_k": 1})
        self.assertEqual((score, nearest), (100.0, "b1.example"))
        score_k2, _ = lookalike(co("x.example"), best, {"weights": W, "top_k": 2})
        self.assertLess(score_k2, 100.0)

    def test_exclusions_are_removed_with_reasons_and_customers_always_excluded(self):
        universe = [co("cust.example"), co("comp.example"), co("dnc.example"), co("keep.example")]
        result = build(universe, [{"domain": "cust.example", "arr": "100"}],
                       [{"domain": "https://www.comp.example/", "reason": "competitor"},
                        {"domain": "dnc.example", "reason": "dnc"},
                        {"domain": "cust.example", "reason": "dnc"}], CONFIG)
        self.assertEqual([a["domain"] for a in result["accounts"]], ["keep.example"])
        self.assertEqual(result["funnel"]["excluded"], {"customer": 1, "competitor": 1, "dnc": 1})

    def test_coverage_math(self):
        cfg = {"personas_per_account": 3, "reps": 2, "accounts_per_rep_per_month": 5,
               "daily_sends": 10, "steps_per_contact": 4, "send_days_per_month": 20}
        accounts = [co("a.example", contacts=5), co("b.example", contacts=1), co("c.example", contacts=0)]
        c = coverage(accounts, cfg)
        self.assertEqual(c["contacts_needed"], 9)
        self.assertEqual(c["contacts_found"], 4)  # 5 is capped at the 3 personas we need
        self.assertEqual(c["accounts_with_no_contact"], 1)
        self.assertEqual(c["months_to_work_every_account"], 0.3)
        self.assertEqual(c["months_of_sending_runway"], 0.1)  # 16 emails / 200 per month
        self.assertEqual(c["months_of_runway_at_full_coverage"], 0.2)

    def test_sample_data_funnel_adds_up(self):
        result = build(load_csv(DATA / "universe.csv"), load_csv(DATA / "customers.csv"),
                       load_csv(DATA / "exclusions.csv"), CONFIG)
        f = result["funnel"]
        self.assertEqual(f["universe_rows"] - f["duplicates_removed"] - sum(f["failed_icp"].values())
                         - sum(f["excluded"].values()), f["tam"])
        self.assertEqual(f["duplicates_removed"], 1)
        scores = [a["lookalike_score"] for a in result["accounts"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        domains = {a["domain"] for a in result["accounts"]}
        self.assertFalse(domains & {"initech.example", "hooli.example", "stark.example", "aperture.example"})
        self.assertEqual(len(result["best_customers"]), 4)
        self.assertNotIn("wayne.example", result["best_customers"])  # lowest ARR is not a seed

    def test_customers_outside_the_universe_warn_or_seed_from_their_own_row(self):
        universe = [co("a.example"), co("b.example")]
        bare = build(universe, [{"domain": "gone.example", "arr": "100"}], [], CONFIG)
        self.assertTrue(bare["warnings"])
        self.assertEqual(bare["best_customers"], [])
        rich = build(universe, [dict(co("gone.example"), arr="100")], [], CONFIG)
        self.assertEqual((rich["warnings"], rich["best_customers"]), ([], ["gone.example"]))
        self.assertGreater(rich["accounts"][0]["lookalike_score"], 0)

    def test_messy_numbers_do_not_crash(self):
        cov = coverage([co("a.example", contacts="3.0"), co("b.example", contacts=""), co("c.example", contacts="x")],
                       CONFIG["coverage"])
        self.assertEqual(cov["accounts_with_no_contact"], 2)
        score, _ = lookalike(co("a.example"), [co("b.example")], {**CONFIG["lookalike"], "top_k": 0})
        self.assertGreater(score, 0)


if __name__ == "__main__":
    unittest.main()
