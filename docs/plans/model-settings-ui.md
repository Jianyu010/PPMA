# PPMA 模型设置页：实施说明与边界

## 架构定位

当前 Jianyu010/PPMA 仓库只有 FastAPI 核心，没有 React/Vue 设置页面；
现有演示用 Stage UI 属于独立的 ppma-health-suite 仓库。
本分支新增独立的 PPMA 本地模型设置页面，不改动其它仓库、不扩展
已发布的 north v0 Contract，也不向 APP 暴露管理接口。

独立管理入口：
- 命令：uv run --locked ppma settings
- 地址：http://127.0.0.1:8766
- 认证：服务在启动时打印一次随机口令；浏览器仅在页面内存中持有
- 存储：~/.config/ppma/model-settings.json（默认、0600、原子覆盖）

## 能力状态

| 设置项 | 页面能力 | 运行时能力 |
| --- | --- | --- |
| URL + API Key + 模型名 | 表单、保存、已配置状态、不回显密钥 | 复用已有 OpenAI-compatible LLMClient；下次启动生效 |
| 已登录 CLI (Claude / Codex / Gemini) | 选择工具、检测本机可执行文件 | 登录态未验证，CLI 推理 bridge 尚未实现 |
| 本地模型 | 预留路径/名称字段 | 仍未实现加载或调用 |
| System 1 继承 | 保存首选项 | 保持当前单模型路径 |
| System 1 JEV / 独立 API / local | 保存模型名、URL、Key | 尚未实现独立 System-1 adapter / pool |

当前 PPMA ADR-0022 明确 Route A 使用单一 LLM，因此暂不伪装 JEV 独立路由已经可用。
未来需要在 HyperAgent 的 Decider port 后增加 JEV-class adapter 和独立的
运行时池，并保证未校准的分数不能直接作为外部命令的置信度。

## 实际操作

1. 终端运行：uv run --locked ppma settings
2. 浏览器打开 http://127.0.0.1:8766，粘贴终端给出的口令
3. 选择 URL + API Key，填写 base URL 和模型名；API Key 可以留空，
   例如由外部反向代理注入认证信息
4. 点击保存；重启 PPMA：uv run --locked ppma serve --profile demo --inference llm
5. 如果部署已有 PPMA_LLM_BASE_URL、PPMA_LLM_MODEL、PPMA_LLM_API_KEY 环境变量，
   相应字段优先从环境变量读取；页面不会偷偷覆盖部署时指定的值

## 安全与测试

- 只绑定 127.0.0.1，不挂载到普通 PPMA API；禁止部署到公网上
- 访问需要独立临时 Bearer Token；限制 Host、Origin 并设置 CSP 和 no-store
- API Key 永不通过 GET 返回、不落浏览器 localStorage/cookie
- 存储文件创建权限 0600，已有权限过宽的文件拒绝加载
- API URL 要求 HTTPS，只有 loopback 可使用 HTTP，拒绝把密钥写进 URL
- 配置不热切换正在运行的模型；密钥删除必须显式勾选
- 验证命令：uv run --locked pytest -q tests/bootstrap/test_model_settings.py
  tests/bootstrap/test_model_settings_ui.py
- PR CI 禁止真实模型调用；测试只检查文件、假客户端和 ASGI 请求

局限：0600 文件适用于可信单用户开发机，生产环境应使用受控 Secret Manager。
CLI 状态探测只查询 PATH，不读取用户账号、不执行未知 CLI、不代表可调用性。
