"""Detection sites: where to go, when the verdict is ready and how to read it."""

from typing import NamedTuple


class SiteSpec(NamedTuple):
    """One external bot or fingerprint detector."""
    id: str
    url: str
    extract: str
    settle_ms: int = 5000
    ready: str | None = None
    ready_timeout_ms: int = 20000
    main_world_action: str | None = None
    click_selector: str | None = None


HELPERS = r'''
  const T = () => (document.body ? document.body.innerText : "");
  const lines = () => T().split("\n").map(s => s.trim()).filter(Boolean);
  const after = (label, n = 1) => { const ls = lines(); const i = ls.findIndex(l => l.toLowerCase() === label.toLowerCase() || l.toLowerCase().startsWith(label.toLowerCase())); return i >= 0 ? ls.slice(i, i + 1 + n) : null; };
  const rx = (re) => { const m = T().match(re); return m ? (m[1] !== undefined ? m[1] : m[0]) : null; };
  const httpStatus = () => { const entry = performance.getEntriesByType("navigation")[0]; return entry ? entry.responseStatus : null; };
  const hasCookie = (name) => document.cookie.split("; ").some(c => c.startsWith(name + "="));
  const wafVerdict = (blocked, passed, extra = {}) => ({ verdict: (blocked ? "blocked: " + blocked : passed ? "passed" : "no verdict") + " | HTTP " + httpStatus(), score: blocked || !passed ? 1 : 0, details: { blocked, passed, status: httpStatus(), ...extra } });
'''

SITES: list[SiteSpec] = [
    SiteSpec(
        id='sannysoft',
        url='https://bot.sannysoft.com/',
        settle_ms=5000,
        ready=r'''document.querySelectorAll("td.passed, td.failed, td.warn").length > 10''',
        extract=r'''
      const rows = [];
      for (const tr of document.querySelectorAll("table tr")) {
        const tds = tr.querySelectorAll("td");
        if (tds.length < 2) continue;
        const res = [...tds].find(td => /\b(passed|failed|warn)\b/.test(td.className));
        if (!res) continue;
        const cls = (res.className.match(/passed|failed|warn/) || [""])[0];
        rows.push({ name: tds[0].innerText.trim().replace(/\s+/g, " ").slice(0, 60), result: cls, value: res.innerText.trim().replace(/\s+/g, " ").slice(0, 100) });
      }
      const failed = rows.filter(r => r.result === "failed");
      const warn = rows.filter(r => r.result === "warn");
      return { verdict: failed.length + " failed (" + failed.map(r => r.name).join(", ") + "), " + warn.length + " warn / " + rows.length, score: failed.length, details: { failed, warn, rows } };
    ''',
    ),
    SiteSpec(
        id='creepjs',
        url='https://abrahamjuliot.github.io/creepjs/',
        settle_ms=8000,
        ready=r'''/like headless|headless:/i.test(document.body ? document.body.innerText : "") && !/loading/i.test((document.querySelector(".visitor-info") || {}).innerText || "")''',
        ready_timeout_ms=60000,
        extract=r'''
      const t = T();
      const pick = (re) => { const m = t.match(re); return m ? m[1] : null; };
      const headless = pick(/(\d+)% headless\b/i) ?? pick(/headless:\s*(\d+)%/i);
      const likeHeadless = pick(/(\d+)% like headless/i);
      const stealth = pick(/(\d+)% stealth/i) ?? pick(/stealth:\s*(\d+)%/i);
      const lies = pick(/lies\s*\((\d+)\)/i);
      const trash = pick(/trash\s*\((\d+)\)/i);
      const errors = pick(/errors\s*\((\d+)\)/i);
      const fp = pick(/FP ID:\s*([0-9a-f]+)/i);
      const crowd = pick(/crowd-blending score:?\s*(\d+%?)/i);
      const block = (title) => { const i = t.toLowerCase().indexOf(title); return i >= 0 ? t.slice(i, i + 600) : null; };
      // sections CreepJS marks as lying get a reddish background
      const lieSections = [];
      for (const el of document.querySelectorAll("div")) {
        const m = (getComputedStyle(el).backgroundColor.match(/[\d.]+/g) || []).map(Number);
        if (m.length < 3 || (m.length === 4 && m[3] === 0)) continue;
        if (!(m[0] > m[1] + 15 && m[0] > m[2] + 15)) continue;
        if (el.parentElement && el.parentElement.closest("div") && lieSections.some(s => s.el.contains(el))) continue;
        lieSections.push({ el, name: ((el.innerText || "").split("\n").map(s => s.trim()).filter(s => s && !/^[\d.]+ms$/.test(s))[0] || "").replace(/\s*[0-9a-f]{8}$/, "").slice(0, 40) });
      }
      const lieNames = lieSections.map(s => s.name).filter(Boolean);
      return {
        verdict: "headless " + headless + "%, like-headless " + likeHeadless + "%, stealth " + stealth + "% | red sections " + lieNames.length + (lieNames.length ? " (" + lieNames.join(", ") + ")" : ""),
        score: likeHeadless === null ? null : Number(likeHeadless),
        details: { headless, likeHeadless, stealth, lies, trash, errors, fp, crowd, lieNames, headlessBlock: block("headless"), liesBlock: block("lies") },
      };
    ''',
    ),
    SiteSpec(
        id='rebrowser',
        url='https://bot-detector.rebrowser.net/',
        settle_ms=4000,
        main_world_action=r'''typeof window.dummyFn === "function" ? (window.dummyFn(), "called") : "no dummyFn"''',
        extract=r'''
      const rows = [];
      for (const tr of document.querySelectorAll("table tr")) {
        const tds = [...tr.querySelectorAll("td")].map(td => td.innerText.trim().replace(/\s+/g, " "));
        if (tds.length >= 2) rows.push(tds.slice(0, 4));
      }
      // first cell is "<status emoji> <test name>": 🟢 pass, 🔴 detected, 🟡 warning, ⚪️ not triggered
      const st = (r) => /🔴/.test(r[0]) ? "red" : /🟡|🟠/.test(r[0]) ? "yellow" : /🟢/.test(r[0]) ? "green" : "white";
      const name = (r) => r[0].replace(/^[^A-Za-z]+/, "");
      const red = rows.filter(r => st(r) === "red").map(name);
      const yellow = rows.filter(r => st(r) === "yellow").map(name);
      const green = rows.filter(r => st(r) === "green").map(name);
      return { verdict: red.length + " red (" + red.join(", ") + ")" + (yellow.length ? ", " + yellow.length + " yellow" : "") + " / " + green.length + " green / " + rows.length, score: red.length, details: { red, yellow, green, rows } };
    ''',
    ),
    SiteSpec(
        id='browserscan',
        url='https://www.browserscan.net/bot-detection',
        settle_ms=8000,
        ready=r'''/Test Results/i.test(document.body ? document.body.innerText : "")''',
        ready_timeout_ms=30000,
        extract=r'''
      const ls = lines();
      const i = ls.findIndex(l => /^Test Results/i.test(l));
      const verdict = i >= 0 ? (ls[i].replace(/^Test Results:?\s*/i, "") || ls[i + 1] || "?") : "?";
      const href = (u) => u.getAttribute("xlink:href") || u.getAttribute("href") || "";
      // category cards: the label of a flagged card is rendered in red
      const cards = [];
      for (const u of document.querySelectorAll("li svg use")) {
        if (!/^#icon-/.test(href(u))) continue;
        const li = u.closest("li");
        const label = li ? li.innerText.trim() : "?";
        const lab = li ? [...li.querySelectorAll("div")].pop() : null;
        const c = lab ? getComputedStyle(lab).color.match(/\d+/g).map(Number) : [255, 255, 255];
        cards.push({ label, red: c[0] > 200 && c[1] < 150 });
      }
      // every detail item carries a #status_success / #status_fail icon next to its <h3> label
      const items = [];
      for (const u of document.querySelectorAll("svg use")) {
        const h = href(u);
        if (h !== "#status_fail" && h !== "#status_success") continue;
        // climb to the smallest box that holds the item label: stop before a section-sized container
        let el = u.closest("svg"), box = null;
        for (let k = 0; k < 6 && el.parentElement; k++) { const p = el.parentElement; if ((p.innerText || "").length > 200) break; el = p; box = p; }
        if (!box) continue;
        const parts = (box.innerText || "").split("\n").map(s => s.trim()).filter(Boolean);
        const label = parts[0];
        if (!label || /^Test Results/i.test(label)) continue;
        items.push({ label, fail: h === "#status_fail", value: parts.slice(1).join(" ").slice(0, 60) });
      }
      const redCards = cards.filter(c => c.red).map(c => c.label);
      const failed = items.filter(x => x.fail).map(x => x.label + "=" + x.value);
      return { verdict: verdict + " | flagged: " + (redCards.join(", ") || "none") + " | " + failed.length + " failed items" + (failed.length ? " (" + failed.join(", ") + ")" : "") + " / " + items.length, score: failed.length + redCards.length, details: { cards, failed, items } };
    ''',
    ),
    SiteSpec(
        id='pixelscan',
        url='https://pixelscan.net/fingerprint-check',
        settle_ms=10000,
        ready=r'''/Your Browser Fingerprint Is\s*(consistent|inconsistent)/i.test(document.body ? document.body.innerText : "")''',
        ready_timeout_ms=60000,
        extract=r'''
      const ls = lines();
      const head = ls.find(l => /Your Browser Fingerprint Is/i.test(l));
      const hi = ls.indexOf(head);
      const consistency = hi >= 0 ? (ls[hi].replace(/.*Fingerprint Is\s*/i, "") || ls[hi + 1] || "?") : "?";
      // result cards render "<finding>\n<category>"
      const cards = {};
      for (const cat of ["Browser", "Location", "Proxy", "Fingerprint", "Bot check"]) {
        const i = ls.indexOf(cat, Math.max(hi, 0));
        if (i > 0) cards[cat] = ls[i - 1];
      }
      const bad = Object.entries(cards).filter(([k, v]) => /spoof|mask|automat|detected|mismatch|inconsist/i.test(v) && !/^No /i.test(v)).map(([k, v]) => k + ": " + v);
      const pending = /scanning|collecting/i.test(consistency);
      return { verdict: (pending ? "scan did not finish (" + consistency + ")" : consistency.toLowerCase()) + (bad.length ? " | " + bad.join("; ") : ""), score: pending ? null : bad.length, details: { cards, bad, pending, head: ls.slice(0, 40) } };
    ''',
    ),
    SiteSpec(
        id='deviceandbrowserinfo',
        url='https://deviceandbrowserinfo.com/are_you_a_bot',
        settle_ms=8000,
        ready=r'''/you are (a bot|human)|bot detection/i.test(document.body ? document.body.innerText : "")''',
        ready_timeout_ms=30000,
        extract=r'''
      const t = T();
      const v = (t.match(/You are (?:a |an )?(bot|human)[^\n]*/i) || [null])[0];
      const flags = [];
      const ls = lines();
      for (const l of ls) {
        const m = l.match(/^"?([A-Za-z][A-Za-z0-9_ ]{2,60})"?\s*[:=]\s*(true|false)\b/);
        if (m && m[1] !== "isBot") flags.push([m[1], m[2] === "true"]);
      }
      const trueFlags = flags.filter(f => f[1]).map(f => f[0]);
      return { verdict: (v || "?").slice(0, 120) + (flags.length ? " (" + trueFlags.length + " true flags / " + flags.length + ")" : ""), score: trueFlags.length, details: { trueFlags, flags, head: ls.slice(0, 80) } };
    ''',
    ),
    SiteSpec(
        id='fingerprint-playground',
        url='https://demo.fingerprint.com/playground',
        settle_ms=10000,
        ready=r'''(/SMART SIGNALS/i.test(document.body ? document.body.innerText : "") && /\nBot\s*\n+\s*\S/.test(document.body.innerText)) || /JavaScript Agent Error/.test(document.body ? document.body.innerText : "")''',
        ready_timeout_ms=45000,
        extract=r'''
      const ls = lines();
      const start = ls.findIndex(l => /^SMART SIGNALS/i.test(l));
      const sig = {};
      for (const label of ["Incognito Mode", "Bot", "VPN", "Browser Tampering", "Developer Tools", "Virtual Machine", "Privacy Settings", "IP Blocklist", "Proxy Detection", "High-Activity Device", "Rare Device", "Suspect Score"]) {
        const i = ls.indexOf(label, Math.max(start, 0));
        if (i >= 0) sig[label] = ls[i + 1];
      }
      const ident = {};
      for (const label of ["Browser", "Operating System", "Confidence Score"]) {
        const i = ls.indexOf(label);
        if (i >= 0 && i < start) ident[label] = ls[i + 1];
      }
      const flagged = Object.entries(sig).filter(([k, v]) => k !== "Suspect Score" && !/^Not detected/i.test(v)).map(([k, v]) => k + ": " + v);
      const agentError = (T().match(/JavaScript Agent Error:[^\n]*/) || [null])[0];
      if (agentError && !sig.Bot) return { verdict: "page broken: " + agentError, score: null, details: { agentError } };
      return { verdict: ("bot: " + (sig.Bot || "?") + " | tampering: " + (sig["Browser Tampering"] || "?") + " | suspect score " + (sig["Suspect Score"] || "?")).slice(0, 200), score: sig["Suspect Score"] ? Number(sig["Suspect Score"]) : null, details: { signals: sig, flagged, identification: ident } };
    ''',
    ),
    SiteSpec(
        id='iphey',
        url='https://iphey.com/',
        settle_ms=15000,
        ready=r'''!/Temporary value/.test(document.body ? document.body.innerText : "Temporary value")''',
        ready_timeout_ms=60000,
        extract=r'''
      const ls = lines();
      const li = ls.findIndex(l => /^Your Digital Identity Looks/i.test(l));
      const verdict = li >= 0 ? (ls[li].replace(/^Your Digital Identity Looks\s*/i, "") || ls[li + 1] || "?") : "?";
      const sections = {};
      for (const name of ["BROWSER", "LOCATION", "IP ADDRESS", "HARDWARE", "SOFTWARE"]) {
        const i = ls.indexOf(name);
        if (i >= 0) sections[name] = ls[i + 1];
      }
      const mi = ls.indexOf("MX SCORE");
      const mx = mi > 0 ? ls[mi - 1] : null;
      const pending = /Temporary value/.test(T());
      return { verdict: (pending ? "scan did not finish (Temporary value)" : verdict) + " | MX score " + mx, score: mx === null ? null : Number(mx), details: { sections, pending } };
    ''',
    ),
    SiteSpec(
        id='incolumitas',
        url='https://bot.incolumitas.com/',
        settle_ms=12000,
        ready=r'''!!document.querySelector("#new-tests") && /\{/.test(document.querySelector("#new-tests").innerText || "")''',
        ready_timeout_ms=40000,
        extract=r'''
      const parse = (sel) => { const el = document.querySelector(sel); if (!el) return null; try { return JSON.parse(el.innerText); } catch (e) { return { raw: el.innerText.slice(0, 2000) }; } };
      const newTests = parse("#new-tests");
      const oldTests = parse("#detection-tests");
      const fails = [];
      const walk = (o, p) => { if (!o || typeof o !== "object") return; for (const [k, v] of Object.entries(o)) { if (v === "FAIL") fails.push(p + k); else if (typeof v === "object") walk(v, p + k + "."); } };
      walk(newTests, "new."); walk(oldTests, "old.");
      const count = (o) => { let n = 0; const w = (x) => { if (!x || typeof x !== "object") return; for (const v of Object.values(x)) { if (v === "OK" || v === "FAIL") n++; else w(v); } }; w(o); return n; };
      const behav = rx(/Your Behavioral Score:\s*([\d.]+)/i);
      return { verdict: fails.length + " FAIL / " + (count(newTests) + count(oldTests)) + " tests", score: fails.length, details: { fails, behavioralScore: behav, newTests, oldTests } };
    ''',
    ),
    SiteSpec(
        id='brotector',
        url='https://ttlns.github.io/brotector/',
        settle_ms=3000,
        click_selector='#clickHere',
        extract=r'''
      // "Average | 6'124.22 | | 1.00 |" first, then a row per detection: "runtime.enabled | 3'287.60 | webdriver | 1 | {...}"
      const rows = [...document.querySelectorAll("table tr")].map(tr => [...tr.querySelectorAll("td")].map(td => td.innerText.trim())).filter(r => r.length >= 4);
      const average = (rows.find(r => r[0] === "Average") || [])[3] || "?";
      const detections = [...new Set(rows.filter(r => r[0] !== "Average").map(r => r[0]))];
      return { verdict: detections.length + " detections (" + detections.join(", ") + "), average score " + average, score: detections.length, details: { average, detections } };
    ''',
    ),
    SiteSpec(
        id='browserleaks-webgl',
        url='https://browserleaks.com/webgl',
        settle_ms=6000,
        extract=r'''
      // table rows render as "label\tvalue"
      const map = {};
      const all = T().split("\n");
      for (let j = 0; j < all.length; j++) {
        const l = all[j]; const i = l.indexOf("\t"); if (i <= 0) continue;
        const k = l.slice(0, i).trim(); let v = l.slice(i + 1).trim();
        // "label\t" followed by an icon line (✔ ! ✖) and the value on the next line
        for (let n = 1; !v && n <= 3 && j + n < all.length; n++) { const c = all[j + n].trim(); if (c.length > 2) v = c; }
        if (!(k in map)) map[k] = v;
      }
      const d = {
        webgl: map["This browser supports WebGL"], webgl2: map["This browser supports WebGL 2"],
        reportHash: map["WebGL Report Hash"], imageHash: map["WebGL Image Hash"],
        vendor: map["Vendor"], renderer: map["Renderer"], glVersion: map["GL Version"], glsl: map["Shading Language Version"],
        unmaskedVendor: map["Unmasked Vendor"], unmaskedRenderer: map["Unmasked Renderer"],
        maxTextureSize: map["Max Texture Size"], maxViewport: map["Max Viewport Dimensions"], extensions: (map["Supported WebGL Extensions"] || "").slice(0, 200),
      };
      const ok = /^True/i.test(d.webgl || "");
      return { verdict: ok ? "WebGL ok | " + d.unmaskedRenderer + " | report hash " + d.reportHash : "WebGL " + (d.webgl || "?"), details: d };
    ''',
    ),
    SiteSpec(
        id='fingerprint-scan',
        url='https://fingerprint-scan.com/',
        settle_ms=5000,
        ready=r'''/Fingerprint collected successfully/.test(document.body ? document.body.innerText : "")''',
        ready_timeout_ms=45000,
        extract=r'''
      // "Bot score", "15", "/100", "Looks like a person", then per category "Browser", "+15", "Medium";
      // until December 2026 "Bot score 39/100", "Hardware / OS: MEDIUM", "+21"
      const ls = lines();
      const score = rx(/Bot score\s*(\d+)\s*\/\s*100/i);
      const levels = {};
      for (const label of ["Hardware / OS", "Browser", "Network / proxy"]) {
        const i = ls.findIndex(l => l === label || l.startsWith(label + ":"));
        if (i < 0) continue;
        let level = ls[i].startsWith(label + ":") ? ls[i].slice(label.length + 1).trim().toUpperCase() : "", points = "";
        for (const l of ls.slice(i + 1, i + 3)) {
          if (/^\+\d+$/.test(l)) { points = l; continue; }
          if (!level && /^(low|medium|high)$/i.test(l)) level = l.toUpperCase();
          break;
        }
        if (level) levels[label] = level + (points ? " " + points : "");
      }
      const label = (ls.find(l => /^Looks like an? (person|bot)$/i.test(l)) || "").toLowerCase();
      const done = /Fingerprint collected successfully/.test(T());
      const parts = Object.entries(levels).map(([k, v]) => k + " " + v);
      return { verdict: (done ? "bot score " + score + "/100" : "scan did not finish") + (label ? " | " + label : "") + (parts.length ? " | " + parts.join(", ") : ""), score: done && score !== null ? Number(score) : null, details: { levels, label } };
    ''',
    ),
    SiteSpec(
        id='browserscan-fingerprint',
        url='https://www.browserscan.net/',
        settle_ms=8000,
        ready=r'''/Browser fingerprint authenticity:\s*\d+%/.test(document.body ? document.body.innerText : "")''',
        ready_timeout_ms=45000,
        extract=r'''
      const authenticity = rx(/Browser fingerprint authenticity:\s*(\d+)%/i);
      const bot = (after("Bot Detection:") || [])[1] || "?";
      return { verdict: "authenticity " + (authenticity ?? "?") + "% | bot detection: " + bot, score: authenticity === null ? null : 100 - Number(authenticity), details: { authenticity, bot } };
    ''',
    ),
    SiteSpec(
        id='pixelscan-bot',
        url='https://pixelscan.net/bot-check',
        settle_ms=8000,
        ready=r'''/Navigator\s*\n\s*(Clear|Detected|Suspicious)/i.test(document.body ? document.body.innerText : "")''',
        ready_timeout_ms=45000,
        extract=r'''
      // Every state of the banner sits in the page: "Running bot detection...", "You're Definitely a Human", "Bot Behavior Detected"
      const shown = (el) => {
        for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
          const s = getComputedStyle(e);
          if (s.display === "none" || s.visibility === "hidden" || Number(s.opacity) === 0) return false;
        }
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      };
      const states = [];
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        const text = node.nodeValue.trim();
        if (/^(You.re Definitely a Human|Bot Behavior Detected|Running bot detection)/.test(text)) states.push({ text, shown: shown(node.parentElement) });
      }
      const banner = (states.find(s => s.shown) || { text: "?" }).text;
      // Then pairs of lines: "Webdriver", "Clear"
      const ls = lines();
      const begin = ls.indexOf("Navigator");
      const end = ls.indexOf("Check Out Other Tools");
      const flagged = [];
      let checked = 0;
      for (let i = begin; i >= 0 && i < (end > 0 ? end : ls.length) - 1; i++) {
        if (/^\d+ parameters$/.test(ls[i]) || /^\d+ parameters$/.test(ls[i + 1])) continue;
        if (ls[i + 1] === "Clear") { checked++; i++; continue; }
        if (/^(Detected|Suspicious|Failed|Bot)/i.test(ls[i + 1])) { flagged.push(ls[i] + ": " + ls[i + 1]); checked++; i++; }
      }
      return { verdict: banner + " | " + flagged.length + " flagged" + (flagged.length ? " (" + flagged.join(", ") + ")" : "") + " / " + checked, score: flagged.length, details: { states, flagged } };
    ''',
    ),
    SiteSpec(
        id='selenium-detector',
        url='https://hmaker.github.io/selenium-detector/',
        settle_ms=3000,
        ready=r'''!/Waiting/.test((document.querySelector("#chromedriver-test-container .test-status") || {}).textContent || "Waiting")''',
        extract=r'''
      // Only the passive tests: the interaction test wants window.token typed in by Selenium
      const status = ((document.querySelector("#chromedriver-test-container .test-status") || {}).textContent || "?").trim();
      const names = [...document.querySelectorAll("#chromedriver-test-container .modal-content .detection strong")].map(e => e.textContent.trim());
      return { verdict: status + " " + names.length + " detections" + (names.length ? " (" + names.join(", ") + ")" : ""), score: names.length, details: { status, names } };
    ''',
    ),
    SiteSpec(
        id='fv-pro',
        url='https://fv.pro/',
        settle_ms=15000,
        ready=r'''/Fraud Score/.test(document.body ? document.body.innerText : "")''',
        ready_timeout_ms=45000,
        extract=r'''
      // "Browser", "5%", "Chrome 158 is not the latest version (latest 150.0)", then "2%", "Fraud Score"
      const ls = lines();
      const bi = ls.indexOf("Browser");
      const browser = bi >= 0 ? ls[bi + 1] : null;
      const reason = bi >= 0 && !/:$/.test(ls[bi + 2] || ":") ? ls[bi + 2] : "";
      const fi = ls.indexOf("Fraud Score");
      const fraud = fi > 0 ? ls[fi - 1] : null;
      return { verdict: "browser " + browser + (reason ? " (" + reason + ")" : "") + " | fraud score " + fraud, score: browser ? Number(browser.replace("%", "")) : null, details: { browser, reason, fraud } };
    ''',
    ),
    # Commercial bot protections. Their verdict depends on the IP as well: a fresh profile through
    # the same address as Google Chrome.
    SiteSpec(
        id='cloudflare-challenge',
        url='https://www.scrapingcourse.com/cloudflare-challenge',
        settle_ms=3000,
        ready=r'''/You bypassed the Cloudflare challenge/.test(document.body ? document.body.innerText : "")''',
        ready_timeout_ms=30000,
        extract=r'''
      // A challenge keeps the title "Just a moment..." and the iframe of challenges.cloudflare.com; the text of the passed page wins over traces of the challenge
      const passed = /You bypassed the Cloudflare challenge/.test(T());
      const challenge = !passed && (document.title.startsWith("Just a moment") || !!document.querySelector('iframe[src*="challenges.cloudflare.com"], script[src*="/cdn-cgi/challenge-platform/"]'));
      return wafVerdict(challenge ? "challenge" : null, passed);
    ''',
    ),
    SiteSpec(
        id='turnstile',
        url='https://peet.ws/turnstile-test/non-interactive.html',
        settle_ms=3000,
        ready=r'''((document.querySelector('input[name="cf-turnstile-response"]') || {}).value || "").length > 0''',
        ready_timeout_ms=30000,
        extract=r'''
      // A non-interactive widget gives a token only to a browser that passes its checks
      const token = (document.querySelector('input[name="cf-turnstile-response"]') || {}).value || "";
      return { verdict: token ? "token issued" : "no token", score: token ? 0 : 1, details: { tokenLength: token.length } };
    ''',
    ),
    SiteSpec(
        id='datadome',
        url='https://datadome.co/',
        settle_ms=6000,
        ready=r'''!!document.querySelector('iframe[src*="captcha-delivery.com"]') || /DataDome/.test(document.title)''',
        ready_timeout_ms=20000,
        extract=r'''
      // The block page has the captcha iframe and the host name "datadome.co" as its title; the title of the site names DataDome
      const captcha = !!document.querySelector('iframe[src*="captcha-delivery.com"]');
      return wafVerdict(captcha ? "captcha" : httpStatus() === 403 ? "403" : null, /DataDome/.test(document.title), { cookie: hasCookie("datadome") });
    ''',
    ),
    SiteSpec(
        id='akamai',
        url='https://www.fedex.com/en-us/home.html',
        settle_ms=6000,
        extract=r'''
      const denied = /Access Denied/i.test(document.title + " " + T()) || /Reference #\d+\./.test(T()) || !!document.querySelector('a[href*="errors.edgesuite.net"]');
      return wafVerdict(denied ? "access denied" : httpStatus() === 403 ? "403" : null, /FedEx/i.test(document.title), { abck: hasCookie("_abck"), bmsz: hasCookie("bm_sz") });
    ''',
    ),
    SiteSpec(
        id='human',
        url='https://www.zillow.com/',
        settle_ms=8000,
        extract=r'''
      const captcha = !!document.querySelector('#px-captcha, iframe[src*="captcha.px-cdn.net"]') || /Press & Hold/i.test(T());
      return wafVerdict(captcha ? "press and hold" : httpStatus() === 403 ? "403" : null, hasCookie("_px3") || /Zillow/i.test(document.title), { px3: hasCookie("_px3") });
    ''',
    ),
    SiteSpec(
        id='aws-waf',
        url='https://www.imdb.com/',
        settle_ms=5000,
        ready=r'''!document.querySelector("#challenge-container") && /IMDb/.test(document.title)''',
        ready_timeout_ms=20000,
        extract=r'''
      // The challenge answers 202 and reloads the page with the aws-waf-token cookie once solved
      const challenge = !!document.querySelector("#challenge-container");
      return wafVerdict(challenge ? "challenge" : [202, 403, 405].includes(httpStatus()) ? String(httpStatus()) : null, /IMDb/.test(document.title), { token: hasCookie("aws-waf-token") });
    ''',
    ),
]
