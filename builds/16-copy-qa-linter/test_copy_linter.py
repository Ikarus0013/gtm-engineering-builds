import unittest
from pathlib import Path

from copy_linter import check_content, check_tags, expand, lint, load, reading_grade, render

CONTACTS = [{"first_name": "Ada", "company": "Acme"}, {"first_name": "", "company": "Northwind"}]
SENDER = {"sender_name": "Maya"}
FOOTER = "Acme Routing, 500 Harbor Street, Springfield. Unsubscribe: https://getacme.example/u"
BODY = ("Hi Ada, I saw Acme is growing the sales team. New leads often wait hours for the right rep. "
        "We route every lead in under a minute. Worth a short call next week?")
DATA = Path(__file__).parent / "sample_data"


def codes(issues, severity=None):
    return [i.code for i in issues if severity is None or i.severity == severity]


def tags(text):
    return check_tags(1, "body", text, CONTACTS, SENDER)


class TagTest(unittest.TestCase):
    def test_clean_tags_pass(self):
        self.assertEqual(tags("{Hi|Hello} {{first_name|there}} at {{company}}, from {{ sender_name }}"), [])

    def test_unknown_tag(self):
        self.assertEqual(codes(tags("Hi {{frist_name}}")), ["merge-unknown"])

    def test_empty_value_without_fallback_shows_what_the_recipient_sees(self):
        issues = tags("Hi {{first_name}}, quick one")
        self.assertEqual(codes(issues, "error"), ["merge-empty"])
        self.assertIn("1 of 2 contacts", issues[0].message)
        self.assertIn('"Hi , quick one"', issues[0].message)

    def test_fallback_fixes_empty_value_but_blank_fallback_warns(self):
        self.assertEqual(tags("Hi {{first_name|there}}"), [])
        self.assertEqual(codes(tags("Hi {{first_name|}}")), ["merge-blank-fallback"])

    def test_malformed_and_foreign_placeholders(self):
        self.assertEqual(codes(tags("Hi {{first_name}")), ["merge-malformed"])
        self.assertEqual(codes(tags("Hi [First Name]")), ["merge-foreign"])
        self.assertEqual(codes(tags("Hi %FIRSTNAME% and *|FNAME|*")), ["merge-foreign", "merge-foreign"])

    def test_spintax_problems(self):
        self.assertEqual(codes(tags("{Hi|Hello there")), ["spintax-unbalanced"])
        self.assertEqual(codes(tags("Hi {first_name}"), "error"), ["spintax-single"])
        self.assertEqual(codes(tags("{Best|Cheers|}"), "warn"), ["spintax-empty-option"])

    def test_expand_enumerates_nested_variants_and_respects_limit(self):
        self.assertEqual(expand("{Hi|Hello} {there|{friend|team}}"),
                         ["Hi there", "Hi friend", "Hi team", "Hello there", "Hello friend", "Hello team"])
        self.assertEqual(len(expand("{a|b}{c|d}{e|f}{g|h}", limit=5)), 5)
        self.assertEqual(expand("no spintax, {{tag}} untouched"), ["no spintax, {{tag}} untouched"])

    def test_render_uses_value_then_fallback(self):
        self.assertEqual(render("{Hi|Hey} {{first_name|there}}", {"first_name": "Ada"}), "Hi Ada")
        self.assertEqual(render("{Hi|Hey} {{first_name|there}}", {"first_name": ""}, variant=1), "Hey there")


class ContentTest(unittest.TestCase):
    def content(self, subject="Lead routing at Acme", body=BODY, footer=FOOTER, step=1):
        return check_content(step, subject, body, footer)

    def test_good_email_has_no_issues(self):
        self.assertEqual(self.content(), [])

    def test_fake_reply_subject_is_an_error_only_on_the_first_step(self):
        self.assertIn("subject-fake-thread", codes(self.content(subject="Re: our chat"), "error"))
        self.assertEqual(self.content(subject="Re: Lead routing at Acme", step=2), [])

    def test_subject_checks(self):
        found = codes(self.content(subject="A VERY LONG SUBJECT LINE THAT KEEPS GOING AND GOING WELL PAST SIXTY!"))
        self.assertEqual(found, ["subject-long", "subject-caps", "subject-exclaim"])
        self.assertEqual(codes(self.content(subject=" ")), ["subject-empty"])

    def test_missing_opt_out_and_address_are_errors(self):
        self.assertEqual(codes(self.content(footer=""), "error"), ["no-opt-out", "no-postal-address"])
        plain = self.content(footer="Acme, PO Box 12, Springfield. Reply 'stop' and I won't email you again.")
        self.assertEqual(plain, [])

    def test_links(self):
        body = BODY + " https://bit.ly/x https://a.example/1 https://a.example/2"
        self.assertEqual(codes(self.content(body=body)), ["links-many", "link-shortener"])
        mismatch = BODY + ' <a href="https://trk.example/c/1">https://getacme.example/demo</a>'
        self.assertIn("link-mismatch", codes(self.content(body=mismatch), "error"))
        honest = BODY + ' <a href="https://www.getacme.example/demo?x=1">https://getacme.example/demo</a>'
        self.assertNotIn("link-mismatch", codes(self.content(body=honest)))

    def test_hype_caps_exclamations_and_pixel(self):
        body = BODY + ' Act now!! It is TOTALLY FREE. <img src="https://t.example/p.gif" width="1" height="1">'
        self.assertEqual(codes(self.content(body=body)), ["tracking-pixel", "hype", "caps", "exclaim"])

    def test_length_and_reading_level(self):
        self.assertIn("body-long", codes(self.content(body="word " * 151)))
        self.assertIn("body-short", codes(self.content(body="Any thoughts?")))
        dense = ("Our comprehensive transformational infrastructure fundamentally eliminates organizational "
                 "inefficiencies across heterogeneous operational environments. ") * 3
        self.assertIn("reading-level", codes(self.content(body=dense)))
        self.assertLess(reading_grade("The cat sat on the mat. It was warm."), 3)


class SequenceTest(unittest.TestCase):
    def test_sample_sequences(self):
        good = lint(*load(str(DATA / "good_sequence.json"), str(DATA / "contacts.csv")))
        self.assertEqual(good, [])
        bad = lint(*load(str(DATA / "bad_sequence.json"), str(DATA / "contacts.csv")))
        self.assertGreaterEqual(len(codes(bad, "error")), 10)
        self.assertEqual({i.step for i in bad}, {1, 2})

    def test_footer_tags_are_checked_too(self):
        seq = {"footer": "{{sender_adress}}", "steps": [{"subject": "Hello", "body": BODY}]}
        issues = lint(seq, CONTACTS)
        self.assertTrue(any(i.code == "merge-unknown" and i.message.startswith("footer:") for i in issues))



class AuditRegressionTest(unittest.TestCase):
    def seq(self, body, subject="Lead routing at {{company}}", footer=FOOTER):
        return {"sender": SENDER, "footer": footer, "steps": [{"subject": subject, "body": body}]}

    def test_ordinary_copy_is_not_a_postal_address(self):
        from copy_linter import ADDRESS_RE
        for text in ("worth 15 minutes to see if there is a better way?", "we saved 3 hours on the road last week"):
            self.assertIsNone(ADDRESS_RE.search(text), text)
        for text in ("500 Harbor Street, Springfield", "PO Box 1234", "Keizersgracht 123", "221B Baker Street",
                     "100 N. Main St.", "12 rue de la Paix"):
            self.assertIsNotNone(ADDRESS_RE.search(text), text)
        issues = lint(self.seq(BODY + " Worth 15 minutes to find a better way?", footer="Reply stop to opt out."), CONTACTS)
        self.assertIn("no-postal-address", codes(issues, "error"))

    def test_every_spintax_variant_is_checked_not_only_the_first(self):
        clean = BODY
        bad = "ACT NOW and click here for a LIMITED TIME offer!!! " + BODY
        issues = lint(self.seq("{" + clean + "|" + bad + "}"), CONTACTS)
        hype = next(i for i in issues if i.code == "hype")
        self.assertIn("in 1 of 2 variants", hype.message)
        self.assertEqual(codes(lint(self.seq("{" + clean + "|" + clean + " Thanks.}"), CONTACTS), "warn"), [])

    def test_compliance_is_checked_per_variant(self):
        footer = "{Acme Routing, 500 Harbor Street, Springfield. Unsubscribe: https://getacme.example/u|Sent with care}"
        found = codes(lint(self.seq(BODY, footer=footer), CONTACTS), "error")
        self.assertIn("no-opt-out", found)
        self.assertIn("no-postal-address", found)

    def test_variant_explosion_is_capped_and_reported(self):
        body = BODY + " " + " ".join("{a|b}" for _ in range(8))        # 256 variants
        self.assertIn("variants-capped", codes(lint(self.seq(body), CONTACTS), "info"))

    def test_empty_sequence_is_an_error_not_a_crash(self):
        from copy_linter import report
        issues = lint({}, CONTACTS)
        self.assertEqual(codes(issues), ["no-steps"])
        self.assertIn("no-steps", report("empty", {}, issues))


if __name__ == "__main__":
    unittest.main()
