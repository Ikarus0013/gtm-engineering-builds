/* Logic for the catalog site. Pure functions are exported for Node tests (docs/test_site.mjs). */
const REPO = "https://github.com/Ikarus0013/gtm-engineering-builds";

const LINES = [
  { key: "signals", name: "Signals", blurb: "Know when to reach out" },
  { key: "data", name: "Data", blurb: "Know who to reach" },
  { key: "outbound", name: "Outbound", blurb: "Get delivered" },
  { key: "revops", name: "RevOps", blurb: "Keep the record clean" },
  { key: "measurement", name: "Measurement", blurb: "Know what worked" },
  { key: "ai", name: "AI", blurb: "Research with guardrails" },
];

const BUILDS = [
  ["01", "signal-detection-engine", "Signal Detection Engine", "signals", "Receives job-change, funding and hiring webhooks, dedupes them, and scores accounts with decay and stacking."],
  ["02", "champion-tracker", "Champion Tracker", "signals", "Spots past customers changing jobs, maps warm intros, queues re-engagement."],
  ["03", "website-visitor-deanonymizer", "Visitor De-anonymizer", "signals", "Turns visitor IPs into companies, filters ISPs and bots, alerts the account owner."],
  ["04", "hiring-signal-scraper", "Hiring Signal Scraper", "signals", "Reads public job boards, classifies roles, detects hiring spikes and tools mentioned."],
  ["05", "sec-filing-watcher", "SEC Filing Watcher", "signals", "Watches EDGAR for new filings and maps 8-K items to sales triggers."],
  ["06", "waterfall-enrichment-router", "Enrichment Router", "data", "Calls data providers by cost per expected hit, caches everything, scores confidence."],
  ["07", "icp-scoring-model", "ICP Scoring Model", "data", "Weighted fit scorecard, backtested against closed-won deals."],
  ["08", "tam-builder", "TAM Builder", "data", "Filters a company universe, applies exclusions, finds lookalikes, does the coverage math."],
  ["09", "email-pattern-finder", "Email Pattern Finder", "data", "Infers a domain's email pattern, ranks guesses, checks MX records."],
  ["10", "title-normalizer", "Title Normalizer", "data", "Turns messy job titles into seniority, function and buying role."],
  ["11", "technographic-detector", "Technographic Detector", "data", "Fingerprints a company's tools from its site and DNS; tracks installs and removals."],
  ["12", "inbox-infrastructure-stack", "Inbox Infrastructure", "outbound", "Sizes domains and mailboxes, generates DNS records and warmup ramps, audits authentication."],
  ["13", "deliverability-monitor", "Deliverability Monitor", "outbound", "Tracks bounce and complaint rates and pauses unhealthy mailboxes."],
  ["14", "multi-channel-orchestrator", "Multi-Channel Orchestrator", "outbound", "Runs sequences across email, LinkedIn tasks and calls, and stops everything on a reply."],
  ["15", "reply-classifier", "Reply Classifier", "outbound", "Tags reply intent, reads out-of-office return dates, routes to Slack."],
  ["16", "copy-qa-linter", "Copy QA Linter", "outbound", "Catches broken merge tags, bad spintax and missing opt-outs before anything sends."],
  ["17", "suppression-service", "Suppression Service", "outbound", "One hashed list of who must not be contacted, with reasons and expiry."],
  ["18", "send-scheduler", "Send Scheduler", "outbound", "Turns a send queue into a schedule that respects caps, ramps and time zones."],
  ["19", "crm-hygiene-pipeline", "CRM Hygiene Pipeline", "revops", "Dedupes records, matches leads to accounts, scores stale data, as a dry-run plan."],
  ["20", "inbound-lead-router", "Inbound Lead Router", "revops", "Territory rules, fair round-robin and speed-to-lead timers with escalation."],
  ["21", "pipeline-hygiene-alerts", "Pipeline Hygiene Alerts", "revops", "Flags stale, pushed and single-threaded deals and digests them per rep."],
  ["22", "attribution-ledger", "Attribution Ledger", "measurement", "Stitches touchpoints and compares five attribution models side by side."],
  ["23", "experiment-harness", "Experiment Harness", "measurement", "Assigns variants, sizes samples, tests significance, guards against peeking."],
  ["24", "outbound-unit-economics", "Outbound Unit Economics", "measurement", "Cost per meeting, payback and break-even reply rate for an outbound motion."],
  ["25", "research-agent", "Research Agent", "ai", "Builds account briefs where every claim must carry a verbatim quote from a source."],
].map(([id, slug, name, line, summary]) => ({ id, slug, name, line, summary }));

/* ---------- A/B sample size (same formula as build 23) ---------- */
function invPhi(p) {
  // Acklam's rational approximation of the inverse normal CDF.
  const a = [-39.69683028665376, 220.9460984245205, -275.9285104469687, 138.357751867269, -30.66479806614716, 2.506628277459239];
  const b = [-54.47609879822406, 161.5858368580409, -155.6989798598866, 66.80131188771972, -13.28068155288572];
  const c = [-0.007784894002430293, -0.3223964580411365, -2.400758277161838, -2.549732539343734, 4.374664141464968, 2.938163982698783];
  const d = [0.007784695709041462, 0.3224671290700398, 2.445134137142996, 3.754408661907416];
  const lo = 0.02425;
  if (p < lo) {
    const q = Math.sqrt(-2 * Math.log(p));
    return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1);
  }
  if (p > 1 - lo) return -invPhi(1 - p);
  const q = p - 0.5, r = q * q;
  return ((((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q) / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1);
}

function sampleSize(baseline, lift, power = 0.8, alpha = 0.05) {
  const p1 = baseline, p2 = baseline + lift;
  if (!(p1 > 0 && p1 < 1 && p2 > 0 && p2 < 1) || lift === 0) return null;
  const za = invPhi(1 - alpha / 2), zb = invPhi(power), pb = (p1 + p2) / 2;
  const n = (za * Math.sqrt(2 * pb * (1 - pb)) + zb * Math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))) ** 2 / lift ** 2;
  return Math.ceil(n);
}

/* ---------- Mailbox sizing (the planning rule from build 12) ---------- */
function sizeInfrastructure(dailyVolume, perMailbox = 30, mailboxesPerDomain = 3) {
  if (!(dailyVolume > 0) || !(perMailbox > 0)) return null;
  const mailboxes = Math.ceil(dailyVolume / perMailbox);
  return { mailboxes, domains: Math.ceil(mailboxes / mailboxesPerDomain) };
}

/* ---------- Email authentication check over DNS-over-HTTPS ---------- */
const DKIM_SELECTORS = ["google", "selector1", "selector2", "s1", "s2", "k1", "default"];
const LOOKUP_MECHANISMS = /^[+\-~?]?(include|a|mx|exists|ptr|redirect)\b/;

function cleanTxt(data) {
  return String(data).replace(/"\s+"/g, "").replace(/^"|"$/g, "");
}

function cleanDomain(input) {
  let d = String(input || "").trim().toLowerCase();
  d = d.replace(/^[a-z]+:\/\//, "").replace(/^.*@/, "").replace(/[/?#].*$/, "").replace(/\.$/, "");
  return /^([a-z0-9-]+\.)+[a-z]{2,}$/.test(d) ? d : null;
}

async function dohQuery(name, type, fetchFn) {
  const res = await fetchFn(`https://dns.google/resolve?name=${encodeURIComponent(name)}&type=${type}`);
  if (!res.ok) throw new Error(`DNS lookup failed (${res.status})`);
  const body = await res.json();
  const code = { TXT: 16, MX: 15 }[type];
  return (body.Answer || []).filter((a) => a.type === code).map((a) => cleanTxt(a.data));
}

async function countSpfLookups(record, query, depth = 0, budget = { left: 14 }) {
  let count = 0;
  for (const term of record.split(/\s+/).slice(1)) {
    const m = term.match(LOOKUP_MECHANISMS);
    if (!m) continue;
    count += 1;
    const target = term.split(/[:=]/)[1];
    if ((m[1] === "include" || m[1] === "redirect") && target && depth < 8 && budget.left > 0) {
      budget.left -= 1;
      const nested = (await query(target.split("/")[0], "TXT")).find((t) => /^v=spf1(\s|$)/i.test(t));
      if (nested) count += await countSpfLookups(nested, query, depth + 1, budget);
    }
  }
  return count;
}

function parseTags(record) {
  const tags = {};
  for (const part of record.split(";")) {
    const [k, ...v] = part.split("=");
    if (k && v.length) tags[k.trim().toLowerCase()] = v.join("=").trim();
  }
  return tags;
}

/** Returns a list of {check, level: "ok"|"fix"|"note", text}. `fetchFn` is injectable for tests. */
async function auditDomain(domain, fetchFn = fetch) {
  const query = (name, type) => dohQuery(name, type, fetchFn);
  const out = [];
  const [txt, dmarcTxt, mx] = await Promise.all([query(domain, "TXT"), query(`_dmarc.${domain}`, "TXT"), query(domain, "MX")]);

  const spf = txt.filter((t) => /^v=spf1(\s|$)/i.test(t));
  if (!spf.length) out.push({ check: "SPF", level: "fix", text: "No SPF record. Receivers cannot tell which servers may send for this domain." });
  else if (spf.length > 1) out.push({ check: "SPF", level: "fix", text: `${spf.length} SPF records found. More than one makes SPF fail outright; merge them into one.` });
  else {
    const all = (spf[0].match(/([+\-~?]?)all\b/i) || [])[1];
    if (/\ball\b/i.test(spf[0]) && (all === "+" || all === "")) out.push({ check: "SPF", level: "fix", text: "The record ends in +all, which authorises every server on the internet." });
    else if (all === "?") out.push({ check: "SPF", level: "note", text: "The record ends in ?all (neutral), which gives receivers no instruction. Use ~all or -all." });
    const lookups = await countSpfLookups(spf[0], query);
    if (lookups > 10) out.push({ check: "SPF", level: "fix", text: `Needs ${lookups} DNS lookups; the limit is 10, so SPF returns a permanent error.` });
    else if (!out.some((o) => o.check === "SPF")) out.push({ check: "SPF", level: "ok", text: `One valid record, ${lookups} of 10 DNS lookups used.` });
    else out.push({ check: "SPF", level: "note", text: `${lookups} of 10 DNS lookups used.` });
  }

  const dmarc = dmarcTxt.filter((t) => /^v=DMARC1/i.test(t));
  if (!dmarc.length) out.push({ check: "DMARC", level: "fix", text: "No DMARC record. Gmail and Yahoo require one from bulk senders." });
  else {
    const p = (parseTags(dmarc[0]).p || "").toLowerCase();
    const rua = parseTags(dmarc[0]).rua;
    if (p === "reject" || p === "quarantine") out.push({ check: "DMARC", level: "ok", text: `Enforcing with p=${p}.` });
    else if (p === "none") out.push({ check: "DMARC", level: "note", text: "p=none only monitors. Move to quarantine once your reports look clean." });
    else out.push({ check: "DMARC", level: "fix", text: "The record has no valid policy (p=)." });
    if (!rua) out.push({ check: "DMARC", level: "note", text: "No rua address, so you receive no aggregate reports." });
  }

  const found = (await Promise.all(DKIM_SELECTORS.map(async (s) => ((await query(`${s}._domainkey.${domain}`, "TXT")).some((t) => /p=[A-Za-z0-9+/]/.test(t)) ? s : null)))).filter(Boolean);
  if (found.length) out.push({ check: "DKIM", level: "ok", text: `Key published for selector ${found.join(", ")}.` });
  else out.push({ check: "DKIM", level: "note", text: "No key at the common selectors. Yours may use a custom selector; check a sent message's DKIM-Signature header." });

  const realMx = mx.filter((m) => !/^\d+\s+\.$/.test(m));
  if (realMx.length) out.push({ check: "MX", level: "ok", text: "The domain can receive replies and bounces." });
  else out.push({ check: "MX", level: "fix", text: "No MX record. Replies and bounces to this domain have nowhere to go." });
  return out;
}

if (typeof module !== "undefined") {
  module.exports = { sampleSize, sizeInfrastructure, auditDomain, cleanDomain, cleanTxt, countSpfLookups, BUILDS, LINES };
}

/* ---------- Page wiring ---------- */
if (typeof document !== "undefined") {
  const $ = (sel) => document.querySelector(sel);
  const el = (tag, attrs = {}, ...kids) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) k === "text" ? (node.textContent = v) : node.setAttribute(k, v);
    node.append(...kids);
    return node;
  };
  let extra = {};

  function showBuild(build, row) {
    document.querySelectorAll(".station[aria-pressed=true]").forEach((b) => b.setAttribute("aria-pressed", "false"));
    document.querySelectorAll(".detail").forEach((d) => (d.hidden = true));
    row.querySelector(`[data-id="${build.id}"]`).setAttribute("aria-pressed", "true");
    const panel = row.querySelector(".detail");
    const more = extra[build.id] || {};
    panel.replaceChildren(
      el("h3", { text: `${build.id} ${build.name}` }),
      el("p", { text: build.summary }),
    );
    const facts = [];
    if (more.difficulty) facts.push(["Difficulty", ["Starter", "Intermediate", "Advanced"][more.difficulty - 1]]);
    if (more.hours) facts.push(["Time to rebuild", `about ${more.hours} hours`]);
    if (more.live) facts.push(["Network mode", "can also run against real endpoints"]);
    if (facts.length) panel.append(el("dl", {}, ...facts.flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })])));
    for (const cmd of more.commands || []) panel.append(el("pre", {}, el("code", { text: cmd })));
    panel.append(el("a", { href: `${REPO}/tree/main/builds/${build.id}-${build.slug}`, text: "Open the build on GitHub" }));
    panel.hidden = false;
  }

  function renderMap() {
    const map = $("#map");
    for (const line of LINES) {
      const builds = BUILDS.filter((b) => b.line === line.key);
      const row = el("section", { class: `line line-${line.key}`, "aria-label": `${line.name} builds` });
      const stations = el("div", { class: "stations", style: `--n:${builds.length}` });
      for (const b of builds) {
        const btn = el("button", { class: "station", type: "button", "data-id": b.id, "aria-pressed": "false" },
          el("span", { class: "dot", "aria-hidden": "true" }), el("span", { class: "label", text: b.name }));
        btn.addEventListener("click", () => showBuild(b, row));
        stations.append(btn);
      }
      row.append(el("header", {}, el("h3", { text: line.name }), el("p", { text: line.blurb })), stations, el("div", { class: "detail", hidden: "" }));
      map.append(row);
    }
  }

  function wireAudit() {
    const form = $("#audit"), list = $("#audit-results"), status = $("#audit-status");
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const domain = cleanDomain(form.domain.value);
      list.replaceChildren();
      if (!domain) { status.textContent = "Enter a domain like yourcompany.com."; return; }
      status.textContent = `Checking ${domain}`;
      try {
        const results = await auditDomain(domain);
        const fixes = results.filter((r) => r.level === "fix").length;
        status.textContent = fixes ? `${domain}: ${fixes} thing${fixes > 1 ? "s" : ""} to fix` : `${domain}: nothing blocking`;
        const word = { ok: "Pass", fix: "Fix", note: "Note" };
        for (const r of results) list.append(el("li", { class: r.level }, el("strong", { text: `${word[r.level]}: ${r.check}` }), el("span", { text: r.text })));
      } catch (err) {
        status.textContent = `Could not check ${domain}. ${err.message || "The DNS service did not answer."} Try again in a moment.`;
      }
    });
  }

  function wireCalculators() {
    const ab = $("#ab"), abOut = $("#ab-out");
    const runAb = () => {
      const base = parseFloat(ab.baseline.value) / 100, target = parseFloat(ab.target.value) / 100;
      const n = sampleSize(base, target - base);
      abOut.textContent = n ? `${n.toLocaleString()} contacts per variant, ${(2 * n).toLocaleString()} in total, to detect a move from ${ab.baseline.value}% to ${ab.target.value}% (80% power, 5% significance).`
        : "Enter two different rates between 0 and 100.";
    };
    ab.addEventListener("input", runAb); runAb();

    const infra = $("#infra"), infraOut = $("#infra-out");
    const runInfra = () => {
      const r = sizeInfrastructure(parseFloat(infra.volume.value), parseFloat(infra.cap.value));
      infraOut.textContent = r ? `${r.mailboxes} mailbox${r.mailboxes > 1 ? "es" : ""} across ${r.domains} sending domain${r.domains > 1 ? "s" : ""}, at 3 mailboxes per domain.`
        : "Enter a daily volume and a per-mailbox cap above zero.";
    };
    infra.addEventListener("input", runInfra); runInfra();
  }

  renderMap(); wireAudit(); wireCalculators();
  fetch("builds.json").then((r) => (r.ok ? r.json() : [])).then((rows) => { for (const r of rows) extra[r.id] = r; }).catch(() => {});
}
