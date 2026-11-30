import json
import unittest
from datetime import date
from pathlib import Path

from reply_classifier import classify, clean, extract_referral, find_date, parse_return_date, route

TODAY = date(2026, 11, 30)  # a Monday


def label(body, sender="ada@acme.example", subject="Re: hello", **kw):
    return classify({"from": sender, "subject": subject, "body": body}, TODAY, **kw)


class CleanTest(unittest.TestCase):
    def test_strips_quoted_thread_and_signature(self):
        body = ("Sounds good, let's talk.\n\nBest,\nAda Quill\nVP RevOps\n\n"
                "On Mon, Nov 23, 2026 at 3:04 PM Maya <maya@getacme.example> wrote:\n"
                "> Please unsubscribe link below\n> not interested?")
        self.assertEqual(clean(body), "Sounds good, let's talk.")

    def test_handles_outlook_headers_wrapped_wrote_line_and_mobile_footer(self):
        self.assertEqual(clean("Yes please.\n\nFrom: Maya\nSent: Monday\nTo: Ada\nremove me"), "Yes please.")
        self.assertEqual(clean("Yes.\n\nOn Mon, Nov 23, 2026 at 3:04 PM Maya Ortiz\n<maya@getacme.example> wrote:\nold"), "Yes.")
        self.assertEqual(clean("Call me.\nSent from my iPhone"), "Call me.")

    def test_quoted_text_never_drives_the_label(self):
        r = label("Happy to chat next week.\n\nOn Mon, Nov 23, 2026 Maya wrote:\n> reply unsubscribe to opt out")
        self.assertEqual(r["label"], "positive")


class ClassifyTest(unittest.TestCase):
    def test_core_labels(self):
        cases = {
            "What does pricing look like?": "positive",
            "Not interested, thanks.": "objection",
            "Circle back next quarter.": "not_now",
            "Wrong person, I'm in finance.": "wrong_person",
            "Looping in Priya Nair who owns this.": "referral",
            "Please remove me from your list.": "unsubscribe",
        }
        for body, expected in cases.items():
            self.assertEqual(label(body)["label"], expected, body)

    def test_not_interested_is_never_positive(self):
        self.assertEqual(label("I'm not interested.")["label"], "objection")
        self.assertEqual(label("We have no interest in this.")["label"], "objection")

    def test_unsubscribe_outranks_everything_else_in_the_message(self):
        r = label("Interesting, and happy to chat some day, but take me off this list. Delete my data.")
        self.assertEqual(r["label"], "unsubscribe")
        self.assertTrue(r["erasure_request"])

    def test_bounce_from_headers(self):
        r = label("Your message wasn't delivered.", sender="mailer-daemon@mail.example", subject="Undeliverable")
        self.assertEqual(r["label"], "bounce")

    def test_ooo_gets_return_and_resume_dates_and_backup_contact(self):
        r = label("I am out of the office until December 11. For urgent matters contact Leo Marsh at "
                  "leo.marsh@gekko.example.", subject="Automatic reply")
        self.assertEqual(r["label"], "ooo")
        self.assertEqual(r["return_date"], date(2026, 12, 12))
        self.assertEqual(r["resume_on"], date(2026, 12, 14))  # the 12th is a Saturday
        self.assertEqual(r["referral"], {"name": "Leo Marsh", "email": "leo.marsh@gekko.example"})

    def test_ooo_without_a_date_resumes_in_about_a_week(self):
        r = label("I'm currently away with limited access to email.")
        self.assertIsNone(r["return_date"])
        self.assertEqual(r["resume_on"], date(2026, 12, 8))

    def test_wrong_person_with_referral_is_a_confident_referral(self):
        r = label("I'm not the right person. The best person to talk to is Jonas Bek: jonas.bek@umbrella.example")
        self.assertEqual(r["label"], "referral")
        self.assertFalse(r["needs_review"])
        self.assertEqual(r["referral"], {"name": "Jonas Bek", "email": "jonas.bek@umbrella.example"})

    def test_not_now_gets_a_snooze_date_with_a_default(self):
        self.assertEqual(label("Bad timing. Circle back in Q2?")["snooze_until"], date(2027, 4, 1))
        self.assertEqual(label("Bad timing, sorry.")["snooze_until"], date(2027, 2, 28))

    def test_mixed_signals_are_flagged_for_review(self):
        r = label("We currently use a competitor but I'd be open to hear how you compare.")
        self.assertTrue(r["needs_review"])
        self.assertTrue(label("ok")["needs_review"])
        self.assertEqual(label("ok")["label"], "unclear")

    def test_llm_hook_is_only_called_for_low_confidence(self):
        calls = []

        def llm(text, labels):
            calls.append(text)
            return "objection"
        self.assertEqual(label("Not interested, thanks.", llm=llm)["source"], "rules")
        r = label("Honestly we looked at tools like this before and it went nowhere.", llm=llm)
        self.assertEqual((r["label"], r["source"], len(calls)), ("objection", "llm", 1))

    def test_sample_set_accuracy_does_not_regress(self):
        path = Path(__file__).parent / "sample_data" / "replies.jsonl"
        msgs = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        right = sum(classify(m, TODAY)["label"] == m["label"] for m in msgs)
        self.assertGreaterEqual(right / len(msgs), 0.9)


class DateTest(unittest.TestCase):
    def test_formats(self):
        cases = {
            "back on 2027-02-01": date(2027, 2, 1), "returning 14 December 2026": date(2026, 12, 14),
            "back Dec 3rd": date(2026, 12, 3), "back on 03/15": date(2027, 3, 15),
            "back on 15.12.2026": date(2026, 12, 15), "back on 15/12": date(2026, 12, 15),
            "returning Monday": date(2026, 12, 7), "back tomorrow": date(2026, 12, 1),
            "back next week": date(2026, 12, 7), "back in two weeks": date(2026, 12, 14),
        }
        for text, expected in cases.items():
            self.assertEqual(parse_return_date(text, TODAY), expected, text)

    def test_until_and_through_mean_the_day_after(self):
        self.assertEqual(parse_return_date("away through 12/18", TODAY), date(2026, 12, 19))
        self.assertEqual(parse_return_date("on leave until January 4", TODAY), date(2027, 1, 5))

    def test_dates_without_a_year_roll_forward_and_nonsense_is_ignored(self):
        self.assertEqual(find_date("March 3", TODAY), date(2027, 3, 3))
        self.assertIsNone(find_date("February 31", TODAY))
        self.assertIsNone(parse_return_date("I will get back to you", TODAY))


class RouteTest(unittest.TestCase):
    def test_positive_posts_to_hot_replies(self):
        msg = {"from": "ada@acme.example", "subject": "Re", "body": "Tell me more."}
        posted = []
        out = route(msg, classify(msg, TODAY), post=posted.append)
        self.assertEqual((out["action"], out["event"]), ("notify_rep", "replied"))
        self.assertEqual(posted[0]["channel"], "#hot-replies")
        self.assertIn("Tell me more.", posted[0]["blocks"][0]["text"]["text"])

    def test_ooo_is_a_pause_event_with_a_date_not_a_stop(self):
        msg = {"from": "ada@acme.example", "subject": "Automatic reply",
               "body": "I am out of office until December 11."}
        out = route(msg, classify(msg, TODAY))
        self.assertEqual((out["action"], out["event"]), ("reschedule", "ooo"))
        self.assertIn("resume_on", out)

    def test_unclear_reply_asks_for_review_instead_of_counting_as_a_reply(self):
        msg = {"from": "ada@acme.example", "subject": "Re", "body": "ok"}
        posted = []
        out = route(msg, classify(msg, TODAY), post=posted.append)
        self.assertEqual((out["action"], out["event"]), ("review", "needs_review"))
        self.assertEqual(posted[0]["channel"], "#reply-review")

    def test_unsubscribe_suppresses_quietly(self):
        msg = {"from": "q@pied.example", "subject": "Re", "body": "unsubscribe"}
        posted = []
        out = route(msg, classify(msg, TODAY), post=posted.append)
        self.assertEqual((out["action"], out["event"], posted), ("suppress", "opted_out", []))

    def test_low_confidence_goes_to_review_channel(self):
        msg = {"from": "e@monarch.example", "subject": "Re", "body": "ok"}
        posted = []
        route(msg, classify(msg, TODAY), post=posted.append)
        self.assertEqual(posted[0]["channel"], "#reply-review")

    def test_sender_address_is_not_a_referral(self):
        self.assertIsNone(extract_referral("you can reach me at ada@acme.example", "ada@acme.example"))



class AuditRegressionTest(unittest.TestCase):
    def test_reply_opening_with_a_signoff_word_is_not_deleted(self):
        self.assertEqual(label("Thanks,\nPlease remove me from your list.")["label"], "unsubscribe")

    def test_ooo_needs_whole_words(self):
        for body in ("I'm outsourcing this to an agency", "I am outraged that you emailed me."):
            self.assertNotEqual(label(body)["label"], "ooo")

    def test_negated_interest_is_an_objection(self):
        for body in ("We're not really interested.", "We are no longer interested", "Honestly uninterested."):
            self.assertEqual(label(body)["label"], "objection", body)
        self.assertEqual(label("Yes, interested. Send details.")["label"], "positive")

    def test_dates_do_not_match_inside_ordinary_text(self):
        r = label("We are evaluating 3 marketing tools, circle back next quarter")
        self.assertEqual(r["snooze_until"], date(2027, 1, 1))
        self.assertEqual(label("We have 24/7 coverage; maybe later")["snooze_until"], date(2027, 2, 28))
        self.assertEqual(find_date("back on 3 March", TODAY), date(2027, 3, 3))

    def test_stale_out_of_office_resumes_now_not_next_year(self):
        r = label("Out of office until Nov 28")
        self.assertEqual((r["return_date"], r["resume_on"]), (date(2026, 11, 29), date(2026, 12, 1)))
        self.assertEqual(label("Out of office until Jan 5")["return_date"], date(2027, 1, 6))

    def test_unknown_llm_label_goes_to_review_instead_of_crashing(self):
        r = label("hmm", llm=lambda text, labels: "spam")
        self.assertEqual((r["label"], r["needs_review"]), ("unclear", True))
        route({"from": "a@b.example"}, r)

    def test_slack_text_is_escaped_and_channels_are_configurable(self):
        posted = []
        msg = {"from": "a@b.example", "subject": "Re: hi", "body": "Interested <!channel> & more"}
        out = route(msg, classify(msg, TODAY), post=posted.append, channels={"positive": "#ae-inbox"})
        self.assertEqual(out["channel"], "#ae-inbox")
        text = posted[0]["blocks"][0]["text"]["text"]
        self.assertIn("&lt;!channel&gt; &amp; more", text)
        self.assertNotIn("<!channel>", text)

    def test_slack_webhook_poster_sends_json_without_a_network(self):
        from reply_classifier import slack_webhook_poster
        sent = []
        post = slack_webhook_poster("https://hooks.slack.example/T/B/x", send=lambda req, timeout: sent.append(req))
        post({"channel": "#x", "text": "hi", "blocks": []})
        self.assertEqual(json.loads(sent[0].data), {"text": "hi", "blocks": []})
        with self.assertRaises(ValueError):
            slack_webhook_poster("http://insecure.example")


if __name__ == "__main__":
    unittest.main()
