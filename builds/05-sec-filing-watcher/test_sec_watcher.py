import json
import unittest
from datetime import date

from sec_watcher import (DOC_URL, SUBMISSIONS_URL, Watcher, exec_direction, parse_submissions,
                         scan_initiatives, to_text)

TODAY = date(2026, 11, 30)
CO = {"cik": "9990001", "name": "Acme", "domain": "acme.example"}


def submissions(rows):
    cols = list(zip(*rows)) if rows else [[], [], [], [], []]
    return json.dumps({"name": "Acme", "filings": {"recent": {
        "accessionNumber": list(cols[0]), "filingDate": list(cols[1]), "form": list(cols[2]),
        "items": list(cols[3]), "primaryDocument": list(cols[4])}}})


def fetcher(rows, docs=None, log=None):
    def fetch(url):
        if log is not None:
            log.append(url)
        if "/submissions/" in url:
            return submissions(rows)
        return (docs or {})[url.rsplit("/", 1)[1]]
    return fetch


class SecWatcherTest(unittest.TestCase):
    def test_parse_submissions_zips_parallel_arrays(self):
        name, filings = parse_submissions(submissions([("a-1", "2026-11-29", "8-K", "5.02,9.01", "d.htm")]))
        self.assertEqual(name, "Acme")
        self.assertEqual(filings, [{"accession": "a-1", "filed": "2026-11-29", "form": "8-K",
                                    "items": "5.02,9.01", "doc": "d.htm"}])

    def test_item_codes_become_triggers_and_unmapped_items_are_ignored(self):
        rows = [("0009990001-26-000001", "2026-11-29", "8-K", "5.02, 2.01,9.01", "d.htm")]
        log = []
        watcher = Watcher(fetcher(rows, {"d.htm": "<p>The Board appointed Ada Quill as CFO.</p>"}, log))
        triggers = watcher.check(CO, TODAY)
        self.assertEqual({t["trigger"] for t in triggers}, {"exec_change", "acquisition_completed"})
        self.assertEqual(next(t for t in triggers if t["trigger"] == "exec_change")["detail"], "appointment")
        self.assertEqual(log, [SUBMISSIONS_URL.format(cik=9990001),
                               DOC_URL.format(cik=9990001, acc="000999000126000001", doc="d.htm")])
        self.assertTrue(log[0].endswith("CIK0009990001.json"))

    def test_other_forms_and_old_filings_are_skipped(self):
        rows = [("a-1", "2026-11-29", "4", "", "x.xml"), ("a-2", "2026-11-29", "S-8", "", "x.htm"),
                ("a-3", "2026-10-01", "8-K", "5.02", "x.htm")]
        self.assertEqual(Watcher(fetcher(rows), read_documents=False).check(CO, TODAY), [])

    def test_each_filing_triggers_once(self):
        rows = [("a-1", "2026-11-29", "10-K", "", "k.htm")]
        watcher = Watcher(fetcher(rows), read_documents=False)
        self.assertEqual([t["trigger"] for t in watcher.check(CO, TODAY)], ["annual_report"])
        self.assertEqual(watcher.check(CO, TODAY), [])

    def test_amendments_are_flagged(self):
        rows = [("a-1", "2026-11-29", "8-K/A", "2.05", "x.htm")]
        trig = Watcher(fetcher(rows), read_documents=False).check(CO, TODAY)[0]
        self.assertEqual((trig["trigger"], trig["amendment"]), ("restructuring", True))

    def test_missing_document_still_yields_item_trigger(self):
        rows = [("a-1", "2026-11-29", "8-K", "1.01", "gone.htm")]
        trig = Watcher(fetcher(rows, {})).check(CO, TODAY)
        self.assertEqual([(t["trigger"], t["excerpts"]) for t in trig], [("material_agreement", [])])

    def test_run_sorts_by_priority_and_survives_a_failing_company(self):
        rows = [("a-1", "2026-11-28", "8-K", "2.02", "x.htm"), ("a-2", "2026-11-29", "8-K", "5.02", "x.htm")]
        inner = fetcher(rows)

        def fetch(url):
            if "CIK0000000042" in url:
                raise TimeoutError
            return inner(url)
        out = Watcher(fetch, read_documents=False).run([{"cik": "42", "name": "Down Co"}, CO], TODAY)
        self.assertEqual([t["trigger"] for t in out], ["exec_change", "earnings", "fetch_failed"])

    def test_scan_finds_theme_sentences_and_merges_themes(self):
        text = ("Ms. Quill will lead our go-to-market team and our expansion into new markets. "
                "Revenue grew. We invest in artificial intelligence.")
        found = scan_initiatives(text)
        self.assertEqual(found[0]["themes"], ["expansion", "go_to_market"])
        self.assertTrue(found[0]["excerpt"].startswith("Ms. Quill"))
        self.assertEqual(found[1], {"themes": ["ai"], "excerpt": "We invest in artificial intelligence."})

    def test_exec_direction_ignores_the_standard_heading(self):
        heading = "Item 5.02 Departure of Directors or Certain Officers; Election of Directors; Appointment of Certain Officers. "
        self.assertEqual(exec_direction(heading + "Bram Oduya resigned as CFO."), "departure")
        self.assertEqual(exec_direction(heading + "The Board appointed Ada Quill."), "appointment")
        self.assertEqual(exec_direction("X retired and Y was named CEO."), "departure and appointment")

    def test_exec_direction_ignores_boilerplate_words(self):
        self.assertEqual(exec_direction("Bram Oduya, a named executive officer, resigned from the Finance Department."), "departure")
        self.assertEqual(exec_direction("The Board appointed Ada Quill as CFO. Her offer letter provides severance upon "
                                        "termination without cause."), "appointment")
        self.assertEqual(exec_direction("The department was reorganized."), "")

    def test_failed_document_is_retried_and_excerpts_follow(self):
        rows = [("0001-26-000001", "2026-11-29", "8-K", "5.02", "d.htm")]
        docs = {}
        watcher = Watcher(fetcher(rows, docs))
        first = watcher.check(CO, TODAY)
        self.assertEqual([(t["trigger"], t["excerpts"]) for t in first], [("exec_change", [])])
        docs["d.htm"] = "<p>We are investing in artificial intelligence across the sales force.</p>"
        second = watcher.check(CO, TODAY)
        self.assertEqual([t["trigger"] for t in second], ["filing_excerpts"])
        self.assertTrue(second[0]["excerpts"])
        self.assertEqual(watcher.check(CO, TODAY), [])

    def test_document_retry_gives_up(self):
        watcher = Watcher(fetcher([("0001-26-000001", "2026-11-29", "8-K", "5.02", "d.htm")], {}))
        for _ in range(4):
            watcher.check(CO, TODAY)
        self.assertEqual(watcher.db.execute("SELECT COUNT(*) FROM doc_retry").fetchone()[0], 0)

    def test_to_text_strips_tags_scripts_and_entities(self):
        self.assertEqual(to_text("<p>A&amp;B</p><script>x()</script><style>p{}</style> <b>C</b>"), "A&B C")


if __name__ == "__main__":
    unittest.main()
