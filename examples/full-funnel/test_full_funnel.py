import json
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import full_funnel as ff

DATA = ff.HERE / "sample_data"
NOW = datetime(2026, 11, 30, 9, 0)
quiet = lambda *args: None


def close(result):
    result["suppression"].db.close()
    result["orchestrator"].db.close()


class FullFunnelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = ff.run(DATA, NOW, say=quiet)

    @classmethod
    def tearDownClass(cls):
        close(cls.r)

    def test_every_stage_hands_over_exactly_what_the_next_one_receives(self):
        r = self.r
        stages = {name[:2]: (n_in, n_out) for name, _, n_in, n_out, _ in r["stages"]}
        self.assertEqual(stages["08"][1], len(r["accounts"]))
        self.assertEqual(stages["07"][0], len(r["accounts"]))
        self.assertEqual(stages["07"][1] + r["by_signal"], len(r["worked"]))
        self.assertTrue(all(c["domain"] in r["worked"] for c in r["people"]))
        self.assertEqual(stages["10"], (len(r["people"]), len(r["targets"])))
        self.assertEqual(stages["06"], (len(r["targets"]), len(r["reachable"])))
        self.assertEqual(len(r["sendable"]) + len(r["blocked"]), len(r["reachable"]))
        self.assertEqual(stages["14"], (len(r["sendable"]), len(r["due"])))
        self.assertEqual(len(r["plan"].slots) + len(r["plan"].carry), len(r["due"]))
        self.assertEqual(stages["20"], (len(r["positives"]), len(r["routed"])))
        self.assertLessEqual(len(r["opps"]), len(r["routed"]))

    def test_no_stage_grows_the_list_of_people(self):
        r = self.r
        sizes = [len(r["people"]), len(r["targets"]), len(r["reachable"]), len(r["sendable"]), len(r["plan"].slots)]
        self.assertEqual(sizes, sorted(sizes, reverse=True))

    def test_suppressed_and_excluded_contacts_are_never_scheduled(self):
        r = self.r
        scheduled = {s["to"] for s in r["plan"].slots}
        blocked = {row["email"] for row, _ in r["blocked"]}
        self.assertTrue(blocked)
        self.assertFalse(scheduled & blocked)
        self.assertIn("hugo.santos@globex.example", blocked)       # unsubscribed by email
        self.assertFalse([to for to in scheduled if to.endswith("@gringotts.example")])  # legal hold on the domain
        for domain in ("initech.example", "hooli.example", "stark.example", "aperture.example"):  # TAM exclusions
            self.assertFalse([to for to in scheduled if to.endswith("@" + domain)])

    def test_only_target_personas_are_contacted(self):
        ids = {s["id"] for s in self.r["plan"].slots}
        self.assertNotIn("C06", ids)  # software engineer
        self.assertNotIn("C18", ids)  # office manager

    def test_unsubscribe_reply_lands_in_suppression_and_stops_the_sequence(self):
        r = self.r
        self.assertEqual(r["labels"]["kai.lindqvist@tyrell.example"], "unsubscribe")
        reasons = [b["reason"] for b in r["suppression"].check({"email": "Kai.Lindqvist@tyrell.example"}, "email")]
        self.assertEqual(reasons, ["unsubscribed"])
        state = next(s for s in r["states"] if s["name"] == "Kai Lindqvist")
        self.assertEqual((state["status"], state["reason"]), ("stopped", "opted_out"))
        again = r["orchestrator"].enroll({"id": "C11", "name": "Kai Lindqvist", "account": "tyrell.example",
                                          "rep": "sol", "email": "kai.lindqvist@tyrell.example"}, NOW, restart=True)
        self.assertEqual(again, "stopped")

    def test_positive_reply_stops_the_whole_account_and_reaches_a_rep(self):
        r = self.r
        acme = {s["name"]: s["reason"] for s in r["states"] if s["account"] == "acme.example"}
        self.assertEqual(acme, {"Ada Quill": "replied", "Cleo Varga": "colleague_replied"})
        self.assertEqual({m["account"] for m in r["routed"]}, {"acme.example", "wonka.example"})
        self.assertTrue(all(m["rep"] and m["in_sla"] for m in r["routed"]))

    def test_out_of_office_snoozes_one_person_and_an_unclear_reply_does_not_stop_her(self):
        r = self.r
        oscorp = {s["name"]: s for s in r["states"] if s["account"] == "oscorp.example"}
        self.assertEqual(r["labels"]["pia.sorensen@oscorp.example"], "ooo")
        self.assertEqual(r["labels"]["quinn.adler@oscorp.example"], "unclear")
        self.assertEqual(oscorp["Pia Sorensen"]["status"], "active")          # away, then back in the sequence
        self.assertEqual(r["snoozed"], [("Pia Sorensen", "2026-12-10")])
        pia_touches = [t["day"] for t in r["human_tasks"] if t["name"] == "Pia Sorensen"]
        self.assertFalse([d for d in pia_touches if "2026-12-01" < d < "2026-12-10"])
        self.assertIn("2026-12-10", pia_touches)                                # picked up on her first day back
        self.assertEqual((oscorp["Quinn Adler"]["status"], oscorp["Quinn Adler"]["reason"]),
                         ("paused", "needs_review"))
        self.assertEqual([(t["contact_id"], t["channel"]) for t in r["open_tasks"] if t["channel"] == "review"],
                         [("C17", "review")])

    def test_follow_ups_go_out_from_the_mailbox_that_started_the_thread(self):
        r = self.r
        first = {s["id"]: s["mailbox"] for s in r["sent"] if s["step"] == 1}
        self.assertTrue(r["followups"])
        for f in r["followups"]:
            self.assertEqual(f["mailbox"], first[f["id"]])
        stopped = {s["id"] for s in r["states"] if s["status"] != "active"}
        self.assertFalse({f["id"] for f in r["followups"]} & stopped)

    def test_every_email_is_confirmed_or_cancelled_and_step_two_follows_the_real_send(self):
        r = self.r
        self.assertEqual(r["pending"], [])
        self.assertEqual(len([s for s in r["sent"] if s["step"] == 1]) + len(r["cancelled"]), len(r["plan"].slots))
        # Cyberdyne's step 1 was pushed to Tuesday, so its follow-up is a day behind everyone else's.
        days = {f["to"].split("@")[1]: f["at"].date().isoformat() for f in r["followups"]}
        self.assertEqual(days["cyberdyne.example"], "2026-12-08")
        self.assertEqual(days["kramerica.example"], "2026-12-07")

    def test_reply_from_someone_we_never_emailed_is_ignored(self):
        self.assertEqual(self.r["labels"]["stranger@elsewhere.example"], "ignored_unknown_sender")

    def test_signal_pulls_in_an_account_the_scorecard_alone_would_skip(self):
        r = self.r
        self.assertEqual(r["accounts"]["wonka.example"]["icp"]["tier"], "C")
        self.assertIn("wonka.example", r["alerts"])
        self.assertIn("wonka.example", r["worked"])

    def test_every_attribution_model_credits_exactly_the_pipeline_created(self):
        r = self.r
        total = sum(float(o["amount"]) for o in r["opps"])
        self.assertGreater(total, 0)
        for model in ("first_touch", "last_touch", "linear", "time_decay", "position"):
            credited = sum(c[f"{model}_pipeline"] for c in r["attribution"]["channels"].values())
            self.assertAlmostEqual(credited, total, places=2)
        self.assertEqual(r["attribution"]["unattributed_opps"], [])

    def test_run_is_deterministic(self):
        again = ff.run(DATA, NOW, say=quiet)
        self.assertEqual(again["stages"], self.r["stages"])
        self.assertEqual([(s["id"], s["mailbox"], s["at"]) for s in again["plan"].slots],
                         [(s["id"], s["mailbox"], s["at"]) for s in self.r["plan"].slots])
        self.assertEqual(ff.summary(again), ff.summary(self.r))
        close(again)

    def test_copy_errors_stop_the_run_before_anything_is_enrolled(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            shutil.copytree(DATA, data)
            seq = json.loads((data / "sequence.json").read_text())
            seq["footer"] = "{{sender_name}}"  # no opt-out, no postal address
            (data / "sequence.json").write_text(json.dumps(seq))
            said = []
            with self.assertRaises(SystemExit):
                ff.run(data, NOW, say=said.append)
            self.assertFalse(any(line.startswith("14 orchestrator") for line in said))


if __name__ == "__main__":
    unittest.main()
