// Node check for the site's calculators and the live domain audit: node docs/test_site.mjs [--live]
import { createRequire } from "node:module";
import assert from "node:assert/strict";
const s = createRequire(import.meta.url)("./site.js");

assert.equal(s.sampleSize(0.04, 0.01), 6745);
assert.equal(s.sampleSize(0.10, 0.01), 14751);
assert.equal(s.sampleSize(0.5, 0.05), 1565);
assert.equal(s.sampleSize(0.04, 0), null);
assert.deepEqual(s.sizeInfrastructure(400, 30), { mailboxes: 14, domains: 5 });
assert.equal(s.cleanDomain("https://Acme.example/pricing"), "acme.example");
assert.equal(s.cleanDomain("ada@acme.example"), "acme.example");
assert.equal(s.cleanDomain("not a domain"), null);
assert.equal(s.cleanTxt('"v=spf1 include:a" "include:b ~all"'), "v=spf1 include:ainclude:b ~all");
assert.equal(s.BUILDS.length, 25);

const zone = {
  "good.example|TXT": ["v=spf1 include:_spf.good.example ~all"], "_spf.good.example|TXT": ["v=spf1 a mx -all"],
  "_dmarc.good.example|TXT": ["v=DMARC1; p=reject; rua=mailto:d@good.example"], "good.example|MX": ["10 mx.good.example."],
  "google._domainkey.good.example|TXT": ["v=DKIM1; k=rsa; p=MIIBIjANBg"],
  "bad.example|TXT": ["v=spf1 +all", "v=spf1 -all"],
};
const fake = async (url) => {
  const u = new URL(url), key = `${u.searchParams.get("name")}|${u.searchParams.get("type")}`;
  const type = { TXT: 16, MX: 15 }[u.searchParams.get("type")];
  return { ok: true, json: async () => ({ Answer: (zone[key] || []).map((data) => ({ type, data })) }) };
};
const good = await s.auditDomain("good.example", fake);
assert.deepEqual(good.map((r) => `${r.check}:${r.level}`), ["SPF:ok", "DMARC:ok", "DKIM:ok", "MX:ok"]);
assert.match(good[0].text, /3 of 10/);
const bad = await s.auditDomain("bad.example", fake);
assert.deepEqual(bad.map((r) => `${r.check}:${r.level}`), ["SPF:fix", "DMARC:fix", "DKIM:note", "MX:fix"]);
console.log("offline checks pass");

if (process.argv.includes("--live")) {
  for (const d of ["github.com", "example.com"]) console.log(d, (await s.auditDomain(d)).map((r) => `${r.check}:${r.level} ${r.text}`));
}
