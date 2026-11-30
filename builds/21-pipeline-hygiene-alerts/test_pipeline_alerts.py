import unittest
from datetime import date

from pipeline_alerts import Config, assess, digests, percentile, stage_baselines

TODAY = date(2026, 5, 18)
BASE = {"Proposal": 18.0}


def opp(**kw):
    o = {"id": "O1", "name": "Deal", "owner": "ana", "stage": "Proposal", "amount": 50000,
         "close_date": "2026-06-20", "stage_entered_at": "2026-05-10", "last_activity_at": "2026-05-15",
         "next_step": "Call on Thursday", "contacts": 3, "history": []}
    o.update(kw)
    return o


def codes(o, **kw):
    return [f["code"] for f in assess(o, TODAY, BASE, **kw)["findings"]]


class ChecksTest(unittest.TestCase):
    def test_healthy_deal_has_no_findings(self):
        a = assess(opp(), TODAY, BASE)
        self.assertEqual((a["findings"], a["risk"], a["band"]), ([], 0, "low"))

    def test_stale_uses_per_stage_limit(self):
        self.assertEqual(codes(opp(last_activity_at="2026-05-08")), ["stale"])  # 10d > 7d for Proposal
        self.assertEqual(codes(opp(stage="Discovery", last_activity_at="2026-05-08")), [])  # 10d <= 14d
        self.assertEqual(codes(opp(last_activity_at=None)), ["no_activity"])

    def test_missing_next_step(self):
        self.assertEqual(codes(opp(next_step="  ")), ["no_next_step"])

    def test_close_date_in_the_past(self):
        a = assess(opp(close_date="2026-05-08"), TODAY, BASE)
        self.assertEqual(a["findings"][0]["detail"], "close date passed 10d ago")
        self.assertEqual(codes(opp(close_date="2026-05-18")), [])  # today is not late

    def test_close_date_pushes_count_only_moves_outward(self):
        push = lambda old, new: {"at": "", "field": "close_date", "old": old, "new": new}
        self.assertEqual(codes(opp(history=[push("2026-04-01", "2026-05-01")])), [])
        self.assertEqual(codes(opp(history=[push("2026-04-01", "2026-05-01"), push("2026-05-01", "2026-04-20")])), [])
        three = [push("2026-03-01", "2026-04-01"), push("2026-04-01", "2026-05-01"), push("2026-05-01", "2026-06-20")]
        a = assess(opp(history=three), TODAY, BASE)
        self.assertEqual([(f["code"], f["points"]) for f in a["findings"]], [("close_date_pushed", 15)])

    def test_stuck_in_stage_against_won_deal_baseline(self):
        self.assertEqual(codes(opp(stage_entered_at="2026-04-20")), ["stuck_in_stage"])
        self.assertEqual(codes(opp(stage="Demo", stage_entered_at="2026-01-01")), [])  # no baseline, no claim

    def test_single_threaded_ignored_in_early_stages(self):
        self.assertEqual(codes(opp(contacts=1)), ["single_threaded"])
        self.assertEqual(codes(opp(contacts=1, stage="Discovery")), [])

    def test_amount_cut_compares_original_to_current(self):
        cut = lambda old, new: {"at": "", "field": "amount", "old": old, "new": new}
        self.assertEqual(codes(opp(amount=40000, history=[cut(60000, 50000), cut(50000, 40000)])), ["amount_cut"])
        self.assertEqual(codes(opp(amount=46000, history=[cut(50000, 46000)])), [])

    def test_risk_is_capped_and_banded(self):
        bad = opp(last_activity_at=None, next_step="", close_date="2026-04-01", stage_entered_at="2026-03-01", contacts=1)
        a = assess(bad, TODAY, BASE)
        self.assertEqual((a["risk"], a["band"]), (100, "high"))
        self.assertEqual(assess(opp(next_step="", contacts=1), TODAY, BASE)["band"], "medium")

    def test_thresholds_are_configurable(self):
        self.assertEqual(codes(opp(last_activity_at="2026-05-08"), cfg=Config(stale_days={"Proposal": 30})), [])


class BaselineTest(unittest.TestCase):
    def test_percentile_interpolates(self):
        self.assertEqual(percentile([1, 2, 3, 4, 5], 0.75), 4)
        self.assertEqual(percentile([10, 20], 0.75), 17.5)
        self.assertEqual(percentile([7], 0.75), 7)

    def test_baselines_need_enough_history(self):
        rows = [{"stage": "Demo", "days": d} for d in (4, 8, 12, 16, 20)] + [{"stage": "Proposal", "days": 9}]
        self.assertEqual(stage_baselines(rows), {"Demo": 16.0})


class DigestTest(unittest.TestCase):
    TEAM = {"quarter_end": "2026-06-30", "reps": {"ana": {"manager": "mia", "quota": 200000, "closed_won": 100000},
                                                  "ben": {"manager": "mia", "quota": 100000, "closed_won": 100000}}}

    def test_coverage_counts_in_quarter_pipeline_against_remaining_quota(self):
        deals = [assess(opp(id="A", amount=150000), TODAY, BASE),
                 assess(opp(id="B", amount=100000, last_activity_at=None, next_step="", contacts=1), TODAY, BASE),
                 assess(opp(id="C", amount=500000, close_date="2026-09-30"), TODAY, BASE)]
        ana = digests(deals, self.TEAM)["reps"]["ana"]
        self.assertEqual((ana["pipeline_in_quarter"], ana["quota_gap"]), (250000, 100000))
        self.assertEqual((ana["coverage"], ana["healthy_coverage"], ana["coverage_ok"]), (2.5, 1.5, False))
        self.assertEqual(ana["at_risk_amount"], 100000)
        self.assertEqual([d["id"] for d in ana["deals"]], ["B", "C", "A"])  # riskiest first, then biggest

    def test_deal_with_unknown_owner_is_reported_not_dropped(self):
        out = digests([assess(opp(id="X", owner="zed"), TODAY, BASE)], self.TEAM)
        self.assertEqual([d["id"] for d in out["unowned"]], ["X"])

    def test_missing_close_date_amount_and_contacts_do_not_crash(self):
        a = assess(opp(close_date=None, amount=None, contacts=None), TODAY, BASE)
        self.assertEqual([f["code"] for f in a["findings"]], ["no_close_date", "single_threaded"])
        self.assertEqual((a["amount"], a["close_date"]), (0.0, None))
        self.assertEqual(digests([a], self.TEAM)["reps"]["ana"]["pipeline_in_quarter"], 0)

    def test_quota_already_hit_has_no_coverage_number(self):
        out = digests([], self.TEAM)
        self.assertIsNone(out["reps"]["ben"]["coverage"])
        self.assertTrue(out["reps"]["ben"]["coverage_ok"])
        self.assertEqual(out["managers"]["mia"]["quota_gap"], 100000)


if __name__ == "__main__":
    unittest.main()
