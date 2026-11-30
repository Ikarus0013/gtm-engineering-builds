import unittest
from datetime import date

from crm_hygiene import (decay, find_duplicate_accounts, find_duplicate_contacts, match_lead,
                         merge_plan, norm_company, norm_domain, norm_email, run_pipeline)

TODAY = date(2026, 6, 1)


def acct(id, name, domain="", **kw):
    return {"id": id, "name": name, "domain": domain, "created_at": "2024-01-01", "updated_at": "2024-01-01", **kw}


def contact(id, name, email, account_id="", **kw):
    return {"id": id, "name": name, "email": email, "account_id": account_id,
            "created_at": "2024-01-01", "updated_at": "2024-01-01", **kw}


class NormalizeTest(unittest.TestCase):
    def test_company(self):
        self.assertEqual(norm_company("The Acme Robotics Co., Inc."), "acme robotics")
        self.assertEqual(norm_company("Hooli & Sons Ltd"), norm_company("Hooli and Sons"))
        self.assertEqual(norm_company("Group"), "group")  # never strip down to nothing

    def test_domain_and_email(self):
        self.assertEqual(norm_domain("https://WWW.Acme.example/about?x=1"), "acme.example")
        self.assertEqual(norm_domain("ada@acme.example"), "acme.example")
        self.assertEqual(norm_email(" Ada.Quill+events@Acme.example "), "ada.quill@acme.example")
        self.assertEqual(norm_email("not an email"), "")


class DedupeTest(unittest.TestCase):
    def test_accounts_merge_on_domain_or_close_name(self):
        groups = find_duplicate_accounts([
            acct("A1", "Acme Robotics Inc.", "acme.example"), acct("A2", "ACME", "www.acme.example"),
            acct("A3", "Northwind Traders LLC", "northwind.example"), acct("A4", "Northwind Trader"),
            acct("A5", "Globex")])
        self.assertEqual(sorted(sorted(r["id"] for r in g["records"]) for g in groups),
                         [["A1", "A2"], ["A3", "A4"]])

    def test_similar_names_on_different_domains_stay_apart(self):
        groups = find_duplicate_accounts([acct("A1", "Stark Analytics", "stark.example"),
                                          acct("A2", "Stork Analytics", "stork.example")])
        self.assertEqual(groups, [])

    def test_transitive_matches_form_one_cluster(self):
        groups = find_duplicate_accounts([acct("A1", "Acme", "acme.example"), acct("A2", "Acme Inc", "acme.example"),
                                          acct("A3", "Acme Incorporated")])
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["records"]), 3)

    def test_contacts_same_email_ignores_case_and_plus_tag(self):
        groups = find_duplicate_contacts([contact("C1", "Ada Quill", "ada@acme.example"),
                                          contact("C2", "A. Quill", "ADA+web@acme.example")])
        self.assertEqual(len(groups), 1)
        self.assertEqual(list(groups[0]["evidence"].values()), [[1.0, "same email"]])

    def test_contacts_fuzzy_name_needs_same_company(self):
        same = find_duplicate_contacts([contact("C1", "Bram Oduya", "bram@nw.example"),
                                        contact("C2", "Bram Oduyah", "b.oduya@nw.example")])
        free = find_duplicate_contacts([contact("C1", "Ines Novak", "ines.novak@gmail.com"),
                                        contact("C2", "Ines Nowak", "ines.nowak@gmail.com")])
        self.assertEqual((len(same), len(free)), (1, 0))


class MergePlanTest(unittest.TestCase):
    def test_oldest_is_master_newest_non_empty_value_wins(self):
        group = {"evidence": {}, "records": [
            {"id": "A2", "name": "ACME", "industry": "Automation", "phone": "", "created_at": "2024-06-01", "updated_at": "2026-03-01"},
            {"id": "A1", "name": "Acme Inc", "industry": "Robotics", "phone": "555", "created_at": "2023-01-01", "updated_at": "2024-01-01"}]}
        plan = merge_plan(group)
        self.assertEqual((plan["master"], plan["merge"]), ("A1", ["A2"]))
        self.assertEqual(plan["fields"]["industry"], {"value": "Automation", "from": "A2"})
        self.assertEqual(plan["fields"]["phone"], {"value": "555", "from": "A1"})  # empty never overwrites

    def test_timestamps_take_the_latest_value(self):
        group = {"evidence": {}, "records": [
            {"id": "C1", "created_at": "2023-01-01", "updated_at": "2024-01-01", "last_activity_at": "2026-05-20"},
            {"id": "C2", "created_at": "2025-01-01", "updated_at": "2026-03-20", "last_activity_at": "2026-03-20"}]}
        self.assertEqual(merge_plan(group)["fields"]["last_activity_at"], {"value": "2026-05-20", "from": "C1"})


class LeadMatchTest(unittest.TestCase):
    ACCOUNTS = [acct("A1", "Acme Robotics Inc.", "acme.example"), acct("A2", "Umbrella Health", "umbrella.example"),
                acct("A3", "Globex North"), acct("A4", "Globex South")]

    def lead(self, email, company=""):
        return match_lead({"id": "L1", "email": email, "company": company}, self.ACCOUNTS)

    def test_domain_beats_name(self):
        m = self.lead("x@acme.example", "Umbrella Health")
        self.assertEqual((m["account"], m["method"]), ("A1", "domain"))

    def test_freemail_falls_back_to_company_name(self):
        m = self.lead("x@gmail.com", "Umbrella Health Inc")
        self.assertEqual((m["account"], m["method"]), ("A2", "fuzzy_name_freemail"))

    def test_freemail_without_company_is_unmatched(self):
        self.assertEqual(self.lead("x@gmail.com")["method"], "unmatched")

    def test_ambiguous_name_goes_to_review(self):
        m = match_lead({"id": "L1", "email": "x@gmail.com", "company": "Globex Nouth"}, self.ACCOUNTS, threshold=0.8, margin=0.1)
        self.assertEqual((m["account"], m["method"]), (None, "review"))
        self.assertEqual(sorted(m["candidates"]), ["A3", "A4"])

    def test_two_accounts_on_one_domain_goes_to_review(self):
        accounts = self.ACCOUNTS + [acct("A9", "Acme EU", "acme.example")]
        m = match_lead({"id": "L1", "email": "x@acme.example"}, accounts)
        self.assertEqual((m["method"], m["candidates"]), ("review", ["A1", "A9"]))


class DecayTest(unittest.TestCase):
    def test_half_life(self):
        self.assertEqual(decay({"id": "C", "last_activity_at": "2026-06-01"}, TODAY)["freshness"], 100)
        d = decay({"id": "C", "last_activity_at": "2025-12-03"}, TODAY)
        self.assertEqual((d["freshness"], d["action"]), (50, "keep"))

    def test_hard_signals_override_recency(self):
        self.assertEqual(decay({"id": "C", "last_activity_at": "2026-05-30", "bounced": "true"}, TODAY)["action"], "reverify")
        self.assertEqual(decay({"id": "C", "last_activity_at": "2026-05-30", "opted_out": "1"}, TODAY)["action"], "archive")

    def test_no_dates_at_all_is_archived(self):
        self.assertEqual(decay({"id": "C"}, TODAY)["action"], "archive")


class PipelineTest(unittest.TestCase):
    def test_contacts_and_leads_follow_the_account_master(self):
        accounts = [acct("A1", "Acme", "acme.example"),
                    {**acct("A2", "ACME Inc", "acme.example"), "created_at": "2025-01-01"}]
        contacts = [contact("C1", "Ada Quill", "ada@acme.example", "A1"),
                    {**contact("C2", "Ada Quill", "ada@acme.example", "A2"), "updated_at": "2026-01-01"}]
        out = run_pipeline(accounts, contacts, [{"id": "L1", "email": "new@acme.example", "company": ""}], TODAY)
        self.assertEqual(out["contact_merges"][0]["fields"]["account_id"]["value"], "A1")
        self.assertEqual(out["lead_matches"][0]["account"], "A1")
        self.assertEqual(out["summary"]["duplicate_accounts"], 1)
        self.assertEqual(len(accounts), 2)  # dry run: inputs untouched

    def test_lone_contact_on_a_merged_account_is_repointed(self):
        accounts = [acct("A1", "Acme", "acme.example"),
                    {**acct("A2", "ACME Inc", "acme.example"), "created_at": "2025-01-01"}]
        out = run_pipeline(accounts, [contact("C1", "Ada Quill", "ada@acme.example", "A2")], [], TODAY)
        self.assertEqual(out["contact_repoints"], [{"contact": "C1", "from": "A2", "to": "A1"}])

    def test_lead_matches_through_a_merged_away_domain(self):
        accounts = [acct("A1", "Globex Logistics GmbH", "globex.example"),
                    {**acct("A2", "Globex Logistics", "globex-logistics.example"), "created_at": "2025-01-01"}]
        out = run_pipeline(accounts, [], [{"id": "L1", "email": "x@globex-logistics.example", "company": ""}], TODAY)
        self.assertEqual(out["account_merges"][0]["master"], "A1")
        self.assertEqual((out["lead_matches"][0]["account"], out["lead_matches"][0]["method"]), ("A1", "domain"))

    def test_free_mail_domain_never_merges_accounts(self):
        groups = find_duplicate_accounts([acct("A1", "Quill Consulting", "gmail.com"),
                                          acct("A2", "Larkin Design", "gmail.com")])
        self.assertEqual(groups, [])

    def test_undated_record_does_not_become_master(self):
        group = {"records": [{**acct("A1", "Acme", "acme.example"), "created_at": ""},
                             acct("A2", "Acme", "acme.example")], "evidence": {}}
        self.assertEqual(merge_plan(group)["master"], "A2")


if __name__ == "__main__":
    unittest.main()
