import random
import unittest
from collections import Counter
from datetime import date

import experiment_harness
from experiment_harness import (assign, chi2_sf, holm, inv_phi, phi, readout, sample_size, srm_check,
                                two_proportion_test)

AB = {"A": 1, "B": 1}
UNITS = [f"acct-{i}" for i in range(20000)]


def experiment(**kw):
    exp = {"name": "t", "control": "A", "variants": AB, "holdout": 0.10, "min_per_arm": 1000,
           "started": "2026-04-06", "horizon_days": 14}
    exp.update(kw)
    return exp


def simulate(exp, rates, units=UNITS, seed=1):
    rng = random.Random(seed)
    return {u: rng.random() < rates[assign(u, exp["name"], exp["variants"], exp["holdout"])] for u in units}


class AssignTest(unittest.TestCase):
    def test_deterministic_and_matches_weights(self):
        weights = {"A": 2, "B": 1, "C": 1}
        first = [assign(u, "exp", weights, holdout=0) for u in UNITS]
        self.assertEqual(first, [assign(u, "exp", weights, holdout=0) for u in UNITS])
        share = {k: v / len(UNITS) for k, v in Counter(first).items()}
        self.assertAlmostEqual(share["A"], 0.50, delta=0.015)
        self.assertAlmostEqual(share["B"], 0.25, delta=0.015)

    def test_holdout_is_the_same_units_in_every_experiment(self):
        held = [{u for u in UNITS if assign(u, name, AB) == "holdout"} for name in ("exp-1", "exp-2")]
        self.assertEqual(held[0], held[1])
        self.assertAlmostEqual(len(held[0]) / len(UNITS), 0.10, delta=0.01)

    def test_experiments_are_independent_of_each_other(self):
        same = sum(assign(u, "exp-1", AB, 0) == assign(u, "exp-2", AB, 0) for u in UNITS) / len(UNITS)
        self.assertAlmostEqual(same, 0.5, delta=0.02)


class StatsTest(unittest.TestCase):
    def test_normal_cdf_and_inverse(self):
        self.assertAlmostEqual(phi(1.96), 0.975, places=4)
        self.assertAlmostEqual(inv_phi(0.975), 1.959964, places=5)
        self.assertAlmostEqual(inv_phi(0.80), 0.841621, places=5)

    def test_sample_size_matches_published_tables(self):
        self.assertAlmostEqual(sample_size(0.10, 0.20), 3841, delta=3)  # 10% -> 12%, alpha 0.05, power 0.80
        self.assertGreater(sample_size(0.10, 0.10), 3 * sample_size(0.10, 0.20))  # half the lift, ~4x the sample
        self.assertGreater(sample_size(0.10, 0.20, power=0.9), sample_size(0.10, 0.20))

    def test_two_proportion_z_test(self):
        t = two_proportion_test(100, 1000, 130, 1000)
        self.assertAlmostEqual(t["z"], 2.1028, places=3)
        self.assertAlmostEqual(t["p_value"], 0.0355, places=3)
        self.assertAlmostEqual(t["relative_lift"], 0.30)
        self.assertTrue(t["ci"][0] > 0 and t["ci"][0] < 0.03 < t["ci"][1])
        self.assertAlmostEqual(two_proportion_test(50, 500, 50, 500)["p_value"], 1.0)
        self.assertEqual(two_proportion_test(0, 100, 0, 100)["z"], 0.0)  # no conversions, no crash

    def test_chi_square_tail_against_critical_values(self):
        for x, df in ((3.841459, 1), (5.991465, 2), (18.307038, 10)):
            self.assertAlmostEqual(chi2_sf(x, df), 0.05, places=5)
        self.assertAlmostEqual(chi2_sf(0.5, 4), 0.973501, places=5)
        self.assertEqual(chi2_sf(0, 3), 1.0)

    def test_srm(self):
        self.assertTrue(srm_check({"A": 1000, "B": 1030}, AB)["ok"])
        self.assertFalse(srm_check({"A": 1000, "B": 1200}, AB)["ok"])
        self.assertTrue(srm_check({"A": 2000, "B": 1000}, {"A": 2, "B": 1})["ok"])

    def test_holm_is_step_down(self):
        out = holm({"a": 0.01, "b": 0.04, "c": 0.03})
        self.assertEqual([out[k]["significant"] for k in "abc"], [True, False, False])
        self.assertAlmostEqual(out["a"]["p_adjusted"], 0.03)
        self.assertAlmostEqual(out["b"]["p_adjusted"], 0.06)  # never below the previous adjusted p
        self.assertTrue(holm({"only": 0.04})["only"]["significant"])


class ReadoutTest(unittest.TestCase):
    RATES = {"A": 0.08, "B": 0.12, "holdout": 0.03}
    DAY_15 = date(2026, 4, 21)

    def test_real_effect_is_called_a_winner_after_the_horizon(self):
        exp = experiment()
        r = readout(exp, simulate(exp, self.RATES), self.DAY_15)
        self.assertEqual(r["blockers"], [])
        self.assertEqual(r["tests"]["B"]["verdict"], "winner")
        self.assertGreater(r["program_vs_holdout"]["diff"], 0.03)
        self.assertEqual(sum(a["n"] for a in r["arms"].values()), len(UNITS))

    def test_peeking_guard_blocks_early_and_small_readouts(self):
        exp = experiment()
        early = readout(exp, simulate(exp, self.RATES), date(2026, 4, 10))
        self.assertEqual(early["tests"]["B"]["verdict"], "keep running")
        self.assertLess(early["tests"]["B"]["p_value"], 0.05)  # significant-looking, still not called
        small = readout(exp, simulate(exp, self.RATES, UNITS[:500]), self.DAY_15)
        self.assertEqual(small["tests"]["B"]["verdict"], "keep running")
        self.assertIn("plan needs 1000", small["blockers"][0])

    def test_no_effect_is_not_a_winner(self):
        exp = experiment()
        r = readout(exp, simulate(exp, {"A": 0.08, "B": 0.08, "holdout": 0.03}), self.DAY_15)
        self.assertEqual(r["tests"]["B"]["verdict"], "no detectable difference")

    def test_worse_variant_is_a_loser(self):
        exp = experiment()
        r = readout(exp, simulate(exp, {"A": 0.12, "B": 0.08, "holdout": 0.03}), self.DAY_15)
        self.assertEqual(r["tests"]["B"]["verdict"], "loser")

    def test_sample_ratio_mismatch_invalidates_the_readout(self):
        exp = experiment()
        outcomes = simulate(exp, self.RATES)
        b_units = [u for u in outcomes if assign(u, "t", AB) == "B"]
        for u in b_units[: len(b_units) // 4]:  # tracking lost a quarter of arm B
            del outcomes[u]
        r = readout(exp, outcomes, self.DAY_15)
        self.assertFalse(r["srm"]["ok"])
        self.assertEqual(r["tests"]["B"]["verdict"], "invalid")

    def test_min_per_arm_defaults_to_the_sample_size_plan(self):
        exp = experiment(min_per_arm=None, baseline=0.08, mde_relative=0.40)
        self.assertEqual(readout(exp, simulate(exp, self.RATES), self.DAY_15)["needed_per_arm"], sample_size(0.08, 0.40))


class EdgeCaseTest(unittest.TestCase):
    TODAY = date(2026, 4, 30)

    def test_control_with_zero_conversions_renders(self):
        exp = experiment()
        r = readout(exp, {u: False for u in UNITS[:4000]}, self.TODAY)
        self.assertIsNone(r["tests"]["B"]["relative_lift"])
        self.assertIn("n/a relative", experiment_harness.render(r, "A"))

    def test_empty_and_tiny_outcomes_do_not_crash(self):
        r = readout(experiment(), {}, self.TODAY)
        self.assertEqual(r["tests"]["B"]["verdict"], "keep running")
        self.assertEqual(r["tests"]["B"]["p_value"], 1.0)
        experiment_harness.render(r, "A")
        readout(experiment(), {"acct-1": True}, self.TODAY)

    def test_sample_size_rejects_impossible_inputs(self):
        for baseline, lift in ((0.08, 0), (0, 0.2), (0.6, 1.0)):
            with self.assertRaises(ValueError):
                sample_size(baseline, lift)


if __name__ == "__main__":
    unittest.main()
