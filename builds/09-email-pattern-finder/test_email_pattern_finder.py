import unittest

from email_pattern_finder import PATTERNS, check_domain, find, infer_pattern, parse_name, permutations

KNOWN = [("Ada Quill", "aquill@acme.example"), ("Bram Oduya", "boduya@acme.example"),
         ("Cleo Varga", "cvarga@acme.example"), ("Sales Team", "sales@acme.example"),
         ("Someone Else", "someone.else@other.example")]
GOOGLE = lambda name, rtype: ["1 aspmx.l.google.com."]


class NameTest(unittest.TestCase):
    def test_accents_and_special_letters_are_folded(self):
        self.assertEqual(parse_name("José Núñez")["first"], ["jose"])
        self.assertEqual(parse_name("José Núñez")["last"], ["nunez"])
        self.assertEqual(parse_name("Søren Weiß")["last"], ["weiss"])
        self.assertEqual(parse_name("Łukasz Żak")["first"], ["lukasz"])

    def test_umlauts_give_both_spellings(self):
        self.assertEqual(parse_name("Jürgen Müller")["last"], ["muller", "mueller"])

    def test_hyphenated_names(self):
        self.assertEqual(parse_name("Anne-Marie Smith")["first"], ["annemarie", "anne-marie", "anne", "marie"])
        self.assertEqual(parse_name("Ada Smith-Jones")["last"], ["smithjones", "smith-jones", "smith", "jones"])

    def test_particles_and_double_surnames(self):
        self.assertEqual(parse_name("Zoë van der Berg")["last"], ["vanderberg", "berg"])
        self.assertEqual(parse_name("Maria García López")["last"], ["lopez", "garcia", "garcialopez"])

    def test_noise_is_stripped(self):
        name = parse_name('Dr. Robert "Bob" J. Doe, PhD')
        self.assertEqual((name["first"], name["last"]), (["robert"], ["doe"]))
        self.assertEqual(parse_name("Cher"), {"first": ["cher"], "last": []})
        self.assertEqual(parse_name(""), {"first": [], "last": []})


class PatternTest(unittest.TestCase):
    def test_infers_dominant_pattern_and_ignores_role_and_foreign_addresses(self):
        probs, n = infer_pattern(KNOWN, "acme.example")
        self.assertEqual(n, 3)
        self.assertEqual(max(probs, key=probs.get), "{f}{last}")
        self.assertAlmostEqual(sum(probs.values()), 1.0)

    def test_no_evidence_falls_back_to_priors(self):
        probs, n = infer_pattern([], "acme.example")
        self.assertEqual(n, 0)
        self.assertAlmostEqual(probs["{first}.{last}"], PATTERNS["{first}.{last}"])

    def test_ambiguous_match_splits_credit(self):
        probs, n = infer_pattern([("Al Bo", "al@acme.example"), ("J Doe", "jdoe@acme.example")], "acme.example")
        self.assertEqual(n, 2)
        self.assertAlmostEqual(probs["{f}{last}"], probs["{first}{last}"] + (0.18 - 0.07) * 2 / 4)

    def test_permutations_are_ranked_unique_and_use_learned_pattern(self):
        probs, _ = infer_pattern(KNOWN, "acme.example")
        cands = permutations("Zoë van der Berg", "ACME.example", probs)
        self.assertEqual(cands[0]["email"], "zvanderberg@acme.example")
        self.assertEqual(len({c["email"] for c in cands}), len(cands))
        self.assertEqual([c["score"] for c in cands], sorted((c["score"] for c in cands), reverse=True))

    def test_single_name_only_gets_first_name_pattern(self):
        self.assertEqual([c["email"] for c in permutations("Cher", "acme.example")], ["cher@acme.example"])


class DomainTest(unittest.TestCase):
    def test_mx_provider_and_gateway_risk(self):
        self.assertEqual(check_domain("a.example", GOOGLE)["provider"], "google")
        gw = check_domain("a.example", lambda n, t: ["10 mxa.gslb.pphosted.com."])
        self.assertEqual((gw["provider"], gw["catch_all_risk"]), ("proofpoint", "high"))

    def test_no_mx_null_mx_and_dns_errors(self):
        self.assertIn("no_mx", check_domain("a.example", lambda n, t: [])["flags"])
        null = check_domain("a.example", lambda n, t: ["0 ."])
        self.assertEqual((null["accepts_mail"], null["factor"]), (False, 0.0))

        def boom(name, rtype):
            raise TimeoutError
        err = check_domain("a.example", boom)
        self.assertIsNone(err["accepts_mail"])
        self.assertEqual(err["flags"], ["dns_error:TimeoutError"])

    def test_free_and_disposable_domains_get_no_guesses(self):
        self.assertEqual(find("Max Reiter", "gmail.com", [], GOOGLE)["candidates"], [])
        self.assertEqual(find("Max Reiter", "mailinator.com", [], GOOGLE)["candidates"], [])

    def test_confidence_rises_with_evidence_and_dies_without_mail(self):
        with_evidence = find("Dax Moreno", "acme.example", KNOWN, GOOGLE)["candidates"][0]
        without = find("Dax Moreno", "acme.example", [], GOOGLE)["candidates"][0]
        dead = find("Dax Moreno", "acme.example", KNOWN, lambda n, t: ["0 ."])["candidates"][0]
        self.assertEqual(with_evidence["email"], "dmoreno@acme.example")
        self.assertGreater(with_evidence["confidence"], without["confidence"])
        self.assertLess(with_evidence["confidence"], 1.0)
        self.assertEqual(dead["confidence"], 0.0)


    def test_audit_regressions(self):
        from email_pattern_finder import check_domain, parse_name
        self.assertEqual(parse_name("J. R. Smith"), {"first": ["j"], "last": ["smith"]})
        self.assertEqual(parse_name("Berg, Zoë"), {"first": ["zoe"], "last": ["berg"]})
        self.assertEqual(parse_name("Ada Quill, PhD"), {"first": ["ada"], "last": ["quill"]})
        self.assertEqual(check_domain("a.example", lambda n, t: ["10 mx.notgoogle.com."])["provider"], "other")
        self.assertEqual(check_domain("a.example", lambda n, t: ["1 aspmx.l.google.com."])["provider"], "google")
        self.assertEqual(check_domain("a.example", lambda n, t: [""])["accepts_mail"], False)  # no IndexError


if __name__ == "__main__":
    unittest.main()
