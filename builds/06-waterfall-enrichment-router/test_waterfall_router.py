import unittest

import contextlib
import io
import os
import tempfile

from waterfall_router import Provider, Router, run, validate

REC = {"full_name": "Ada Quill", "domain": "acme.example"}


def provider(name, cost, payload, calls, **kw):
    def lookup(record):
        calls.append(name)
        return payload
    return Provider(name, tuple(kw.pop("fields", payload.keys() or ("email",))), cost, lookup, **kw)


class RouterTest(unittest.TestCase):
    def test_cheapest_expected_hit_goes_first_and_stops_when_filled(self):
        calls = []
        cheap = provider("cheap", 0.01, {"email": "ada@acme.example"}, calls, base_confidence=0.9)
        pricey = provider("pricey", 0.50, {"email": "ada@acme.example"}, calls, base_confidence=0.9)
        res = Router([pricey, cheap]).enrich(REC, ["email"])
        self.assertEqual(calls, ["cheap"])
        self.assertAlmostEqual(res.spent, 0.01)

    def test_low_confidence_keeps_falling_and_agreement_raises_confidence(self):
        calls = []
        a = provider("a", 0.0, {"email": "ada@acme.example"}, calls, base_confidence=0.5)
        b = provider("b", 0.02, {"email": "ADA@acme.example"}, calls, base_confidence=0.6)
        res = Router([a, b], min_confidence=0.7).enrich(REC, ["email"])
        self.assertEqual(calls, ["a", "b"])
        self.assertAlmostEqual(res.fields["email"]["confidence"], 0.8)
        self.assertEqual(res.fields["email"]["sources"], ["a", "b"])

    def test_cache_prevents_paying_twice_including_for_misses(self):
        calls = []
        miss = provider("miss", 0.05, {}, calls, fields=("email",))
        router = Router([miss])
        self.assertAlmostEqual(router.enrich(REC, ["email"]).spent, 0.05)
        self.assertAlmostEqual(router.enrich(REC, ["email"]).spent, 0.0)
        self.assertEqual(calls, ["miss"])

    def test_cache_expires(self):
        calls, clock = [], [0.0]
        p = provider("p", 0.05, {}, calls, fields=("email",))
        router = Router([p], cache_ttl_days=1, now=lambda: clock[0])
        router.enrich(REC, ["email"])
        clock[0] = 2 * 86400
        router.enrich(REC, ["email"])
        self.assertEqual(len(calls), 2)

    def test_budget_cap_skips_expensive_provider(self):
        calls = []
        pricey = provider("pricey", 0.30, {"phone": "+1 415 555 0100"}, calls)
        res = Router([pricey], max_cost_per_record=0.10).enrich(REC, ["phone"])
        self.assertEqual(calls, [])
        self.assertEqual(res.trace, [{"provider": "pricey", "skipped": "budget"}])

    def test_bill_on_hit_only(self):
        p = provider("p", 0.25, {}, [], fields=("phone",), bill_on_miss=False)
        self.assertEqual(Router([p]).enrich(REC, ["phone"]).spent, 0.0)

    def test_conflict_keeps_higher_confidence_and_records_it(self):
        a = provider("a", 0.0, {"email": "a.quill@acme.example"}, [], base_confidence=0.5)
        b = provider("b", 0.01, {"email": "ada@acme.example"}, [], base_confidence=0.9)
        res = Router([a, b]).enrich(REC, ["email"])
        self.assertEqual(res.fields["email"]["value"], "ada@acme.example")
        self.assertEqual(len(res.conflicts), 1)

    def test_learned_hit_rate_reorders_providers(self):
        dud = provider("dud", 0.01, {}, [], fields=("email",))
        good = provider("good", 0.02, {"email": "x@acme.example"}, [], base_confidence=0.9)
        router = Router([dud, good])
        for i in range(40):
            router.enrich({"full_name": f"P {i}", "domain": "acme.example"}, ["email"])
        self.assertLess(router.cost_per_expected_hit(good, ["email"]),
                        router.cost_per_expected_hit(dud, ["email"]))

    def test_failing_provider_is_skipped_not_fatal(self):
        def boom(record):
            raise TimeoutError("vendor down")
        ok = provider("ok", 0.05, {"email": "ada@acme.example"}, [], base_confidence=0.9)
        res = Router([Provider("down", ("email",), 0.0, boom), ok]).enrich(REC, ["email"])
        self.assertEqual(res.fields["email"]["sources"], ["ok"])

    def test_records_without_key_fields_do_not_share_cache(self):
        def lookup(record):
            return {"email": record["name"].split()[0].lower() + "@acme.example"}
        router = Router([Provider("p", ("email",), 0.01, lookup, base_confidence=0.9)])
        a = router.enrich({"name": "Ada Quill"}, ["email"])
        b = router.enrich({"name": "Bram Oduya"}, ["email"])
        self.assertEqual(a.fields["email"]["value"], "ada@acme.example")
        self.assertEqual(b.fields["email"]["value"], "bram@acme.example")

    def test_hit_only_billing_is_priced_per_hit(self):
        hit_only = Provider("hit_only", ("phone",), 0.25, lambda r: {}, bill_on_miss=False, prior_hit_rate=0.1)
        always = Provider("always", ("phone",), 0.20, lambda r: {}, prior_hit_rate=0.5)
        router = Router([hit_only, always])
        self.assertAlmostEqual(router.cost_per_expected_hit(hit_only, ["phone"]), 0.25)
        self.assertAlmostEqual(router.cost_per_expected_hit(always, ["phone"]), 0.40)

    def test_header_only_csv_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "empty.csv")
            with open(path, "w") as fh:
                fh.write("full_name,domain\n")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                run(path, ["email"], 0.5)
        self.assertIn("no records", out.getvalue())

    def test_validators(self):
        self.assertEqual(validate("email", "not-an-email", REC), 0.0)
        self.assertEqual(validate("email", "info@acme.example", REC), 0.4)
        self.assertEqual(validate("email", "ada@other.example", REC), 0.6)
        self.assertEqual(validate("phone", "12345", REC), 0.3)


if __name__ == "__main__":
    unittest.main()
