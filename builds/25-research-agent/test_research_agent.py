import unittest
from datetime import date

from pathlib import Path

from research_agent import (Claim, FetchRefused, Source, gather, http_get, make_fetch, number_list, numbers,
                            render, research, rule_based_claims, sentences, to_text, verify)

TODAY = date(2026, 11, 30)
TEXT = ("As of June 30, 2026 we served 1,840 customers in 14 countries. "
        "We plan to double the size of our outbound sales team in fiscal 2027. "
        "The weather was pleasant at the offsite and everyone enjoyed it.")
SRC = {"10k": Source("10k", "10-K", "Annual report", "https://acme.example/10k", date(2026, 9, 15), TEXT)}
MANIFEST = [{"id": "10k", "type": "10-K", "title": "Annual report", "url": "u1", "published": "2026-09-15"}]
PADDED = TEXT + " " + "Filler sentence number one goes here for length. " * 3


def claim(text, quote, source_id="10k", category="priority"):
    return Claim(text, quote, source_id, category)


class VerifierTest(unittest.TestCase):
    def test_verbatim_quote_passes_despite_case_whitespace_and_smart_quotes(self):
        src = {"p": Source("p", "podcast", "t", "u", TODAY, "We don’t   use\nspreadsheets for territory planning anymore.")}
        c = claim("They don't use spreadsheets for territory planning", "we don't use spreadsheets for territory planning", "p")
        self.assertEqual(verify(c, src, TODAY), [])

    def test_fabricated_quote_is_rejected(self):
        c = claim("Signed a partnership with Globex", "we entered into a strategic partnership with Globex")
        self.assertEqual(verify(c, SRC, TODAY), ["quote_not_in_source"])

    def test_wrong_number_is_rejected_even_with_a_real_quote(self):
        c = claim("Serves 2,500 customers in 14 countries", "we served 1,840 customers in 14 countries")
        self.assertEqual(verify(c, SRC, TODAY), ["number_not_in_quote: 2500"])
        ok = claim("Serves 1840 customers in 14 countries", "we served 1,840 customers in 14 countries")
        self.assertEqual(verify(ok, SRC, TODAY), [])

    def test_real_quote_attached_to_unrelated_claim_is_rejected(self):
        c = claim("The CFO wants to replace the billing vendor", "we served 1,840 customers in 14 countries")
        self.assertEqual(verify(c, SRC, TODAY), ["claim_not_supported_by_quote"])

    def test_trivial_quote_unknown_source_and_stale_source(self):
        self.assertIn("quote_too_short", verify(claim("They served customers", "we served"), SRC, TODAY))
        self.assertEqual(verify(claim("x", "y", "nope"), SRC, TODAY), ["unknown_source"])
        old = {"c": Source("c", "careers", "t", "u", date(2026, 9, 1), TEXT)}
        reasons = verify(claim("Plans to double the outbound sales team",
                               "We plan to double the size of our outbound sales team", "c"), old, TODAY)
        self.assertEqual(reasons, ["stale_source: 90 days old"])

    def test_numbers_normalization(self):
        self.assertEqual(numbers("1,840 customers, 112% NRR, $4.5M, in 2027."), {"1840", "112", "4.5", "2027"})


class PipelineTest(unittest.TestCase):
    def test_rule_extractor_categorizes_and_skips_filler(self):
        got = {(c.category, c.text[:20]) for c in rule_based_claims(list(SRC.values()))}
        self.assertEqual(got, {("metric", "As of June 30, 2026 w"[:20]), ("priority", "We plan to double the"[:20])})

    def test_rule_based_claims_always_verify(self):
        result = research("Acme", MANIFEST, lambda url: PADDED, TODAY)
        self.assertEqual((len(result["accepted"]), result["rejected"]), (2, []))

    def test_generate_hook_accepts_dicts_and_guardrail_filters_hallucinations(self):
        def llm(sources):
            return [{"text": "Plans to double the outbound sales team in fiscal 2027", "source_id": "10k",
                     "quote": "We plan to double the size of our outbound sales team in fiscal 2027"},
                    {"text": "Plans to double the outbound sales team in fiscal 2027", "source_id": "10k",
                     "quote": "we plan to double the size of our outbound sales team in fiscal 2027"},
                    {"text": "Raised a $90M Series C", "source_id": "10k", "category": "metric",
                     "quote": "we closed a $90M Series C led by Example Capital"}]
        result = research("Acme", MANIFEST, lambda url: PADDED, TODAY, generate=llm)
        self.assertEqual(len(result["accepted"]), 1)  # duplicate quote collapsed
        self.assertEqual(result["rejected"][0]["reasons"], ["quote_not_in_source"])
        brief = render(result)
        self.assertIn("Plans to double the outbound sales team in fiscal 2027 [1]", brief)
        self.assertNotIn("Series C", brief)

    def test_gather_skips_failed_and_thin_sources(self):
        manifest = MANIFEST + [{"id": "down", "type": "press", "title": "t", "url": "u2", "published": "2026-11-01"},
                               {"id": "thin", "type": "press", "title": "t", "url": "u3", "published": "2026-11-01"}]

        def fetch(url):
            if url == "u2":
                raise TimeoutError
            return PADDED if url == "u1" else "<h1>Access denied</h1>"
        sources, skipped = gather(manifest, fetch)
        self.assertEqual([s.id for s in sources], ["10k"])
        self.assertEqual([s["id"] for s in skipped], ["down", "thin"])

    def test_html_blocks_and_speaker_labels(self):
        text = to_text("<h1>GTM Engineer</h1><p>We&#39;re hiring.</p><script>x()</script><p>Guest: Our plan is simple. It works.</p>")
        self.assertEqual(sentences(text), ["GTM Engineer", "We're hiring.", "Our plan is simple.", "It works."])


class GuardrailRegressionTest(unittest.TestCase):
    NRR = {"10k": Source("10k", "10-K", "t", "u", date(2026, 9, 15),
                         "Net revenue retention was 112% for the fiscal year. We served 1,840 customers in 14 countries.")}

    def test_quote_cut_inside_a_number_is_rejected(self):
        c = claim("Net revenue retention was 11%", "Net revenue retention was 11")
        self.assertIn("quote_not_in_source", verify(c, self.NRR, TODAY))
        c = claim("Served 1,840 customers in 1 country", "We served 1,840 customers in 1")
        self.assertIn("quote_not_in_source", verify(c, self.NRR, TODAY))

    def test_quote_cut_inside_a_word_or_before_percent_is_rejected(self):
        self.assertIn("quote_not_in_source",
                      verify(claim("Retention was 112", "Net revenue retention was 112"), self.NRR, TODAY))
        self.assertIn("quote_not_in_source",
                      verify(claim("Net revenue retention", "et revenue retention was 112% for"), self.NRR, TODAY))

    def test_numbers_as_words_sign_and_order(self):
        quote = "Net revenue retention was 112% for the fiscal year"
        words = claim("Net revenue retention was one hundred thirty-five percent", quote)
        self.assertIn("number_not_in_quote: 135", verify(words, self.NRR, TODAY))
        self.assertIn("number_not_in_quote: -112", verify(claim("Net revenue retention was -112%", quote), self.NRR, TODAY))
        swapped = claim("Served 14 customers in 1,840 countries", "We served 1,840 customers in 14 countries")
        self.assertEqual(verify(swapped, self.NRR, TODAY), ["numbers_reordered"])
        self.assertEqual(number_list("fourteen countries, 10-12 reps, one of the best"), ["14", "10", "12"])
        same = claim("Served customers in fourteen countries", "We served 1,840 customers in 14 countries")
        self.assertEqual(verify(same, self.NRR, TODAY), [])

    def test_empty_claim_and_future_dated_source(self):
        quote = "Net revenue retention was 112% for the fiscal year"
        self.assertIn("empty_claim", verify(claim("", quote), self.NRR, TODAY))
        self.assertEqual(verify(claim("Net revenue retention was 112%", quote), self.NRR, date(2026, 1, 1)),
                         ["future_dated_source"])

    def test_sentence_splitter_keeps_common_abbreviations(self):
        got = sentences("Revenue in the U.S. Grew faster than Acme Corp. Expected vs. Last year. We are pleased.")
        self.assertEqual(len(got), 2)


class FetchTest(unittest.TestCase):
    def test_live_is_opt_in_and_files_win(self):
        folder = Path(__file__).parent / "sample_data"
        manifest = [{"id": "a", "url": "https://acme.example/careers", "file": "careers_page.html"},
                    {"id": "b", "url": "https://acme.example/feed.xml"}]
        calls = []
        get = lambda url, ua: calls.append((url, ua)) or "live body"
        offline = make_fetch(folder, manifest, get=get)
        self.assertIn("GTM Engineer", offline("https://acme.example/careers"))
        with self.assertRaises(FetchRefused):
            offline("https://acme.example/feed.xml")
        live = make_fetch(folder, manifest, live=True, user_agent="Me me@mine.example", get=get)
        self.assertEqual(live("https://acme.example/feed.xml"), "live body")
        self.assertEqual(calls, [("https://acme.example/feed.xml", "Me me@mine.example")])

    def test_sec_needs_a_user_agent_and_only_http_is_fetched(self):
        with self.assertRaises(FetchRefused):
            http_get("https://www.sec.gov/Archives/edgar/data/1/x.htm", None)
        with self.assertRaises(FetchRefused):
            http_get("file:///etc/passwd", "x")

    def test_missing_published_date_is_skipped_not_fatal(self):
        sources, skipped = gather([{"id": "x", "type": "press", "title": "t", "url": "u"}], lambda url: PADDED)
        self.assertEqual((sources, skipped[0]["reason"]), ([], "missing or invalid published date"))

    def test_feed_with_cdata_and_escaped_html_becomes_text(self):
        feed = "<rss><item><description><![CDATA[<p>We plan to hire.</p>]]></description>" \
               "<content>&lt;p&gt;Second block.&lt;/p&gt;</content></item></rss>"
        self.assertEqual(to_text(feed), "We plan to hire.\nSecond block.")


if __name__ == "__main__":
    unittest.main()
