# PPMA Local LLM：独立 Feature 设计与开发交接文档

日期：**2026-10-23**（Asia/Shanghai）　负责人：**BESTTOOLBOX**　实现接收方：**DeepSeek**

关联：[#773](https://github.com/Jianyu010/PPMA/issues/773)。唯一交付分支：**`independent_feature/local_llm`**。本次产物是设计和实现交接；功能尚待开发，下面的接口、默认值和测试矩阵不得表述为 main 已经具备的能力。

## 1. 要实现的功能与结论

**本地模型接入、local/API 引擎选择、技术失败回退和路由控制条，都放在 HyperAgent。Core 继续通过现有 `Agent.ask(AskRequest)` 使用模型，不新增 Core 路由协调器，不要求 Core 指定模型或读取 slider。**

用户通过一个可拖动的“路由严谨度”控制条调整 API 使用倾向：**最左 0 只走本地，最右 100 只走 API，中间越靠右，越多请求交给 API。** 这影响引擎选择，不改变记忆、业务动作的审核标准，也不承诺 API 一定回答正确。

这是独立 feature，默认关闭，可单独回退。复用现有 ask、OpenAI-compatible client、引擎设置、clearance、预算和测试体系。开启后，普通 ask 在 local 与 API 两个 peer 中选择；关闭时完整保留既有 main/S1/task-media 路径。Missions/Workers 的执行协议不纳入本次重构，端点模式的出站约束仍不能被它们绕过。

1. **职责明确。** Core 决定问什么、提供哪些上下文、如何审核和提交；HyperAgent 决定这次 ask 用哪个引擎、如何发送及技术失败时能否换引擎。
2. **端点严格。** 0 时本地无法处理就明确失败/等待，绝不上 API；100 时只发 API，不试本地、S1 或 CLI。中间位置才允许有界 local→API 技术回退。
3. **质量与格式分开。** 格式、截断、能力和传输检查在 HyperAgent；事实正确性、记忆冲突、业务目标是否满足仍在 Core。不能把合法 JSON 或模型自报 confidence 当作质量证明。
4. **一个最终回答。** 本地技术失败的草稿不提交、不执行、不流给用户；API 接收原问题，所有已花开销保留。

交付分两步：先完成 HyperAgent 的 peer 接入、控制条、确定性选择与技术回退；再完成固定模型/任务的质量评测与中间位置的准入调优。#773 提到的“内容质量不足自动请 API 帮忙”，如需在线语义判断，必须以 Core 定义的任务契约/现有审核信号另行实现；第一步不能宣称已经解决所有合法但错误的回答。

**本次修订（2026-10-23）：** 替换上一版 Core-owned router 的实现方案，取消新增 `core/ask_routing/`、`TargetedAsks` 及 local 专用对话 candidate shape 的要求，并加入用户指定的连续控制条。下文按此版本实现，不沿用旧版的 Core 协调器设计。

## 2. 核查基线与当前分支事实

| 项目 | 本次核查结果 |
|---|---|
| 远端仓库 | [Jianyu010/PPMA](https://github.com/Jianyu010/PPMA) |
| 设计分析 main | **`5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f`**；2026-10-23 16:50:16 +08:00，合并 #1294；Git fetch 与 GitHub ref 读取一致 |
| 首次交付同步 | **`a6f7211b68dc4958e47d68e3630aae6e073f66c2`**，合并 #1075；原交付时已合入 feature |
| 本次修订初次同步 | **`a1d4a9ba207d1aabd28eb201586c01bd0e6a830d`**，合并 #1306；新增 dashboard、CI/版本/设置和摄入修复，已合入 feature |
| 本次修订分析与同步 | **`0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd`**，合并 #1297；交付检查期间 main 新增 JiuwenSwarm A2A 引擎、设置与 UI，已合入并重新核查。ADR-0028/0033 职责边界不变；本地/API router 不接管 A2A。源码索引固定到本行 SHA；最终远端状态见验证记录 |
| 最后交付同步 | **`1a5a12c6801122f257b323243ca736cbc086a2eb`**，合并 #1327；仅更新 JiuwenSwarm 的计划/状态文档，产品代码与上述已测试基线相同。已合入 feature；保留源码索引固定到 0a7a5b5e |
| 指定分支 | [independent_feature/local_llm](https://github.com/Jianyu010/PPMA/tree/independent_feature/local_llm) |
| 初次检查 | 约 17:55，feature 与远端 main 同 SHA；`main...feature` 为 **0 / 0**；不存在历史落后 |
| 原 checkout | `/Users/edge/Desktop/PPMA/PPMA`；当时在 `fix/1030-input-settles-and-drain-survives`，有 Missions 未提交修改；本 feature 不切换、不 reset、不提交这些内容 |
| 独立开发目录 | `/Users/edge/Desktop/PPMA/worktrees/local-llm`；同一个 Git 仓库的独立 worktree，追踪指定 feature 分支 |
| 桌面交接文档 | `/Users/edge/Desktop/PPMA/2026-10-23_PPMA_Local_LLM开发交接文档.md` |
| 分支内文档 | `docs/plans/2026-10-23-local-llm-development-handoff.md`；与桌面正文同步 |
| 参考与验证 | 桌面 `artifacts/local-llm-handoff-2026-10-23/` 保存固定源码、issue 取证、图和实际检查记录；不把这些快照当开发工作树 |

“最新 main”仅指本次固定时点。实现者开工、推送、交付前必须重新 fetch 并核对第 21 节的同步条件，不能继续把这个 SHA 当作永远最新。

## 3. #773 与相邻 issue：复用什么，不重做什么

#773 本次重新读取仍 Open，分配给 BESTTOOLBOX，标签含 area/hyper-agent；正文要求本地与 API 并列接入，并评估任务质量。用户补充要求增加 0=本地、100=API 的控制条。下表相邻 issue 状态来自首次设计取证，开工仍需重新读取；它们不是已实现证明。

| Issue / 已有工作 | 核查状态 | 对本 feature 的约束 |
|---|---|---|
| #156 routing/fallback/health/lifecycle | Open；lh913137941 | 与本 feature 重叠；在 HyperAgent 复用/扩展既有路由与 wrapper，不另造 Core router 或领取对方 issue |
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
| ADR-0008，经 ADR-0026 修订 | 使用现有 Agent.ask；本地模型运行在独立服务；供应商实现位于 HyperAgent adapters；bootstrap 组装 |
| ADR-0026 | Runtime ingress 仍按消息类型分 lane；Core 的既有阶段提出语义问题，不增加消息入口模型 |
| ADR-0028 §1/4/7 | HyperAgent 负责任务/媒体路由、引擎适配、格式和调用管理；Core 保留 framing、上下文选择、语义审核、校准和提交。local LLM→API LLM 的同一 ask 技术回退不等同于 System-1→System-2 业务升级 |
| ADR-0028 §2/3/6/9 | MVP 不增加 Core 目标调用端口；复用 Agent/AskRequest/AskAnswer 和 Task 注册表。若实现确需修改共享端口，同提交完成 Core-side review 与 conformance；每腿只用一层 transport retry |
| ADR-0028 Amendment 1 | 不新增每引擎/每空间请求频率限额；并发与预算有界不等于 rate limit |
| ADR-0033 | slider 不授予数据权限。每次发送重查完整 labels 与目标 clearance；不因“更严谨”而把未授权材料送 API |
| ADR-0033 的 main reduction 实现 | permitted view 只由既有 Core renderer 生成；首版中间位置不准入有 Reduction/自主业务重问的阶段，避免回退链相乘 |
| ADR-0040 | request box 的 reply、摄入和动作决定仍分别存在；slider 作用于各次 ask，不能用回复本地命中率代表整个事件零 API |
| ADR-0041 | 不在运行中的 Worker 中途切换引擎；不跨 engine/model/trust partition 复用 transcript |
| AGENTS invariants 3–7/9–12 | Core 唯一业务 commit；不跨层导入；保留 provenance 与校准；离线 CI 不调用真实模型 |

**本文件不是新 Accepted ADR。** Router 放在 HyperAgent 是遵从现有边界，不需要重议 ADR-0028。local 槽位、控制条设置是待实施的内部配置增量，按现有 settings 协议和评审规则登记；只有确实改变共享契约、边界或不变量时才需要相应 ADR/修订，不把一个新 Core 端口作为开工前提。ADR 中 proposed 的 dispatch 难度方案不自动变成普通 ask 的语义分类权限。

## 5. 最新 main 已有的能力与代码落点

以下路径相对产品仓库。行号以第 2 节“本次修订分析与同步”的 SHA 为准。

| 文件 | 已存在的能力 | 本 feature 应补什么 |
|---|---|---|
| `hyper_agent/ports/ask.py` | AskRequest/AskAnswer、JSON/Text/Options shape、labels/history/tools/budget | 主接口保持；Core 不传模型名、slot 或 slider；不新增 TargetedAsks |
| `hyper_agent/adapters/agents/openai_compat.py` | OpenAIAgent，JSON mode、严格校验、最多一次 shape re-ask；不支持直接 PDF transport | 本地 OpenAI-compatible 服务继续用它；禁止另写简陋 HTTP chat 客户端绕过校验 |
| `hyper_agent/adapters/agents/llm_client.py` | POST `/chat/completions`、`json_object`、无重定向、8 MiB 响应界限、可选参数 400 兼容重发及计数 | 本地传输须明确绕过环境代理；兼容重发/shape 重问计入预算和真实 calls |
| `hyper_agent/adapters/agents/routing.py` | task@media、exact task、最长 dotted prefix、default 的确定性映射 | 在 HyperAgent 扩展 slider 选择；feature=off 保留原优先级；不把它说成已有质量 router |
| `hyper_agent/adapters/agents/runtime.py` | main/system1 热切换；OptionsShape 选择 S1；S1 对部分错误回退 main；健康结果防旧请求覆盖新配置 | local/API binding 与路由留在 HyperAgent；开启后不通过 legacy S1/CLI 形成第三跳 |
| `bootstrap/engine_runtime.py` | main/system1 的设置、URL 校验、keychain、provider trust/secret、health/probe/roster；已新增 jiuwenswarm-a2a 与 KEYED_KINDS | local 独立配置和版本；兼容已有 openai/CLI/A2A remembered、a2a_attested 与 trust，不能用旧枚举覆盖新 main |
| `hyper_agent/ports/settings.py`、`api/engine_settings.py` | 内部设置协议和 owner-only loopback API | additive local/settings policy；所有读写/测试继续用相同身份与 Origin 检查 |
| `core/asking.py` | Asks 构造/打 labels、Core Pydantic 校验、Cost、NotCleared 后的一次 permitted-view retry | 首版保持既有调用；不注入路由器、不替它吞掉业务校验失败 |
| `core/ingestor/gate.py`、`answers.py` | **GateAnswer 是 JSON**：digest/noise、categories、reason、fast | 中间位置先走 API；独立评测后再准入。不在 HyperAgent 判断 digest/noise 的业务含义 |
| `core/commander/exit_check.py` | **ExitAnswer 是 JSON**；已使用 exit slice；失败有既有 keep/recheck 语义 | 先保留 main 路径，评估后再准入；不要按旧 issue 把它误当 OptionsShape |
| `core/facade/events.py:991` | converse.reply 是 TextShape，读取 external surface；用户原话按 SENSITIVE 打标 | 沿用同一 TextShape/framing；受测的小上下文可做首批中间位置准入；不增加 local candidate shape |
| `bootstrap/__init__.py:695` | CallPolicy/Capped/Tally 包装；configured engine 每槽位 retry；`engine_ready` 目前只看 main 是否配置 | 注入一个实现 Agent 的 HyperAgent router；每腿经过 wrapper；仅配置 local 不能被 main-only gate 永久挡住 |
| `hyper_agent/adapters/agents/replay.py` | 请求内容/labels/history 作为 key；预算/deadline 不在 key；已有 S1 版本隔离 key | 本地模型/量化/路由策略需新的隔离 namespace，防止缓存让升级测试假成功 |
| `tests/hyper_agent/conformance/` | fake HTTP server、独立进程 kill/reattach、形状/失败/计数测试 | 复用 fake server 扩展 local/hybrid 组合，不让 CI 依赖 GPU/Ollama |

不要使用本机原 checkout 的未合并 Missions 修改作为“main 已实现”的依据，也不要为了本 feature 顺手合入该工作分支。

## 6. 架构与流程图

英文 Mermaid 流程图；可编辑 `.mmd` 与本段保持一致。**路由和 slider 策略都在 HyperAgent 框内，Core 只保留原 ask 与审核/commit。**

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
  request["Core Stage\nExisting Labelled AskRequest"]
  slider["Owner Slider\n0 = Local Only / 100 = API Only"]
  subgraph ha["HyperAgent"]
    policy["Engine Router\nSlider / Task Profile / Size / Capability"]
    target{"Selected Target?"}
    localguard["Local Guard\nCapacity / Clearance / Remaining Bounds"]
    local["Local LLM Server\nOriginal Task and Answer Shape"]
    valid{"Technical Result Valid?\nShape / Completeness"}
    fallback{"0 < Slider < 100\nand API Send Permitted?"}
    apiguard["API Guard\nFresh Mode / Clearance / Budget"]
    api["Configured API Engine\nOriginal Request"]
    blocked["Explicit Block / Failure\nNo Endpoint Rule Bypass"]
    accepted["One Returned Answer\nActual Winner / Attempt Trace"]
    legacy["Feature Off\nExisting Main / S1 / Media Routing"]
  end
  review["Core\nExisting Semantic Review / Commit"]

  request --> policy
  slider -. Saved Policy .-> policy
  policy --> target
  target -- Local --> localguard --> local --> valid
  target -- API --> apiguard
  target -- Off --> legacy
  localguard -. Unavailable / Too Large .-> fallback
  local -. Typed Failure .-> fallback
  valid -- Yes --> accepted
  valid -- No --> fallback
  fallback -- Yes --> apiguard --> api --> accepted
  fallback -- No --> blocked
  apiguard -. Denied .-> blocked
  legacy --> accepted
  accepted --> review
```

图中 Technical Result Valid 仅指请求的格式、完整性等技术契约，不表示事实已验证。业务语义在 Core 原路径处理，不从该节点调用 Core 新增的路由协调器。feature=off 才走 legacy S1/CLI；启用时普通 ask 仅 local/API 两目标，不引入路由 LLM 预读全部材料。

## 7. 控制条的产品语义与范围

控制条建议显示“路由严谨度”，两端清楚标注“仅本地”和“仅 API”，说明文字为“越靠右，越倾向使用 API”。刻度 0–100，键盘可调；0/25/50/75/100 是便于操作的定位点，不是五套独立模型。

| 状态 / 位置 | 路由行为 | 失败或缺配置 |
|---|---|---|
| feature 关闭，默认 | 原 main/S1/task-media/CLI 路径完整保留；slider 不生效 | 与 main 当前行为一致 |
| 0：仅本地 | 所有进入普通 ask router 的请求选择 local；不按内容另选 API | 能力/容量/clearance 不足就 typed failure/pending；API send=0 |
| 1–99：混合 | 用第 10 节的确定性阈值选 local/API；越靠右，本地集合单调缩小 | 选 local 后遇技术失败，可在剩余预算与许可内回退 API；不反向循环 |
| 100：仅 API | 所有普通 ask 选择 API；local/S1/CLI send=0 | API 未配置、不是 HTTP API、失败或未授权时明确失败，不偷换本地 |

**API 目标必须是用户配置的 OpenAI-compatible HTTP API。** 首版可复用 main 的 kind=openai 配置，不另写供应商体系；如果当前 main 是 CLI，混合/API 模式需要用户先配置 API，不能把 CLI 显示成 API。仅本地可在完全没配置 API 时运行。local 与 API 是独立 binding、凭据和 trust；local role 不自动等于 trust=local。同一个 endpoint/model 不得伪装成两个不同候选；UI 展示实际目标身份，HTTP 本身不是本地/云端的证明。

最新 main 已提供 `jiuwenswarm-a2a`。它是委派 Agent 后端，不能因为也走 HTTP 就冒充这里的 LLM API；开启 router 时若 main 为 A2A，按 API 目标未配置处理。off 时完整保留其设置、attestation、Agent Card health、probe、凭据和 roster；扩展 local/slider 不删除或重写这些新字段。

“全走本地/API”约束的是目标选择，不保证任意模型能处理所有输入。缺少图片、PDF、tools 或足够窗口时，端点模式明确失败，不能偷偷跨端点。Missions/Workers 的工具执行、sandbox、会话生命周期仍按原协议；不能把控制条解释为本次已实现通用离线 mission。共享发送边界在 0 阻止新的非本地推理，在 100 阻止新的本地/S1/CLI 推理；无法满足端点约束的新 Harness 调用明确 blocked。中间位置普通 ask router 不接管独立 Harness 的引擎 roster，统计要分开。

首版包括：local attach、API peer、控制条保存/恢复、可解释路由、能力/版本准入、技术回退、权限、预算、记录和质量评测。首版不负责下载权重、安装驱动、supervisor、训练小模型、自动检测所有语义错误、Worker 中途换模型。它们不能作为假定已完成的前提。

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

### 9.1 local 槽位与 slider 配置

在现有 main/system1 旁增加 local，kind 先只允许 openai；API role 绑定到 kind=openai 的 main。旧配置不含 routing 时默认关闭。保留 `--profile fake` 全离线与显式 `--agent` 的现有优先级；只有 owner 明确启用路由时才启用 slider。旧 engines.json 不能无意改变显式 CLI 选择。

建议 typed 设置（拟新增，当前 main 尚不接受）：

```json
{
  "routing": {
    "enabled": false,
    "strictness": 100,
    "policy_version": "<config-revision>",
    "local_profile_revision": "<evaluated-profile-id>"
  }
}
```

`strictness` 必须是 0–100 的严格整数，布尔值、小数、越界值、NaN、字符串均拒绝，不能静默 clamp 或强转。首次开关默认 off、保留值 100；首次开启时根据该位置验证目标配置。本地/API 模式从数值推导，**不再维护可能与控制条冲突的 mode 或 remote_fallback 开关**。owner 保存 1–99 表示允许该策略选择 API，以及本地技术失败后的 API 回退；0 明确撤销后续 API 发送许可，100 明确撤销后续 local 发送许可。权限与预算仍独立成立。

拖动只修改 UI draft，不在每个 pointermove 写文件或发 probe；Save 后一次原子保存并应用。失败时回显已保存值；取消/刷新不会把未保存值应用到服务。键盘/屏幕阅读器具备 label、min/max/current value。UI 不显示“提高到 100 保证正确率 100%”。

owner-only 设置 API 复用现有 token、loopback Host/Origin 与 no-store；可添加静态 `/_local/engines/routing` GET/PUT（放在 `{slot}` 前）。响应返回 saved value、policy revision、local/API readiness 与非秘密状态，不返回 key/prompt/草稿回答。模型输出不能修改 slider 或 trust。

路由内部的受版本管理配置还包括：任务 profile、完整上下文/输出预留、能力、local 时间 slice、API 最小剩余时间。local slice 建议初值 8 秒、API 预留 10 秒、local transport max_attempts=1；这些是待评测工程初值，不是 ADR 或实测 SLA。预算不足时以真实剩余量为准。

### 9.2 连通、能力、质量分别记录

- **连通**：GET /models 或 synthetic probe 成功，只证明接口可达。
- **能力**：受控测试 Text/JSON/Options、窗口、截断、physical counts；不使用用户材料。local 不支持某项输入就拒绝/跳过，不能丢字段后再发。
- **质量 profile**：固定 model/runtime/量化、task framing/schema 与路由版本的评测结果。更换上述任一条件，中间位置的旧准入/profile 失效；0 是 owner 强制本地选择，不冒充该任务已经通过质量准入。

当前 LLMClient 使用 json_object，不能当成服务端强制 JSON Schema；PPMA 仍执行请求 schema 校验。Ollama 的窗口需服务端部署匹配；完整序列化输入（instructions/question/context/history/模板）加输出预留都计入容量，不只看用户句子长度。

### 9.3 一次 ask 的快照与最新撤权

HyperAgent 固定这次 ask 的 saved slider、profile、local/API provider/model/config generation；中途拖动不把请求切成另一模型的两半。每次实际发送仍检查最新端点模式与 clearance：local 尚未回退时 owner 保存 0，后续 API send 必须为 0；保存 100 后不再启动新的 local。中间位置的新阈值用于下一 ask，不在运行中的请求里来回跳。

最新权限必须属于快照中的同一 provider。API 从 A 改到 B，不能把 B 的宽权限套给旧 A；A 授权无法确认就阻止下一发送，不能偷换 B。已经发出的调用可能完成，改 slider 不能谎称已终止远端 GPU/CLI；晚到结果依原取消/会话规则处理。

## 10. HyperAgent Router 如何使用“严谨度”

### 10.1 先处理端点，再处理技术选择

1. feature=off：调用原 legacy agent，不改变 S1、媒体或 CLI 路由。
2. strictness=0：只选 local；不执行“太难所以发 API”的分支。未满足能力/容量/权限时明确失败。
3. strictness=100：只选 API；local 调用为 0；不通过 legacy RuntimeAgent.ask 偷走 S1/CLI。
4. 1–99：检查受测任务 profile，再按可解释阈值选 local/API。无 profile、能力不匹配或完整输入超本地容量，选 API；API 也无权读取则 blocked。

### 10.2 中间位置的单调阈值

第一版用确定性规则，不增加一个理解业务内容的 router LLM。由固定 profile 给出 task 的基准需求，结合完整输入占本地窗口比例等技术因素，得到 `d`（0–100，越大越不适合本地）。示意：`d = max(task_floor, input_pressure)`；不支持的能力直接排除 local，不塞进一个模糊分数。

当 `0 < strictness < 100`，且任务已有合格 profile、local 技术条件满足时，**`d <= 100 - strictness` 选择 local，否则选择 API**。例如同一请求 d=40：slider=25 时 local，75 时 API；0/100 永远按端点规则执行。task_floor、input_pressure 的具体映射从固定评测得到并随版本保存，不能把示意常数说成实测难度或概率。

对同一 request、模型/profile、配置和健康快照，slider 越靠右，本地候选集合必须是前一个位置的子集；不使用随机比例抽签。系统负载、模型更换或请求变化可能改变后续决策，因此单调性测试固定这些条件。

这是工程上的本地适配度估计，**不判断场地变更真假、记忆是否冲突或任务是否已经完成**。不在 HyperAgent 建领域关键词词表，不读取 Storage/surface API，不向 Core 索要模型名。没有可靠 tokenizer/受测上界时保守排除自动 local；不能用裁剪 history/surface 或降低 labels 提高适配分。

### 10.3 初始任务策略

| task | 中间位置第一版 | 0 / 100 |
|---|---|---|
| converse.reply | 优先评测小而完整的 TextShape 请求；通过 profile 才允许自动 local | 沿用原 TextShape/framing；端点只选指定目标，技术约束仍执行 |
| ingest.gate | 初始 API；完成关键事件召回与漏摄入评测后才加入 profile | GateAnswer 仍 JSON；HyperAgent 不按 digest/noise/fast 内容决定业务正确性 |
| command.exit_check | 初始 API，后续单独评测 | ExitAnswer 仍 JSON，不冒充 System-1 |
| ingest.extract/intake/jurisdiction/trim 与 batch/burst | 初始 API | 本地端点可选择支持的 local；原 Core 校验/失败策略继续生效 |
| command.decide | 初始 API，不用“输出短”证明适合本地 | local 输出仍 calibrated=false；Core 校准、holder、flow、effect policy 不变 |
| OptionsShape | 无独立受测 profile 先 API；开启 feature 时不暗调 S1 | 由目标适配器明确支持该 shape；不把 LLM 自报概率标为 calibrated |
| mission.run / Worker | 不加入普通 ask 的动态回退链 | 由独立 Harness 处理；端点 admission 不满足就 blocked，不重放执行效果 |

任务是否“影响业务”不改变 HyperAgent 的归属；profile 的上线标准依据 Core 任务契约/评测制定。0 强制选 local 也不能覆盖 hard capability/clearance/budget，不能绕过 Core。

### 10.4 回答质量不足：本版能做什么

HyperAgent 可因超时、服务退出、请求 schema 不符或截断触发技术回退。对于格式合法但事实错误的答案，仍由 Core 原审核处理；**首版不承诺自动发现并上 API**，也不改 converse 为 local-only JSON candidate。两个目标接收相同语义的 AskRequest、任务 framing 和 answer shape。

保留 Core 的职责不表示当前每个任务都已有语义判错器；现有 converse 路径不能替 router 自动识别所有幻觉。没有可信在线质量信号时，按评测/profile 保守选择 API，不能把“交给 Core”当成已经实现内容质量兜底。

#773 第二步如要求逐条回答的语义升级，需要先明确哪个 Core 任务能产生可信的“需进一步推理”信号、如何保持全链预算与幂等；Core 决定是否提出进一步问题，HyperAgent 仍执行引擎选择。新增 task/shape/port 必须按 ADR-0028 评审，不能在 adapter prompt 加业务裁判。model confidence、API 的同意、引用 ID 存在都不能单独充当真值。

一个 user.request 可能同时产生 reply、摄入和 Commander ask；slider 分别作用于这些调用。指标分开统计 reply-level、普通 ask 和完整 event，包括独立 Harness 消耗。converse 当前携带 SENSITIVE 和完整 surface，短句不等于小请求或可上云。

## 11. 内部接线：一个 Agent，路由封装在 HyperAgent

### 11.1 Core 的依赖保持不变

Core 继续调用现有 `Agent.ask(request) -> AskAnswer`。不新增 TargetedAsks、Core snapshot/ask_on 调用、`core/ask_routing/`、local 专用 prompt/shape 或 slider 参数。Core/Asks 不知道本地还是 API，结果 provenance 和原 Cost 按既有路径使用。

### 11.2 HyperAgent 内部组合

先检查 #156 是否提供等价实现；优先复用 `routing.py` 与 RuntimeAgent 的 binding/health 机制。若需拆文件，可新增 `hyper_agent/adapters/agents/local_router.py`（实现 Agent），以及纯 policy helper；这些都是 adapter 内部实现，不是 Core 的新端口。

建议组合：`Tally → LocalApiRouter → selected engine leg → CallPolicy/Capped/Cleared → engine adapter`。准确的现有 wrapper 次序以 bootstrap 为准，关键是每次真实发送都经过 clearance、模式和预算 admission，每腿一层 retry，整个 ask 只汇总一次。不能把全路由链再包一层可重试 CallPolicy，导致 local→API 整链被重新播放。

binding 快照、选择器、剩余预算和 attempt observer 在 HyperAgent/组装内部。Core 不调用 `_invoke` 或 bootstrap，adapter 不 import Core 的 GateAnswer/Pydantic 类；它只校验 request.shape 的通用 schema。API 目标必须直接指向已验证的 API binding，不能调用 legacy agent 后被 S1/CLI 再次改路。

### 11.3 不修改业务契约来迁就路由

同一 ask 在两个目标使用相同 task、instructions/question、context/history、labels 和 answer shape；只允许缩短剩余预算、设置更严格 deadline 及既有引擎格式渲染。local 修复对话和候选答案不进入 API 的原始业务问题。

运行轨迹先走 HyperAgent 内部 observer/现有可观测性通道；最终 AskAnswer 使用现有 provenance/Usage/calls。若现有字段确实无法满足一个必须跨组件传递的新语义，列出最小端口 diff 并同步 review/conformance；不默认新增一个让 Core 选模型的接口。

## 12. 一次 logical ask 的完整算法

1. Core 原 stage 构造带 labels 的 AskRequest；Agent 指向 bootstrap 注入的 HyperAgent router。
2. HyperAgent 读取 saved enabled/strictness 与模型/profile/binding 快照。off 委托原 legacy；on 启动覆盖整条链的 wall budget，与绝对 deadline 取严格值。
3. 按 0/100 端点或中间阈值选目标。0 不因缺能力转 API；100 不试 local。中间位置无合格 profile/超容量就直接 API，保留可解释 reason。
4. 发送前重查最新端点限制、该 provider 的 clearance、请求完整 labels、能力和剩余预算；禁止静默改问题或裁剪。
5. 选 local 时，使用有界 slice 调用现有适配器；只检查 request.shape、截断等通用技术契约。技术合格就返回原 AskAnswer，由 Core 原审核继续处理。
6. local 技术失败时，仅在最初和最新 saved 策略仍允许混合回退、API 配置有效且预算/clearance 满足时调用 API；0 与 100 均不跨端点兜底。
7. API 收原始语义请求，只拿剩余时间/调用预算。API 失败终止，不再跳 local。不同目标最多 local、API 两个，repair/transport retry 计入实际次数。
8. 合并所有可报告 calls/usage；provenance 始终是实际回答者。内部 trace 记录 selected/skip/failure/reason，不把技术成功标成业务真值。
9. Core 原路径解析、审核并 commit；Core 额外的 typed/cross-field/业务拒绝不被 HA 捕获后偷偷换模型。保留原 pending/owed/failure 语义。
10. cancel 下传，晚到草稿不交回用户；usage 不确定显式记录，不后台并跑另一个候选。无 hedging、无限自纠错或整链重试。

一次 Agent.ask 不等于一个完整 Core trigger。首版中间位置只准入无 Reduction/无自主业务重问的任务；其他任务选 API。这样原 Core permitted-view retry 仍只在 API 路径发生，不形成 local→API→local→API。后续扩大准入前必须单独解决跨 ask 的 retry affinity/总预算，不能悄悄添加 Core router。

## 13. 技术回退与端点约束矩阵

| 选中目标 / 结果 | 0：本地 | 1–99：混合 | 100：API |
|---|---|---|---|
| local 不可用/超窗口/不支持输入 | 本地失败或 blocked，API=0 | 可直接 API，仍查权限/预算 | 不调用 local |
| local 连接失败/超时/服务退出 | 明确失败，API=0 | 本地 slice 内结束后可 API | 不适用 |
| local AnswerShapeError，含一次 repair 后仍错/截断 | 明确失败，API=0 | 可 API，保留失败开销 | 不适用 |
| local 技术合格但业务内容错误 | 交 Core 原审核，不谎称正确 | 同左；HA 不新增语义升级 | 不适用 |
| API 失败/未配置/目标是 CLI | 不调用 API | 明确失败，不反向跳 local | 明确失败，local/S1/CLI=0 |
| 目标 NotCleared | 不降标签；typed refusal | 仅可按 owner 策略考虑另一个已授权 API；不转发给未清理目标 | typed refusal；沿用合法 Core Reduction |
| 全链预算耗尽/无法验证显式硬成本 | 零新增发送 | 零新增发送 | 零新增发送 |
| 用户 cancel 或保存新的端点限制 | 阻止不允许的新发送 | 最新 0 禁 API、最新 100 禁 local | 同样重查最新限制 |
| 非法请求/未注册 Task/坏 attachment ref | typed failure | 不盲目转发坏输入碰运气 | typed failure |

业务质量拒绝不伪装成技术错误；JSON parse/schema 属 HyperAgent，Core 的 Pydantic cross-field/语义检查仍属 Core。对本地环境代理、redirect 或凭据错误，不能靠换云端目标绕过本地安全约束。

与既有 Reduction 组合时，HyperAgent 不生成 permitted view。首版自动 local 的任务不得已有该业务重问；其余仅走 API，Core 按原规则记录 withheld 并重问。端点 0 下的重问仍只能 local，不能因拒绝自动获得 API 许可。不把两次 Core ask 虚报成一条已共享预算的路由链。

## 14. 隐私、本地传输与凭据

1. 调用 `request_labels` 计算 context、instructions/question 的 outer stamp、attachments、history 的并集；None 不当 general。每个目标都经过自身 ClearedAgent。
2. 数据已进入 local 后，其输出和 reason 继承来源 labels；不能把模型摘要当作脱敏数据送 API。技术 fallback 不发送本地草稿。
3. local HTTP client 明确不使用 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY` 等环境代理；以受控 transport factory 复用当前 NoRedirect 和响应界限。main 的代理设置不受影响。
4. 默认优先使用 `127.0.0.1`/`[::1]`；若支持 localhost，解析结果和实际连接不得逃到非 loopback。local scope 不接受任意主机、重定向或含账号/查询的 URL。
5. localhost 上的代理云服务仍可能外发；trust pin 和部署确认保留，不把地址检查当作模型地理位置证明。
6. keychain 按 slot/provider endpoint 隔离；不能把 main API key 复制到 local，或把本地 token 发 main。settings、日志、trace/cassette 的 metadata 不记录 credential。
7. 正常日志只记 task、role、engine fingerprint、reason code、耗时/计数；诊断不打印 prompt/surface、完整模型回答、原始 HTTP error body。
8. 本 feature 不新增模型从网络自行拉取 refs 的能力。既有 ref/material loading 的 provenance 与 label 检查必须保留。

## 15. 预算、计数、成本与取消

### 15.1 全链预算

`global_expiry = min(logical_start + effective_max_seconds, request.deadline)`；用 monotonic 时钟执行 wall bound，绝对 UTC deadline 用来校验。local 冷启动、queue wait、shape repair、400 兼容重发、retry backoff、通用技术校验都属于同一逻辑 ask。每个物理发送前计算 remaining，不能每个 role 重新取默认 120 秒。

`max_tokens` 保留既有单次输出上界语义。可选 owner 路由预算 `max_total_output_tokens` 是新的内部全链设置，缺省不承诺硬总 token cap；它需要区分**沿用的单次输出上界**与本 feature 的**全链总输出约束**。若对用户承诺全链 cap，就维护累计生成 tokens 和 remaining；reasoning/repair 也计入。usage 缺失时不能假设花了零 token 后给 main 全额；对硬总 cap 无法证明剩余额度则停止。不要静默重定义当前 AskBudget 已有字段，新增 chain accounting 通过内部协议登记。

显式 `max_cost_usd` 保持当前 B3 规则：无真实可验证 admission 则零 egress 拒绝。local 的 API 不收费不等于 PPMA 已证明 hard cost 能被支持；首版不以 cost=0 的假数据绕过它。未声明美元硬 cap 的普通推理仍可按原机制运行，报告已知/未知金额。

### 15.2 不放大重试或吞掉失败开销

- 每个 engine leg 只有一层 CallPolicy。local 可使用 max_attempts=1 的策略；不要让本地先跑完默认五次 retry 再重新给 main 一整套时间。
- 目前客户端可能因可选预算参数 HTTP 400 物理重发；shape 也可能重问一次。按真实 completion.calls / InferenceError.calls 累计，不能把一次 ask 恒当一个 POST。
- CallCap 仍是测试/take 的 call budget，不是生产 rate limiter；local/main 所有真实发送必须被其统计，且避免 router 与 engine 两层各扣一次。
- 现有 cap 对 shape re-ask/compat resend 的边界要在组合测试中真实验证；不能宣称新 router 自动提供 #157 尚缺的每次物理调用权威美元 admission。
- local 在 repair/截断/shape failure 前可能已花 tokens；最终只保留 API 的 Usage 会低估开销。成功/失败的已报告部分都累加，不知道的部分保留 unknown。

### 15.3 最终 answer 与 attempt trace

最终 provenance 指向实际 winner，保持 LLM calibrated=false。另有至多两个目标的 bounded attempt trace：attempt ID、role、engine/model/config revision、status/reason、known calls、reported usage、unknown usage、耗时；不能把赢家 model 写成 local+main 的虚构模型。

总 calls 加上失败尝试；总 tokens/美元只汇总可报告部分。现有 Usage 没有 token_known 字段，因此内部 observer/owner 状态明确保留 unknown，不能把其数字默认值说成精确总量。任何 constituent cost 不知时，aggregate cost_known=false；不能让最终 API 的已知价格掩盖本地失败的未知使用量。返回 AskAnswer.calls 和 Usage 的已报告总量供原 Core Cost.plus 一次累加；tally 不再次重复计算各腿。winner 的 provenance 与总量口径分开说明，Core 不新增 trace 依赖；trace 不充当业务状态库。

HTTP 通过 to_thread 的同步网络实现不能仅凭 asyncio CancelledError 宣称远端 GPU 已停止。需要 socket timeout/可取消连接实现或明确保留 in-flight unknown；不得取消本地 Future 后继续把其晚到结果交给调用方。因为首版不使用 tools/mission effects，失败回退不自动重放外部动作；这一限制不能在后续工具扩展时被遗忘。

## 16. 状态保存、恢复与可观测性

| 内容 | 所有者 / 存放 | 约束 |
|---|---|---|
| local/main/S1、routing.enabled 与 strictness | 现有 EngineManager 的 engines.json 控制面 | 原子保存、默认 off、slider 范围校验、无密钥；不由模型改写 |
| credentials | 既有 OS native keychain | endpoint 绑定；probe 不持久化 draft key |
| capability/profile 与质量准入版本 | settings 的非秘密元数据/评测文件 | 绑定 model digest、runtime/prompt/schema；模型变更使旧质量准入失效 |
| in-flight routing session | 内存冻结 binding + deadline/attempt trace | 不保存可恢复 vendor session；重启不盲目重放两条回答 |
| 最终业务决定与原 cost/model basis | 原 Core stage → commit | 沿用现有 schema 与因果关系；Core 不因 slider 新增独立状态库 |
| 路由选择/端点阻断/attempt trace | HyperAgent 内部 observer 与 owner 诊断状态 | 按 causation/trace ID 关联，bounded、无 prompt/key；不直接写业务 Storage |
| usage/health/circuit 状态 | 现有 tally/EngineManager 扩展 | 只将 engine 故障标坏，privacy/schema/request 错误分开；不写无限 heartbeat |
| 评测材料 | 人工批准的脱敏或合成 corpus 与 results | 真实数据不随便提交仓库；cassettes 不是可公开日志 |

PPMA 重启先恢复原来的 owed intake/wake/dispatch 语义；router 只恢复设置，不持久化“此 local draft 已经成功”然后发第二个回复。模型计算可能重复，业务提交按原幂等规则处理；不承诺跨崩溃 exactly-once 推理。

至少展示：routing mode、local 连通/能力/质量状态、saved slider、每 task local selected/returned/skip/fallback/blocked、按原因的失败、目标与事件级远端调用量、calls/tokens/cache、warm/cold p50/p95、unknown usage。业务质量差不能显示为“网络断开”；`GET /models` 成功不能冲掉刚发生的生成失败。

slider=0 或仅配置本地时，修正 bootstrap 现有 main-only `engine_ready`：这个无参数布尔值只表示当前模式至少有候选可用，不证明每个 task 都可执行。精确能力/配置/clearance 检查仍在 HyperAgent 每次 ask 内完成，不给 Core/Runtime 新增 task→模型查询端口。缺引擎按既有恢复等待，单个请求能力/权限不足保持 typed request failure；纯机械提交仍按既有无模型路径运行。

## 17. Record/replay、S1 与 Missions 的兼容

1. feature=off 时现有 cassette identity、selected slot、model trust、S1 fallback 和错误语义保持兼容。
2. feature=on 增加 routing namespace：saved strictness、policy/profile version、role、provider identity fingerprint、model revision/digest、量化/runtime/capability version，以及原 request key。不能 local A 与 main B 只因内容相同就命中同一记录。
3. 推荐按 engine leg record/replay，在 HyperAgent 重演 slider/技术路由，Core 原审核照常运行；全链 record 另存策略版本和安全 trace。replay 不访问真实本地/云端、不静默 live fallback；缺 leg 则明确 ReplayMiss。
4. cache token 未报告用 None/unknown；本地慢或无费用不等于命中了缓存。不要破坏 main 的 append-only prompt layout 或 Codex session partition。
5. mission.run 不进入普通 ask 的动态 local→API 链；如既有 AskHarness 共享该 Agent 引用，按注册 Task 交回已有 mission delegate，并执行同一端点 admission，不能递归再走 router。`EngineManager._dispatch_base` 目前遍历 KEYED_KINDS（openai 与 jiuwenswarm-a2a）；扩展 SLOTS 时显式排除 local，保留现有 A2A/CLI roster，不能把 local 自动变成 mission 执行体。
6. Worker 按 engine/model/trust generation 分区；保留 ADR-0041 的 reset/owed/review 行为。禁止运行到一半无感换模型继续工具执行。

## 18. 质量评测与控制条调优

合法 JSON 和 smoke test 只证明技术连通。为中间位置建立版本固定的任务 corpus/profile，先离线合成，再经授权评估真实脱敏样本。slider 改的是模型使用倾向；不会把一个不合格模型调成合格，也不修改 Core 校准、动作阈值或 trust。

| 测试集 | 内容与判断方法 |
|---|---|
| Gate | 噪声/应 digest、否定、更正、多个事实和低频重要事件；真值标注，特别测漏摄入；未过门槛不准入中间位置 |
| Converse | 可回答/缺信息/冲突过期信息/跨条目推理；人工检查支持性、幻觉和漏项，保持原 TextShape |
| 技术能力 | Text/JSON/Options、长输入、Unicode、截断、错误模型、服务重启/OOM；不能据此替代语义真值 |
| Slider | 固定请求集分别跑 0/25/50/75/100，验证端点、单调性、位置保存与 selection reason |
| Privacy / Event | labels、热撤权、代理与 redirect；同一事件 reply/intake/Commander/Harness 的总 calls 和出站目标 |

至少比较 API-only、local-only、多个中间位置。API 不是 oracle；人类/可执行真值独立标注，冻结 prompt/schema/model/profile，用 held-out 集。报告不同位置的 local 比例、API 比例、技术 fallback 比例、业务错误/漏摄入、cold/warm p50/p95、calls/tokens/cache、known/unknown 成本与事件总开销。

建议初始质量门槛需在评测前约定：权限负例零绕过，重要事件不能被系统性漏掉，converse 错误率不超过约定容差。报告样本量与不确定性，不用十个例子的零错误宣称 100% 正确。格式合法但答错的样本计为 false accept，不能说 router 已经发现它；失败的 task profile 不在中间位置自动本地化。0 仍是用户强制本地模式，状态明确显示质量尚未准入，不悄悄改走 API。

上线：off 回归→显式 probe→固定质量评测/profile→owner 保存位置→观察→调优。shadow 默认关闭、独立授权/预算与 clearance；本 feature 不接管 #160 的训练。#773 的逐回答语义升级如未实现，交付必须列为剩余范围，不能用离线 profile 或“更靠右”宣称已完成。

## 19. 文件级实现清单

所有新名字是建议；若最新 main/#156 已有同义模块则复用。**生产路由不新增 Core 模块或模型目标端口。**

| 文件 | 开发内容 | 边界 |
|---|---|---|
| `hyper_agent/adapters/agents/routing.py` / NEW `local_router.py` 与 policy helper | 实现 Agent、slider 阈值、冻结 binding、端点模式、技术回退、全链 bounds/trace | 不 import Core/Storage；不判断业务事实，不改任务 prompt |
| `hyper_agent/adapters/agents/runtime.py` | local/API binding 的内部选择与 generation health；off 保留 main/S1 | 不能让 API-only 偷走 S1/CLI；不公开 Core ask_on |
| `hyper_agent/ports/settings.py` | additive local slot、enabled/strictness、profile/readiness typed view | 缺字段默认 off；共享契约改动按 ADR-0028 review/conformance |
| `hyper_agent/adapters/agents/llm_client.py` / transport helper | local proxy bypass、NoRedirect/响应界限/物理计数 | 复用当前 client，不重写云端，不放宽预算 |
| `bootstrap/engine_runtime.py` | local 配置/secret/trust、slider 原子保存、probe/profile、local 排除 roster | API role 必须 kind=openai；不把 CLI 伪装为 API |
| `bootstrap/__init__.py`、`wiring.py` | 注入一个 Agent router，每腿 wrapper、按目标能力 readiness | Core 仍只接 Agent；避免整链重试或双计数 |
| `api/engine_settings.py`、`gui_assets/js/model.js`、i18n | 控制条 draft/save、端点标签、键盘/读屏、配置/状态 | owner-only、no-store；不因拖动自动生成/保存，模型无配置权 |
| 共同 invocation admission、mission_wrap、probe/shadow | 每次发送重查最新 0/100 限制和 clearance | 不改变 Missions 生命周期；无法满足端点模式就 blocked |
| `hyper_agent/adapters/agents/replay.py`、cassette helpers | slider/profile/模型 namespace 与 leg replay | off 保留旧 key；replay 不访问真实模型 |
| `tests/hyper_agent/`、`tests/api/`、相关 GUI tests | 第 20 节路由/slider/权限/预算/组合用例 | fake transport，端点按真实发送次数验证 |
| `tests/core/test_asking.py` 与现有摄入/Commander 集成 | 验证原 framing/shape/业务审核/commit 不变 | 不新增 tests/core/ask_routing 或业务路由实现 |
| docs/specs/status/architecture | slider 设置、真实完成范围、图与评测 | 不改 Accepted ADR 的含义；未实现不记成事实 |

`core/asking.py`、Gate/Converse prompt、committer 等首版不因 router 改写。若发现为了 slider 必须新增 Core→模型目标依赖，应回到内部组合方案排查；确有共享边界变更再列最小 diff，而非照旧版建立 Core coordinator。不顺手领取 #156/#157/#447，不修改 Missions 未提交工作。

## 20. 测试用例与验收矩阵

下面 **72 条是待实现的验收用例**，不是本次已执行的新模型/router 测试。检查实际 fake transport 次数、目标/labels/calls/usage、saved policy 与 Core 最终状态；并发用 barrier/Event，时间用 ManualClock，恢复用新实例和临时设置文件。

### E：引擎设置与兼容（8）

| ID | 场景 | 必须结果 |
|---|---|---|
| E01 | 旧文件无 routing/local；fake/显式 --agent/configured 启动 | 默认 off；main/S1/媒体/CLI 优先级不变；fake 零真实调用 |
| E02 | local 返回原 Text/JSON/Options | 原 ask port 正确，provenance 为实际模型；LLM calibrated=false |
| E03 | main 有 key，fresh local 免 key；未装 keyring | 不复制 main key；免 key local 可用；既有凭据不降为明文 |
| E04 | URL/model/量化/runtime/schema/profile 更换 | 中间位置旧质量准入失效；0 不冒充已受测 |
| E05 | in-flight local A 后改 B/slider | 原 ask 不拼接 B；旧 health 不覆盖 B；下一 ask 用新配置 |
| E06 | probe 或 slider draft 变化但不 Save | 文件/引擎/keychain/trust/saved slider 不变，零自动推理 |
| E07 | 只有 local；另测 main 是 CLI / jiuwenswarm-a2a / 重复 local 目标 | 0 可用支持的 local；中间/100 不冒充有效 API，有明确 setup 状态 |
| E08 | 新增 local slot 后列 roster，切回 A2A | local 不自动加入 mission；A2A attestation/remembered/roster 与 off 行为保持 |

### R：控制条与路由（12）

| ID | 场景 | 必须结果 |
|---|---|---|
| R01 | feature off，各 slider 值 | local=0；完整 legacy 行为不变 |
| R02 | slider=0，本地成功；API/S1/CLI 另已配置 | 只调用 local；其余 send=0，不按任务 floor 改走 API |
| R03 | slider=0，本地不可用/超窗/不支持输入/shape 失败 | 明确失败/blocked；API=0，不能“太难就上云” |
| R04 | slider=100，local/S1/CLI 均可用 | 仅 API；原 framing/shape/labels 完整，local/S1/CLI=0 |
| R05 | slider=100，API 失败/缺失/未授权 | typed failure；local=0，无反向兜底 |
| R06 | 固定 request/profile/health，遍历 1–99 | 阈值确定、位置越右 local 集合单调缩小，无随机抽签 |
| R07 | 中间位置 local 连接失败/shape repair 后仍错 | 合法 API 技术回退，最多两目标，计入失败 spend |
| R08 | 中间位置无 profile/完整 surface 超窗/能力不支持 | 按策略直接 API 或 blocked，无裁剪/降标签 |
| R09 | local→API 后 API 也失败 | 无 API→local 循环，原 pending/error 语义保持 |
| R10 | 0/100 下另走 probe/shadow/Harness 新发送 | 0 无非本地生成；100 无 local/S1/CLI 生成；不谎报旧 run 已停止 |
| R11 | 开启 feature，OptionsShape 与 S1 并存 | 选 local/API 直接 binding；不经 RuntimeAgent.ask 隐藏第三跳 |
| R12 | 关闭 feature，task@media/exact/prefix/default | 原路由优先级与 S1 fallback 完整恢复 |

### Q：质量与 Core 边界（10）

| ID | 场景 | 必须结果 |
|---|---|---|
| Q01 | task 无合格 profile，如未评测 Gate | 中间位置 API；0 可强制 local，但不标成质量合格 |
| Q02 | Gate 合法 noise/fast 内容 | HA 不读取其业务含义改路/触发效果；Core 原策略决定行为 |
| Q03 | JsonShape enum/required/type 不符 | HA 通用 schema failure；中间可 API，0 不能 API |
| Q04 | schema 合法但 Core cross-field/语义拒绝 | 原 Core 拒绝/失败策略；HA 不捕获后秘密升级，不提交坏候选 |
| Q05 | converse 在 local/API 使用原 TextShape/framing | 不新增 candidate shape、claims 或 needs_remote prompt；语言与 labels 保留 |
| Q06 | 已知事实错误/伪造引用的标注样本 | 评测记错，不谎称 schema 已证明事实；profile 门槛据真值判断 |
| Q07 | slider 从 25 到 75/100 | 只改变目标选择，不修改 Core 校准、effect threshold 或事实标准 |
| Q08 | 模型自报 confidence=0.99/请求修改 slider | 不能自授信任、改设置、标 calibrated 或跳过审核 |
| Q09 | 中文请求、local 失败后 API 成功 | 只发一个最终回答，正确语言；草稿不先流给用户 |
| Q10 | 一个事件多 stage，部分本地部分 API/Harness | reply/ask/event 指标分开；动作审核与 commit 沿原路径 |

### S：隐私、撤权与设置（12）

| ID | 场景 | 必须结果 |
|---|---|---|
| S01 | slider=100 但 API 无 sensitive clearance | API=0；位置不是授权，typed refusal |
| S02 | local 阶段后 owner 保存 0 | 下一 API 发送=0；旧策略快照不能覆盖撤回 |
| S03 | outer general，context/history/attachment 未 stamp | 完整并集按既有敏感规则检查，不发 general-only API |
| S04 | 本地生成敏感摘要，API 不可读原材料 | 不以摘要洗 labels；fallback 原 request，未授权 send=0 |
| S05 | local 301/302/307/308 到外网 | 不跟 redirect，body/key 不外泄 |
| S06 | HTTP_PROXY/HTTPS_PROXY/ALL_PROXY 指向 fake proxy | local 生成/health/probe 绕 proxy；API 原代理保持 |
| S07 | local scope 远端 URL/localhost 解析非 loopback | scope 校验拒绝，不自动 trust=local |
| S08 | API A 切宽授权 B，或撤销 A clearance | B 权限不能套 A，旧链不偷换 B，未授权 send=0 |
| S09 | 未授权 origin/token 或 slider=-1/101/NaN/字符串/布尔值/小数 | 拒绝，无状态写入/推理；不静默 clamp 或强转 |
| S10 | endpoint/key/remembered backend 变更 | 凭据按 provider 隔离；空 key/免 key 语义保持 |
| S11 | 已有 Reduction 阶段的 main 拒绝 | 中间位置不自动 local，保留原 permitted-view/withheld，不四跳 |
| S12 | local 尚未发送时保存 100；无合法 Reduction 的请求 | 新 local send=0；敏感内容不裁剪/降标签，失败明确 |

### B：预算、取消与开销（10）

| ID | 场景 | 必须结果 |
|---|---|---|
| B01 | local 耗时后 API 技术回退 | API 只拿剩余 wall，整链不重置计时 |
| B02 | 总 deadline 在 local 中到期 | API send=0，typed 全局预算结束 |
| B03 | local slice 到期、全链仍有 API 预留 | 区分 slice 与总耗尽，有界回退且无晚到草稿输出 |
| B04 | repair/推理消耗与可选硬总 token cap | 不静默改 max_tokens 语义；unknown 时不假作零余额消耗 |
| B05 | 显式 max_cost_usd 无真实 admission | UnverifiableBudgetError，两个目标零发送，不清空 cap |
| B06 | shape re-ask、400 compat POST、API retry | calls 等于 fake HTTP 次数；每腿一层 retry，整链不重试 |
| B07 | local shape 失败已有 usage，API 成功 | 合计已报告 local+API；winner 仅 API，原 Core Cost 一次累加 |
| B08 | local 失败 usage 不知，API 金额已知 | 内部 unknown、aggregate cost_known=false；不假完整账单 |
| B09 | CallCap 临界、并发 fallback | 不双扣，不足不发新腿；保留物理调用 uncertainty 约束 |
| B10 | cancel/阻塞 HTTP/晚到结果 | 无取消后自动 API、无第二回复，in-flight unknown 保留 |

### A：记录、UI 与可观测性（8）

| ID | 场景 | 必须结果 |
|---|---|---|
| A01 | 同 prompt，不同 slider/profile/model/digest | namespace 隔离，不跨版本错误命中 |
| A02 | replay local 成功/技术回退/API-only | 零真实网络，路由与 winner 可解释，hit 不谎报 live spend |
| A03 | replay 缺 API leg | ReplayMiss，无 live fallback |
| A04 | 模型/trust 热切换，旧请求返回 | 旧 health 不污染新 binding，schema/request fault 不算断网 |
| A05 | 日志/状态/trace/settings 检索 | 无 key/prompt/完整私有答案；saved value 与 reason 可追踪 |
| A06 | 多 space/stage 与 slider 保存并发 | trace 因果隔离；每 ask 快照一致，最新端点限制优先 |
| A07 | slider draft/Save 失败/成功/重启/键盘/读屏 | draft 不应用；原子成功后恢复 saved value，失败不误显已生效 |
| A08 | feature 关闭/恢复旧配置/调用中保存 0或100 | legacy 恢复且 pins/Worker 不误删；新发送遵守端点，旧 run 状态诚实 |

### I：集成（6）

| ID | 场景 | 必须结果 |
|---|---|---|
| I01 | owner UI 拖动→保存→重启→发请求 | saved slider 与实际目标一致；端点标签、语言、credential 边界正确 |
| I02 | fake 本地进程正常→kill→重连，不同 slider | 0 不 API，中间可回退，100 不 local；不声称生产 supervisor |
| I03 | 大 surface/Codex/A2A main/off 路径 | 开启时 API target 校验；关闭时 cache/session/A2A attestation 与委派能力不变 |
| I04 | local/slider 与 Missions/Worker 并存 | 不中途换模型/重放效果；端点守卫不被独立 Harness 绕过 |
| I05 | 本地排队慢/短 deadline/并发请求 | queue 纳入总 deadline，无无限等待/生产 rate limit |
| I06 | 完整回归/arch/types/conformance | Core 仍只依赖 Agent；无 Core router/adapter import，旧契约兼容 |

### G：分支与交付（6）

| ID | 场景 | 必须结果 |
|---|---|---|
| G01 | main 前进，再同步 feature | main 为 feature 祖先，保留 feature commits，不 reset/force |
| G02 | main merge 真冲突 | 解决后重检，无标记/删测试/半结果推送 |
| G03 | 远端 feature 被别人推进 | fetch/正常合并/重检，不强推覆盖 |
| G04 | checks 期间 main 又前进 | 重新 fetch/判祖先并纳入，没同步不能称最新交付 |
| G05 | 仅 push feature；另比较非 main-base PR 的 CI | push 无自动该套 gate；最新规则的 non-main PR 只有 tier1，不冒称 merge-gate |
| G06 | 最终交付与 main 集成 | 只更新指定 feature；不自动向 main 开 PR/合并，用户决定最终集成 |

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

最新 main 的 #1298/#1300 已支持 **base 不是 main 的非 Draft PR 只跑 tier1 check/hygiene**，不会获得 merge-gate 或被自动 merger 合并；这与直接 push feature 不触发 CI 是两回事。将来若按用户要求拆子分支 PR，可目标设为此 feature 并遵守 maintainer 集成规则；本次不自动创建 PR。另一方案是此分支专用 push/workflow_dispatch，复用现有 CI；不要为了跑 CI 创建一个会被自动合入 main 的 PR。

main→feature 的持续同步若要无人值守，需要明确的执行者：本地定时维护任务或受控 runner，按 21.2 做 fetch/merge/check/push，使用有限权限和冲突停推策略。**仅把 schedule/on:push-main 的 YAML 放在 feature 分支，不能假定默认分支会按它调度。** 不给 main 擅自加 workflow。这里给出维护方案，不声称本次已经安装后台定时器；实际启用时记录频率、执行主机、鉴权、最后成功/失败与 main lag。

## 22. 实现切片、PR 与最终合入

| 切片 | 开发结果 | 完成条件 |
|---|---|---|
| D0 边界与配置 | HyperAgent-owned router、slider schema、与 #156 的复用点 | Core 保持 Agent；0/100 语义、API target、旧配置默认明确 |
| D1 本地 peer 接入 | local slot、HTTP、secret/trust/probe/capability | E/S 组；fake 进程成功，不宣称质量完成 |
| D2 Router 与技术回退 | HA 内部阈值/快照/端点 admission/剩余 bounds/计数 | R/B/A 组；无 Core coordinator、隐形 S1/CLI 或整链重试 |
| D3 控制条 UI/API | draft/save、owner 授权、0–100 校验、恢复/键盘/状态 | A/I/S 组；实际发送符合 saved value，不按拖动自动生成 |
| D4 质量评测与 profile | 固定任务 corpus、多个位置对比、受测准入 | Q 组；列清 false accept 与在线语义升级尚未实现的范围 |
| D5 分支交付 | main 同步、完整回归、设置迁移/禁用说明 | G 组；由用户决定是否集成 main |

每个切片正常 commit 到指定 feature，不要求六个 PR；可先提交默认关闭的基础增量。源码/测试/设计只 push 指定分支，不自动 push main、建 main PR 或 auto-merge。

如后续决定实现逐回答的语义升级，单独列切片：Core 定义可信的任务质量/进一步推理契约，HyperAgent 继续执行引擎选择；评审 task/port 与 conformance，不能把业务裁判塞进本版 router。将来用户发起 main 集成后，按当时 AGENTS/ADR 的检查、review 与 gate 准备 PR，用户掌握最终集成时间。

## 23. 验证命令、真实测试与证据

在 `/Users/edge/Desktop/PPMA/worktrees/local-llm` 执行，首先读取该分支最新 AGENTS。以下既有测试路径在固定 SHA 存在：

```bash
uv sync --locked
uv run --locked pytest tests/hyper_agent/adapters/agents/test_routing.py tests/hyper_agent/test_engine_runtime.py
uv run --locked pytest tests/hyper_agent/test_engine_trust_settings.py tests/hyper_agent/test_dispatch_roster.py
uv run --locked pytest tests/hyper_agent/test_engine_runtime_a2a.py tests/hyper_agent/adapters/agents/test_jiuwenswarm_agent.py
uv run --locked pytest tests/hyper_agent/conformance tests/hyper_agent/adapters/agents/test_call_policy.py
uv run --locked pytest tests/hyper_agent/adapters/agents/test_http_400_physical_157.py tests/hyper_agent/adapters/agents/test_hard_money_preflight.py
uv run --locked pytest tests/core/test_asking.py tests/core/ingestor/test_reduction.py tests/core/commander/test_reduction.py
make check
```

新模块建好后运行新增 HyperAgent router/slider、settings、fake transport 与 end-to-end tests；Core 运行既有业务回归，不建立 Core route 测试目录。离线测试不启动真实 Ollama、不下载权重、不访问真实模型 API 或系统 keychain。真实 local/API 测试单独记录显式运行环境、模型/量化/digest、runtime/context 设置、权限、cold/warm、样本和结果，不能由 fake CI 结果代替。

每次交接记录：基线 main、feature commit、fetch 时间与祖先检查；命令、exit code、pass/fail/skip 的真实数量；未完成检查及原因；功能/质量哪些已验证、哪些仅计划。完整 make check 失败或依赖不可用时，不伪报绿色，也不修改无关源码掩盖问题。

本次设计文档的实际验证、推送及分支同步结果单独保存到桌面 `artifacts/local-llm-handoff-2026-10-23/delivery-validation.json`，便于区分“文档已交付”和“本地 LLM 功能已完成”。

## 24. 可直接交给 DeepSeek 的实现指令

> 实现 #773 独立 local LLM feature。目录 `/Users/edge/Desktop/PPMA/worktrees/local-llm`，唯一远端开发分支 `independent_feature/local_llm`。设计/测试/源码只推此分支，不自动建 main PR/合入 main；按第 21 节每次开工/推送/交付同步 main 并记录，不 force，不动原 Missions checkout。
>
> 重新读取当前 AGENTS、ADR-0026/0028/0033/0040/0041、#773 和 #156/#157；第 2 节 SHA 仅为固定基线。复用 OpenAIAgent/LLMClient/RuntimeAgent/EngineManager。**本地接入、引擎路由、slider 与技术回退在 HyperAgent；Core 继续现有 Agent.ask。不要新增 core/ask_routing、TargetedAsks、让 Core 指定 slot，或 local 专用 converse candidate shape。** 共享端口确需修改时同步 review/conformance，不重议已定边界。
>
> 用户要求一根 0–100 控制条：0=仅本地，100=仅 API，中间越右越倾向 API。off 保留 legacy；on 不暗调 S1/CLI。API role 必须是真正配置的 HTTP API，不把 CLI 标成 API。0 失败不得 API，100 失败不得 local；1–99 才有最多 local→API 的技术回退。支持范围/权限/预算不足明确失败，不静默改端点。按第 9/10 节实现 saved/draft、确定性阈值与固定条件下单调性。
>
> 两目标接收相同任务问题/shape/上下文/labels；HA 只校验通用技术契约，不判断事实、memory 冲突或业务目标。Core 原审核/校准/提交继续；格式合法但错答无法由 MVP 保证自动升级，需诚实列为限制，后续以 Core 定义的任务契约单独设计。
>
> 每次 egress 重查最新端点限制、完整 labels、同 provider 的 clearance 与全链剩余 bounds。保存 0 后不得新发 API，保存 100 后不得新发 local/S1/CLI；独立 Harness/probe/shadow 不得绕过。保留 hard-cost 零发送、no proxy/redirect 泄漏、一层 retry、真实 physical counts 与 unknown usage；winner provenance 诚实，Core 不新增路由 trace 依赖。
>
> 实现第 20 节 72 条适用验收、既有回归与完整 make check；fake CI、真实 local/API、固定任务质量与多个 slider 位置的评测分别列证据。不用 API 当真值，不承诺 slider=100 就一定正确。交付 feature commits、测试/质量、迁移/关闭、main 同步与未完成语义升级范围，由用户决定何时集成 main。

## 25. 来源索引

仓库文件链接固定至本次 SHA，issue 状态是读取时点；历史 issue 的旧术语不覆盖当前代码/ADR。

- [#773 需求](https://github.com/Jianyu010/PPMA/issues/773)、[指定 feature 分支](https://github.com/Jianyu010/PPMA/tree/independent_feature/local_llm)、[#156 通用路由](https://github.com/Jianyu010/PPMA/issues/156)、[#157 预算现状](https://github.com/Jianyu010/PPMA/issues/157)、[#165 进程边界](https://github.com/Jianyu010/PPMA/issues/165)。
- [AGENTS](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/AGENTS.md)、[ARCHITECTURE](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/ARCHITECTURE.md)。
- [ADR-0028](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/adr/0028-hyperagent-scope-ports-and-failures.md)、[ADR-0033](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/adr/0033-flow-policy-labels-clearances-engine-trust.md)、[ADR-0040](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/adr/0040-the-request-box-answers-first-from-memory.md)、[ADR-0041](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/adr/0041-workers-are-checkpoints-with-a-layered-delta-track.md)。
- [Ask port](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/ports/ask.py)、[RuntimeAgent](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/runtime.py)、[RoutingAgent](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/routing.py)。
- [OpenAIAgent](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/openai_compat.py)、[LLMClient](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/llm_client.py)、[CallPolicy](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/call_policy.py)、[Trust labels](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/ports/trust.py)。
- [EngineManager](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/bootstrap/engine_runtime.py)、[运行时设置 spec](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/specs/hyperagent-runtime-settings.md)、[Core Asks](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/core/asking.py)、[Gate 实际 shape](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/core/ingestor/gate.py)、[Converse 实际 shape](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/core/facade/events.py#L991)。
- [S1 fake 独立进程验收](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/tests/hyper_agent/conformance/test_external_s1_process.py)、[现有 CI 触发范围](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/.github/workflows/ci.yml)。

本文件的 local 槽位、slider 设置、HyperAgent 内部选择器/profile 与时间初值是待实施设计；不新增 Core router/目标端口/candidate shape。既有事实、ADR 约束、待开发功能和质量缺口分别注明，不能把建议当作 main 已实现。
