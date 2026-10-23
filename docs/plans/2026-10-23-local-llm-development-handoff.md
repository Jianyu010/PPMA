# PPMA Local LLM：独立 Feature 设计与开发交接文档

日期：**2026-10-23**（Asia/Shanghai）　负责人：**BESTTOOLBOX**　实现接收方：**DeepSeek**

关联：[#773](https://github.com/Jianyu010/PPMA/issues/773)。唯一交付分支：**`independent_feature/local_llm`**。本次产物是设计和实现交接；功能尚待开发，下面的接口、默认值和测试矩阵不得表述为 main 已经具备的能力。

## 1. 要实现的功能与结论

把本地部署的模型和当前 main 引擎作为两个独立配置的候选，**短、受支持且通过质量检查的请求由本地完成；其余请求由当前主引擎处理；本地回答不足时，由 Core 决定是否升级，再由 HyperAgent 调用主引擎**。

这是独立 feature，默认关闭，可单独回退。复用 PPMA 的 Agent.ask、OpenAI-compatible client、引擎设置、清理/权限、预算和测试体系；不在 Runtime ingress 前增加理解消息含义的模型，不改 Ingestor/Commander 的职责，不创建另一套记忆或任务执行系统。

这里的“简单”按 **完整 AskRequest 的任务、上下文规模、能力、风险和本地候选的可验证结果**判断，不按用户句子短不短判断。四个原则贯穿实现：

1. **路由与质量升级分层。** HyperAgent 执行选定引擎、校验格式、报告错误；业务质量与是否升级由 Core 决定，遵从 ADR-0028。
2. **本地成功不等于 JSON 合法。** 格式检查、任务级校验、真实样本质量评测是不同的门槛。
3. **本地失败不授予上云权限。** 只有用户启用回退，且目标引擎确实被清理为可读取本次全部 labels 时才允许发送。
4. **同一逻辑 ask 只有一个最终结果。** 本地候选在被接受之前不能改记忆、执行动作或流给用户；升级前后的真实开销均保留。

推荐分两阶段交付：第一阶段完成本地连通和可控引擎选择；第二阶段完成 Core 质量检查与有界 local→main 升级。**两阶段都完成、并有质量评测结果后，才称 #773 的混合路由能力完成。**

## 2. 核查基线与当前分支事实

| 项目 | 本次核查结果 |
|---|---|
| 远端仓库 | [Jianyu010/PPMA](https://github.com/Jianyu010/PPMA) |
| 设计分析 main | **`5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f`**；2026-10-23 16:50:16 +08:00，合并 #1294；Git fetch 与 GitHub ref 读取一致 |
| 交付阶段新增同步 | **`a6f7211b68dc4958e47d68e3630aae6e073f66c2`**，合并 #1075；已合入 feature。增量涉及 CI 证据/脱敏与 soak；本设计引用的模型端口与 ADR 均无变化。最后同步结果见交付验证记录 |
| 指定分支 | [independent_feature/local_llm](https://github.com/Jianyu010/PPMA/tree/independent_feature/local_llm) |
| 初次检查 | 约 17:55，feature 与远端 main 同 SHA；`main...feature` 为 **0 / 0**；不存在历史落后 |
| 原 checkout | `/Users/edge/Desktop/PPMA/PPMA`；当时在 `fix/1030-input-settles-and-drain-survives`，有 Missions 未提交修改；本 feature 不切换、不 reset、不提交这些内容 |
| 独立开发目录 | `/Users/edge/Desktop/PPMA/worktrees/local-llm`；同一个 Git 仓库的独立 worktree，追踪指定 feature 分支 |
| 桌面交接文档 | `/Users/edge/Desktop/PPMA/2026-10-23_PPMA_Local_LLM开发交接文档.md` |
| 分支内文档 | `docs/plans/2026-10-23-local-llm-development-handoff.md`；与桌面正文同步 |
| 参考与验证 | 桌面 `artifacts/local-llm-handoff-2026-10-23/` 保存固定源码、issue 取证、图和实际检查记录；不把这些快照当开发工作树 |

“最新 main”仅指本次固定时点。实现者开工、推送、交付前必须重新 fetch 并核对第 21 节的同步条件，不能继续把这个 SHA 当作永远最新。

## 3. #773 与相邻 issue：复用什么，不重做什么

#773 仍 Open，分配给 BESTTOOLBOX；正文要求先建与 API 并列的本地连通路径，再检查事件处理质量，不够时请 API 帮助。它是需求依据，不是已实现证明。

| Issue / 已有工作 | 核查状态 | 对本 feature 的约束 |
|---|---|---|
| #156 routing/fallback/health/lifecycle | Open；lh913137941 | 与本 feature 重叠；复用/对接通用执行端口，不另造通用 router 或领取对方 issue |
| #154 service classes | Open；lh913137941 | 业务升级在 Core；不新增引擎请求频率上限；资源隔离与队列等待仍需有界 |
| #155 answer honesty | Open；lh913137941 | 本地 LLM 与 API LLM 都是 calibrated=false；最终 provenance 不能标成笼统的 router |
| #157 budgets/accounting | Open；lh913137941 | 已有重试、hard-cost 预拒绝和物理调用计数；权威生产 money admission 仍未接好，不宣称本 feature 补齐全套预算 |
| #165 local process boundary | Closed | 已有 fake 独立进程→kill→main fallback→手工 reattach 测试；其评论明确这**不是生产进程 supervisor**。Closed 不代表自动部署、重启、GPU 管理已完成 |
| #161 conformance | Open；lh913137941 | kit 与 fake HTTP engine 已存在，继续扩展；issue Open 也不代表需要从零重建 |
| #160 shadow/learning | Open；lh913137941 | 可复用评估思路；不把 API 答案直接当真值、不自动训练、不影响在线决定 |
| #447 permitted-view retry | Open；lh913137941 | main 已有 Core reduction 代码；本 feature 不在路由层复制或放宽它 |
| #1199 Codex cache/session | Closed | main 已有分区会话与热切换逻辑；继续保留，不能因新 router 退回每次重建 CLI |
| #1287 release baselines | Open；lh913137941 | 本 feature 的评测可输出同类指标，避免另改全仓发布基准系统 |

真正实现前按最新 AGENTS 复核 #773、个人 claim 和共享文件分工。此次文档交付不冒充已领取 #156/#157，也不替其他开发者发消息、改分配或关闭 issue。

## 4. 当前 ADR 与架构边界

| 来源 | 本设计如何遵从 |
|---|---|
| ADR-0008，经 ADR-0026 修订 | 使用现有 Agent.ask；本地模型在独立服务进程；供应商实现位于 HyperAgent adapters；bootstrap 组装 |
| ADR-0026 | 入口 router 仍只按消息类型分 lane；所有语义模型问题由 Core 的既有阶段提出 |
| ADR-0028 §1/4/7 | Core 持有任务 framing、上下文和升级决定；HyperAgent 不判断事实、不校准、不写记忆；实际回答者进入 provenance |
| ADR-0028 §2/3/6/9 | 新内部调用端口需 Core-side review 和同提交 conformance；复用 Task 注册表；每次引擎调用只有一层 transport retry；fake 入场测试 |
| ADR-0028 Amendment 1 | 不新增每引擎/每空间请求频率限额；并发资源约束不是 rate limit |
| ADR-0033 | 每个实际目标都检查 request_labels 的完整并集；未知 constituent 按既有敏感规则处理；不能因为 fallback 降低标签 |
| ADR-0033 的 main reduction 实现 | 只由已有 Core renderer 生成 permitted view 并记录 withheld；新 router 不裁剪/重写问题以获得上云资格 |
| ADR-0040 | request box 的回答和动作决定分别存在；把 converse.reply 本地化不代表同一请求的 command.decide 也已经本地处理 |
| ADR-0041 | 不将 local→main 升级塞进同一 Worker 的执行中途；不跨 engine/model/trust partition 复用 transcript |
| AGENTS invariants 3–7/9–12 | Core 唯一业务 commit；不跨层导入；保留来源与校准规则；离线 CI 不运行真实模型 |

**本文件是设计提案和实施说明，不是新 Accepted ADR。** 增加 local 槽位、owner 路由策略、显式目标调用端口是新增契约选择：实现切片需要同步一份聚焦 #773 的 ADR/修订，按当时索引编号。它应登记这些增量，不能重写已定 ADR，也不能把业务升级挪进 HyperAgent 来避免登记。设计与接线工作可以据本文件具体推进，未获确认的选择不伪装成现有规范。

## 5. 最新 main 已有的能力与代码落点

以下路径相对产品仓库。行号以第 2 节 SHA 为准。

| 文件 | 已存在的能力 | 本 feature 应补什么 |
|---|---|---|
| `hyper_agent/ports/ask.py` | AskRequest/AskAnswer、JSON/Text/Options shape、labels/history/tools/budget | 保持主接口，新增端口仅解决显式目标和调用证据，不复制整个 ask schema |
| `hyper_agent/adapters/agents/openai_compat.py` | OpenAIAgent，JSON mode、严格校验、最多一次 shape re-ask；不支持直接 PDF transport | 本地 OpenAI-compatible 服务继续用它；禁止另写简陋 HTTP chat 客户端绕过校验 |
| `hyper_agent/adapters/agents/llm_client.py` | POST `/chat/completions`、`json_object`、无重定向、8 MiB 响应界限、可选参数 400 兼容重发及计数 | 本地传输须明确绕过环境代理；兼容重发/shape 重问计入预算和真实 calls |
| `hyper_agent/adapters/agents/routing.py` | task@media、exact task、最长 dotted prefix、default 的确定性映射 | 复用任务词汇；它目前不是质量 router，不要覆盖其既有优先级 |
| `hyper_agent/adapters/agents/runtime.py` | main/system1 热切换；OptionsShape 选择 S1；S1 对部分错误回退 main；健康结果防旧请求覆盖新配置 | 新增 local role 的显式调用；hybrid 不经过已有 S1 自动回退再形成隐藏第三跳 |
| `bootstrap/engine_runtime.py` | main/system1 的设置、URL 校验、原子落盘、native keychain、provider 绑定 trust/secret、health/probe/dispatch roster | local 独立配置、能力与版本标识、完整热切换；保持 legacy slots 行为 |
| `hyper_agent/ports/settings.py`、`api/engine_settings.py` | 内部设置协议和 owner-only loopback API | additive local/settings policy；所有读写/测试继续用相同身份与 Origin 检查 |
| `core/asking.py` | Asks 构造/打 labels、Core Pydantic 校验、Cost、NotCleared 后的一次 permitted-view retry | 在 typed 解析处调用 Core route coordinator；语义拒绝必须发生在结果提交之前 |
| `core/ingestor/gate.py`、`answers.py` | **GateAnswer 是 JSON**：digest/noise、categories、reason、fast | 可做第一批本地候选；noise/fast/未知 category 不能直接作为低风险成功 |
| `core/commander/exit_check.py` | **ExitAnswer 是 JSON**；已使用 exit slice；失败有既有 keep/recheck 语义 | 先保留 main 路径，评估后再准入；不要按旧 issue 把它误当 OptionsShape |
| `core/facade/events.py:991` | converse.reply 是 TextShape，读取 external surface；用户原话按 SENSITIVE 打标 | 短上下文、无工具的回答可用 Core-owned structured local candidate；大型 surface 仍不适合小模型 |
| `bootstrap/__init__.py:695` | CallPolicy/Capped/Tally 包装；configured engine 每槽位 retry；`engine_ready` 目前只看 main 是否配置 | 显式路由仍必须穿过这些 wrapper；仅本地配置不能被旧 main-only availability gate 永久挡住 |
| `hyper_agent/adapters/agents/replay.py` | 请求内容/labels/history 作为 key；预算/deadline 不在 key；已有 S1 版本隔离 key | 本地模型/量化/路由策略需新的隔离 namespace，防止缓存让升级测试假成功 |
| `tests/hyper_agent/conformance/` | fake HTTP server、独立进程 kill/reattach、形状/失败/计数测试 | 复用 fake server 扩展 local/hybrid 组合，不让 CI 依赖 GPU/Ollama |

不要使用本机原 checkout 的未合并 Missions 修改作为“main 已实现”的依据，也不要为了本 feature 顺手合入该工作分支。

## 6. 架构与流程图

图使用英文标签和 Mermaid；独立 `.mmd` 与本段保持一致。Core 的检查读取当前信息但只产生候选；既有审核与 commit 决定最终生效。

```mermaid
---
config:
  layout: elk
  theme: base
  themeVariables:
    primaryColor: '#E8F3FF'
    primaryTextColor: '#17456D'
    primaryBorderColor: '#9BB8D0'
    lineColor: '#718096'
    clusterBkg: '#FAFCFF'
    clusterBorder: '#C6D5E3'
    fontFamily: 'Arial, sans-serif'
    fontSize: '16px'
  flowchart:
    htmlLabels: false
    nodeSpacing: 45
    rankSpacing: 65
---
flowchart TB
  request["Core Stage\nLabelled AskRequest"]
  policy["Core Routing Policy\nTask / Size / Risk / Budget"]
  eligible{"Local Eligible?"}
  legacy["Existing Main / S1 Path\nPer-engine Trust Check"]
  localguard["Local Invocation Guard\nBinding / Clearance / Bounds"]
  local["Local LLM Server\nHTTP / JSON"]
  quality{"Core Validation\nAccept Candidate?"}
  remote{"Fallback Authorized\nand Budget Remaining?"}
  mainguard["Main Invocation Guard\nFresh Clearance / Remaining Bounds"]
  main["Configured Main Engine\nOriginal Request"]
  blocked["Explicit Block / Failure\nNo Hidden Remote Send"]
  accepted["One Accepted Answer\nActual Winner / Full Attempt Trace"]
  commit["Existing Core Review / Commit\nReply or Memory Proposal"]

  request --> policy --> eligible
  eligible -- No --> legacy
  eligible -- Yes --> localguard
  localguard --> local
  local --> quality
  localguard -. Unavailable .-> remote
  local -. Typed Failure .-> remote
  quality -- Yes --> accepted
  quality -- No --> remote
  remote -- Yes --> mainguard --> main
  remote -- No --> blocked
  main --> accepted
  legacy --> accepted
  accepted --> commit
```

Local 与 main 在执行层并列；流程上的 local→main 只是一次 ask 的有界选择。传输错误、质量原因、权限阻断使用不同 reason code。禁止“一个 router LLM 先读所有请求再选模型”作为第一版默认实现：它多一次推理，而且这个 router 自己也要被清理、评测和计费。

## 7. 功能范围与上线模式

| 模式 | 行为 | 未配置引擎时 |
|---|---|---|
| `off`，默认 | 完整保留现有 main/S1 路径 | 与 main 当前行为一致；不悄悄使用 local |
| `hybrid` | 符合 allowlist 与能力/规模条件时 local-first；其余走 legacy main/S1；Core 按规则升级到 main | 本地不可用可按授权走 main；无许可则 blocked；main 不存在不冒充混合能力就绪 |
| `local_only` | 只允许本地处理已准入任务；不发任何 API/CLI 远端调用 | 不能处理的阶段显式 pending/blocked/拒绝；不承诺整个 PPMA 都可离线工作 |

“main”是当前主引擎角色，可以是 API 或既有 CLI。为完全保留用户配置，不能把 main 强制改成某个云厂商。若用户选择严格的“只允许回退 HTTP API”，配置验证要求 fallback main 的 kind=openai；否则按界面说明允许当前主引擎。**local role 和 trust=local 不是一个字段。**

`remote_fallback=never` 限制的是本地候选之后的自动升级；hybrid 中未准入的任务仍按用户既有 main/S1 配置执行。需要禁止所有新的非本地推理时使用 `local_only`：在共同的实际发送边界执行 mode 检查，连 legacy main/S1、probe、shadow 和 Harness 的新模型调用也不得绕过。已有远端执行不能靠改设置宣称已被停止；需明确显示并按其既有控制机制处理。不要只在 Core coordinator 拦截一处，却在 mission_wrap 或 RuntimeAgent 留一个仍能上云的旁路。

首版包括：本地服务 attach、连通/能力测试、热切换、可解释路由、质量升级、权限、预算、记录和评测。首版不负责下载权重、安装驱动、自动拉起/杀掉用户已有模型服务、训练小模型、生产自动更新模型、全任务离线路径、mission 中途换模型。这些可另做后续切片，不能假称 #165 已经提供。

## 8. 引擎接入与本地部署约定

**推荐首个适配目标：Ollama 的 OpenAI-compatible 本地 HTTP 服务。** 在用户已有 Linux GPU 服务时，也可接 vLLM；后者同样提供 OpenAI-compatible serving。PPMA 不把 torch/transformers/vLLM 变成自身的运行依赖。选择哪一个本地模型，须根据实际内存/显存、上下文、中文能力和评测决定；本交接不凭空保证某个参数规模适合当前电脑。

示例配置是拟新增设计，**当前 main 尚不接受 local 槽位**；不是现在就能直接粘贴的 API 契约：

```json
{
  "slot": "local",
  "kind": "openai",
  "base_url": "http://127.0.0.1:11434/v1",
  "model": "<installed-local-model-id>",
  "endpoint_scope": "loopback",
  "context_window_tokens": 16384,
  "model_revision": "<verified-model-digest-or-build-id>"
}
```

其中 16,384 是部署和测试的示例，不是检测结果或所有模型的默认容量。native keychain、可选 API key、endpoint 绑定、remembered settings 和 trust pins 使用现有机制；不能复制 main 的密钥给 local。无认证的 loopback 服务不需要伪造一个真实云端密钥。

全新、明确不使用 credential 的 local 配置应能在未安装可选 keyring 的环境中连接；不能因为 main 支持付费 API，就让本地免 key 服务也强制依赖系统 vault。已有凭据的读取、迁移、替换或清除仍按现有安全规则处理，vault 不可用时不回退成明文文件或复制别的 slot 的密钥。

Ollama 同时能代理云模型，因此 **127.0.0.1 不能单独证明推理在本机**。本地配置要求用户确认本地权重；Ollama 本地部署使用其禁用云能力的配置，记录所测 runtime/model revision。`trust=local` 仍须 owner 明确设置；PPMA 不从 IP 或模型名称自动提权。使用局域网 GPU 服务时，另列 `managed_endpoint` 部署能力与授权，首版 loopback 的安全承诺不能直接扩展过去。

官方资料已核查：[Ollama OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility)、[Structured outputs](https://docs.ollama.com/capabilities/structured-outputs)、[FAQ](https://docs.ollama.com/faq)、[List models](https://docs.ollama.com/api/tags)、[vLLM online serving](https://docs.vllm.ai/en/latest/serving/online_serving/)。端点兼容是接入依据，不是 PPMA 已通过真实质量验收的证明。

## 9. 设置、能力与热切换

### 9.1 local 槽位与路由策略

在现有 main/system1 旁新增 local，kind 先只允许 openai。旧配置缺 local 或 routing 字段时默认关闭；保留 main/system1 顺序和数据，读取旧文件不触发隐式启用、连通测试或清理授权。

保留入口优先级：`--profile fake` 继续全离线；显式 `--agent openai/claude-code/...` 保留其原选择，除非新增的路由选项被用户明确开启。默认 configured 模式才读取这套 owner 保存的 local/routing 配置。不能让一份旧 engines.json 无意覆盖显式 CLI 参数，也不能让单元测试默认 build(fake) 开始连接本机服务。

owner 路由策略建议包含：

| 字段 | 意义 / 默认 |
|---|---|
| mode | off/hybrid/local_only；默认 off |
| eligible_tasks | 精确 Task allowlist；未知 task 拒绝配置，不以任意通配覆盖全部任务 |
| remote_fallback | never / cleared；默认 never，用户启用 hybrid 时明确选择 |
| local_first | 允许的任务先尝试 local；不是对所有任务强制先跑本地 |
| policy_version | 单调 revision 或配置指纹，供解释、回放、评测隔离 |
| prompt/context limits | 每目标的输入上界、输出预留和版本；容量不清楚时不启用自动本地 |
| local_slice_seconds | 本地阶段建议最多 8 秒；首请求冷启动另做显式 warm-up，不反复拿完整 ask 时间 |
| min_remote_seconds | 建议给 main 预留至少 10 秒；不足则一开始就跳过本地，或明确无可行候选 |
| local_max_attempts | 传输层建议 1；是 CallPolicy 的配置，不能自己再加一层 retry loop |

这些数值是**待评测工程初值**，不来自现有 ADR 或实测 SLA。若一个阶段原预算比建议值更短，以原阶段/全局预算为准。local_only 的路由范围也受模型准入控制，不能以模式覆盖硬能力或质量检查。

设置复用 owner-only `/_local/engines` 的授权，建议新增 `/_local/engines/routing` 的 typed GET/PUT；实现时静态路径要放在 `{slot}` 路由之前。设置写入不是一条模型指令，模型输出不能启用回退或修改 trust。GET 返回状态、计数与安全说明；不返回密钥、完整 prompt 或模型候选答案。

### 9.2 连通、能力、质量分别记录

- **连通**：`GET /models` 或既有 probe 成功；说明接口可达，不证明 JSON/容量/推理正确。
- **能力**：显式 synthetic test 检查 Text/JSON、必要 schema、输出截断、容量与物理调用报告；不接触用户材料。
- **质量准入**：对固定 model revision、量化、runtime、prompt/schema/policy 版本的评测结果；更换这些条件时不能沿用旧合格标记。

JSON mode 与 server-enforced JSON Schema 不能混为一谈：当前 LLMClient 发送的是 `response_format={"type":"json_object"}`，最终仍依赖 PPMA 校验。若增加 native schema feature，走 capability negotiation，不能默认所有 OpenAI-compatible 服务都支持。

Ollama 上下文容量需要服务端部署匹配；OpenAI-compatible 请求并不会自动为 PPMA 把本地窗口扩成 16k/32k。路由检查完整序列化请求与输出预留，不能仅检查 TURN 的字数；不得通过自动丢 history、surface、attachment 或降低 labels 来满足容量。

### 9.3 热切换的原子快照

一次 ask 固定 policy_version、local/main 的 engine identity/model revision/config generation。并发改模型不把一条链前半段和另一条配置后半段拼起来；旧请求的健康结果不覆盖新引擎。**权限撤回另行生效：** 每次 egress 仍检查最新 trust/clearance；快照不赋予旧权限永久通行。

最新权限必须属于快照中的**同一 provider identity**。当 main 从 A 切到 B 时，不能把 B 的宽权限套给仍绑定 A 的回退调用；A 的当前授权无法确认就阻止下一发送，也不能偷换成 B 完成旧链。

## 10. Router 具体如何判断简单与困难

### 10.1 请求进入前的确定性筛选

由 Core 读 task policy；HyperAgent 返回目标能力/可用性。以下任一成立就不尝试本地：

1. feature 关闭、task 未准入，或请求包含 tools / mission.run / Worker 执行 history。
2. 第一版不支持的图片/PDF/音频等 attachments；走既有媒体路由，不能静默变成纯文本。
3. 完整 prompt 加模板和输出预留超出已确认的本地容量，或容量/版本未知。
4. local 未配置、尚未完成必要能力测试，或被标记为不可用。
5. 总时间不足以容纳本地阶段并保留主引擎预算；调用上限/硬预算已不能允许下一发送。

任务符合且 local 可见全部 labels 时才调用 local。选择 main 也不意味着可以发送：同样检查 owner policy 与目标 clearance。对无许可的云目标，给出 `fallback_not_authorized`，不能用“问题难”覆盖它。

这里的适合本地不等于“业务风险低到不用校验”。如果输入长度只能粗略估算，保留估算方法、模板和输出余量；不能把字节数除以常数当成已证明的 token 容量。没有匹配模型的 tokenizer/受测容量上界时保守跳过，server 报 context overflow 仍按显式能力失败处理，不重新截断重问。

### 10.2 首批任务的明确策略

| task | 第一版策略 | 本地结果怎样接受 / 升级 |
|---|---|---|
| ingest.gate | 第一批候选，使用现有 **GateAnswer JSON** | 只接受 digest、全部 category 已注册、reason 非空、fast=false 的候选；noise / fast=true / 未知 category / 无有效 category 升级主引擎。避免小模型误判 noise 后事实永久错过 |
| converse.reply | 第一批候选，但默认须完成质量准入后才开启 | 完整上下文适合本地、无工具。使用下节 Core-owned structured local candidate；不确定/无证据/格式错误走主引擎 |
| command.exit_check | 先 main，作为后续准入任务 | keep/act/let_go 会改变后续行为，不能只因输出短就当低风险；准入需单独错误代价评测 |
| ingest.extract / intake / jurisdiction / trim 及 batch/burst | 第一版 main | 影响记忆内容和更新规则；本 feature 不自动把全部 ingest.* 导向 local |
| command.decide | 第一版 main | 决定 commands/plans/dispatch，保留校准、holder、flow 和 effect policy |
| mission.run | 保留现有 Harness/roster/Worker | 不参与逐 ask local→main 升级，避免执行中的模型切换和效果重试 |
| 既有 OptionsShape 调用 | feature 不覆盖时完整保留 legacy S1→main | 已进入显式 local-first 的链不再先后调用 system1/local/main 三次 |

Gate 的保守规则偏向“多摄入一点”，并不证明所有错误都被抓到；digest 结果仍需后续 Core 摄入审核。第一版不以固定词表识别“医疗/金融复杂问题”来替代 labels 或既有领域无关的规则。

**这项保守选择有成本。** 如果真实流量大多是 noise，而本地的 noise 还要主引擎确认，hybrid 可能多花一次本地推理却节省很少 API，p95 也可能变差。必须实测后决定是否启用 Gate。后续若要接受本地 noise，需单独的 Core 策略和关键事件召回评测，不能默默删除本版确认规则；也不能用 prompt-cache 命中或本地硬件成本的不同口径制造收益。

### 10.3 本地对话候选的质量契约

在 Core 的 converse 任务 framing 中定义一个 **local candidate shape**，示意字段如下；这是 Core 内部候选，不是 north API 或新 Task：

```json
{
  "status": "answered | needs_remote",
  "answer": "...",
  "claims": [{"text": "...", "evidence_entry_ids": ["entry-id"]}],
  "reason": "..."
}
```

local 使用 JsonShape 提出候选；main fallback 收到原来的 TextShape 问题与原始上下文，不收到被当作事实的本地候选。Core 只在以下条件全部成立时把候选规范化成最终 TextShape 的 AskAnswer：status=answered、答案非空/未截断、无工具调用、claims 的 IDs 确实属于本次可见 surface、没有伪造来源、任务级约束通过。

**引用存在不能证明蕴含关系。** 这些检查能拒绝一批坏答案，但无法保证所有“格式正确、引证错误”的幻觉都被自动发现。是否能在该模型上接受此类候选，必须用第 18 节的人类标签/任务真值评估；没有达到门槛就保持该任务 main-only。不要把小模型自报 confidence 或“我能回答”直接当作质量概率，也不要把 main 的同意当事实真值。

若无适用证据或任务无法建立可信验证，保守返回 needs_remote。对不依赖记忆的通用闲聊，可后续扩展单独的受评测任务策略；第一版不让一句“这是闲聊”绕过正常问题和来源规则。

### 10.4 request box 的实际效果

一个 user.request 可能同时产生 converse.reply、摄入和 Commander wake。即使本地完成了给用户的简单回答，其余阶段仍可能合法调用 main。界面与指标要区分“这次 reply 由本地完成”和“整个事件零远端调用”，不要用回复命中率冒充事件级节省比例。

当前 converse 按 SENSITIVE 打标签，且常携带完整 surface。短问题也可能无法装入本地模型，或无法上云；本 feature 不为了提升命中率删掉 surface、把用户原话自动重标 general，或绕过 #447 的限制。

## 11. Core 与 HyperAgent 的内部接线契约

### 11.1 建议新增的窄端口

优先查 #156 是否已合入等价接口；若有则适配，避免同义文件。若仍缺失，在 `hyper_agent/ports/` 增加一个内部目标调用 Protocol，由 Core-side review 与 conformance 一起确认：

```python
# 设计示意，不是当前可导入接口；沿用现有 AskRequest / AskAnswer / errors。
class TargetedAsks(Protocol):
    def snapshot(self) -> EngineRouteSnapshot: ...

    async def ask_on(
        self,
        snapshot: EngineRouteSnapshot,
        role: EngineRole,  # local / main；不接受任意外部 URL 或 SDK 对象
        request: AskRequest,
    ) -> AskAnswer: ...
```

EngineRouteSnapshot 是冻结数据：opaque binding IDs、model/config revision、capabilities、policy_version；不含 credential、可执行 callback 或 vendor session。HyperAgent 实现内部绑定旧 adapter；Core 不导入 `bootstrap.engine_runtime` 或 concrete agent。

`ask_on` 只执行指定目标，**绝不在内部自动换另一个 role**；返回原有 typed error，由 Core 决定下一步。无对应 binding 是 calls=0 的明确不可用；运行中的旧 binding 可完成，但下一发送须验证最新权限。实现需要失败/cancel 的调用证据时，以内部 typed outcome/observer 补充，不用原始异常字符串当数据契约。

### 11.2 Core coordinator 与现有 Asks

建议新增 `core/ask_routing/`：policy、coordinator、quality、trace。它不写 Storage，不拥有消息入口，只服务既有 Asks。

- `Asks.json`：在 Core Pydantic model_validate 这一层识别 local 候选是否符合任务；不能等 typed parse 已抛出后由调用阶段把失败吞掉，导致错过合法回退。
- `Asks.text`：对准入的 converse 使用 Core-owned candidate framing/shape；候选接受后规范化为原来调用方所需 text；其余阶段不改 framing。
- 现有 label stamping、in_user_zone、cache_order、reply language、Reduction 与 Cost 的语义保留；每次实际候选调用继续有正确 provenance 和计数。
- 协调器产生一次最终结果和 bounded trace，调用方沿原路径提交。HyperAgent 的任务是解析/传输/信任校验，不读取 surface 或自行评价业务答案。

建议不要给所有 AskRequest 都加一个任意字符串 `difficulty` 来要求每个调用者手动指定模型；第一版由 task policy 加请求能力决定候选，再由 Core quality rule 判定结果。将来若增加 difficulty 或校准 abstain，走已有 task/port 评审，不与 dispatch.difficulty 混用。

## 12. 一次 logical ask 的完整算法

1. 既有 Core stage 构造完整带 labels 的 request；保留因果/space/trace 身份。
2. 固定 routing policy 和候选 binding 快照；启动一个涵盖全链的 monotonic wall budget，并与绝对 deadline 取更严格者。
3. 策略 off 或任务不准入时走完整 legacy 行为；local_only 时不能隐式借 legacy main；eligible hybrid 走显式目标路径。
4. 不满足 local 规模/能力/可用性时记录 skip reason；有许可且 main 可用才直接 main，否则显式 blocked。
5. 为 local 分配有界 slice，通过既有 per-engine CallPolicy/Cleared/Capped 执行。local 返回的结果先进行 schema、Core typed 和任务质量检查，不产生业务提交。
6. local 被接受则返回它；记录实际 winner=local 和所有开销。
7. local 错误或质量拒绝时，按第 13 节决定能否升级。重新检查 remote_fallback、main 最新 clearance、剩余预算和最新撤权。
8. main 收原 request；只使用剩余 wall/output/call 预算。不能把本地草稿、低 confidence 推测或 repair conversation 当成已知事实加进去。
9. main 成功后由原阶段继续审核/commit；trace 记录 local 为 rejected/failed、main 为 accepted。main 失败按已有阶段错误/owed intake 语义收尾，不再次跳回 local。
10. cancel 立即向下传播；未确定结束的 transport 留 unknown 使用记录，不能在同一逻辑 ask 后台继续两套候选并输出两个回复。

每条 eligible 链最多两个不同目标：local 一次、main 一次；shape repair 和同目标的 transport retries 由原层处理并计数，不另套“router 重试”。没有 hedged parallel race、无限自纠错或 local→main→local 循环。

## 13. 回退错误与权限矩阵

| local 结果 | 是否允许考虑 main | 附加条件 / 最终行为 |
|---|---|---|
| 连接拒绝、服务退出、transient failure | 可以 | local fail-fast 预算内结束；remote policy/clearance/剩余 budget 仍要满足；健康故障可记录 |
| AnswerShapeError，含一次修复仍不合法 | 可以 | 记录 shape failure；不伪装成成功；调用已花开销保留 |
| Core Pydantic / quality rule 拒绝 | 可以 | 只有 Core 判断；仍有完整 request，可原样升级 |
| candidate.status=needs_remote | 可以 | 是升级信号，不是校准置信度；主引擎仍独立检查 |
| local NotClearedError | 只可依据既定 owner 策略另选合法目标 | 不转发给未被清理的 main；绝不降低 label；旧 permitted-view 机制仍由 Core 决定 |
| main NotClearedError | 不再跨引擎兜底 | 显式记录 refused；若原 stage 支持现有 Reduction，按下一节限定执行 |
| whole-chain wall/token/call budget exhausted | 不可以 | 不能为 main 重置预算；保持 typed budget failure |
| local slice 到期，但整条链仍有预留 | 可以 | 区分 slice 与全局 exhaustion；在本地请求已终止/不再被当作有效候选后才升级 |
| 显式 hard cost 无可验证 admission | 不可以 | 保留 UnverifiableBudgetError 零发送；不能清空 max_cost_usd 来“方便本地” |
| AttachmentError / 非法 request / 未注册 task | 默认不作质量升级 | 属于输入/能力问题；媒体已在 preflight 路由；不可转发坏 ref 碰运气 |
| cancel、用户禁用回退、权限被撤回 | 不可以 | 保留 cancel/blocked，不将取消当作自动 fallback trigger |

**与 Reduction 的组合：** 当 main 以 NotCleared 拒绝后，若当前 Core stage 已有合法 Reduction，允许它按既有规则重新渲染 permitted view，并记录 withheld。该重新渲染仍属于同一 logical ask，沿用剩余 deadline/budget，固定为 main 目标，不再从 local 开始路由。converse、history/attachments 等当前不能安全 reduction 的情形维持拒绝。不得叠成“local 完整→main 完整→local 缩减→main 缩减”的四跳链。

## 14. 隐私、本地传输与凭据

1. 调用 `request_labels` 计算 context、instructions/question 的 outer stamp、attachments、history 的并集；None 不当 general。每个目标都经过自身 ClearedAgent。
2. 数据已进入 local 后，其候选答案和新 reason 继承来源 labels；不能把模型生成的摘要当作脱敏数据送 main。首版 fallback 不发送本地答案。
3. local HTTP client 明确不使用 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY` 等环境代理；以受控 transport factory 复用当前 NoRedirect 和响应界限。main 的代理设置不受影响。
4. 默认优先使用 `127.0.0.1`/`[::1]`；若支持 localhost，解析结果和实际连接不得逃到非 loopback。local scope 不接受任意主机、重定向或含账号/查询的 URL。
5. localhost 上的代理云服务仍可能外发；trust pin 和部署确认保留，不把地址检查当作模型地理位置证明。
6. keychain 按 slot/provider endpoint 隔离；不能把 main API key 复制到 local，或把本地 token 发 main。settings、日志、trace/cassette 的 metadata 不记录 credential。
7. 正常日志只记 task、role、engine fingerprint、reason code、耗时/计数；诊断不打印 prompt/surface、完整模型回答、原始 HTTP error body。
8. 本 feature 不新增模型从网络自行拉取 refs 的能力。既有 ref/material loading 的 provenance 与 label 检查必须保留。

## 15. 预算、计数、成本与取消

### 15.1 全链预算

`global_expiry = min(logical_start + effective_max_seconds, request.deadline)`；用 monotonic 时钟执行 wall bound，绝对 UTC deadline 用来校验。local 冷启动、queue wait、shape repair、400 兼容重发、retry backoff、quality validation 都属于同一逻辑 ask。每个物理发送前计算 remaining，不能每个 role 重新取默认 120 秒。

`max_tokens` 需要区分**沿用的单次输出上界**与本 feature 的**全链总输出约束**。若对用户承诺全链 cap，就维护累计生成 tokens 和 remaining；reasoning/repair 也计入。usage 缺失时不能假设花了零 token 后给 main 全额；对硬总 cap 无法证明剩余额度则停止。不要静默重定义当前 AskBudget 已有字段，新增 chain accounting 通过内部协议登记。

显式 `max_cost_usd` 保持当前 B3 规则：无真实可验证 admission 则零 egress 拒绝。local 的 API 不收费不等于 PPMA 已证明 hard cost 能被支持；首版不以 cost=0 的假数据绕过它。未声明美元硬 cap 的普通推理仍可按原机制运行，报告已知/未知金额。

### 15.2 不放大重试或吞掉失败开销

- 每个 engine leg 只有一层 CallPolicy。local 可使用 max_attempts=1 的策略；不要让本地先跑完默认五次 retry 再重新给 main 一整套时间。
- 目前客户端可能因可选预算参数 HTTP 400 物理重发；shape 也可能重问一次。按真实 completion.calls / InferenceError.calls 累计，不能把一次 ask 恒当一个 POST。
- CallCap 仍是测试/take 的 call budget，不是生产 rate limiter；local/main 所有真实发送必须被其统计，且避免 router 与 engine 两层各扣一次。
- 现有 cap 对 shape re-ask/compat resend 的边界要在组合测试中真实验证；不能宣称新 router 自动提供 #157 尚缺的每次物理调用权威美元 admission。
- local 有效但被 quality 拒绝，也确实花了 tokens；最终只保留 main 的 Usage 会低估开销。

### 15.3 最终 answer 与 attempt trace

最终 provenance 指向实际 winner，保持 LLM calibrated=false。另有至多两个目标的 bounded attempt trace：attempt ID、role、engine/model/config revision、status/reason、known calls、reported usage、unknown usage、耗时；不能把赢家 model 写成 local+main 的虚构模型。

总 calls 加上失败尝试；总 tokens/美元只汇总可报告部分，并显式保留 unknown 标记。任何 constituent cost 不知时，aggregate cost_known=false；不能让最终 API 的已知价格掩盖本地失败的未知使用量。Core Cost/basis 与现有 tally 做一次汇总，检查双计数；trace 不充当第二个业务状态库。

HTTP 通过 to_thread 的同步网络实现不能仅凭 asyncio CancelledError 宣称远端 GPU 已停止。需要 socket timeout/可取消连接实现或明确保留 in-flight unknown；不得取消本地 Future 后继续把其晚到结果交给调用方。因为首版不使用 tools/mission effects，失败回退不自动重放外部动作；这一限制不能在后续工具扩展时被遗忘。

## 16. 状态保存、恢复与可观测性

| 内容 | 所有者 / 存放 | 约束 |
|---|---|---|
| local/main/S1 与 owner policy | 现有 EngineManager 的 engines.json 控制面 | 原子保存、schema/default 迁移、无密钥；不由模型改写 |
| credentials | 既有 OS native keychain | endpoint 绑定；probe 不持久化 draft key |
| capability/profile 与质量准入版本 | settings 的非秘密元数据/评测文件 | 绑定 model digest、runtime/prompt/schema；模型变更使旧质量准入失效 |
| in-flight routing session | 内存冻结 binding + deadline/attempt trace | 不保存可恢复 vendor session；重启不盲目重放两条回答 |
| 最终决定、路由 basis、拒绝原因 | 原 Core stage → commit | 与原 decision 同路径，包含因果关系；不由 HyperAgent 写库 |
| usage/health/circuit 状态 | 现有 tally/EngineManager 扩展 | 只将 engine 故障标坏，privacy/quality/request 错误分开；不写无限 heartbeat |
| 评测材料 | 人工批准的脱敏或合成 corpus 与 results | 真实数据不随便提交仓库；cassettes 不是可公开日志 |

PPMA 重启先恢复原来的 owed intake/wake/dispatch 语义；router 只恢复设置，不持久化“此 local draft 已经成功”然后发第二个回复。模型计算可能重复，业务提交按原幂等规则处理；不承诺跨崩溃 exactly-once 推理。

至少展示：routing mode、local 连通/能力/质量状态、每 task local accepted/skip/escalated/blocked、按原因的失败、目标与事件级远端调用量、calls/tokens/cache、warm/cold p50/p95、unknown usage。质量差不能显示为“网络断开”；`GET /models` 成功不能冲掉刚发生的生成失败。

`local_only` 或仅配置本地时，修正现有 main-only `engine_ready`：能处理的 task 继续推进，其他任务精确 blocked，不能用一个全局 false 把所有工作挂起，也不能用全局 true 宣称 command.decide 可运行。纯机械提交仍按其既有无模型路径运行。

## 17. Record/replay、S1 与 Missions 的兼容

1. feature=off 时现有 cassette identity、selected slot、model trust、S1 fallback 和错误语义保持兼容。
2. feature=on 增加 routing namespace：policy version、role、provider identity fingerprint、model revision/digest、量化/runtime/capability version，以及原 request key。不能 local A 与 main B 只因内容相同就命中同一记录。
3. 推荐按 engine leg record/replay，在 Core 重演路由与 quality 检查；全链 record 另存策略版本和安全 trace。replay 不访问真实本地/云端、不静默 live fallback；缺 leg 则明确 ReplayMiss。
4. cache token 未报告用 None/unknown；本地慢或无费用不等于命中了缓存。不要破坏 main 的 append-only prompt layout 或 Codex session partition。
5. mission.run 不准入 router，不能因为新增 local slot 就自动加入 dispatch roster。`EngineManager._dispatch_base` 当前会遍历 openai slots，扩展 SLOTS 时须显式排除 local，直到另一个实现切片声明其工具/工作区能力。
6. Worker 按 engine/model/trust generation 分区；保留 ADR-0041 的 reset/owed/review 行为。禁止运行到一半无感换模型继续工具执行。

## 18. 质量评测与上线准入

单个合法 JSON 或一个聊天 smoke test 只能说明连通，不足以允许自动 local-first。建立一个小但分层的 PPMA task corpus，先做离线合成测试，再经用户授权对真实脱敏样本评估。

| 测试集 | 内容与判断方法 |
|---|---|
| Gate | 噪声/应 digest、中文/英文、时间变化、多个事实、否定、更新、更正、重要低频事件；人工/任务真值标记；特别测把重要事件误当 noise |
| Converse | 已知 surface 可回答、缺信息应升级、冲突/过期信息、跨条目推理；人工检查支持性、漏项、幻觉与 needs_remote 召回 |
| Capability | JSON schema、边界长输入、Unicode、输出截断/hidden reasoning、错误模型、服务重启和 OOM |
| Privacy | general 与敏感并集、未标 constituent、回退未授权、trust 热撤回、proxy/redirect |
| Event-level | 同一 user.request 的 reply/intake/Commander 全链总 calls、总远端调用与最终动作，不只测单 ask 的 local 命中 |

至少比较三组：main-only、local-only（仅已准入任务）、hybrid。主引擎不是 oracle，需人类/可执行业务真值；样本与 prompt 版本冻结，用独立 held-out 集，不为通过结果不断改同一测试样本。

**建议初始准入标准，待用户实测确认：** 决策/权限负例零绕过；gate 的关键事件不可丢；converse 不支持断言率和错误率不得劣于 main-only 的事先约定容差；报告 local acceptance、false accept、escalation recall、成本和 p95，而不只报“节省百分比”。语义比较给出样本量、置信区间/不确定性，不能用十个例子的零错误宣称生产正确率 100%。

结构化/引用检查通过但实际错答的样本，进入 false accept 集并阻止相关任务准入。没有可接受质量时，交付“本地可连接、该任务仍 main-only”的诚实状态；不能通过降低测试标准宣布 router 完成。

上线顺序：关闭状态下通过回归 → 显式 synthetic probe → 固定模型质量评测 → owner 开启少量 task → 观察 local/remote 路径 → 再扩 allowlist。shadow 如需实现，应默认关闭、单独授权/预算、相同 clearance，结果不参与在线决定；本 feature 不接管 #160 的训练项目。

## 19. 文件级实现清单

所有新名字均为建议落点；若最新 main/#156 已提供同义模块则复用。

| 文件 | 开发内容 | 边界 |
|---|---|---|
| `hyper_agent/ports/routing.py` NEW（如需） | frozen EngineRouteSnapshot/identity/capability、显式目标调用 Protocol、失败 attempt 证据 | 复用 AskRequest/Answer/errors；不带 vendor/Storage/业务事实 |
| `hyper_agent/ports/settings.py` | local Slot、typed routing policy/view、能力版本 | additive 内部协议；保留旧默认 |
| `hyper_agent/adapters/agents/runtime.py` | 目标快照、ask_on、不自动跨 role、健康观测 generation | 不写 Core quality prompt，不读取 memory |
| `hyper_agent/adapters/agents/llm_client.py` / transport helper | local proxy bypass、保留 NoRedirect/字节界限/physical counts；能力支持按需增量 | 不重写云 API transport，不放宽 hard budget |
| `bootstrap/engine_runtime.py` | local 配置/迁移/secret/trust、probe/health/capability、local 排除 roster | 拆纯 helper 控制文件体积，不做全仓重构 |
| `core/ask_routing/{policy,coordinator,quality,trace}.py` NEW | task allowlist、全链 bounds、质量检查、是否升级、winner/trace | Core 业务逻辑；无 write ports/HTTP |
| `core/asking.py` | 注入 coordinator，typed parse 前后检查、trace/Cost、Reduction 组合 | 保留旧模式、没有新模型时行为兼容 |
| `core/ingestor/gate.py` | 注册 GateAnswer 的本地接受规则 | 不改变 gate 主定义，不重写 filter |
| `core/facade/events.py` 或其 converse helper | local candidate framing、evidence IDs、最终 text 规范化 | on_delta 只发送最终接受答案，语言和 labels 保留 |
| `bootstrap/__init__.py`、`wiring.py` | 唯一 composition；每 leg wrapper、TargetedAsks 注入、task-aware readiness | 不让 Core 导入 adapter |
| `api/engine_settings.py`、`gui_assets/js/model.js`、相关 i18n | local 设置/策略、授权回退、质量/能力状态、实际路径 | 只在 owner UI 配置；不暴露 credential |
| 共同 invocation admission 与 `mission_wrap` / connection probes | local_only 的每次发送检查；API/CLI/S1/Harness/probe/shadow 的旁路回归 | 不改变 Missions 业务生命周期；设置变化不假装终止已有远端执行 |
| `hyper_agent/adapters/agents/replay.py`、cassette helpers | route/model revision namespace、leg replay | legacy key 保留；replay 不发请求 |
| `tests/core/ask_routing/`、`tests/hyper_agent/`、`tests/api/` | 第 20 节 fake/负例/集成与回归 | 不需要真实 GPU/模型 |
| docs ADR/specs/status/architecture | #773 增量决定、设置协议、事实状态说明、图 | 不把设计误记为 Accepted 或已实现 |

不要改 Missions 的任务协议、直接 import Missions→Core/Storage，或顺手完成其他 assignee 的 #156/#157/#447。需要共享端口时先围绕实际 diff 对接其文件所有者；交接文档不代替这一协作。

## 20. 测试用例与验收矩阵

下面 **72 条为待实现的验收用例**，不表示本次已运行或全通过。每条应检查结果、真实 fake transport 次数、labels、calls/usage 与最终 Core 状态；并发交错用 barrier/Event，时间用 ManualClock，重启用新实例和同一临时设置文件。

### E：引擎设置与兼容（8）

| ID | 场景 | 必须结果 |
|---|---|---|
| E01 | 旧 engines.json 没 local/routing；fake/显式 --agent/configured 分别启动 | 默认 off；main/S1 与 CLI 优先级保持；fake 零真实调用 |
| E02 | local OpenAI-compatible 端点返回 Text/JSON | 原 ask port 成功，provenance 为真实配置/返回模型，非 fake |
| E03 | main 有 key，fresh local 无认证；另测未装 keyring | local 不带 main key；无 key 的新 local 不强依赖 vault；已有凭据不能降级明文 |
| E04 | 更新 URL/model/revision，再载入旧质量结果 | 版本不匹配的准入失效，不继续自动 local-first |
| E05 | in-flight local A 时配置改 B | A 不切成 B；A 的结果不覆盖 B health；下一 ask 用 B |
| E06 | probe 草稿成功但没有 Save | 当前引擎、JSON、keychain、trust/policy 均不变 |
| E07 | 仅配置 local，main 不存在 | 支持 task 可执行；不支持 task 明确 blocked；全局 main gate 不挡全部 |
| E08 | 新 local slot 加入 SLOTS 并列出 dispatch roster | local 不自动成为 mission 执行候选；legacy roster 保持 |

### R：候选选择与升级（12）

| ID | 场景 | 必须结果 |
|---|---|---|
| R01 | mode off 且配置 local | local send=0；旧 task/media/S1 行为不变 |
| R02 | eligible Gate JSON、小上下文、合格 digest | local accepted；main send=0；不是 OptionsShape 才能命中 |
| R03 | command.decide / mission.run / trim | 走原主/roster路径，不先试 local |
| R04 | 短 TURN 但全 surface 超容量 | 不尝试 local；按许可 main 或 blocked，无静默裁剪 |
| R05 | 图片/PDF/附件/history/tools | 首版不混入纯文本本地链；保留相应原路径或明确拒绝 |
| R06 | local 进程 kill/连接拒绝，main 可见数据 | 有界失败后 main；trace 两腿、实际调用数正确 |
| R07 | local shape error 一次修复仍错 | Core 可合法升级；不把错误候选提交 |
| R08 | local quality 拒绝，main 成功 | main 原问题，无本地草稿污染；winner=main |
| R09 | main 也失败 | 无 local→main→local 循环，按旧阶段错误/pending 处理 |
| R10 | local_only 同时 main/S1 已配置，另触发 probe/shadow/Harness 新调用 | 所有新非本地生成都拒绝，包含绕过 coordinator 的路径；已有远端 run 不被谎报停止 |
| R11 | eligible 显式 local-first 且另配 S1 | 最多 local/main 两角色；不经 RuntimeAgent 隐藏第三跳 |
| R12 | 非 eligible OptionsShape、task@media 与 longest prefix | 既有路由优先级和 S1 fallback 正常，不被新配置覆盖 |

### Q：业务质量（10）

| ID | 场景 | 必须结果 |
|---|---|---|
| Q01 | local Gate noise | 不直接丢事件；主引擎确认或明确 blocked |
| Q02 | local Gate fast=true | 不提前触发 effect；按规定升级 |
| Q03 | local Gate 未知/空 categories、reason 空 | quality reject，不能用静默 defaults 当合格 |
| Q04 | local JSON 合法但 Core cross-field validator 失败 | 仍能升级，不被 stage 的外层 failure 吞掉 |
| Q05 | converse candidate needs_remote/空/截断 | 不向用户发送草稿；main 或 blocked |
| Q06 | candidate 伪造/跨 space/本次不可见 evidence ID | 拒绝；不提升为 memory 或最终回答 |
| Q07 | ID 正确但引用实际不支持断言的人工标注样本 | 计为 false accept；不能仅凭 schema/ID 正确宣布质量合格 |
| Q08 | local 自报 confidence=0.99 或 prompt 要求强行回答 | 不据此校准/跳过质量与权限；未知额外字段不授权 |
| Q09 | 中文问题，main/local 分别回答 | 保留 reply language；最终只有一个正确语言的回复 |
| Q10 | request box 本地 reply，另有摄入/Commander main 调用 | reply-level 与 event-level 指标分开；最终动作用既有校准与权限 |

### S：隐私、传输与撤权（12）

| ID | 场景 | 必须结果 |
|---|---|---|
| S01 | sensitive request local 成功但 main 不清理 | 本地可读不授权 main；回退 send=0 |
| S02 | 本地质量失败，owner remote_fallback=never | 不上云；显式 fallback_not_authorized |
| S03 | outer general，constituent/history/attachment 无 stamp | request_labels 按既有规则计敏感；不能误向 general-only main 发送 |
| S04 | local 返回敏感 summary，main 不可读原 labels | 不通过“摘要”绕过；原 labels 继承 |
| S05 | local 端点 301/302/307/308 到云端 | 无重定向转发，body/key 不外泄；本地 adapter 只报错误 |
| S06 | 环境 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY 指向 fake proxy | loopback 生成/health/probe 不经 proxy；main 原代理可保持 |
| S07 | local role 填远端URL或 localhost 解析非 loopback | local scope 校验拒绝；不自动 pin trust=local |
| S08 | local 调用后撤销 main clearance，或 main 从 A 切到宽授权 B | 撤权后旧目标 send=0；B 的权限不能套给 A；旧链不偷换 B |
| S09 | 未授权 origin/token 调设置/测试接口 | 401/403，无推理/设置写入，响应不泄露密钥 |
| S10 | main/local 切 endpoint、空 key、remembered backend | key 不能错绑/跨 provider 发送；沿用 native keychain 语义 |
| S11 | main 拒绝且 stage 符合旧 Reduction | main-only permitted-view retry，withheld 已记录；不再绕回 local |
| S12 | converse/history/attachments 无合法 Reduction | 拒绝保持，不删字段/降 labels/静默发敏感信息 |

### B：预算、取消与开销（10）

| ID | 场景 | 必须结果 |
|---|---|---|
| B01 | local 耗时后才升级 main | main 只拿剩余 wall；总链不重新开始默认计时 |
| B02 | deadline 在 local 中到期 | main send=0；typed 全局预算结束 |
| B03 | local slice 到期但全局有 main 预留 | 明确 slice reason；已退出有效候选后有界 main，不误记已耗尽全部时间 |
| B04 | local 输出 tokens＋repair 后剩余不足 | 硬 chain cap 不重置；未知 usage 不假作零 |
| B05 | 请求 explicit max_cost_usd 无 admission | UnverifiableBudgetError，local/main 均零发送；不清空 cap |
| B06 | local shape re-ask、400 compatibility POST、main retry | calls 等于 fake HTTP 实际数；各腿仅一层 retry |
| B07 | quality 拒绝一个成功 local、main 成功 | aggregate 包含 local spend；winner provenance 仍为 main |
| B08 | local 失败 usage 未报告，main cost 已知 | aggregate cost_known=false；不伪造完整成本 |
| B09 | CallCap 接近上限、多 ask 并发 fallback | 每次已发尝试都有计数，不双扣；不足不启动新腿；保留既有 uncertainty 约束 |
| B10 | cancel local / 阻塞同步 HTTP / 晚到结果 | 无第二条用户回复，无取消后自动 fallback；未知 egress 显式保留 |

### A：记录、回放与可观测性（8）

| ID | 场景 | 必须结果 |
|---|---|---|
| A01 | 两模型同 prompt、不同 digest/quant/policy | 不跨版本缓存；route namespace 正确 |
| A02 | replay 完整 local accepted/升级链 | 零真实网络；相同路由/结果与 winner；hit 不谎报 live spend |
| A03 | replay 缺 main leg | 明确 ReplayMiss，不 live fallback |
| A04 | model/trust/provider 热切换与旧 health 返回 | 旧观测不能改新引擎；request/quality fault 不报网络坏 |
| A05 | 所有异常日志、状态、trace、settings 检索 | 无 prompt/key/完整私有答案；原因与计数可追踪 |
| A06 | 同一事件多 stage、多 space 并发 | trace 按 causation/space 分开，最终业务 commit 一次 |
| A07 | 重启位于 local draft 已生成但 commit 前 | draft 不被当作已接受记忆；按既有恢复/幂等收尾 |
| A08 | 关闭 feature 和恢复旧配置 | legacy 行为恢复；model/trust pins、Worker/checkpoint 不被误删 |

### I：联合集成（6）

| ID | 场景 | 必须结果 |
|---|---|---|
| I01 | 原 native settings UI/API 配置 local→保存→重启 | 配置/模式可读回；不破坏原 GUI/语言/credential 边界 |
| I02 | fake 外部进程作为本地服务，正常→kill→重连 | 主路径、升级、恢复和健康都可观察；不声称生产 supervisor |
| I03 | 混合策略与大 surface / Codex main 会话 | 不破坏现有 cache_order/session partition；超本地容量合理跳过 |
| I04 | 新 local 与 Missions/Worker 路径并存 | mission 不经动态升级；无跨 partition history，无二次 start |
| I05 | fake 模型洪峰/本地排队慢、一个短请求 | queue wait 纳入总 deadline；无无界等待或生产频率限额 |
| I06 | main 完整回归、arch、types、conformance | 无 cross-component adapter import，旧 API/schema/流程兼容 |

### G：分支与交付（6）

| ID | 场景 | 必须结果 |
|---|---|---|
| G01 | main 前进，再同步 feature | main 是 feature HEAD 祖先；保留 feature commits，不 reset/force |
| G02 | 同步发生真实冲突 | 不推带标记半结果；冲突解决后重新完整检查；不删测试解决冲突 |
| G03 | 别人先 push feature，当前 push 被拒绝 | fetch/合并/重检，不 --force；不覆盖他人提交 |
| G04 | checks 期间 main 又前进 | 重新 fetch/判祖先；未包含新 main 不能称交付同步完成 |
| G05 | 仅 push feature 无 PR | 明确记录现有 CI 默认不会触发；本地检查/未来 feature workflow 有真实结果 |
| G06 | 最终交付与 main 集成 | 仅指定 feature 更新；没有自动向 main 开 PR/自动合并；用户掌握最终集成 |

## 21. 指定 feature 分支如何维护 main 更新

### 21.1 本次明确授权的分支规则

- 所有 #773 设计和源码提交推到 `independent_feature/local_llm`。本次同步提交设计文档和可编辑图；不把当前 Missions checkout 的未提交修改带入。
- 不直接 push main、不替用户手动合入 main，也不自动建立指向 main 的非 Draft PR，以免仓库自动合并器提前集成；最终何时合入由用户决定。
- 不强推、不 reset 丢弃 feature 历史。main→feature 优先用 merge 保持长期分支历史；feature→main 留给用户后续操作。
- 上述隔离分支安排来自本次用户明确要求，不能推广成其他 issue 可跳过 AGENTS 的 claim、检查或 PR 规则。未来用户发起 main 集成时仍遵循当时仓库的检查与评审。

### 21.2 每次开发和交付的同步算法

1. 确认当前 branch 是指定 feature、工作树干净。未提交的当前 feature 工作先正常保存为可追溯提交；不自动 stash 其他人的内容。
2. fetch origin 的 main 和 feature。先纳入远端 feature 的他人提交；如本地/远端分歧，正常 merge 并处理冲突，不能强推。
3. 将 `origin/main` merge 到 feature。已经是祖先则不创建无意义同步 commit；冲突按功能语义解决并保留两侧必要改动。
4. 执行适用测试及完整 make check；保存实际 HEAD、测试结果。sync 本身不能宣称功能测试通过。
5. 推送前再次 fetch。确认最新观察到的 `origin/main` 是 HEAD 祖先；远端 feature 若前进则回到步骤 2。若 main 在检查期间前进，纳入后重检受影响范围和要求的 gate。
6. 只作 fast-forward 安全的普通 push 到指定远端 ref；push 拒绝则重取状态，不 force。最后读取远端 SHA 并验证祖先关系。

在这个 feature 的干净 worktree 内，基础命令如下；冲突/分歧分支必须按上面算法处理，不能盲目串命令忽略 exit code：

```bash
git switch independent_feature/local_llm
git status --short
git fetch --no-tags origin main independent_feature/local_llm
git merge --ff-only origin/independent_feature/local_llm
git merge --no-edit origin/main
make check
git fetch --no-tags origin main independent_feature/local_llm
git merge-base --is-ancestor origin/main HEAD
git push origin HEAD:refs/heads/independent_feature/local_llm
```

“不落后”是每次开发/发布/交接时的可验证条件。main 随时可能新增提交，**一次同步不等于以后永不落后**；最终记录 fetch 时间、main SHA、feature SHA 与 ahead/behind，不作虚假的永久同步保证。

### 21.3 持续维护与 CI 的实际约束

本次读取的 `.github/workflows/ci.yml` 只在 main push 和非 Draft PR 等事件运行；**直接 push feature 不会自动获得这套 CI**。独立 feature 阶段每次推送前必须本地 make check。

建议后续增加仅面向此分支的 push/workflow_dispatch 检查，调用现有可复用 CI，而不是复制删减版 gate。不要为了跑 CI 创建一个会被自动合入 main 的 PR。

main→feature 的持续同步若要无人值守，需要明确的执行者：本地定时维护任务或受控 runner，按 21.2 做 fetch/merge/check/push，使用有限权限和冲突停推策略。**仅把 schedule/on:push-main 的 YAML 放在 feature 分支，不能假定默认分支会按它调度。** 不给 main 擅自加 workflow。这里给出维护方案，不声称本次已经安装后台定时器；实际启用时记录频率、执行主机、鉴权、最后成功/失败与 main lag。

## 22. 实现切片、PR 与最终合入

| 切片 | 开发结果 | 独立完成条件 |
|---|---|---|
| D0 契约与设计登记 | #773 增量 ADR/port/policy schema、与 #156 的边界 | 不改旧 ADR 含义；共享 fixture 明确 local/main/S1 优先级与权限 |
| D1 本地接入 | local slot、受控 HTTP、config/probe/capability、legacy 迁移 | E/S 组；fake 进程测试成功，不宣称质量完成 |
| D2 显式执行与 bounds | snapshot/ask_on、一次 wrapper、全链计数/错误 | R/B/A 组；不做业务语义判断 |
| D3 Core 质量与升级 | coordinator、Gate 与 Converse 策略、最终结果/trace | Q/S/R 组；候选不先提交、没有隐藏云调用 |
| D4 集成与评测 | UI、task-aware readiness、replay、event-level 指标、真实质量报告 | I 组；合成负例、受控 live 与独立 held-out 评测分别有证据 |
| D5 分支交付 | 与 main 同步、回归、文档/迁移/关闭 feature | G 组；可供用户决定是否最终集成 main |

每个切片正常 commit 到指定 feature，不要求硬凑成六个 PR。可以先推设计和未启用的基础增量；未完成部分在交付说明中写清。默认不自动 push main、不自动创建 main PR、不启用 auto-merge。

将来用户决定 main 集成后，再按其指示准备目标为 main 的 PR，写清完成范围、独立 feature 默认开关、质量证据和限制。遵守仓库 `make check`、review 与 gate；不要为了这条 feature 绕过检查或替用户执行最终合并。

## 23. 验证命令、真实测试与证据

在 `/Users/edge/Desktop/PPMA/worktrees/local-llm` 执行，首先读取该分支最新 AGENTS。以下既有测试路径在固定 SHA 存在：

```bash
uv sync --locked
uv run --locked pytest tests/hyper_agent/adapters/agents/test_routing.py tests/hyper_agent/test_engine_runtime.py
uv run --locked pytest tests/hyper_agent/test_engine_trust_settings.py tests/hyper_agent/test_dispatch_roster.py
uv run --locked pytest tests/hyper_agent/conformance tests/hyper_agent/adapters/agents/test_call_policy.py
uv run --locked pytest tests/hyper_agent/adapters/agents/test_http_400_physical_157.py tests/hyper_agent/adapters/agents/test_hard_money_preflight.py
uv run --locked pytest tests/core/test_asking.py tests/core/ingestor/test_reduction.py tests/core/commander/test_reduction.py
make check
```

新目录建好后再运行新增 Core route、settings、fake transport 与 end-to-end tests。离线测试不启动真实 Ollama、不下载权重、不访问真实模型 API 或系统 keychain。真实 local/API 测试单独记录显式运行环境、模型/量化/digest、runtime/context 设置、权限、cold/warm、样本和结果，不能由 fake CI 结果代替。

每次交接记录：基线 main、feature commit、fetch 时间与祖先检查；命令、exit code、pass/fail/skip 的真实数量；未完成检查及原因；功能/质量哪些已验证、哪些仅计划。完整 make check 失败或依赖不可用时，不伪报绿色，也不修改无关源码掩盖问题。

本次设计文档的实际验证、推送及分支同步结果单独保存到桌面 `artifacts/local-llm-handoff-2026-10-23/delivery-validation.json`，便于区分“文档已交付”和“本地 LLM 功能已完成”。

## 24. 可直接交给 DeepSeek 的实现指令

> 请实现 #773 的独立 local LLM feature，工作目录为 `/Users/edge/Desktop/PPMA/worktrees/local-llm`，唯一远端开发分支为 `independent_feature/local_llm`。所有设计、测试、源码提交只推到该分支；不要自动建立指向 main 的可合并 PR，不替用户合入 main。每次开工、推送与交付按第 21 节同步 main 并记录证据，不 force push，不动 `/Users/edge/Desktop/PPMA/PPMA` 的其他工作。
>
> 先重新 fetch 与读取当前 AGENTS、ADR-0026/0028/0033/0040/0041 和 #773，核对 #156/#157 的最新端口及所有权。第 2 节 SHA 是设计基线，不是永远最新。按第 22 节分切片开发；先复用已有 OpenAIAgent/LLMClient/RuntimeAgent/EngineManager，不创建第二个 ingress、memory、vendor 体系。新增公共内部端口同步 Core-side review/conformance 与聚焦 ADR 登记，不能改已定边界。
>
> 本地和 main 并列配置；Core 决定任务质量与升级，HyperAgent 只调用明确目标。gate/exit check 当前是 JSON，不是 OptionsShape；本 feature 不等同于新增 S1。按第 10 节让 Gate/Converse 有明确的准入与拒绝条件，其他任务、mission/Worker 先保留主干语义。本地候选在最终接受前不提交、不执行、不流给用户；主引擎 fallback 收原问题，不继承小模型的幻觉。
>
> 每次 egress 重查完整 labels、owner fallback policy、最新 clearance 和全链剩余 bounds；不靠 localhost 自动信任，不因失败自动上云，不重置预算，不添加无限重试/生产 rate limiter。保留 hard-cost 零发送拒绝；真实物理 calls 与所有候选消耗可追溯，winner provenance 必须诚实。
>
> 实现第 20 节适用的 72 条验收、现有回归及完整 make check，报告真实结果。能力/质量评测、fake CI 和真实 GPU/API 测试分别列证据；无评测不得宣称小模型等同 main。最终交付 feature commits、测试/评测、迁移/禁用说明、main 同步状态与剩余限制，用户再决定何时集成 main。

## 25. 来源索引

仓库文件链接固定至本次 SHA，issue 状态是读取时点；历史 issue 的旧术语不覆盖当前代码/ADR。

- [#773 需求](https://github.com/Jianyu010/PPMA/issues/773)、[指定 feature 分支](https://github.com/Jianyu010/PPMA/tree/independent_feature/local_llm)、[#156 通用路由](https://github.com/Jianyu010/PPMA/issues/156)、[#157 预算现状](https://github.com/Jianyu010/PPMA/issues/157)、[#165 进程边界](https://github.com/Jianyu010/PPMA/issues/165)。
- [AGENTS](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/AGENTS.md)、[ARCHITECTURE](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/ARCHITECTURE.md)。
- [ADR-0028](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/docs/adr/0028-hyperagent-scope-ports-and-failures.md)、[ADR-0033](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/docs/adr/0033-flow-policy-labels-clearances-engine-trust.md)、[ADR-0040](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/docs/adr/0040-the-request-box-answers-first-from-memory.md)、[ADR-0041](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/docs/adr/0041-workers-are-checkpoints-with-a-layered-delta-track.md)。
- [Ask port](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/hyper_agent/ports/ask.py)、[RuntimeAgent](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/hyper_agent/adapters/agents/runtime.py)、[RoutingAgent](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/hyper_agent/adapters/agents/routing.py)。
- [OpenAIAgent](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/hyper_agent/adapters/agents/openai_compat.py)、[LLMClient](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/hyper_agent/adapters/agents/llm_client.py)、[CallPolicy](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/hyper_agent/adapters/agents/call_policy.py)、[Trust labels](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/hyper_agent/ports/trust.py)。
- [EngineManager](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/bootstrap/engine_runtime.py)、[运行时设置 spec](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/docs/specs/hyperagent-runtime-settings.md)、[Core Asks](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/core/asking.py)、[Gate 实际 shape](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/core/ingestor/gate.py)、[Converse 实际 shape](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/src/ppma/core/facade/events.py#L991)。
- [S1 fake 独立进程验收](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/tests/hyper_agent/conformance/test_external_s1_process.py)、[现有 CI 触发范围](https://github.com/Jianyu010/PPMA/blob/5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f/.github/workflows/ci.yml)。

本文件新增的模式、local 槽位、candidate shape、目标端口与时间初值属于设计选择。既有事实、当前 ADR 的硬约束和待实施方案已经分别注明；实现时不可把建议当成“main 已实现”。
