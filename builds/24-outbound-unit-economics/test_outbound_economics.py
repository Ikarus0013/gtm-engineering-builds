import json
import math
import unittest
from pathlib import Path

from outbound_economics import breakeven_reply_rate, model, reply_rate_table, sensitivity, size_for_meetings, with_value

SIMPLE = {
    "infrastructure": {"mailboxes": 10, "mailboxes_per_domain": 3, "sends_per_mailbox_per_day": 20,
                       "send_days_per_month": 20, "emails_per_lead": 4},
    "costs": {"domain_per_year": 12, "mailbox_per_month": 5, "sending_tool_per_month": 100,
              "other_tools_per_month": 0, "data_per_lead": 0.10, "hourly_rate": 50, "ops_hours_per_month": 10,
              "minutes_per_positive_reply": 30, "hours_per_meeting": 1},
    "rates": {"reply": 0.05, "positive_share": 0.4, "positive_to_meeting": 0.5, "show": 0.8,
              "meeting_to_opp": 0.5, "opp_to_win": 0.25},
    "deal": {"acv": 12000, "gross_margin": 0.75},
}


class EconomicsTest(unittest.TestCase):
    def test_funnel_and_costs_by_hand(self):
        m = model(SIMPLE)
        self.assertEqual((m["domains"], m["emails"], m["leads"]), (4, 4000, 1000))
        self.assertAlmostEqual(m["replies"], 50)
        self.assertAlmostEqual(m["positive_replies"], 20)
        self.assertAlmostEqual(m["meetings_booked"], 10)
        self.assertAlmostEqual(m["meetings_held"], 8)
        self.assertAlmostEqual(m["opportunities"], 4)
        self.assertAlmostEqual(m["customers"], 1)
        self.assertAlmostEqual(m["cost_infrastructure"], 4 + 50 + 100)      # domains + mailboxes + tool
        self.assertAlmostEqual(m["cost_data"], 100)
        self.assertAlmostEqual(m["people_hours"], 10 + 20 * 0.5 + 8)
        self.assertAlmostEqual(m["cost_people"], 28 * 50)
        self.assertAlmostEqual(m["cost_total"], 1654)
        self.assertAlmostEqual(m["cost_per_meeting_held"], 1654 / 8)
        self.assertAlmostEqual(m["cac"], 1654)
        self.assertAlmostEqual(m["cac_payback_months"], 1654 / 750)
        self.assertAlmostEqual(m["roi_first_year"], 9000 / 1654)

    def test_zero_rate_gives_infinite_unit_costs_not_a_crash(self):
        m = model(with_value(SIMPLE, "rates.reply", 0))
        self.assertTrue(math.isinf(m["cac"]) and math.isinf(m["cost_per_meeting_held"]))
        self.assertEqual(m["customers"], 0)

    def test_with_value_does_not_mutate(self):
        with_value(SIMPLE, "rates.reply", 0.5)
        self.assertEqual(SIMPLE["rates"]["reply"], 0.05)

    def test_breakeven_reply_rate_is_where_margin_equals_cost(self):
        be = breakeven_reply_rate(SIMPLE)
        m = model(with_value(SIMPLE, "rates.reply", be))
        self.assertAlmostEqual(m["first_year_gross_margin"], m["cost_total"], places=3)
        self.assertLess(be, SIMPLE["rates"]["reply"])   # the sample motion is profitable
        hopeless = with_value(SIMPLE, "deal.acv", 1)
        self.assertIsNone(breakeven_reply_rate(hopeless))

    def test_sensitivity_direction_and_ordering(self):
        rows = sensitivity(SIMPLE, ["rates.reply", "costs.data_per_lead", "costs.hourly_rate"])
        by = {r["input"]: r for r in rows}
        self.assertLess(by["rates.reply"]["cac_change_if_higher"], 0)        # more replies, cheaper customers
        self.assertGreater(by["rates.reply"]["cac_change_if_lower"], 0)
        self.assertGreater(by["costs.hourly_rate"]["cac_change_if_higher"], 0)
        self.assertEqual([r["cac_range"] for r in rows], sorted((r["cac_range"] for r in rows), reverse=True))

    def test_reply_rate_table_improves_monotonically(self):
        cacs = [r["cac"] for r in reply_rate_table(SIMPLE, [0.01, 0.02, 0.04, 0.08])]
        self.assertEqual(cacs, sorted(cacs, reverse=True))

    def test_sizing_for_a_meeting_target(self):
        s = size_for_meetings(SIMPLE, 16)            # double the 8 meetings the 10 mailboxes produce
        self.assertAlmostEqual(s["leads_per_month"], 2000)
        self.assertEqual((s["mailboxes"], s["domains"]), (20, 7))
        self.assertAlmostEqual(model(with_value(SIMPLE, "infrastructure.mailboxes", 20))["meetings_held"], 16)
        s = size_for_meetings(SIMPLE, 9)             # partial mailboxes round up
        self.assertEqual(s["mailboxes"], 12)
        with self.assertRaises(ValueError):
            size_for_meetings(with_value(SIMPLE, "rates.show", 0), 10)

    def test_tam_runway(self):
        a = with_value(SIMPLE, "infrastructure.tam_contacts", 10000)
        self.assertAlmostEqual(size_for_meetings(a, 16)["months_until_tam_is_exhausted"], 5)

    def test_sample_assumptions_load_and_run(self):
        a = json.loads((Path(__file__).parent / "sample_data" / "assumptions.json").read_text())
        self.assertGreater(model(a)["meetings_held"], 0)

    def test_sensitivity_never_pushes_a_rate_above_one(self):
        a = with_value(SIMPLE, "rates.show", 0.9)
        row = sensitivity(a, ["rates.show"])[0]
        self.assertAlmostEqual(row["cac_if_higher"], model(with_value(a, "rates.show", 1.0))["cac"])


if __name__ == "__main__":
    unittest.main()
