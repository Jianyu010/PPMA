# WSL 启动 PPMA 模型设置 UI：URL + API Key 演示

> 此指南用于 Windows 11 + Ubuntu WSL2。所有命令在 **Ubuntu/WSL 终端**运行，
> 网页在 Windows Chrome/Edge 浏览器打开。不要将真实 API Key 贴到 Issue、PR、
> 命令历史或聊天记录。

## 1. 拉取个人分支

如果 `~/PPMA` 尚未存在（私有仓库要求 GitHub 登录授权）：

```bash
cd ~
git clone https://github.com/Jianyu010/PPMA.git
cd PPMA
git fetch origin lh913137941/model-settings-ui-20261016
git switch --track origin/lh913137941/model-settings-ui-20261016
```

如果已经有 `~/PPMA` 工作区：

```bash
cd ~/PPMA
git status --short
git fetch origin lh913137941/model-settings-ui-20261016
git switch --track origin/lh913137941/model-settings-ui-20261016
```

若提示本地分支已存在，改用 `git switch lh913137941/model-settings-ui-20261016`。
如果 `git status --short` 不是空的，请先提交或暂存自己的修改，不要用 `-f` 强制覆盖。

WSL 中需要 Python 3.12+ 和 `uv`。如果已安装可以跳过：

```bash
command -v uv || echo '请安装 uv：https://docs.astral.sh/uv/getting-started/installation/'
uv python install 3.12
uv sync --locked --python 3.12
```

先做无真实模型调用的测试：

```bash
uv run --locked pytest -q \
  tests/bootstrap/test_model_settings.py \
  tests/bootstrap/test_model_settings_ui.py
```

## 2. WSL 终端 A：启动设置页面

```bash
cd ~/PPMA
uv run --locked ppma settings
```

终端预期显示：

```text
PPMA model settings: http://127.0.0.1:8766
Temporary access token (paste into the page): <每次不同的随机口令>
```

在 Windows 浏览器打开 **http://localhost:8766**，将该随机口令粘贴到
「访问验证 → 本地访问口令」，点击「连接设置」。

注意：这不是 PPMA 现有 Stage 的「设置」侧边栏；它是 PPMA 仓库新增的
独立模型配置控制台。浏览器到 WSL2 的 localhost 转发取决于 Windows/WSL 网络设置，
大多数默认 WSL2 配置都可直接访问。如果打开失败，先在 WSL 中运行：

```bash
curl -I http://127.0.0.1:8766/
```

不要把设置服务绑定到 `0.0.0.0` 或通过公网隧道暴露出去。

## 3. 网页演示：选择 URL + API Key

1. 点击「通用推理模型 → URL + API Key」。
2. 在 **API Base URL** 填服务商给出的 OpenAI-compatible **base URL**，
   例如 `https://api.example.com/v1`（此域名只作格式示例，并非真实服务）。
   如果你有可用的本机 OpenAI-compatible 服务，也可以填
   `http://127.0.0.1:8000/v1`。
3. 在 **模型标识** 填服务商提供的实际 model ID，例如 `your-model-id`。
4. 在 **API Key** 输入自己的 Key，或对不需要认证的本地服务留空。
   不要在此文件、终端命令或聊天中明文记录真实 Key。
5. 点击页面底部「保存设置」。看到「设置已保存」以及
   「API Key 已安全保存」说明配置写入成功。
6. 刷新页面后重新输入本次进程口令解锁。「API Key」输入框仍应为空，
   但旁边标记为「已安全保存」，这是为了避免密钥回显。

保存文件默认位于 `~/.config/ppma/model-settings.json`。可以检查权限而不看密钥：

```bash
stat -c '%a %n' ~/.config/ppma/model-settings.json
# 预期：600 /home/.../.config/ppma/model-settings.json
```

## 4. WSL 终端 B：确认 PPMA 已读取 URL、模型和 Key 状态

新开一个 Ubuntu/WSL 终端，执行以下**不会调用外网模型**的检查：

```bash
cd ~/PPMA
uv run --locked python - <<'PY'
from ppma.bootstrap import build_llm_client
client = build_llm_client()
print("Base URL:", client._base_url)
print("Model:", client._model)
print("API Key configured:", bool(client._api_key))
PY
```

若 UI 填写了有效的 base URL 和模型 ID，输出应展示对应的 URL 与名称。
`API Key configured` 只显示 `True`/`False`，不会打印 Key。

注意：`PPMA_LLM_BASE_URL`、`PPMA_LLM_MODEL`、`PPMA_LLM_API_KEY`
环境变量优先于 UI 保存的相应字段。若观察到与表单不同的结果，
检查这些环境变量是否被部署脚本设置，而不是直接输出它们的值。

## 5. WSL 终端 B：启动使用该模型配置的 PPMA

```bash
cd ~/PPMA
uv run --locked ppma serve --profile demo --inference llm
```

预期服务监听 `http://127.0.0.1:8765`。这一步会实例化使用已保存 URL、
model 和 API Key 的 `LLMClient`，但**只启动服务不等于实际请求大模型成功**。

若要验证真实模型是否能响应，需要在受控测试数据下发起合法业务请求，
并确认提供商、模型名称、额度、网络和服务商 API 协议都兼容。
PR 的单测不会发真实模型请求。

## 6. 安全与其它选项说明

- 「已登录 CLI」可选择 Claude、Codex、Gemini 并检测本机 PATH 中是否存在程序，
  **尚未实现**通过 CLI 已登录会话调用推理。
- 「本地模型」只保存预留路径；不会下载/运行本地模型。
- 「System 1 → JEV / 独立 API / 本地」只保存偏好，**尚未实现**
  单独的 JEV/Decider 适配器。当前单 LLM 路径不会被该选项切换。
- Token 只在终端打印，每次启动变化；网页不使用 localStorage 存储 Token/Key。
- 可用 `Ctrl+C` 分别停止设置服务和 PPMA 服务。
- 如果 `curl -I` 返回 405，说明服务可达但此路由没有实现 HEAD；
  也可以用 `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8766/`，
  预期得到 200。
