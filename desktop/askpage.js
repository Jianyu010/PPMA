// The window a connector's question opens in the PPMA app (#621, ADR-0038).
//
// The title bar says only what kind of thing it is ("PPMA needs your decision"), so it is never
// cropped; the body holds the whole matter, the details (scrolling when long), a *Why?* that
// shows PPMA's explanation of the decision behind it, and one button per choice. Hovering or
// focusing a button says what it does. *Ask me later* is always there. A close mark (×, top
// right; the Escape key does the same) dismisses the question immediately: PPMA will not ask
// it again (#1043). A click shows at once: the
// button spins "Sending…" and the others lock until PPMA has the answer, then the window says
// "Received" and closes; if PPMA did not take it, it says why and the buttons work again (#739). Plain node, no Electron:
// askPage(q) returns the HTML, which main.js loads with askpreload.js; tested by
// tests/api/test_desktop_notices.py. The page's own words are in the shell's language (#1042);
// the question, its choices and their effects are as PPMA or the app wrote them.

"use strict";

const { htmlLang, t } = require("./i18n");

const escapeHtml = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const APP_NAMES = { eventkit: "Calendar and Reminders", code: "Code" };

// A string in the page's script: JSON, with "<" escaped so no text can close the <script>.
const scriptString = (text) => JSON.stringify(text).replace(/</g, "\\u003c");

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
  return lines.length ? lines.join("\n") : t("PPMA has no explanation for this one.");
}

/** The page for question ``q`` (as parsed by notices.parseAsk). */
function askPage(q) {
  const from = q.app ? `<p class="from">${escapeHtml(t("From {app}", { app: APP_NAMES[q.app] ? t(APP_NAMES[q.app]) : q.app }))}</p>` : "";
  const prompt = q.prompt ? `<div class="details">${escapeHtml(q.prompt)}</div>` : "";
  const why = q.why
    ? `<details id="why"><summary>${escapeHtml(t("Why is PPMA asking?"))}</summary><div id="why-text" class="why">${escapeHtml(q.why.rationale ?? t("Loading…"))}</div></details>`
    : "";
  const buttons = q.choices
    .map(
      (c, i) =>
        `<button type="button" class="btn${i === 0 ? " primary" : ""}" data-choice="${i}" data-effect="${escapeHtml(c.effect)}" title="${escapeHtml(c.effect)}">${escapeHtml(c.label)}</button>`,
    )
    .join("");
  const field = q.freeText
    ? `<form id="free"><textarea id="answer" rows="3" placeholder="${escapeHtml(t("Your answer"))}" aria-label="${escapeHtml(t("Your answer"))}"></textarea><button type="submit" class="btn primary" data-effect="${escapeHtml(t("Sends your answer to PPMA."))}">${escapeHtml(t("Send"))}</button></form>`
    : "";
  const later = q.later === null ? "" : `<button type="button" class="btn quiet" data-later="1" data-effect="${escapeHtml(q.later.effect)}" title="${escapeHtml(q.later.effect)}">${escapeHtml(q.later.label)}</button>`;
  const dismissEffect = t("Dismiss this question. PPMA will not ask it again.");
  const dismiss = `<button type="button" id="dismiss" aria-label="${escapeHtml(t("Dismiss this question"))}" data-effect="${escapeHtml(dismissEffect)}" title="${escapeHtml(dismissEffect)}">&times;</button>`;
  return `<!doctype html><html lang="${htmlLang()}"><meta charset="utf-8"><title>${escapeHtml(q.title)}</title>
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
.btn:disabled{opacity:.55;cursor:default}.btn[aria-busy=true]{opacity:.9;cursor:progress}
.spinner{display:inline-block;width:12px;height:12px;margin-right:6px;border-radius:50%;border:2px solid currentColor;border-right-color:transparent;vertical-align:-1px;animation:spin .7s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
#effect.ok{color:var(--accent)}#effect.error{color:#b5432f}
#dismiss{position:fixed;top:14px;right:16px;width:26px;height:26px;padding:0;border-radius:8px;border:1px solid transparent;background:transparent;color:var(--muted);font:16px/1 -apple-system,system-ui,sans-serif;cursor:pointer}
#dismiss:hover{color:var(--ink);border-color:var(--line);background:var(--card)}
#dismiss:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
#dismiss:disabled{opacity:.55;cursor:default}
form{display:flex;flex-direction:column;gap:8px;margin:0 0 4px}
textarea{font:inherit;padding:8px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink);resize:vertical}
form .btn{align-self:flex-end}
</style>
<body>${dismiss}<main>
<p class="kind">${escapeHtml(q.title)}</p>
<h1>${escapeHtml(q.heading)}</h1>${from}${prompt}${why}${field}
</main><footer><p id="effect" aria-live="polite"></p><div class="row">${later}${buttons}</div></footer>
<script>
const TEXT = {
  closing: ${scriptString(t("Closing…"))},
  sending: ${scriptString(t("Sending…"))},
  sendingAnswer: ${scriptString(t("Sending your answer to PPMA…"))},
  received: ${scriptString(t("Received. PPMA acts on your answer; it shows in PPMA's feed."))},
  notTaken: ${scriptString(t("PPMA did not take your answer. Try again, or answer in PPMA."))},
};
const effect = document.getElementById("effect");
let sending = false;
const say = (el) => { if (!sending) { effect.className = ""; effect.textContent = el.dataset.effect || ""; } };
for (const el of document.querySelectorAll("[data-effect]")) {
  el.addEventListener("mouseenter", () => say(el));
  el.addEventListener("focus", () => say(el));
  el.addEventListener("mouseleave", () => { if (!sending) effect.textContent = ""; });
}
const controls = () => document.querySelectorAll("button, textarea");
const send = async (el, deliver, later) => {
  if (sending) return;
  sending = true;
  const label = el.innerHTML;
  for (const c of controls()) c.disabled = true;
  el.setAttribute("aria-busy", "true");
  el.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + (later ? TEXT.closing : TEXT.sending);
  effect.className = "";
  effect.textContent = later ? "" : TEXT.sendingAnswer;
  let result;
  try {
    result = await deliver();
  } catch (error) {
    result = { ok: false, error: String(error && error.message || error) };
  }
  if (result && result.ok) {
    el.innerHTML = label;
    effect.className = "ok";
    effect.textContent = later ? "" : TEXT.received;
    return; // the window closes in a moment
  }
  sending = false;
  for (const c of controls()) c.disabled = false;
  el.removeAttribute("aria-busy");
  el.innerHTML = label;
  effect.className = "error";
  effect.textContent = (result && result.error) || TEXT.notTaken;
};
for (const el of document.querySelectorAll("[data-choice]")) {
  el.addEventListener("click", () => send(el, () => window.ppmaAsk.choose(Number(el.dataset.choice))));
}
const laterButton = document.querySelector("[data-later]");
laterButton?.addEventListener("click", () => send(laterButton, () => window.ppmaAsk.later(), true));
const dismissButton = document.getElementById("dismiss");
const dismiss = () => {
  // #1043: the × and the Escape key dismiss the question at once; PPMA will not ask it again.
  if (dismissButton) send(dismissButton, () => window.ppmaAsk.dismiss(), true);
};
dismissButton?.addEventListener("click", dismiss);
document.addEventListener?.("keydown", (event) => {
  // an input method's Escape cancels its composition, not the question (#1077 review F2)
  if (event.key === "Escape" && !event.isComposing && event.keyCode !== 229) dismiss();
});
const free = document.getElementById("free");
if (free) free.addEventListener("submit", (event) => {
  event.preventDefault();
  const value = document.getElementById("answer").value.trim();
  if (value) send(free.querySelector("button"), () => window.ppmaAsk.text(value));
});
const draft = document.getElementById("answer");
if (draft) draft.addEventListener("input", () => {
  // Typing restarts the unattended timeout and unsent text holds it (#1043); clearing the
  // text lets it run again (#1077 review F1).
  window.ppmaAsk.activity(Boolean(draft.value.trim()));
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
