import json
import unittest
from datetime import date

from hiring_signals import HiringTracker, URLS, classify, extract_tools, parse_board, scan, strip_html

D1, D2 = date(2026, 11, 23), date(2026, 11, 30)


def job(jid, title, description=""):
    function, seniority = classify(title)
    return {"id": jid, "title": title, "department": "", "location": "", "description": description,
            "function": function, "seniority": seniority, "tools": extract_tools(description)}


class HiringSignalsTest(unittest.TestCase):
    def test_classify_function_and_seniority(self):
        cases = {"Revenue Operations Manager": ("revops", "manager"),
                 "Sales Operations Analyst": ("revops", "ic"),
                 "GTM Engineer": ("revops", "ic"),
                 "Senior Account Executive": ("sales", "senior"),
                 "VP of Sales": ("sales", "vp"),
                 "Head of Demand Generation": ("marketing", "director"),
                 "Chief Revenue Officer": ("sales", "c_level"),
                 "Staff Software Engineer": ("engineering", "senior"),
                 "Data Engineer": ("data", "ic"),
                 "Marketing Intern": ("marketing", "intern"),
                 "Office Dog": ("other", "ic")}
        for title, expected in cases.items():
            self.assertEqual(classify(title), expected, title)

    def test_tool_extraction_uses_word_boundaries(self):
        text = "Own Salesforce and dbt. HubSpot-like tools. We use Segmentation, not clay pots; Clay too."
        self.assertEqual(extract_tools(text), ["Salesforce", "Clay", "dbt"])

    def test_strip_html_handles_double_escaped_greenhouse_content(self):
        self.assertEqual(strip_html("&lt;p&gt;Know &lt;b&gt;Salesforce&lt;/b&gt; &amp;amp; Gong&lt;/p&gt;"),
                         "Know Salesforce & Gong")

    def test_parsers_normalize_all_three_ats_shapes(self):
        gh = json.dumps({"jobs": [{"id": 1, "title": "SDR", "location": {"name": "NYC"},
                                   "departments": [{"name": "Sales"}], "content": "&lt;p&gt;Outreach&lt;/p&gt;"}]})
        lever = json.dumps([{"id": "x", "text": "SDR", "categories": {"team": "Sales", "location": "NYC"},
                             "descriptionPlain": "Outreach"}])
        ashby = json.dumps({"jobs": [{"id": "y", "title": "SDR", "department": "Sales", "location": "NYC",
                                      "isListed": True, "descriptionPlain": "Outreach"},
                                     {"id": "z", "title": "Hidden", "isListed": False}]})
        for ats, raw in (("greenhouse", gh), ("lever", lever), ("ashby", ashby)):
            jobs = parse_board(ats, raw)
            self.assertEqual(len(jobs), 1, ats)
            self.assertEqual((jobs[0]["title"], jobs[0]["department"], jobs[0]["location"], jobs[0]["function"],
                              jobs[0]["tools"]), ("SDR", "Sales", "NYC", "sales", ["Outreach"]), ats)
        with self.assertRaises(ValueError):
            parse_board("workday", "{}")

    def test_first_scan_is_a_baseline_not_a_spike(self):
        tracker = HiringTracker()
        signals = tracker.update("a.example", [job(str(i), "Account Executive") for i in range(5)], D1)
        self.assertEqual([s["signal"] for s in signals], ["baseline"])

    def test_spike_first_hire_leadership_and_tool_signals(self):
        tracker = HiringTracker(watch_tools=("clay",))
        base = [job("1", "Account Executive"), job("2", "Software Engineer")]
        tracker.update("a.example", base, D1)
        new = base + [job("3", "SDR"), job("4", "SDR"), job("5", "VP of Sales"),
                      job("6", "RevOps Manager", "Own Clay and Salesforce")]
        signals = {(s["signal"], s.get("function")) for s in tracker.update("a.example", new, D2)}
        self.assertEqual(signals, {("hiring_spike", "sales"), ("leadership_hire", "sales"),
                                   ("first_hire_in_function", "revops"), ("new_reqs", "revops"),
                                   ("tool_mentioned", "revops")})
        self.assertEqual(tracker.update("a.example", new, D2), [])  # same snapshot again: nothing new

    def test_reqs_pulled_and_reopen(self):
        tracker = HiringTracker()
        jobs = [job(str(i), "Software Engineer") for i in range(4)]
        tracker.update("a.example", jobs, D1)
        signals = tracker.update("a.example", jobs[:1], D2)
        self.assertEqual([s["signal"] for s in signals], ["reqs_pulled"])
        self.assertEqual(tracker.open_by_function("a.example"), {"engineering": 1})
        self.assertEqual(tracker.update("a.example", jobs, D2), [])  # reposted reqs are not new
        self.assertEqual(tracker.open_by_function("a.example"), {"engineering": 4})

    def test_failed_fetch_is_reported_and_does_not_close_reqs(self):
        tracker = HiringTracker()
        watch = [{"domain": "a.example", "ats": "lever", "token": "a"}]
        payload = json.dumps([{"id": "1", "text": "SDR", "categories": {}, "descriptionPlain": ""}])
        seen = []

        def ok(url):
            seen.append(url)
            return payload

        def down(url):
            raise TimeoutError
        scan(tracker, watch, ok, D1)
        self.assertEqual(seen, [URLS["lever"].format(token="a")])
        self.assertEqual([s["signal"] for s in scan(tracker, watch, down, D2)], ["fetch_failed"])
        self.assertEqual(tracker.open_by_function("a.example"), {"sales": 1})

    def test_reqs_pulled_fires_once_not_on_every_later_scan(self):
        tr = HiringTracker()
        tr.update("g.example", [job(str(i), "Account Executive") for i in range(5)], D1)
        left = [job("0", "Account Executive")]
        first = [s["signal"] for s in tr.update("g.example", left, D2)]
        again = [s["signal"] for s in tr.update("g.example", left, D2)]
        self.assertEqual((first, again), (["reqs_pulled"], []))

    def test_common_words_are_not_tools(self):
        self.assertEqual(extract_tools("cold outreach to a segment; clay pots. Segment the list by stripe color"), [])
        self.assertEqual(extract_tools("Stack: Salesforce, Outreach, Clay and SEGMENT-free hubspot"),
                         ["Salesforce", "HubSpot", "Outreach", "Clay"])

    def test_empty_first_scan_is_the_baseline(self):
        tr = HiringTracker()
        self.assertEqual(tr.update("e.example", [], D1)[0]["signal"], "baseline")
        signals = [s["signal"] for s in tr.update("e.example", [job(str(i), "SDR") for i in range(5)], D2)]
        self.assertIn("hiring_spike", signals)

    def test_seniority_traps(self):
        self.assertEqual(classify("Internal Tools Engineer")[1], "ic")
        self.assertEqual(classify("International Account Executive")[1], "ic")
        self.assertEqual(classify("Marketing Intern")[1], "intern")
        self.assertEqual(classify("Executive Assistant to the CRO")[1], "ic")
        self.assertEqual(classify("Assistant to the VP of Sales")[1], "ic")


if __name__ == "__main__":
    unittest.main()
