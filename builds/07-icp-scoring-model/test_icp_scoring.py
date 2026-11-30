import json
import unittest
from pathlib import Path

from icp_scoring import attr_score, auc, backtest, bucket, fit, load_csv, score_account, split, tier_for

DATA = Path(__file__).parent / "sample_data"
CONFIG = json.loads((DATA / "icp_config.json").read_text())
PERFECT = {"industry": "saas", "employees": "2000", "region": "na", "funding_stage": "series_b",
           "tech": "salesforce|hubspot|marketo", "hiring_sales": "true"}


class ScoringTest(unittest.TestCase):
    def test_perfect_account_scores_100_and_explains_every_point(self):
        res = score_account(PERFECT, CONFIG)
        self.assertEqual(res["score"], 100.0)
        self.assertEqual(res["tier"], "A")
        self.assertAlmostEqual(sum(w["points"] for w in res["why"]), 100.0, places=1)

    def test_missing_and_unknown_values_fall_back_to_defaults(self):
        res = score_account({"industry": "gov", "employees": "n/a"}, CONFIG)
        self.assertEqual(res["tier"], "D")
        self.assertLess(res["score"], 15)

    def test_bands_and_open_ended_top_band(self):
        cfg = CONFIG["attributes"]["employees"]
        self.assertEqual(bucket(cfg, "50"), "11-50")
        self.assertEqual(bucket(cfg, "51"), "51-500")
        self.assertEqual(bucket(cfg, "90000"), "5001+")
        self.assertEqual(bucket(cfg, ""), "unknown")

    def test_set_attribute_sums_and_caps_at_one(self):
        cfg = CONFIG["attributes"]["tech"]
        self.assertAlmostEqual(attr_score(cfg, "salesforce|unknown_tool")[0], 0.4)
        self.assertEqual(attr_score(cfg, "salesforce|hubspot|outreach|gong")[0], 1.0)

    def test_tier_thresholds(self):
        tiers = {"A": 70, "B": 50, "C": 30}
        self.assertEqual([tier_for(s, tiers) for s in (70, 69.9, 50, 30, 29)], ["A", "B", "B", "C", "D"])

    def test_auc_by_hand(self):
        self.assertEqual(auc([0.9, 0.8, 0.2, 0.1], [True, True, False, False]), 1.0)
        self.assertEqual(auc([0.1, 0.9], [True, False]), 0.0)
        self.assertEqual(auc([0.5, 0.5], [True, False]), 0.5)

    def test_backtest_tiers_are_ordered_on_sample_history(self):
        bt = backtest(load_csv(DATA / "historical_deals.csv"), CONFIG)
        rates = {t["tier"]: t["win_rate"] for t in bt["tiers"]}
        self.assertGreater(rates["A"], rates["D"])
        self.assertGreater(bt["auc"], 0.6)
        self.assertEqual(sum(t["deals"] for t in bt["tiers"]), bt["deals"])

    def test_fit_gives_weight_to_the_attribute_that_predicts_wins(self):
        deals = []
        for i in range(60):
            hiring = i % 2 == 0
            deals.append({"domain": f"d{i}.example", "industry": "saas", "employees": "100", "region": "na",
                          "funding_stage": "seed", "tech": "", "hiring_sales": str(hiring).lower(),
                          "outcome": "won" if hiring else "lost"})
        fitted = fit(deals, CONFIG)
        self.assertGreater(fitted["attributes"]["hiring_sales"]["weight"], 95)
        self.assertEqual(fitted["attributes"]["hiring_sales"]["scores"], {"false": 0.0, "true": 1.0})
        self.assertEqual(CONFIG["attributes"]["hiring_sales"]["weight"], 5)  # input config untouched

    def test_fitted_weights_beat_hand_weights_on_holdout(self):
        train, hold = split(load_csv(DATA / "historical_deals.csv"))
        self.assertGreater(backtest(hold, fit(train, CONFIG))["auc"], backtest(hold, CONFIG)["auc"])

    def test_split_is_stable_and_disjoint(self):
        deals = load_csv(DATA / "historical_deals.csv")
        a, b = split(deals)
        self.assertEqual(split(deals)[0], a)
        self.assertEqual(len(a) + len(b), len(deals))
        self.assertFalse({d["domain"] for d in a} & {d["domain"] for d in b})


class RegressionTest(unittest.TestCase):
    def test_empty_history(self):
        self.assertEqual(backtest([], CONFIG)["deals"], 0)
        with self.assertRaises(ValueError) as ctx:
            fit([], CONFIG)
        self.assertIn("won and one lost", str(ctx.exception))

    def test_set_tokens_are_stripped_and_accept_other_separators(self):
        clean = attr_score(CONFIG["attributes"]["tech"], "salesforce|hubspot")
        self.assertEqual(attr_score(CONFIG["attributes"]["tech"], "Salesforce | HubSpot"), clean)
        self.assertEqual(attr_score(CONFIG["attributes"]["tech"], "salesforce, hubspot"), clean)
        self.assertGreater(clean[0], 0)

    def test_messy_employee_counts_land_in_a_band(self):
        cfg = CONFIG["attributes"]["employees"]
        self.assertEqual(bucket(cfg, "1,200"), bucket(cfg, "1200"))
        self.assertNotEqual(bucket(cfg, "10.5"), "unknown")

    def test_fit_rescales_tier_cutoffs_to_keep_tier_sizes(self):
        deals = load_csv(DATA / "historical_deals.csv")
        fitted = fit(deals, CONFIG)
        self.assertNotEqual(fitted["tiers"], CONFIG["tiers"])
        before, after = backtest(deals, CONFIG), backtest(deals, fitted)
        for b, a in zip(before["tiers"], after["tiers"]):
            self.assertLessEqual(abs(b["deals"] - a["deals"]), 0.05 * len(deals))


if __name__ == "__main__":
    unittest.main()
