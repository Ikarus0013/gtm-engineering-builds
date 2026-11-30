import unittest

from title_normalizer import classify, clean_title, coverage_report

PERSONAS = [
    {"persona": "economic_buyer", "functions": ["sales", "revops", "marketing", "executive"],
     "seniority": ["c_level", "vp", "founder"]},
    {"persona": "champion", "functions": ["revops", "sales", "marketing"], "seniority": ["head", "director", "manager"]},
    {"persona": "end_user", "functions": ["sales", "revops"], "seniority": ["ic", "entry"]},
    {"persona": "technical_evaluator", "functions": ["it", "engineering"]},
]


def c(title):
    r = classify(title, PERSONAS)
    return r["seniority"], r["function"]


class TitleTest(unittest.TestCase):
    def test_abbreviations(self):
        self.assertEqual(c("CRO"), ("c_level", "sales"))
        self.assertEqual(c("SVP Sales"), ("vp", "sales"))
        self.assertEqual(c("Sr. Dir, Rev Ops"), ("director", "revops"))
        self.assertEqual(c("V.P. Engineering"), ("vp", "engineering"))
        self.assertEqual(c("Mktg Mgr"), ("manager", "marketing"))
        self.assertEqual(c("CISO"), ("c_level", "it"))

    def test_noise_is_stripped(self):
        self.assertEqual(clean_title("SVP, Global Sales (EMEA) [he/him]")[0], "senior vice president sales")
        self.assertEqual(c("Head of Sales at Northwind Engineering"), ("head", "sales"))
        self.assertEqual(c("Enterprise AE - DACH"), ("ic", "sales"))

    def test_compound_titles_keep_every_function_in_order(self):
        r = classify("VP Sales & Marketing", PERSONAS)
        self.assertEqual((r["seniority"], r["functions"], r["confidence"]), ("vp", ["sales", "marketing"], 0.8))
        self.assertEqual(classify("Co-Founder & CTO", PERSONAS)["functions"], ["engineering", "executive"])
        self.assertEqual(classify("Director of Sales/Customer Success", PERSONAS)["functions"],
                         ["sales", "customer_success"])

    def test_false_positive_traps(self):
        self.assertEqual(c("Assistant to the VP of Sales"), ("ic", "admin"))
        self.assertEqual(c("Executive Assistant to CEO"), ("ic", "admin"))
        self.assertEqual(c("Sales Engineer"), ("ic", "sales_engineering"))
        self.assertEqual(c("Account Executive"), ("ic", "sales"))
        self.assertEqual(c("Product Owner"), ("ic", "product"))
        self.assertEqual(c("Senior Product Manager"), ("ic", "product"))
        self.assertEqual(c("Product Marketing Manager"), ("ic", "marketing"))
        self.assertEqual(c("Customer Success Manager"), ("ic", "customer_success"))
        self.assertEqual(c("Lead Generation Specialist"), ("ic", "marketing"))
        self.assertEqual(c("Lead Engineer"), ("ic", "engineering"))
        self.assertEqual(c("Chief of Staff"), ("director", "executive"))
        self.assertEqual(c("Vice President"), ("vp", "unknown"))
        self.assertEqual(c("President"), ("c_level", "executive"))
        self.assertEqual(c("Marketing Operations Manager"), ("manager", "revops"))
        self.assertEqual(c("Assistant Vice President, Sales"), ("director", "sales"))

    def test_multilingual_basics_with_reduced_confidence(self):
        self.assertEqual(c("Leiterin Vertrieb"), ("head", "sales"))
        self.assertEqual(c("Geschäftsführer"), ("c_level", "executive"))
        self.assertEqual(c("Directeur Commercial"), ("director", "sales"))
        self.assertEqual(c("Jefe de Ventas"), ("head", "sales"))
        self.assertEqual(c("Gerente de Marketing"), ("manager", "marketing"))
        self.assertEqual(classify("Directrice Générale", PERSONAS)["seniority"], "c_level")
        self.assertEqual(classify("Jefe de Ventas", PERSONAS)["confidence"], 0.81)

    def test_personas_first_matching_rule_wins(self):
        p = lambda t: classify(t, PERSONAS)["persona"]
        self.assertEqual(p("Chief Revenue Officer"), "economic_buyer")
        self.assertEqual(p("Director of Revenue Operations"), "champion")
        self.assertEqual(p("SDR"), "end_user")
        self.assertEqual(p("IT Director"), "technical_evaluator")
        self.assertEqual(p("Head of Customer Success"), "not_relevant")
        self.assertEqual(p("VP Engineering & Sales"), "economic_buyer")  # any listed function qualifies

    def test_partial_and_unmatched(self):
        self.assertEqual(classify("Marketing", PERSONAS)["confidence"], 0.6)
        self.assertEqual(classify("Manager", PERSONAS)["confidence"], 0.5)
        r = classify("Chief Happiness Wizard", PERSONAS)
        self.assertEqual((r["seniority"], r["function"], r["persona"], r["confidence"]),
                         ("unknown", "unknown", "unknown", 0.0))
        self.assertEqual(classify("", PERSONAS)["confidence"], 0.0)
        self.assertEqual(classify(None, PERSONAS)["confidence"], 0.0)

    def test_coverage_report_lists_unmatched_by_frequency(self):
        results = [classify(t, PERSONAS) for t in ["CRO", "Ninja", "Ninja", "Wizard", "Marketing"]]
        rep = coverage_report(results)
        self.assertEqual((rep["fully_matched"], rep["partially_matched"], rep["unmatched"]), (0.2, 0.2, 0.6))
        self.assertEqual(rep["top_unmatched"][0], ("Ninja", 2))


    def test_audit_regressions(self):
        import csv, os, tempfile
        from title_normalizer import run_batch
        self.assertEqual(classify("It is what it is", PERSONAS)["function"], "unknown")
        for title in ("IT Manager", "it manager", "Head of IT"):
            self.assertEqual(classify(title, PERSONAS)["function"], "it")
        self.assertEqual(classify("Account Director", PERSONAS)["function"], "sales")
        with tempfile.TemporaryDirectory() as tmp:
            src, out = os.path.join(tmp, "in.csv"), os.path.join(tmp, "out.csv")
            with open(src, "w") as fh:
                fh.write("name,title\n")
            import contextlib, io
            with contextlib.redirect_stdout(io.StringIO()):
                run_batch(src, "title", PERSONAS, out, show=False)   # header-only file must not crash
            with open(out, newline="") as fh:
                self.assertEqual(next(csv.reader(fh))[:2], ["name", "title"])


if __name__ == "__main__":
    unittest.main()
