import unittest

from suppression import DAY, SuppressionList, digest, hint, normalize, parent_domains


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = [1_000_000.0]
        self.sup = SuppressionList(now=lambda: self.clock[0])


class NormalizeTest(unittest.TestCase):
    def test_email_case_plus_tags_and_gmail_dots(self):
        self.assertEqual(normalize("email", "  Ada.Quill+news@Acme.Example "), "ada.quill@acme.example")
        self.assertEqual(normalize("email", "a.d.a+x@googlemail.com"), "ada@gmail.com")
        self.assertEqual(normalize("email", "ada.quill@acme.example"), "ada.quill@acme.example")  # dots kept elsewhere

    def test_domain_from_url_or_email(self):
        for raw in ("https://www.Acme.example/pricing", "acme.example.", "ada@acme.example", "WWW.ACME.EXAMPLE:443"):
            self.assertEqual(normalize("domain", raw), "acme.example")

    def test_parent_domains_stop_before_the_tld(self):
        self.assertEqual(parent_domains("mail.eu.acme.example"),
                         ["mail.eu.acme.example", "eu.acme.example", "acme.example"])
        self.assertEqual(parent_domains("acme.example"), ["acme.example"])

    def test_digest_is_stable_normalised_and_pepper_dependent(self):
        self.assertEqual(digest("email", "Ada+x@Acme.example"), digest("email", "ada@acme.example"))
        self.assertNotEqual(digest("email", "ada@acme.example"), digest("domain", "ada@acme.example"))
        self.assertNotEqual(digest("email", "ada@acme.example"), digest("email", "ada@acme.example", pepper="s3"))

    def test_hint_masks_emails_and_is_blank_for_erasure(self):
        self.assertEqual(hint("email", "ada.quill@acme.example", "unsubscribed"), "a***@acme.example")
        self.assertEqual(hint("email", "ada.quill@acme.example", "gdpr_erasure"), "")


class CheckTest(Base):
    def test_email_match_survives_formatting_differences(self):
        self.sup.add("email", "quinn@pied.example", "unsubscribed", "t")
        self.assertEqual(self.sup.check({"email": "Quinn+work@PIED.example"})[0]["reason"], "unsubscribed")
        self.assertEqual(self.sup.check({"email": "other@pied.example"}), [])

    def test_domain_entry_blocks_subdomains_and_everyone_there(self):
        self.sup.add("domain", "initech.example", "customer", "t")
        self.assertEqual(self.sup.check({"email": "dax@eu.initech.example"})[0]["level"], "domain")
        self.assertEqual(self.sup.check({"domain": "https://www.initech.example"})[0]["reason"], "customer")
        self.assertEqual(self.sup.check({"email": "dax@notinitech.example"}), [])

    def test_account_level_entry(self):
        self.sup.add("account", "ACC-0042", "legal_dnc", "t")
        self.assertEqual(self.sup.check({"email": "x@y.example", "account_id": "acc-0042"})[0]["level"], "account")

    def test_scope_limits_the_block_to_one_channel(self):
        self.sup.add("email", "zed@oldco.example", "bounced", "t")       # default scope: email
        self.sup.add("email", "nora@aperture.example", "manual", "t", scope="call")
        self.assertTrue(self.sup.check({"email": "zed@oldco.example"}, "email"))
        self.assertEqual(self.sup.check({"email": "zed@oldco.example"}, "call"), [])
        self.assertEqual(self.sup.check({"email": "nora@aperture.example"}, "email"), [])
        self.assertTrue(self.sup.check({"email": "nora@aperture.example"}, "call"))

    def test_not_now_expires_after_90_days_and_unsubscribe_never_does(self):
        self.sup.add("email", "milo@oscorp.example", "not_now", "t")
        self.sup.add("email", "quinn@pied.example", "unsubscribed", "t")
        self.clock[0] += 89 * DAY
        self.assertTrue(self.sup.check({"email": "milo@oscorp.example"}))
        self.clock[0] += 2 * DAY
        self.assertEqual(self.sup.check({"email": "milo@oscorp.example"}), [])
        self.clock[0] += 3650 * DAY
        self.assertTrue(self.sup.check({"email": "quinn@pied.example"}))
        self.assertEqual(self.sup.purge_expired(), 1)

    def test_multiple_reasons_are_all_reported(self):
        self.sup.add("email", "a@acme.example", "unsubscribed", "t")
        self.sup.add("domain", "acme.example", "customer", "t")
        self.assertEqual({b["reason"] for b in self.sup.check({"email": "a@acme.example"})},
                         {"unsubscribed", "customer"})

    def test_check_list_splits_rows(self):
        self.sup.add("email", "a@acme.example", "unsubscribed", "t")
        ok, blocked = self.sup.check_list([{"email": "a@acme.example"}, {"email": "b@globex.example"}])
        self.assertEqual([r["email"] for r in ok], ["b@globex.example"])
        self.assertEqual(blocked[0][1][0]["reason"], "unsubscribed")


class GuardTest(Base):
    def test_permanent_reasons_cannot_be_removed_without_force(self):
        self.sup.add("email", "q@pied.example", "unsubscribed", "t")
        with self.assertRaises(PermissionError):
            self.sup.remove("email", "q@pied.example", "unsubscribed", "maya")
        self.assertTrue(self.sup.check({"email": "q@pied.example"}))
        self.assertTrue(self.sup.remove("email", "q@pied.example", "unsubscribed", "legal", force=True))
        actions = [r[0] for r in self.sup.db.execute("SELECT action FROM audit")]
        self.assertEqual(actions, ["add", "remove_forced"])

    def test_removable_reason(self):
        self.sup.add("domain", "initech.example", "customer", "t")
        self.assertTrue(self.sup.remove("domain", "initech.example", "customer", "crm-sync"))
        self.assertEqual(self.sup.check({"domain": "initech.example"}), [])

    def test_free_mail_domains_and_bad_input_are_refused(self):
        with self.assertRaises(ValueError):
            self.sup.add("domain", "gmail.com", "competitor", "t")
        with self.assertRaises(ValueError):
            self.sup.add("email", "a@b.example", "because", "t")
        with self.assertRaises(ValueError):
            self.sup.add("email", "a@b.example", "manual", "t", scope="fax")

    def test_no_plaintext_address_is_stored_anywhere(self):
        self.sup.add("email", "sami.kato@bluth.example", "gdpr_erasure", "privacy", source="privacy-inbox")
        dump = "\n".join(self.sup.db.iterdump())
        self.assertNotIn("sami", dump)
        self.assertNotIn("bluth", dump)


class ShareTest(Base):
    def test_export_is_hash_only_and_import_blocks_the_same_people(self):
        self.sup.add("email", "q@pied.example", "unsubscribed", "t")
        self.sup.add("email", "m@oscorp.example", "not_now", "t")
        exported = self.sup.export("maya")
        self.assertEqual(set(exported[0]), {"kind", "hash", "reason", "scope", "expires_at"})
        other = SuppressionList(now=lambda: self.clock[0])
        self.assertEqual(other.import_hashed(exported, "agency", "client-list"), 2)
        self.assertEqual(other.import_hashed(exported, "agency", "client-list"), 0)  # idempotent
        self.assertEqual(other.check({"email": "Q@pied.example"})[0]["reason"], "unsubscribed")

    def test_import_with_a_different_pepper_matches_nothing_and_bad_rows_are_skipped(self):
        peppered = SuppressionList(pepper="shared-secret", now=lambda: self.clock[0])
        peppered.add("email", "q@pied.example", "unsubscribed", "t")
        self.sup.import_hashed(peppered.export("t"), "t", "partner")
        self.assertEqual(self.sup.check({"email": "q@pied.example"}), [])
        self.assertEqual(self.sup.import_hashed([{"kind": "email", "hash": "nope", "reason": "manual"}], "t", "x"), 0)

    def test_expired_entries_are_not_exported(self):
        self.sup.add("email", "m@oscorp.example", "not_now", "t")
        self.clock[0] += 91 * DAY
        self.assertEqual(self.sup.export("t"), [])



class AuditRegressionTest(Base):
    EMAIL = "quinn.adler@pied.example"

    def test_permanent_entry_cannot_be_narrowed_or_given_an_expiry(self):
        self.sup.add("email", self.EMAIL, "unsubscribed", "maya")
        for kwargs in ({"scope": "linkedin"}, {"expires_days": 1}):
            with self.assertRaises(PermissionError):
                self.sup.add("email", self.EMAIL, "unsubscribed", "mallory", **kwargs)
        self.clock[0] += 5 * DAY
        self.assertEqual(self.sup.purge_expired(), 0)
        self.assertTrue(self.sup.check({"email": self.EMAIL}, "email"))
        self.assertTrue(self.sup.check({"email": self.EMAIL}, "call"))

    def test_readding_only_widens(self):
        self.sup.add("email", self.EMAIL, "not_now", "maya")                      # all channels, 90 days
        self.sup.add("email", self.EMAIL, "not_now", "maya", scope="email", expires_days=1)
        self.clock[0] += 30 * DAY
        self.assertTrue(self.sup.check({"email": self.EMAIL}, "call"))
        self.sup.add("email", self.EMAIL, "not_now", "maya", scope="email", expires_days=1, force=True)
        self.assertFalse(self.sup.check({"email": self.EMAIL}, "call"))

    def test_erasure_scrubs_hints_on_every_entry_for_that_person(self):
        self.sup.add("email", self.EMAIL, "unsubscribed", "maya")
        self.sup.add("email", self.EMAIL, "gdpr_erasure", "dpo")
        self.sup.add("email", self.EMAIL, "bounced", "esp")                        # later adds stay blank too
        hints = [h for (h,) in self.sup.db.execute("SELECT hint FROM entries")]
        self.assertEqual(hints, ["", "", ""])

    def test_hint_never_holds_a_whole_local_part(self):
        self.assertEqual(hint("email", "q@pied.example", "bounced"), "***@pied.example")
        self.assertEqual(hint("email", "qa@pied.example", "bounced"), "***@pied.example")
        self.assertEqual(hint("email", "quinn@pied.example", "bounced"), "q***@pied.example")

    def test_import_rejects_unknown_scope(self):
        good = {"kind": "email", "hash": "a" * 64, "reason": "bounced", "scope": "email"}
        self.assertEqual(self.sup.import_hashed([dict(good, scope="bogus"), {"kind": "email"}, good], "maya", "agency"), 1)

    def test_public_suffix_and_bare_tld_cannot_be_suppressed(self):
        for value in ("co.uk", "com", "github.io"):
            with self.assertRaises(ValueError):
                self.sup.add("domain", value, "competitor", "maya")
        self.sup.add("domain", "acme.co.uk", "competitor", "maya")
        self.assertTrue(self.sup.check({"email": "x@mail.acme.co.uk"}))
        self.assertFalse(self.sup.check({"email": "x@other.co.uk"}))

    def test_channel_is_validated_and_case_insensitive(self):
        self.sup.add("email", self.EMAIL, "bounced", "esp")                        # email-scoped
        self.assertTrue(self.sup.check({"email": self.EMAIL}, "Email"))
        with self.assertRaises(ValueError):
            self.sup.check({"email": self.EMAIL}, "fax")


if __name__ == "__main__":
    unittest.main()
