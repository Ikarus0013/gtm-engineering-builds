import unittest
from datetime import date

from champion_tracker import Tracker, classify, detect_moves, is_icp, priority, warm_paths

TODAY = date(2026, 11, 30)


def row(cid, domain, title, employees=500, industry="software", company="Co"):
    return {"contact_id": cid, "full_name": f"Person {cid}", "company": company if domain else "",
            "domain": domain, "title": title, "company_employees": str(employees) if domain else "",
            "company_industry": industry if domain else "", "as_of": "2026-11-30"}


PREV = [row("c1", "acme.example", "RevOps Manager")]
CHAMPS = [{"contact_id": "c1", "strength": "power_user", "relationship_owner": "Mara", "relationship": "CSM"}]


class ChampionTrackerTest(unittest.TestCase):
    def test_detects_move_retitle_and_departure_but_not_missing_rows(self):
        prev = [row("a", "acme.example", "Manager"), row("b", "acme.example", "Manager"),
                row("c", "acme.example", "Manager"), row("d", "acme.example", "Manager"),
                row("e", "acme.example", "Manager")]
        curr = [row("a", "tyrell.example", "VP"), row("b", "ACME.example ", "Director"),
                row("c", "", ""), row("d", "acme.example", "manager")]
        kinds = {m["contact_id"]: m["kind"] for m in detect_moves(prev, curr)}
        self.assertEqual(kinds, {"a": "moved", "b": "retitled", "c": "left"})

    def test_classification(self):
        crm = {"opp.example": {"status": "prospect", "open_opp": "yes"},
               "cold.example": {"status": "prospect", "open_opp": "no"},
               "cust.example": {"status": "customer", "open_opp": "no"}}
        def cat(domain, **kw):
            return classify(detect_moves(PREV, [row("c1", domain, "VP Sales", **kw)])[0], crm)
        self.assertEqual(cat("opp.example"), "prospect_open_opp")
        self.assertEqual(cat("cold.example"), "prospect_in_crm")
        self.assertEqual(cat("cust.example"), "existing_customer")
        self.assertEqual(cat("new.example"), "new_icp_account")
        self.assertEqual(cat("big.example", employees=90000), "non_icp")
        self.assertEqual(cat("odd.example", industry="mining"), "non_icp")
        self.assertEqual(cat(""), "left_workforce")

    def test_promotion_only_when_crossing_into_senior_title(self):
        up = detect_moves(PREV, [row("c1", "acme.example", "Director of RevOps")])[0]
        sideways = detect_moves(PREV, [row("c1", "acme.example", "RevOps Specialist")])[0]
        self.assertEqual(classify(up, {}), "promoted")
        self.assertEqual(classify(sideways, {}), "")

    def test_warm_paths_include_relationship_owner_and_ex_colleagues(self):
        move = detect_moves(PREV, [row("c1", "tyrell.example", "VP")])[0]
        history = [{"employee": "Jonas", "past_domain": "Tyrell.example", "from_year": "2020", "to_year": "2023"},
                   {"employee": "Sol", "past_domain": "other.example", "from_year": "2019", "to_year": "2020"}]
        paths = warm_paths(move, CHAMPS[0], history)
        self.assertEqual(len(paths), 2)
        self.assertIn("Jonas", paths[1])

    def test_priority_adds_strength_seniority_and_path(self):
        move = detect_moves(PREV, [row("c1", "tyrell.example", "VP Revenue Operations")])[0]
        self.assertEqual(priority("new_icp_account", move, CHAMPS[0], ["x"]), 70 + 10 + 10 + 5)
        self.assertEqual(priority("non_icp", move, CHAMPS[0], ["x"]), 10)

    def test_queue_is_idempotent_and_respects_ramp(self):
        tracker = Tracker()
        curr = [row("c1", "tyrell.example", "VP Revenue Operations")]
        first = tracker.process(PREV, curr, CHAMPS, [], [], TODAY)
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["act_on"], "2026-12-30")
        self.assertEqual(tracker.process(PREV, curr, CHAMPS, [], [], TODAY), [])
        self.assertEqual(tracker.due(TODAY), [])
        self.assertEqual(len(tracker.due(date(2026, 12, 30))), 1)

    def test_open_opp_is_urgent_and_old_customer_gets_churn_flag(self):
        crm = [{"domain": "tyrell.example", "status": "prospect", "open_opp": "yes", "owner": "Priya"},
               {"domain": "acme.example", "status": "customer", "open_opp": "no", "owner": "Mara"}]
        trig = Tracker().process(PREV, [row("c1", "tyrell.example", "VP")], CHAMPS, crm, [], TODAY)[0]
        self.assertEqual((trig["category"], trig["act_on"], trig["owner"]), ("prospect_open_opp", "2026-11-30", "Priya"))
        self.assertTrue(trig["churn_risk"])

    def test_contacts_without_a_champion_record_are_ignored(self):
        self.assertEqual(Tracker().process(PREV, [row("c1", "tyrell.example", "VP")], [], [], [], TODAY), [])

    def test_icp_bounds(self):
        self.assertTrue(is_icp({"employees": 50, "industry": "software"}))
        self.assertFalse(is_icp({"employees": 49, "industry": "software"}))

    def test_leaving_rejoining_and_leaving_again_triggers_each_time(self):
        tracker = Tracker()
        here, gone = [row("c1", "acme.example", "RevOps Manager")], [row("c1", "", "")]
        counts = [len(tracker.process(a, b, CHAMPS, [], [], TODAY))
                  for a, b in ((here, gone), (gone, gone), (here, gone), (here, gone))]
        self.assertEqual(counts, [1, 0, 0, 0])  # re-runs of the same departure add nothing
        back = [row("c1", "acme.example", "Director of RevOps")]
        tracker.process(gone, back, CHAMPS, [], [], TODAY)  # a 'moved' back in
        self.assertEqual(len(tracker.process(back, gone, CHAMPS, [], [], TODAY)), 1)

    def test_messy_crm_values(self):
        curr = [dict(row("c1", "new.example", "VP Sales"), company_employees="1,200")]
        move = detect_moves(PREV, curr)[0]
        self.assertEqual(move["employees"], 1200)
        crm = {"new.example": {"status": "Customer ", "open_opp": "No"}}
        self.assertEqual(classify(move, crm), "existing_customer")
        self.assertEqual(classify(move, {"new.example": {"status": "Prospect", "open_opp": "YES"}}), "prospect_open_opp")

    def test_close_removes_trigger_from_due_list(self):
        tracker = Tracker()
        tracker.process(PREV, [row("c1", "", "")], CHAMPS, [], [], TODAY)
        self.assertEqual(len(tracker.due(TODAY)), 1)
        self.assertEqual(tracker.close("c1"), 1)
        self.assertEqual(tracker.due(TODAY), [])


if __name__ == "__main__":
    unittest.main()
