"use strict";
let token = "";
const $ = (id) => document.getElementById(id);
const fields = [
  "primary_base_url", "primary_model", "primary_api_key", "cli_tool",
  "local_model_path", "system1_mode", "system1_base_url", "system1_model",
  "system1_api_key"
];
function showStatus(message, ok) {
  const el = $("save-message");
  el.textContent = message;
  el.className = ok ? "success" : "error";
}
async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Authorization": "Bearer " + token, ...(options.headers || {}) },
    cache: "no-store"
  });
  const body = await response.json();
  if (!response.ok) {
    throw new Error(response.status === 401 ? "访问口令无效" : (body.detail || "请求失败"));
  }
  return body;
}
function setPanels() {
  const mode = document.querySelector('input[name="primary_mode"]:checked').value;
  document.querySelectorAll("[data-primary]").forEach((node) => {
    node.hidden = node.dataset.primary !== mode;
  });
  const system1 = $("system1_mode").value;
  $("system1-hint").textContent = system1 === "inherit"
    ? "当前沿用已有的模型决策路径，独立 System 1 调度尚未实现。"
    : "此选项目前仅保存偏好：JEV / 独立兼容接口 / 本地 System 1 适配器尚未接入，运行时不会调用它。";
}
function fill(data) {
  const chosen = document.querySelector('input[name="primary_mode"][value="' + data.primary_mode + '"]');
  if (chosen) chosen.checked = true;
  for (const field of fields) {
    $(field).value = field.endsWith("_api_key") ? "" : (data[field] || "");
  }
  $("primary-key-state").textContent = data.has_primary_api_key ? "已安全保存" : "未配置";
  $("system1-key-state").textContent = data.has_system1_api_key ? "已安全保存" : "未配置";
  $("clear_keys").checked = false;
  setPanels();
  showStatus("已读取当前本地配置。修改后点击保存。", true);
}
async function load() {
  try {
    const data = await api("/api/settings");
    fill(data);
    $("model-form").hidden = false;
    $("connection-status").textContent = "已连接：仅当前浏览器页面内保持口令";
    $("connection-status").className = "status success";
  } catch (err) {
    $("model-form").hidden = true;
    $("connection-status").textContent = err.message;
    $("connection-status").className = "status error";
  }
}
$("unlock").addEventListener("click", async () => {
  token = $("access-token").value.trim();
  $("access-token").value = "";
  await load();
});
$("access-token").addEventListener("keydown", (event) => {
  if (event.key === "Enter") $("unlock").click();
});
document.querySelectorAll('input[name="primary_mode"]').forEach((radio) => {
  radio.addEventListener("change", setPanels);
});
$("system1_mode").addEventListener("change", setPanels);
$("reset").addEventListener("click", load);
$("check-cli").addEventListener("click", async () => {
  try {
    const data = await api("/api/cli");
    const tool = $("cli_tool").value;
    const available = data[tool].installed;
    $("cli-result").textContent = available
      ? "已检测到 " + tool + " CLI，但无法安全确认登录状态，且 PPMA 尚无 CLI 推理桥接。"
      : "未找到 " + tool + " CLI。即使安装并登录，仍需要 PPMA CLI 适配器才能使用。";
  } catch (err) {
    $("cli-result").textContent = err.message;
  }
});
$("model-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const selected = document.querySelector('input[name="primary_mode"]:checked');
  const settings = { primary_mode: selected.value };
  for (const field of fields) settings[field] = $(field).value;
  const button = $("save");
  button.disabled = true;
  try {
    const saved = await api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings, clear_keys: $("clear_keys").checked })
    });
    fill(saved);
    showStatus("设置已保存。主模型 API 配置将在下次以 LLM 模式启动后生效。", true);
  } catch (err) {
    showStatus("保存失败：" + err.message, false);
  } finally {
    button.disabled = false;
  }
});
