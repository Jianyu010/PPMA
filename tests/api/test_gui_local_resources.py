"""The bottom-right dock polls resources independently and never displays stale gauges (#773)."""

from __future__ import annotations

import json
import shutil

import pytest

from tests.api.test_gui_preference import ASSET, STUB, _run_node


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_resources_refresh_even_without_tokens_and_cleanup_aborts_inflight_reads() -> None:
    script = f"""
      {STUB}
      const timers = new Map(), listeners = new Map(); let nextTimer = 0;
      Object.assign(window, {{
        location: {{search: ""}},
        setTimeout: (fn, ms) => {{timers.set(++nextTimer, {{fn, ms}}); return nextTimer;}},
        clearTimeout: id => timers.delete(id),
        addEventListener: (name, fn) => listeners.set(name, fn),
        removeEventListener: name => listeners.delete(name),
      }});
      const requests = []; let fail = false, hold = false, heldSignal;
      let metrics = {{model: "qwen3:8b", status: "ok", cpu_percent: 12.5,
                      memory_bytes: 1.5 * 1024 ** 3, tokens_per_second: 35.4,
                      speed_source: "ollama_eval"}};
      globalThis.fetch = async (path, options) => {{
        requests.push(path);
        if (options.method !== "GET" || options.headers["X-PPMA-Setup-Token"] !== "owner")
          throw new Error("invalid resource request");
        if (path === "/_local/status?space=me")
          return new Response(JSON.stringify({{inference: null}}), {{status: 200}});
        if (path !== "/_local/metrics/local-runtime") throw new Error("unexpected " + path);
        if (fail) throw new TypeError("offline");
        if (hold) {{ heldSignal = options.signal; return new Promise(() => {{}}); }}
        return new Response(JSON.stringify({{local_runtime: metrics}}), {{status: 200}});
      }};
      const {{setSetupToken}} = await import({json.dumps((ASSET / "client.js").as_uri())});
      setSetupToken("owner");
      const {{renderUsage}} = await import({json.dumps((ASSET / "usage.js").as_uri())});
      const display = new StubNode("div");
      const stop = renderUsage({{display}});
      const settle = () => new Promise(resolve => setImmediate(resolve));
      const row = () => walk(display).find(n => "data-local-resources" in n.attrs);
      const seen = () => row() ? text(row()) : null;
      const speed = () => text(walk(display).find(n => "data-local-speed" in n.attrs));
      const poll = async () => {{
        const entry = [...timers].find(([, timer]) => timer.ms === 2000);
        if (!entry) throw new Error("resource poll missing");
        timers.delete(entry[0]); await entry[1].fn(); await settle();
      }};
      await settle(); const first = seen(), firstSpeed = speed();
      metrics = {{...metrics, cpu_percent: 250, memory_bytes: 800 * 1024 ** 2}};
      await poll(); const updated = seen();
      fail = true; await poll(); const stale = seen(), staleSpeed = speed();
      fail = false; metrics = {{...metrics, status: "sampling", cpu_percent: 9}};
      await poll(); const sampling = seen();
      metrics = {{...metrics, status: "ok", cpu_percent: null, memory_bytes: null}};
      await poll(); const unknown = seen();
      metrics = null; await poll(); const detached = seen();
      metrics = {{model: "llama3.2:3b", status: "ok", cpu_percent: 0, memory_bytes: 0}};
      listeners.get("ppma:engines-changed")(); await settle();
      const switched = seen(), switchedSpeed = speed();
      hold = true; const pending = poll(); await settle();
      const resourceReads = requests.filter(p => p === "/_local/metrics/local-runtime").length;
      stop();
      console.log(JSON.stringify({{first, firstSpeed, updated, stale, staleSpeed,
        sampling, unknown, detached, switched, switchedSpeed,
        resourceReads, tokenReads: requests.filter(p => p.includes("status?")).length,
        aborted: heldSignal.aborted, timers: [...timers.values()].map(v => v.ms),
        listeners: [...listeners.keys()]}}));
    """
    seen = _run_node(script)
    assert "CPU 12.5%" in seen["first"]
    assert "RAM 1.5 GB" in seen["first"]
    assert "35.4 tokens/s" in seen["firstSpeed"]
    assert "— tokens/s" in seen["staleSpeed"]
    assert "— tokens/s" in seen["switchedSpeed"]
    assert "CPU 250%" in seen["updated"]
    assert "800 MB" in seen["updated"]
    for state in ("stale", "sampling", "unknown"):
        assert "CPU —" in seen[state]
        assert "RAM —" in seen[state]
    assert seen["detached"] is None
    assert "CPU 0%" in seen["switched"]
    assert "RAM 0 MB" in seen["switched"]
    assert seen["tokenReads"] == 1
    assert seen["resourceReads"] == 8
    assert seen["aborted"]
    assert seen["listeners"] == []
    assert 2000 not in seen["timers"]
    assert 30000 not in seen["timers"]
    assert seen["timers"] == []
