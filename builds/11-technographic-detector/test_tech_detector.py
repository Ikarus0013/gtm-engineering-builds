import json
import re
import unittest
from pathlib import Path

from tech_detector import collect, detect, diff, fixture_io, load_signatures, scan

FOLDER = Path(__file__).parent / "sample_data" / "acme.example"
SIGS = load_signatures()
NO_DNS = lambda name, rtype: []


def page(body="", headers=()):
    return lambda url: {"status": 200, "headers": list(headers), "body": body}


def names(result):
    return {t["name"] for t in result["technologies"]}


class DetectorTest(unittest.TestCase):
    def test_every_signature_is_valid(self):
        for sig in SIGS:
            self.assertTrue(sig["name"] and sig["category"] and sig["checks"])
            for check in sig["checks"]:
                self.assertIn(check["where"], {"html", "script", "header", "cookie", "mx", "txt", "cname"})
                self.assertTrue(0 < check["confidence"] <= 1)
                re.compile(check["pattern"])
        self.assertEqual(len({s["name"] for s in SIGS}), len(SIGS))

    def test_collect_extracts_scripts_headers_cookie_names_and_dns(self):
        fetch = page('<script src="https://cdn.segment.com/a.js"></script><a href="/x">x</a>',
                     [("Server", "cloudflare"), ("Set-Cookie", "_ga=GA1.2.3; Path=/")])
        dns = {("acme.example", "MX"): ["10 Mail.Acme.Example."], ("acme.example", "TXT"): ['"v=spf1 -all"'],
               ("help.acme.example", "CNAME"): ["acme.zendesk.com."]}
        ev = collect("acme.example", fetch, lambda n, t: dns.get((n, t), []))
        self.assertEqual(ev["script"], ["https://cdn.segment.com/a.js", "/x"])
        self.assertEqual(ev["header"], ["server: cloudflare", "set-cookie: _ga=GA1.2.3; Path=/"])
        self.assertEqual(ev["cookie"], ["_ga"])
        self.assertEqual((ev["mx"], ev["txt"]), (["mail.acme.example"], ["v=spf1 -all"]))
        self.assertEqual(ev["cname"], ["help -> acme.zendesk.com"])

    def test_each_evidence_source_detects(self):
        self.assertEqual(names(scan("a.example", page('<script src="//js.hs-scripts.com/1.js"></script>'), NO_DNS, SIGS)),
                         {"HubSpot"})
        self.assertEqual(names(scan("a.example", page(headers=[("X-Vercel-Id", "fra1::1")]), NO_DNS, SIGS)), {"Vercel"})
        self.assertEqual(names(scan("a.example", page(headers=[("Set-Cookie", "_mkto_trk=1")]), NO_DNS, SIGS)), {"Marketo"})
        mx = lambda n, t: ["0 acme-example.mail.protection.outlook.com."] if t == "MX" else []
        self.assertEqual(names(scan("a.example", page(), mx, SIGS)), {"Microsoft 365"})
        txt = lambda n, t: ['"v=spf1 include:sendgrid.net ~all"'] if t == "TXT" else []
        self.assertEqual(names(scan("a.example", page(), txt, SIGS)), {"SendGrid"})
        cname = lambda n, t: ["acme.zendesk.com."] if (n, t) == ("support.a.example", "CNAME") else []
        self.assertEqual(names(scan("a.example", page(), cname, SIGS)), {"Zendesk"})

    def test_independent_evidence_raises_confidence_and_is_reported(self):
        sig = [{"name": "X", "category": "c", "checks": [
            {"where": "script", "pattern": "x\\.js", "confidence": 0.5},
            {"where": "cookie", "pattern": "^x$", "confidence": 0.5}]}]
        ev = {"html": "", "script": ["/x.js"], "header": [], "cookie": [], "mx": [], "txt": [], "cname": []}
        self.assertEqual(detect(ev, sig)[0]["confidence"], 0.5)
        ev["cookie"] = ["x"]
        tech = detect(ev, sig)[0]
        self.assertEqual(tech["confidence"], 0.75)
        self.assertEqual([e["where"] for e in tech["evidence"]], ["script", "cookie"])

    def test_plain_text_mention_is_not_a_detection(self):
        body = "<p>We compared HubSpot, Marketo and Segment in this blog post about Zendesk.</p>"
        self.assertEqual(names(scan("a.example", page(body), NO_DNS, SIGS)), set())

    def test_fetch_and_dns_failures_are_recorded_not_fatal(self):
        def down(url):
            raise TimeoutError
        mx = lambda n, t: ["1 aspmx.l.google.com."] if t == "MX" else []
        result = scan("a.example", down, mx, SIGS)
        self.assertEqual(names(result), {"Google Workspace"})
        self.assertEqual(result["errors"], ["http: TimeoutError"])

        def dns_down(name, rtype):
            raise OSError
        result = scan("a.example", page(), dns_down, SIGS)
        self.assertEqual(result["technologies"], [])
        self.assertIn("dns MX a.example: OSError", result["errors"])

    def test_snapshot_diff_finds_installs_removals_and_replacements(self):
        jan = scan("acme.example", *fixture_io(FOLDER / "2026-01.json"), SIGS)
        apr = scan("acme.example", *fixture_io(FOLDER / "2026-04.json"), SIGS)
        d = diff(jan, apr)
        self.assertIn({"category": "marketing_automation", "from": "HubSpot", "to": "Marketo"}, d["replaced"])
        self.assertIn("6sense", {t["name"] for t in d["added"]})
        self.assertIn("WordPress", {t["name"] for t in d["removed"]})
        self.assertNotIn("Intercom", {t["name"] for t in d["added"] + d["removed"]})
        self.assertEqual(diff(jan, jan), {"added": [], "removed": [], "replaced": [], "unverified": []})
        json.dumps(jan)  # snapshots must be serialisable for storage


    def test_audit_regressions(self):
        def tech(name, category, where="script"):
            return {"name": name, "category": category, "confidence": 0.9, "evidence": [{"where": where, "match": "x"}]}
        # two out, two in: not four "replacements"
        old = {"technologies": [tech("A", "chat"), tech("B", "chat")], "errors": []}
        new = {"technologies": [tech("C", "chat"), tech("D", "chat")], "errors": []}
        d = diff(old, new)
        self.assertEqual(d["replaced"], [])
        self.assertEqual((len(d["added"]), len(d["removed"])), (2, 2))
        # a failed homepage fetch is not a removal of everything seen in HTML
        failed = {"technologies": [], "errors": ["http: TimeoutError"]}
        mixed = {"technologies": [tech("A", "chat"), tech("M", "email_provider", "mx")], "errors": []}
        d = diff(mixed, failed)
        self.assertEqual([t["name"] for t in d["removed"]], ["M"])
        self.assertEqual([t["name"] for t in d["unverified"]], ["A"])
        # the same string seen in html and in a script URL is one piece of evidence
        sig = [{"name": "X", "category": "c", "checks": [
            {"where": "html", "pattern": "x\\.example", "confidence": 0.9},
            {"where": "script", "pattern": "x\\.example", "confidence": 0.85},
            {"where": "cookie", "pattern": "^xid$", "confidence": 0.5}]}]
        ev = {"html": '<script src="https://x.example/a.js">', "script": ["https://x.example/a.js"], "cookie": []}
        self.assertEqual(detect(ev, sig)[0]["confidence"], 0.9)
        ev["cookie"] = ["xid"]
        self.assertEqual(detect(ev, sig)[0]["confidence"], 0.95)


if __name__ == "__main__":
    unittest.main()
