"""The home token dock shows qualified local savings, including unknown and stale reads (#773)."""

from __future__ import annotations

import json
import shutil

import pytest

from tests.api.test_gui_preference import ASSET, STUB, _run_node


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_the_token_dock_shows_estimates_without_changing_actual_usage() -> None:
    """Polling changes the estimate; a failed read marks it stale and a restart resets it."""
    script = f"""
      {STUB}
      const timers = new Map(); let nextTimer = 0;
      Object.assign(window, {{
        location: {{search: ""}},
        setTimeout: (fn, ms) => {{timers.set(++nextTimer, {{fn, ms}}); return nextTimer;}},
        clearTimeout: id => timers.delete(id),
        addEventListener: () => {{}}, removeEventListener: () => {{}},
      }});
      let fail = false;
      let savings = {{estimated_api_tokens_saved: 1200,
                      local_only_answers: 2, unestimated_answers: 0}};
      globalThis.fetch = async (path, options) => {{
        if (path !== "/_local/status?space=me" || options.method !== "GET")
          throw new Error("unexpected request " + path);
        if (fail) throw new TypeError("offline");
        return new Response(JSON.stringify({{inference: {{
          live: {{calls: 4, input_tokens: 5000, output_tokens: 500}}, local_savings: savings,
        }}}}), {{status: 200}});
      }};
      const {{setSetupToken}} = await import({json.dumps((ASSET / "client.js").as_uri())});
      setSetupToken("owner");
      const {{renderUsage}} = await import({json.dumps((ASSET / "usage.js").as_uri())});
      const display = new StubNode("div");
      const stop = renderUsage({{display}});
      await new Promise(resolve => setImmediate(resolve));
      const row = () => walk(display).find(node => "data-local-savings" in node.attrs);
      const seen = () => ({{text: text(display), saved: row() ? text(row()) : null,
                           rows: walk(display).filter(node =>
                             String(node.className).includes("usage-display-row")).length,
                           stale: display.attrs["data-stale"]}});
      const first = seen();
      const poll = async () => {{
        const entry = [...timers].find(([, timer]) => timer.ms === 30000);
        if (!entry) throw new Error("usage poll missing");
        timers.delete(entry[0]); await entry[1].fn();
      }};
      savings = {{estimated_api_tokens_saved: 1200, local_only_answers: 3, unestimated_answers: 1}};
      await poll(); const unknown = seen();
      fail = true; await poll(); const stale = seen();
      fail = false;
      savings = {{estimated_api_tokens_saved: 0, local_only_answers: 0, unestimated_answers: 0}};
      await poll(); const restarted = seen();
      savings = null; await poll(); const older = seen();
      stop();
      console.log(JSON.stringify({{first, unknown, stale, restarted, older}}));
    """
    seen = _run_node(script)
    assert "Local saved" in seen["first"]["saved"]
    assert seen["first"]["rows"] == 3
    assert "≈1.2k" in seen["first"]["saved"]
    assert "estimate" not in seen["first"]["text"]
    assert "（估算）" not in seen["first"]["text"]  # noqa: RUF001
    assert "5,500 tokens" in seen["first"]["text"], "actual usage is not reduced by an estimate"
    assert "1 unknown" in seen["unknown"]["saved"]
    assert "direct local replies" not in seen["first"]["text"]
    assert "Cached input is read" not in seen["first"]["text"]
    assert seen["stale"]["stale"] == "true"
    assert seen["stale"]["saved"] == seen["unknown"]["saved"]
    assert "0 API tokens" in seen["restarted"]["saved"]
    assert seen["restarted"]["stale"] == "false"
    assert seen["older"]["saved"] is None
