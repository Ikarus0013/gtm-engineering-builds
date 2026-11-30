import unittest
from datetime import date, datetime, timedelta

from orchestrator import Orchestrator, Step, add_business_days

MON = datetime(2026, 11, 2, 15, 0)  # Monday 15:00 UTC


def contact(cid="c1", account="acme.example", rep="maya", **kw):
    base = {"id": cid, "name": cid, "account": account, "rep": rep, "email": f"{cid}@{account}",
            "phone": "+1 415 555 0100", "linkedin_url": f"https://www.linkedin.com/in/{cid}", "utc_offset": 0}
    base.update(kw)
    return base


def run_days(orch, start, days):
    """Tick once a day at the same hour; return [(day offset, channel, contact)]."""
    out = []
    for d in range(days):
        for t in orch.tick(start + timedelta(days=d)):
            out.append((d, t["channel"], t["contact_id"]))
    return out


class OrchestratorTest(unittest.TestCase):
    def test_business_day_math_skips_weekends(self):
        self.assertEqual(add_business_days(date(2026, 11, 6), 1), date(2026, 11, 9))   # Fri -> Mon
        self.assertEqual(add_business_days(date(2026, 11, 7), 0), date(2026, 11, 9))   # Sat -> Mon
        self.assertEqual(add_business_days(date(2026, 11, 2), 5), date(2026, 11, 9))

    def test_full_sequence_runs_in_order_with_delays(self):
        orch = Orchestrator()
        orch.enroll(contact(), MON)
        touches = run_days(orch, MON, 20)
        self.assertEqual([c for _, c, _ in touches], ["email", "linkedin", "call", "email", "call", "email"])
        self.assertEqual([d for d, _, _ in touches], [0, 1, 3, 7, 10, 16])
        self.assertEqual(orch.states()[0]["status"], "finished")

    def test_email_is_a_send_and_other_channels_are_human_tasks(self):
        orch = Orchestrator()
        orch.enroll(contact(), MON)
        self.assertEqual(orch.tick(MON)[0]["kind"], "send")
        self.assertEqual(orch.tick(MON + timedelta(days=1))[0]["kind"], "task")

    def test_nothing_is_emitted_outside_the_contacts_business_hours(self):
        orch = Orchestrator()
        orch.enroll(contact(utc_offset=-8), MON.replace(hour=6))
        self.assertEqual(orch.tick(MON.replace(hour=15)), [])      # 07:00 local
        self.assertEqual(len(orch.tick(MON.replace(hour=18))), 1)  # 10:00 local
        self.assertEqual(orch.tick(datetime(2026, 11, 7, 18, 0)), [])  # Saturday

    def test_missing_channel_data_skips_the_step_but_keeps_the_cadence(self):
        orch = Orchestrator()
        orch.enroll(contact(phone=""), MON)
        touches = run_days(orch, MON, 20)
        self.assertEqual([c for _, c, _ in touches], ["email", "linkedin", "email", "email"])
        self.assertEqual([d for d, _, _ in touches], [0, 1, 7, 16])

    def test_reply_stops_the_contact_and_colleagues_at_the_account(self):
        orch = Orchestrator()
        for cid, account in (("c1", "acme.example"), ("c2", "acme.example"), ("c3", "globex.example")):
            orch.enroll(contact(cid, account), MON)
        orch.tick(MON)
        orch.record_event("c1", "replied", MON + timedelta(hours=2))
        later = run_days(orch, MON + timedelta(days=1), 5)
        self.assertEqual({c for _, _, c in later}, {"c3"})
        state = {s["id"]: s["reason"] for s in orch.states()}
        self.assertEqual((state["c1"], state["c2"]), ("replied", "colleague_replied"))

    def test_opt_out_stops_only_that_person_and_calls_the_hook(self):
        opted = []
        orch = Orchestrator(on_opt_out=lambda c: opted.append(c["email"]))
        orch.enroll(contact("c1"), MON)
        orch.enroll(contact("c2"), MON)
        orch.record_event("c1", "opted_out", MON)
        self.assertEqual({t["contact_id"] for t in orch.tick(MON)}, {"c2"})
        self.assertEqual(opted, ["c1@acme.example"])

    def test_meeting_booked_stops_the_whole_account_and_resume_brings_one_back(self):
        orch = Orchestrator()
        orch.enroll(contact("c1"), MON)
        orch.enroll(contact("c2"), MON)
        orch.record_event("c1", "meeting_booked", MON)
        self.assertEqual(orch.tick(MON), [])
        orch.resume("c2", MON)
        self.assertEqual([t["contact_id"] for t in orch.tick(MON + timedelta(days=1))], ["c2"])

    def test_bounce_disables_email_but_other_channels_continue(self):
        orch = Orchestrator()
        orch.enroll(contact(), MON)
        orch.tick(MON)
        orch.record_event("c1", "bounced", MON)
        channels = [c for _, c, _ in run_days(orch, MON + timedelta(days=1), 20)]
        self.assertEqual(channels, ["linkedin", "call", "call"])

    def test_suppressed_contacts_never_start_and_are_rechecked_before_every_touch(self):
        blocked = {"c1@acme.example"}
        orch = Orchestrator(is_suppressed=lambda c: c["email"] in blocked)
        self.assertEqual(orch.enroll(contact("c1"), MON), "stopped")
        orch.enroll(contact("c2"), MON)
        self.assertEqual([t["contact_id"] for t in orch.tick(MON)], ["c2"])
        blocked.add("c2@acme.example")
        self.assertEqual(orch.tick(MON + timedelta(days=1)), [])
        self.assertEqual(orch.states()[1]["reason"], "suppressed")

    def test_daily_cap_defers_overflow_to_the_next_day(self):
        orch = Orchestrator(sequence=(Step("email", 0, "intro"),), daily_caps={"email": 2})
        for i in range(3):
            orch.enroll(contact(f"c{i}"), MON)
        self.assertEqual(len(orch.tick(MON)), 2)
        self.assertEqual(len(orch.tick(MON + timedelta(hours=1))), 0)
        self.assertEqual([t["contact_id"] for t in orch.tick(MON + timedelta(days=1))], ["c2"])

    def test_ticking_twice_never_double_sends(self):
        orch = Orchestrator()
        orch.enroll(contact(), MON)
        self.assertEqual(len(orch.tick(MON)), 1)
        self.assertEqual(orch.tick(MON), [])
        self.assertEqual(orch.tick(MON + timedelta(hours=1)), [])



class AuditRegressionTest(unittest.TestCase):
    def test_re_enrolling_never_resurrects_a_stopped_contact_or_a_bounced_address(self):
        orch = Orchestrator()
        orch.enroll(contact("c1"), MON)
        orch.enroll(contact("c2", account="globex.example"), MON)
        orch.tick(MON)
        orch.record_event("c1", "opted_out", MON)
        orch.record_event("c2", "bounced", MON)
        self.assertEqual(orch.enroll(contact("c1"), MON), "stopped")
        self.assertEqual(orch.enroll(contact("c1"), MON, restart=True), "stopped")   # opt-out outlives restart
        self.assertEqual(orch.enroll(contact("c2", account="globex.example"), MON), "active")
        state = {s["id"]: s for s in orch.states()}
        self.assertEqual((state["c1"]["status"], state["c2"]["step"]), ("stopped", 1))  # c2 not reset to step 0
        self.assertEqual(orch.db.execute("SELECT email_valid FROM contacts WHERE id='c2'").fetchone()[0], 0)
        self.assertEqual([t for t in run_days(orch, MON, 30) if t[1:] == ("email", "c2")], [])

    def test_opt_out_is_remembered_by_email_under_a_new_contact_id(self):
        orch = Orchestrator()
        orch.enroll(contact("c1"), MON)
        orch.record_event("c1", "opted_out", MON)
        self.assertEqual(orch.enroll(contact("c9", email="C1@acme.example"), MON), "stopped")

    def test_restart_works_for_a_finished_or_not_interested_contact(self):
        orch = Orchestrator()
        orch.enroll(contact("c1"), MON)
        orch.record_event("c1", "not_interested", MON)
        self.assertEqual(orch.enroll(contact("c1"), MON), "stopped")
        self.assertEqual(orch.enroll(contact("c1"), MON, restart=True), "active")

    def test_contacts_without_an_account_are_not_colleagues(self):
        orch = Orchestrator()
        orch.enroll(contact("c1", account=""), MON)
        orch.enroll(contact("c2", account=""), MON)
        orch.record_event("c1", "replied", MON)
        self.assertEqual({s["id"]: s["status"] for s in orch.states()}, {"c1": "stopped", "c2": "active"})

    def test_unknown_contact_event_does_not_crash_and_opt_out_still_reaches_the_hook(self):
        seen = []
        orch = Orchestrator(on_opt_out=seen.append)
        self.assertFalse(orch.record_event("ghost", "opted_out", MON))
        self.assertFalse(orch.record_event("ghost", "replied", MON))
        self.assertEqual(seen, [{"id": "ghost"}])
        self.assertEqual(orch.enroll(contact("ghost"), MON), "stopped")

    def test_open_human_tasks_are_cancelled_on_stop(self):
        orch = Orchestrator(sequence=(Step("call", 0, "first_call"), Step("email", 1, "follow_up")))
        orch.enroll(contact("c1"), MON)
        orch.enroll(contact("c2", account="globex.example"), MON)
        orch.tick(MON)
        self.assertEqual(len(orch.open_tasks("maya")), 2)
        self.assertTrue(orch.complete_task("c2", 1))
        orch.record_event("c1", "replied", MON)
        self.assertEqual(orch.open_tasks(), [])
        self.assertFalse(orch.complete_task("c1", 1))

    def test_missing_utc_offset_defaults_to_utc(self):
        orch = Orchestrator()
        c = contact("c1")
        del c["utc_offset"]
        self.assertEqual(orch.enroll(c, MON), "active")
        self.assertEqual(len(orch.tick(MON)), 1)


if __name__ == "__main__":
    unittest.main()
