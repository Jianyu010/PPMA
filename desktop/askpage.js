// The window a connector's question opens in the PPMA app (#621, ADR-0038).
//
// The title bar says only what kind of thing it is ("PPMA needs your decision"), so it is never
// cropped; the body holds the whole matter, the details (scrolling when long), a *Why?* that
// shows PPMA's explanation of the decision behind it, and one button per choice. Hovering or
// focusing a button says what it does. *Ask me later* is always there. Plain node, no Electron:
// askPage(q) returns the HTML, which main.js loads with askpreload.js; tested by
// tests/api/test_desktop_notices.py.

"use strict";

const escapeHtml = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const APP_NAMES = { eventkit: "Calendar and Reminders", code: "Code", notify: "Notifications" };

/** One readable block from an ``Explanation`` (summary, then its steps), or the rationale. */
function explainText(explanation, rationale) {
  const lines = [];
  if (explanation && typeof explanation === "object") {
    if (explanation.summary) lines.push(String(explanation.summary));
    else if (explanation.rationale) lines.push(String(explanation.rationale));
    for (const step of Array.isArray(explanation.steps) ? explanation.steps : []) {
      if (step && step.summary) lines.push(`• ${step.summary}`);
    }
  }
  if (lines.length === 0 && rationale) lines.push(String(rationale));
  return lines.length ? lines.join("\n") : "PPMA has no explanation for this one.";
}

/** The page for question ``q`` (as parsed by notices.parseAsk). */
function askPage(q) {
  const from = q.app ? `<p class="from">From ${escapeHtml(APP_NAMES[q.app] ?? q.app)}</p>` : "";
  const prompt = q.prompt ? `<div class="details">${escapeHtml(q.prompt)}</div>` : "";
  const why = q.why
    ? `<details id="why"><summary>Why is PPMA asking?</summary><div id="why-text" class="why">${escapeHtml(q.why.rationale ?? "Loading…")}</div></details>`
    : "";
  const buttons = q.choices
    .map(
      (c, i) =>
        `<button type="button" class="btn${i === 0 ? " primary" : ""}" data-choice="${i}" data-effect="${escapeHtml(c.effect)}" title="${escapeHtml(c.effect)}">${escapeHtml(c.label)}</button>`,
    )
    .join("");
  const field = q.freeText
    ? `<form id="free"><textarea id="answer" rows="3" placeholder="Your answer" aria-label="Your answer"></textarea><button type="submit" class="btn primary" data-effect="Sends your answer to PPMA.">Send</button></form>`
    : "";
  const later = q.later === null ? "" : `<button type="button" class="btn quiet" data-later="1" data-effect="${escapeHtml(q.later.effect)}" title="${escapeHtml(q.later.effect)}">${escapeHtml(q.later.label)}</button>`;
  return `<!doctype html><html lang="en"><meta charset="utf-8"><title>${escapeHtml(q.title)}</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<style>
:root{--bg:#f6f3ec;--card:#fffdf8;--ink:#1f1d19;--muted:#6f6a60;--line:#e2ddd1;--accent:#2f4a3a;--accent-ink:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#141512;--card:#1d1f1a;--ink:#ece8de;--muted:#a19c90;--line:#34362f;--accent:#9cc3a8;--accent-ink:#10140f}}
*{box-sizing:border-box}html,body{height:100%}
body{margin:0;font:14px/1.5 -apple-system,system-ui,sans-serif;color:var(--ink);background:var(--bg);display:flex;flex-direction:column}
main{flex:1;overflow:auto;padding:22px 24px 8px}
.kind{font-size:12px;letter-spacing:.04em;text-transform:uppercase;color:var(--muted);margin:0 0 6px}
h1{font:500 19px/1.35 ui-serif,Georgia,serif;margin:0 0 6px;overflow-wrap:anywhere}
.from{color:var(--muted);margin:0 0 12px;font-size:13px}
.details{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin:0 0 12px;font-size:13px}
details{margin:0 0 12px}summary{cursor:pointer;color:var(--accent)}
.why{white-space:pre-wrap;color:var(--muted);margin-top:6px;font-size:13px}
footer{border-top:1px solid var(--line);padding:12px 24px 16px;background:var(--bg)}
#effect{min-height:20px;color:var(--muted);font-size:13px;margin:0 0 10px}
.row{display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end}
.btn{font:inherit;padding:7px 14px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
.btn.primary{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
.btn.quiet{margin-right:auto;background:transparent}
.btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
form{display:flex;flex-direction:column;gap:8px;margin:0 0 4px}
textarea{font:inherit;padding:8px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink);resize:vertical}
form .btn{align-self:flex-end}
</style>
<body><main>
<p class="kind">${escapeHtml(q.title)}</p>
<h1>${escapeHtml(q.heading)}</h1>${from}${prompt}${why}${field}
</main><footer><p id="effect" aria-live="polite"></p><div class="row">${later}${buttons}</div></footer>
<script>
const effect = document.getElementById("effect");
const say = (el) => { effect.textContent = el.dataset.effect || ""; };
for (const el of document.querySelectorAll("[data-effect]")) {
  el.addEventListener("mouseenter", () => say(el));
  el.addEventListener("focus", () => say(el));
  el.addEventListener("mouseleave", () => { effect.textContent = ""; });
}
for (const el of document.querySelectorAll("[data-choice]")) {
  el.addEventListener("click", () => window.ppmaAsk.choose(Number(el.dataset.choice)));
}
document.querySelector("[data-later]")?.addEventListener("click", () => window.ppmaAsk.later());
const free = document.getElementById("free");
if (free) free.addEventListener("submit", (event) => {
  event.preventDefault();
  const value = document.getElementById("answer").value.trim();
  if (value) window.ppmaAsk.text(value);
});
const why = document.getElementById("why");
if (why) why.addEventListener("toggle", async () => {
  if (!why.open || why.dataset.loaded) return;
  why.dataset.loaded = "1";
  document.getElementById("why-text").textContent = await window.ppmaAsk.why();
}, { once: false });
</script></body></html>`;
}

module.exports = { askPage, explainText, escapeHtml };
