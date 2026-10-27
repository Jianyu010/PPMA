# PPMA Local LLM：独立 Feature 设计与开发交接文档

> 2026-10-27 更新：当前约束见 [ADR-0048](../adr/0048-optional-local-model-task-routing.md)。交互总时限为 120 秒，100 为仅 API；首批本地范围是回复、筛选、提取。下文的 30 秒、两端均兜底和 converse-only 为历史设计，不覆盖当前记录。

日期：**2026-10-23**（Asia/Shanghai）　负责人：**BESTTOOLBOX**　实现接收方：**DeepSeek**

关联：[#773](https://github.com/Jianyu010/PPMA/issues/773)。唯一交付分支：**`independent_feature/local_llm`**。本次产物是设计和实现交接；功能尚待开发，下面的接口、默认值和测试矩阵不得表述为 main 已经具备的能力。

## 1. 最新需求与本版结论

**本地模型可选；HyperAgent 负责 local/API 路由、影子运行与有界切换；Core 负责问题、上下文、任务质量判据和业务提交。不新增 Core 路由协调器。** 本文件是实现交接，功能、安装器、真实质量和节省效果均未实现或实测。

用户于 2026-10-23 明确确认以下新语义，覆盖旧版“严格两端”和“单向回退”的设计：

1. **控制条 0=本地优先，100=API 优先，两端均允许失败切换。** slider 是偏好，不是数据授权或断网开关。未部署 local 时正常只用 API，不能要求先安装模型。
2. **本地是 API 的通信兜底，API 是本地的质量兜底。** API 连接/服务不可用时可改 local；本地技术失败或质量不足时可改 API。一次前台请求最多两个目标、最多切换一次，不能循环。两边都不合格时明确失败/澄清，不能捡回已判错的答案。
3. **评分主要从实际 API 请求的本地影子运行积累。** 同一输入同时产生 API 答案和本地候选，比较关键结论、约束、证据和任务完成情况；API 对齐是弱参考，不是绝对正确率。独立验证案例、用户纠错与执行反馈校验这种参考的可靠性。
4. **正常路由兼顾 API 费用与延迟。** 本地稍慢可接受；交互回答从服务端接受请求到返回/明确失败共用最多 **30 秒**，队列、两目标调用、修复、检查都计入。30 秒不是每个模型各有 30 秒，也不是下载或后台 mission 的期限。
5. **本地部署为可跳过的产品流程。** 检测硬件→推荐最多三个候选→用户选择→安装运行时/下载模型→启动→技术与延迟验证→接入路由。支持连接现有服务；不因打开设置自动下载模型。

本文保留现有 `Agent.ask(AskRequest)` 作为业务调用入口，给出影子比较、质量反馈与安装控制面的拟新增契约。涉及共享端口的实现仍须按 ADR-0028 完成 Core review 与 conformance；不修改 Accepted ADR，不把拟议接口写成 main 已有能力。

本次是设计更新，不能因此关闭 #773。真正交付需要完成可选部署、双向回退、30 秒约束、影子数据闭环和至少一个明确支持任务的质量反馈测试；未具备通用语义验证时，仍不能宣传能发现所有“流畅但答错”的输出。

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

#773 本次重新读取仍 Open，分配给 BESTTOOLBOX，标签含 area/hyper-agent；正文要求本地与 API 并列接入，并评估任务质量。用户最新确认控制条两端是偏好、可双向故障切换、交互最多30秒、本地安装可选。下表相邻 issue 状态来自首次设计取证，开工仍需重新读取；它们不是已实现证明。

| Issue / 已有工作 | 核查状态 | 对本 feature 的约束 |
|---|---|---|
| #156 routing/fallback/health/lifecycle | Open；lh913137941 | 与本 feature 重叠；在 HyperAgent 复用/扩展既有路由与 wrapper，不另造 Core router 或领取对方 issue |
| #154 service classes | Open；lh913137941 | 业务升级在 Core；不新增引擎请求频率上限；资源隔离与队列等待仍需有界 |
| #155 answer honesty | Open；lh913137941 | 本地 LLM 与 API LLM 都是 calibrated=false；最终 provenance 不能标成笼统的 router |
| #157 budgets/accounting | Open；lh913137941 | 已有重试、hard-cost 预拒绝和物理调用计数；权威生产 money admission 仍未接好，不宣称本 feature 补齐全套预算 |
| #165 local process boundary | Closed | 已有 fake 独立进程→kill→main fallback→手工 reattach 测试；其评论明确这**不是生产进程 supervisor**。Closed 不代表自动部署、重启、GPU 管理已完成 |
| #161 conformance | Open；lh913137941 | kit 与 fake HTTP engine 已存在，继续扩展；issue Open 也不代表需要从零重建 |
| #160 shadow/learning | Open；lh913137941 | 本feature增加用户要求的pair采样/统计路由，复用既有工作并确认接口分工；shadow本身不提交业务结果，不把API当真值，不自动训练主LLM，不擅自领取此issue |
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
| ADR-0028 §2/3/6/9 | 不增加Core目标调用端口；复用Agent.ask与Task注册表。拟新增AnswerReview和安装控制面共享协议同增量完成Core-side review与conformance；每腿一层transport retry |
| ADR-0028 Amendment 1 | 不新增每引擎/每空间请求频率限额；并发与预算有界不等于 rate limit |
| ADR-0033 | slider 不授予数据权限。每次发送重查完整 labels 与目标 clearance；不因“更严谨”而把未授权材料送 API |
| ADR-0033 的 main reduction 实现 | permitted view 只由既有 Core renderer 生成；首版中间位置不准入有 Reduction/自主业务重问的阶段，避免回退链相乘 |
| ADR-0040 | request box 的 reply、摄入和动作决定仍分别存在；slider 作用于各次 ask，不能用回复本地命中率代表整个事件零 API |
| ADR-0041 | 不在运行中的 Worker 中途切换引擎；不跨 engine/model/trust partition 复用 transcript |
| AGENTS invariants 3–7/9–12 | Core 唯一业务 commit；不跨层导入；保留 provenance 与校准；离线 CI 不调用真实模型 |

**本文件不是新 Accepted ADR。** Router 放在 HyperAgent，继续遵从 ADR-0028 已确定的职责。local/安装/偏好设置及质量反馈是待实施增量；共享端口按 ADR-0028 的 Core-side review/conformance 规则落实。本文不预先豁免 AGENTS 对职责、契约形状或技术栈变更的决策要求，也不重议已确定的边界。ADR 中 proposed 的 dispatch 难度方案不自动赋予普通 ask router 事实判断权。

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
| `core/asking.py` | Asks 构造/打 labels、Core Pydantic 校验、Cost、NotCleared 后的一次 permitted-view retry | 继承交互回复绝对deadline，复用只读任务检查；不把引擎选择放入Core，业务拒绝不能被HA吞掉 |
| `core/ingestor/gate.py`、`answers.py` | **GateAnswer 是 JSON**：digest/noise、categories、reason、fast | 中间位置先走 API；独立评测后再准入。不在 HyperAgent 判断 digest/noise 的业务含义 |
| `core/commander/exit_check.py` | **ExitAnswer 是 JSON**；已使用 exit slice；失败有既有 keep/recheck 语义 | 先保留 main 路径，评估后再准入；不要按旧 issue 把它误当 OptionsShape |
| `core/facade/events.py:991` | converse.reply 是 TextShape，读取 external surface；用户原话按 SENSITIVE 打标 | 沿用同一 TextShape/framing；受测的小上下文可做首批中间位置准入；不增加 local candidate shape |
| `bootstrap/__init__.py:695` | CallPolicy/Capped/Tally 包装；configured engine 每槽位 retry；`engine_ready` 目前只看 main 是否配置 | 注入一个实现 Agent 的 HyperAgent router；每腿经过 wrapper；仅配置 local 不能被 main-only gate 永久挡住 |
| `hyper_agent/adapters/agents/replay.py` | 请求内容/labels/history 作为 key；预算/deadline 不在 key；已有 S1 版本隔离 key | 本地模型/量化/路由策略需新的隔离 namespace，防止缓存让升级测试假成功 |
| `tests/hyper_agent/conformance/` | fake HTTP server、独立进程 kill/reattach、形状/失败/计数测试 | 复用 fake server 扩展 local/hybrid 组合，不让 CI 依赖 GPU/Ollama |

不要使用本机原 checkout 的未合并 Missions 修改作为“main 已实现”的依据，也不要为了本 feature 顺手合入该工作分支。

## 6. 架构与流程图

英文 Mermaid 流程图；可编辑 `.mmd` 与本段保持一致。**路由和偏好策略都在 HyperAgent 框内；Core 继续拥有任务、质量判据与 commit，宿主负责可选安装。**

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
    wrappingWidth: 280
    nodeSpacing: 55
    rankSpacing: 75
---
flowchart TB
  request["Core Stage\nExisting Labelled AskRequest\nShared 30-Second Reply Deadline"]
  slider["Owner Preference\n0 = Local First / 100 = API First"]
  setup["Optional Local Setup\nDetect / Recommend / Select / Install\nVerify Runtime and Latency"]
  review["Core Task Review and Pair Rubric\nProposed Read-Only Shared Contract"]

  subgraph ha["HyperAgent"]
    binding["Local Availability\nAPI-only When Local Is Absent"]
    policy["Engine Router\nEvidence / Cost / Latency / Preference"]
    first["Run First Target\nClearance / Capability / Remaining Time"]
    valid{"Technical + Applicable Review\nUsable Candidate?"}
    fallback{"Allowed Failure?\nOther Target Available Within Bounds?"}
    second["Other Target Once\nLocal Quality Failure to API\nAPI Unavailable to Local"]
    secondvalid{"Technical + Applicable Review\nUsable Backup?"}
    accepted["One Answer with Review Status\nActual Engine Provenance"]
    failed["Failure / Clarification\nNo More Target Switches"]
    legacy["Feature Off\nExisting Agent Routing"]
    shadow["Sampled Local Shadow\nSame Input / No Tools or Effects\nDoes Not Delay API Reply"]
    compare["Pair Evaluation\nCore-Owned Rubric / Unknown Allowed"]
    profile["Versioned Evidence for Next Requests\nReference Agreement + Independent Anchors\nCost / Latency / Coverage"]
  end

  result["Core Reply / Commit\nExisting Authority and Checks"]

  setup --> binding
  binding -. Availability .-> policy
  request --> policy
  slider -. Saved Preference .-> policy
  policy --> first --> valid
  policy -- Off --> legacy --> accepted
  valid -- Yes --> accepted
  valid -- Failure --> fallback
  fallback -- Yes --> second --> secondvalid
  fallback -- No --> failed
  secondvalid -- Yes --> accepted
  secondvalid -- No --> failed
  first -. API-first Sample .-> shadow
  first -. API Candidate .-> compare
  shadow -. Local Candidate .-> compare
  compare --> profile
  profile -. Next Requests .-> policy
  review -. Check Verdict .-> valid
  review -. Check Verdict .-> secondvalid
  review -. Comparison Contract .-> compare
  accepted --> result
```

图中的适用 review 来自 Core 拟新增的只读契约；无适用判据记 not_assessed，不代表事实正确。允许返回这种候选与否取决于任务原契约，不能把它当作已通过语义验证。两端都允许一次切换，但必须符合第 13 节故障分类与权限/时间限制；已有同输入 shadow 可以提升为备用而不重复调用。API-first 抽样用于后续 profile，不等待比较完成再回复。安装可跳过；安装成功和各任务质量准入分别显示。图是总览，详细状态/账本/取消规则见后文。

## 7. 控制条、可选本地与范围

UI 使用“模型偏好”，两端显示“本地优先”“API 优先”，固定说明“故障或质量不足时，可能切换到另一模型；数据权限独立生效”。保留 0–100 严格整数与键盘操作，位置只影响正常首选，不修改事实标准、动作阈值或 clearance。

| 状态 | 正常首选 | 失败后的行为 |
|---|---|---|
| feature 关闭，默认 | 完整 legacy main/S1/task-media/CLI/A2A | 保留 main 行为 |
| 未安装/未连接 local | API；显示“本地模型未配置，可选安装” | API 不可用则明确不可用；后台不擅自下载 |
| 0：本地优先 | 能力/容量/权限/时间允许时先 local；质量检查继续 | local 技术或质量失败可 API |
| 1–99：均衡 | 第 10 节质量证据、API 预期开销、延迟与偏好联合选择 | local→API 或 API通信失败→local，最多一次切换 |
| 100：API 优先 | API，仍可抽样运行本地 shadow | API 通信失败可 local；不是禁止本地的开关 |
| 只有 local、没有 API | 能力允许时 local；UI 如实显示没有 API 质量后援 | local 不合格则失败/澄清，不假造 API 结果 |

API role 绑定 kind=openai 的 main；CLI、S1 与 `jiuwenswarm-a2a` 不伪装成 LLM API。local 是单独 binding/provider/model/clearance，默认走本机 loopback。两个 role 不得把同一 endpoint/model 冒充互相独立的后援。A2A 与既有设置/attestation/roster 在 off 时保持兼容。

Missions/Workers 的 Harness 和工具执行不进入这条普通 ask 自动切换链，不因 slider 中途换执行体或重放工具效果。所有模型出站仍经过现有 trust/flow/预算，但删除旧版“0/100 全局禁止另一引擎”的 admission。UI 将普通 ask 与独立 Harness 的使用量分开显示。

同一 user.request 可产生 reply、摄入、Commander 多次 ask；30 秒交互回复预算和后台事件处理期限分开。不能以一次本地 reply 命中宣称整个事件无 API。

## 8. 可选安装、硬件推荐与模型部署

### 8.1 用户流程

首次使用提供“仅使用 API”“安装本地模型”“连接已有本地服务”。API-only 是完整可用路径，不安装本地依赖、不轮询不存在的 Ollama、不让 engine_ready 因缺 local 为 false。用户之后可在设置启用或移除本地能力。

安装卡片只显示用户决策所需信息：推荐理由、下载大小、预计资源占用范围、可用磁盘、兼容性、尚未测得的速度状态、许可证和安装位置。用户选定模型并点击安装后，系统完成运行时安装、下载、启动和验证；不再要求用户手工复制命令。必要的系统安装授权使用原生系统流程，解释用途；不隐藏提权、不自动安装 GPU 驱动、不关闭系统校验。

首版一次只有一个激活的 local binding；三个选项供选择，不代表同时下载或常驻三份模型。切换型号按同一安装/验证流程，失效旧 profile；旧权重可保留缓存供用户删除。重启 PPMA 时恢复已保存的选择，按所有权检查后恢复自有服务；不因恢复而新增系统开机启动项或接管用户的外部实例。

### 8.2 硬件检测与候选排序

采集 OS/架构/运行时兼容性、CPU、物理内存与当前内存压力、GPU/驱动/可用显存、安装卷剩余空间、电源状态。Apple Silicon 的统一内存只算一个池，不能把 RAM 和 GPU 内存相加；独显机器分别检查系统 RAM 与 VRAM。型号/总内存只用于初筛，不能据此承诺响应时间。

候选的预估峰值为 `weights + KV/context + runtime/scratch + concurrency overhead`，按选定 quant/backend/context 计算；磁盘要覆盖未缓存 blobs、临时下载、运行时与安全余量，不能把模型文件大小当运行内存。建议初始系统保留 `max(4 GiB, 25% RAM)`、独显保留 `max(1 GiB, 20% VRAM)`；这些是可版本化工程余量，仍需本机实测与运行时压力检查。磁盘/兼容性不满足的候选不显示为“推荐”。

优先显示“轻量”“均衡”“更强”最多三个经发行目录审核的选项。推荐函数先筛兼容/资源，再以已测延迟与任务质量排序；未有该硬件证据时显示“待试运行”，不把参数更多直接等同于更适合。CPU-only 或内存紧张可只给轻量及 API-only；不会强推一个勉强装得下但超出 30 秒交互预算的模型。

### 8.3 本版候选目录快照（2026-10-23，需发行时重新解析）

初版优先使用 Ollama 接入；复用其 OpenAI-compatible 推理接口，下载/进度/模型信息用运行时管理接口。以下是可列入验证目录的候选，不是 PPMA 已完成质量认证的型号：

| 选项 | 官方候选 | 官方页面当前 llama.cpp 变体 | 推荐策略 |
|---|---|---|---|
| 轻量 | [Qwen3.5 2B](https://ollama.com/library/qwen3.5:2b) | Q8_0，约 2.7 GB；页面另有 MLX 变体 | 资源较少/速度优先，按实际峰值与试运行决定 |
| 均衡 | [Qwen3.5 4B](https://ollama.com/library/qwen3.5:4b) | Q4_K_M，约 3.3 GB；页面另有 MLX 变体 | 16 GB Apple Silicon 可优先试此候选，不能据容量保证时延 |
| 更强 | [Qwen3.5 9B](https://ollama.com/library/qwen3.5:9b) | Q4_K_M，约 6.6 GB；页面另有 MLX 变体 | 更大可用内存/显存时考虑；16 GB 机器仅作为需验证的备选 |

本次只读检测当前电脑为 Apple M2 Pro、16 GiB 统一内存、arm64；因此 4B 是推荐试运行的起点，2B 是轻量备选，9B 需另测峰值与延迟。**尚未选择、下载、安装或运行任何模型。** 这是当前机器示例，软件须动态检测每位用户的系统，不写死此配置。

模型目录记录 model_id、明确 backend/quant、完整 digest、runtime 最低兼容版本、下载清单/大小、许可证、上下文配置和测量版本。页面 tag 会变化，不能永远追 `latest`；用户选定时解析审核目录并固定 digest，pull 后验证实际 manifest/backend。不要从页面短 hash 臆造完整 digest。目录无法确认对应变体时暂停该候选安装，保留 API 使用，不悄悄下载另一个更大的变体。运行时支持不等于任务准入，模型宣称的最大 context 不作为本机默认；先用受测的 4K/8K 部署配置，完整请求超窗时转 API，不裁剪 Core surface。

### 8.4 安装与服务状态机

`not_installed → inspecting → awaiting_selection → preparing_runtime → downloading → verifying → starting → benchmarking → ready_unprofiled`；安装期间可分支到 paused、cancelled、failed。完成技术验证即算安装成功，不要求用户等学习分数积累。服务另报 running/stopped/failed，任务质量另报 unprofiled/eligible/retired；不能用一个全局 ready 状态暗示所有任务都已准入。下载与本机验证是后台 job，进度独立于 30 秒回答限时。`ready_unprofiled` 表示技术可用、可 shadow/通信备用，也可供显式本地优先试用，仍须通过适用任务检查。

- 一个安装 job 一个 idempotency key；重复点击不产生两次下载或两个服务。记录阶段、字节、可恢复 blob 状态与有界错误；“100% 下载”不等于可推理。
- 从固定官方发行源安装运行时，核对 hash/平台签名；调用进程使用 argv，不把模型名/路径插入 shell。允许列表禁止云端代理模型、任意脚本、非本地 URL 冒充本地权重。
- 独立下载客户端可以使用用户的网络代理访问官方 registry；本地推理/health/probe 的 loopback HTTP 必须绕过环境代理且不跟重定向。不能把推理的 no-proxy 规则错误套到需要联网的下载器。
- 断网后重试复用运行时已验证缓存；取消/暂停后实际停止读取，若运行时仍有在途工作需如实展示。不能只取消 UI Future 就声称下载已停；崩溃恢复先核对实际文件/manifest/进程，不盲目再启动。
- 优先复用用户已经运行且兼容的 Ollama；只对 PPMA 自己管理的实例启停/升级。绑定 loopback，端口占用时辨认服务身份，不 kill 用户进程。安装/重启不得影响既有 API key、A2A 或 system1。
- 启动进行 synthetic Text/JSON/截断/窗口测试，再测 warm/cold、完整输入到完整输出时间、OOM/内存压力。不使用私人事件做安装 probe。资源不足或超时可提示选轻量型号，切换仍由用户选择，不替其自动下载新模型。
- “停用本地”只停止路由/影子任务并释放自有资源；“删除模型”展示可释放空间，只删归本安装管理且无共享引用的 blobs。外部服务/共享模型不得连带删掉。卸载后自动恢复 API-only，保留用户 API 配置。

### 8.5 安装的模块边界

API/GUI 负责选择与 job 展示；宿主 Runtime 负责安装任务、取消/恢复和本地进程生命周期；平台下载/启动实现通过 bootstrap 注入，HyperAgent 负责模型适配、能力与调用，不在 `Agent.ask` 中安装软件。安装 job/配置是控制面状态，不写业务 memory；Core 不决定下哪个权重。共享控制面端口与配置按现有评审规则登记，不能新增一个可执行任意命令的 owner API。

拟新增的内部控制面操作如下，具体 URL 在实现时沿用 `/_local` 的现有命名和鉴权约定；这些不是已发布 north contract：

| 操作 | 输入与返回 | 必须保证 |
|---|---|---|
| inspect / list_candidates | 返回 hardware_snapshot_id、catalog_revision、兼容候选及推荐理由 | 仅读取；不安装、不启动服务、不向模型发送私人上下文 |
| start_install | catalog_id、候选 variant/digest、snapshot_id、安装位置枚举、idempotency_key；返回 job_id | 只接受目录候选；重新核对磁盘/兼容性；过期目录需重新展示，不能自动换型号 |
| get_job / cancel / resume | job_id；返回阶段、completed/total bytes、可恢复性、有界 reason、runtime/model identity | owner-only；未知总量显示不定进度；取消不冒充已终止；重试幂等 |
| attach_external / disable | 已核验 loopback binding 或受管理 deployment_id | 区分外部与自有；停用后下一请求按剩余候选服务 |
| remove_managed_model | deployment_id、目录中已解析模型 identity | 重查所有权/共享引用/在途工作；不接受任意文件路径或 shell 命令 |

安装 job 的持久化记录至少含 schema_version、job/deployment ID、owner/space、固定目录版本与完整 manifest、运行时路径/版本/所有权、目标安装卷、阶段/字节/更新时间、幂等键和错误码。恢复时以磁盘与进程实况为准；不能把旧 job 的 running 标志当作存活证明。安装成功后先原子发布 local binding，再发设置变更通知；前台已有请求继续使用冻结快照。影子学习开关在部署完成页说明用途，保存用户选择后生效。

向导的最终动作标为“安装并启用”。技术验证成功后，原子保存 deployment/binding 与 routing.enabled=true，沿用已保存的偏好（首次为 API 优先）；失败则不激活半成品，继续使用原可用引擎。用户也可以停在已下载、未启用状态。影子学习保持独立可见开关，不能因启动服务就悄悄保存私人 pair。

平台支持逐项验收，不能把 macOS 验证宣传成 Windows/Linux 都通过。Ollama 当前 macOS 文档要求 macOS 14+，Apple M 支持 CPU/GPU，x86 为 CPU；其 GPU/driver 支持随发行变化，应使用与已固定运行时对应的矩阵。[macOS](https://docs.ollama.com/macos)、[硬件支持](https://docs.ollama.com/gpu)、[模型下载 API](https://docs.ollama.com/api/pull)、[OpenAI 兼容接口](https://docs.ollama.com/api/openai-compatibility)。本交接不执行这些安装动作。

## 9. 设置、热切换与就绪状态

建议新增的内部配置如下，当前 main 尚不接受。旧配置缺字段时默认关闭 feature；显式 fake/CLI/A2A 行为保持。

```json
{
  "routing": {
    "enabled": false,
    "policy_version": "dual-fallback-v1",
    "strictness": 100,
    "interactive_deadline_seconds": 30,
    "max_target_switches": 1,
    "shadow": {"enabled": false, "warmup_sample_rate": 1.0, "steady_sample_rate": 0.1}
  },
  "local": {"deployment_mode": "none", "catalog_selection": null}
}
```

strictness 为 0–100 严格整数，拒绝布尔值、小数、NaN、字符串与越界值；不静默 clamp。0/100 是首选偏好，两端都允许对方兜底；不再维护与控制条冲突的 mode 或 remote_fallback 开关。网络外发权限由现有 flow/clearance 维护，移动 slider 不撤销/授予权限。old feature 配置若带旧 policy_version，迁移时展示新端点含义并由 owner 保存新设置，不能把旧“仅本地”静默改为可外发。尚未公开发布不等于可以忽略测试中已有旧配置。

拖动只改 draft，Save 原子应用；失败回显已保存值。owner-only、loopback Host/Origin、token、no-store 与键盘/读屏沿用。模型不能修改设置。local.deployment_mode 为 none / managed / external；none 时 slider 显示当前只有 API，并保留偏好值供未来本地就绪后使用。

一次 ask 冻结 policy/profile/binding 与最终 deadline。中途保存偏好用于下一 ask；真正的 provider clearance 撤销在每次实际 egress 生效；禁用 local 或删除其 binding 会阻止下一 local send。API 从 A 改 B，不能把 B 的权限套给旧 A，也不能中途把候选换 B。模型卸载需等待/取消自有在途工作后再删除文件。

分别展示连通、技术能力、安装状态、影子学习状态、质量准入、延迟表现。GET /models 成功只代表连通；更换模型/quant/runtime/template/framing/schema/generation 参数使相关历史 profile 失效。实际 remaining 不足受测运行预算时不能沿用该 profile 的延迟保证。

engine_ready 应表示当前模式至少一个候选可服务：API-only 不依赖 local，API 断线但 local 可用也不能被 main-only 判断挡住。精确权限、窗口、任务能力仍在 HA 每 ask 检查；不向 Core 新增“这个 task 用哪台模型”的查询端口。

## 10. 路由决策：质量证据、费用与延迟

### 10.1 四类信号不混为一个“正确率”

| 信号 | 产生方式 | 用途 |
|---|---|---|
| availability | 真实生成/连接故障、受控 health；区分 provider down 与请求错 | API 不可用时改用本地，不表示本地内容一定好 |
| teacher_agreement | API 前台请求与 local shadow 的任务级语义比较 | 学习本地能否替代该 API；只是弱参考标签 |
| anchored_quality / Core review | 独立验证案例、用户明确纠错、任务可执行判据；Core 的只读任务检查 | 约束两边一起答错与局部事实错误，不能用一致率覆盖 critical failure |
| cost / latency | 每条物理调用实际 usage、价格版本、queue/TTFT/完成时间、冷启动 | 选择能省 API 费用且满足交互时限的首选 |

不把 embedding/cosine 高相似、逐字相同、自报 confidence 或引用 ID 存在当正确答案。事实判定、任务 framing 与业务提交仍归 Core；HA 消费路由统计和 Core 的检查结果，不自建领域事实裁判。

### 10.2 评分从 API 使用期间学习

API 原本要处理请求时，对同一只读 AskRequest 抽样并行跑 local，复用这次 API 答案作为参考，额外消耗主要是本地计算。API 回复不等待 shadow；shadow 不展示、不 commit、不执行工具。冷启动可对有资源的 API 请求全部采样，达到覆盖目标后降至 10% 的工程初值；前台优先，资源/预算不足就跳过并记原因。采样是辅助评测选择，不是生产引擎的请求频率限制。

语义比较由 Core 定义的任务 rubric 产出 `equivalent / local_worse / local_better / both_bad / unknown`；结构化字段依原契约比较，自由文本比较关键结论、否定、数值、实体、约束、证据和必答项，不比较措辞。若缺必要证据不能判，记 unknown。API 答案被 Core 拒绝或已知错误，不当作正例 teacher；local_better 只有独立证据确认后才可记正例。第 18 节给出采样、比较成本和统计发布规则。

按 task、shape/framing、输入规模/history/media、两端模型版本与生成条件分桶。沿用完整 token 窗口计算和精确契约摘要；不能为了增加命中率丢 history/surface/labels。每条样本保留角色、版本、采样概率、来源强弱及结果，别把故障/unknown/未完成样本悄悄删掉。

`agreement_score` 是具备有效参考的样本中“本地等价或有独立证据更好”的比例，报告分母、unknown coverage 与区间；API/local 同时错误为负例。v1 使用双侧 95% Wilson 区间的下界（z=1.96），分母与 unknown 处理见第 18 节；它必须叫参考一致性下界，不能改叫本答案正确率。[区间计算说明](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm)。独立 anchor 集的失败率另报，不能被大量相似 teacher 正例稀释。

### 10.3 正常首选的具体算法

1. feature off 委托 legacy；没有 local 就 API-only，没有 API 就尝试有权限/能力的 local。配置缺失不在每次 ask 临时安装。
2. 过滤能力、完整窗口、clearance、健康和 deadline 明确不允许的候选。不裁剪问题、不降标签；API 不具备权限不意味着可借助 local 摘要外发。
3. 两端都可用时，0 首选 local，100 首选 API；质量检查和 30 秒 bounds 始终有效。0 的试用结果不自动生成高分 profile。
4. 1–99 在匹配 profile 已有足够证据且 primary local 时长可容纳时，比较下面的预计代价；无有效 profile 或无可靠费用估计时先 API 并积累 shadow。工程初值为每桶至少 50 条 reference、已判定 coverage 至少 80%、至少 30 个不同的冻结独立 anchor 且无 critical failure，计数口径见第 18 节；它不是统计充分性的保证，仍需 held-out 验证。

```text
# s in 1..99; C and T are estimates for the whole foreground path,
# including expected fallback, not only the first model call.
lambda(s) = s / (100 - s)
r_local = max(1 - agreement_lower_bound, 1 - anchor_lower_bound)
J_local = E[API_cost | local_first] / C_api_reference
          + 0.25 * E[latency | local_first] / 30
          + lambda(s) * r_local
J_api   = E[API_cost | api_first] / C_api_reference
          + 0.25 * E[latency | api_first] / 30
first = local if eligible_local and J_local < J_api else api
```

代价相等选 API。`C_api_reference` 必须为正、可解释且有价格版本；缺失时用保守 API 路径，不伪造精确美元。`anchor_lower_bound` 使用同一 Wilson 定义，对独立 anchor 的任务通过/失败计数计算；不得由 teacher 一致样本冒充。0.25、50 个样本和函数形式为可版本化工程初值，不是用户批准的 SLA/质量概率或实测优势。`r_local` 是相对替代风险指标，不是业务校准概率。固定候选/profile/健康/价格/输入时，s 增大只增加 local 的风险惩罚，正常首选 local 集合不会增大；实际 fallback 和 shadow 比例不承诺单调。

`E[API_cost | local_first]` 至少包含本地失败后上 API 的概率×API 费用、摊销的比较/审计费用；本地无 API 账单不等于零电量/零资源成本。分别记录付费 input/output/cache tokens，本地 tokens 仍然存在；“省 token”指减少付费远端 token/费用，不能把所有 token 都减少当结论。输入输出长度不同、缓存折扣不同，不能只按 API 调用次数计费。

例：纯示意，同一任务 API-first 预计成本 1、用时 4 秒；local-first 含回退/比较的 API 成本 0.20、用时 10 秒，r_local=0.10。s=25 时 J_local≈0.3167、J_api≈1.0333，选 local；s=90 时 J_local≈1.1833，选 API。用户接受的额外本地等待在代价里有权重，但 30 秒是独立硬边界。

### 10.4 本地返回以后，何时上 API

- transport、空答、截断、通用 shape 失败：HA 可直接识别；有界 repair 仍失败后尝试未用过的 API。
- Core 的任务检查明确 reject，或“证据不足，需要进一步推理”的 unknown：通过第 11 节拟议反馈契约触发 API 质量后援，发生在输出发布/commit 前。
- 经独立验证的轻量 answer-risk estimator 提示当前候选需要复核：可作为请求任务检查/换引擎的风险信号；不得标成事实真值或修改 Core 的任务通过标准。首版可先仅用通用生成特征与已实现的 Core 检查，不预置一个未经训练验证的语义打分器。
- 某任务没有语义检查器：记录 `semantic_quality=not_assessed`；历史 profile 只支持统计性选择，不能保证发现每个流畅错答。不能让 local 每次成功都再付费问 API 验证，却仍宣传本地命中节费。

### 10.5 API 返回/失败以后

API 连接不可达、DNS/连接重置、生成传输超时、429/5xx 等 typed 可用性失败，在尚未尝试 local 且剩余时间足够时转 local。API 鉴权/配置错误单列诊断，可用明确的 provider-unavailable 分类启用本地备用，但不能把非法请求、权限拒绝、预算耗尽统称网络失败。

API 输出仍执行技术与该任务已有语义检查。API 事实错误不是“通信故障”；不因为叫 API 就放行。API 已作为本地失败后的第二目标又失败时，不能再跑 local 或返回先前已拒绝的 local 答案。API-first 的本地备用也保持原 Core 动作/holder/flow 规则；本地质量不能满足任务时应澄清/失败，不能为在线率提交坏结果。

### 10.6 支持范围与场地示例

初始正常自动 local 准入优先 `converse.reply`，Gate/Commander 等随各自 rubric、held-out 证据与回退预算测试逐项开放；不能只用“容易/困难”关键词硬编码。API 通信失败时的 local 候选可使用技术就绪但尚未正常准入的模型，须标记 backup/unprofiled，并接受同样任务检查；没有本地能力不能删字段硬跑。任务原有 Reduction/多 ask 机制需共享外层期限与已尝试目标，未接通前不开放自动多层回退，避免乘法重试。

“场地取消，周六小王不能来”产生一次 reply ask：已有 profile 表明本地通常足够，且预计便宜、10 秒可完成，于是先本地。若得到“大家周六都空”，Core 的已实现冲突检查可 reject，然后 HA 将原请求给 API；没有这种检查时必须承认可能漏检。反过来，首选 API 连接 2 秒失败，本地可用，则把剩余时间交本地。两边都无法给出可接受答案时明确失败/澄清，最多一次切换。

## 11. 边界与质量反馈契约

### 11.1 路由始终在 HyperAgent

Core 继续提出 AskRequest，不新增 Core router、TargetedAsks、slot/remote_required 字段或 local 专用 converse candidate。两端使用同一问题/shape/完整上下文/labels。HA 不 import Core/Storage，不自加任务或领域提示词；只在 bootstrap 装配实现。

复用 RoutingAgent、RuntimeAgent binding/generation、OpenAIAgent/LLMClient、CallPolicy/Capped/Cleared 与 record/replay。准确 wrapper 次序以源码为准；不要给两目标整链再包可重试 policy。API role 直接绑定 HTTP API，不通过 legacy ask 隐藏跳去 S1/CLI。

### 11.2 Core 提供判据，HA 执行切换（拟新增、须共享契约评审）

当前 main 没有通用候选质量反馈。建议新增最小、只读的共享 `AnswerReview` Protocol，由 bootstrap 将 **Core 所有的任务检查实现**注入 HA router，Agent.ask 的调用入口保持。以下是设计草案，不是当前可 import 的类型：

```text
AnswerReview.assess(request, candidate, review_deadline) -> ReviewResult
ReviewResult = {verdict: accept|reject|unknown|not_assessed,
                contract_revision, bounded_reason_code}
```

Core 实现依据该 request 的冻结上下文及原任务契约检查，不能 commit、发命令或改设置；HA 只按 verdict 和未用目标/剩余预算选择是否切换。`accept` 只指该检查支持的要求通过，不替代之后的 flow/holder/commit；`not_assessed` 表示没有适用检查，不能冒充 accept。若检查实际运行但无法判断，返回 unknown，走任务定义的进一步推理/澄清策略。

首版 reviewer 不得递归调用带同一 reviewer 的 router，也不隐式消耗新的模型预算；优先复用任务的确定性验证。若要额外模型判别，Core 必须定义注册任务/framing，并显式复用同一截止时间和调用账本，防止 judge→judge 递归；其 token/延迟计入费用。不能把一项未经评测的 LLM 裁判自动视为可靠。自由文本通用事实验证仍是有错误率的能力，应明确覆盖范围。

这个新增共享 Protocol、Core 纯检查入口、bootstrap 注入和相应 conformance 必须在同一实现增量接受 Core-side review（ADR-0028 §2）。不修改 Accepted ADR，也不把“质量裁判的代码在 Core”变成“模型选择器在 Core”。若实际架构评审不接受该注入方式，先将等价最小契约落实后再做语义升级；不能把它省掉却声称完整实现质量兜底。

### 11.3 影子比较与业务权威分开

HA 采集已授权的 pair；Core 定义比较任务/rubric；评测工作流输出 comparison label 与诊断统计，HA 用已验证版本的统计/估计器选择引擎。比较不能写业务 memory，不自动训练主模型，不改 pinned slider。自由文本比较若用模型，仍经注册 Task 与 Agent.ask，标记 evaluation purpose 以排除再次 shadow；所有敏感 labels 与预算完整继承。

## 12. 前台调用与影子运行算法

1. 在交互请求入口建立绝对截止时间，最长 30 秒；Core 构造原 AskRequest。该回复的后续 asks/检查继承同一边界，不能在 HA 开始时再领新的 30 秒。
2. 冻结 policy/profile、两端 binding/config generation，过滤不允许/不支持的候选。off 走 legacy；无 local 走 API-only。
3. 第 10 节选首目标；建立 visited_targets、switch_count=0、预算与唯一物理调用账本。
4. 每次发送重查该 provider 的最新 clearance、完整 labels、binding 是否仍启用和 remaining。slider 不构成授权或撤权。
5. 首选 API 且被采样、资源允许时启动同输入的 local shadow；API 结果不等它。shadow 不做 tools/commit；同一 local 请求只能有一个实例。
6. 取得候选后技术验证，调用适用的 Core review；不把未审语义标正确。local 技术/质量失败，或 API typed 可用性失败，可进入 switch；已向用户发送回复 delta 后禁止切换。
7. switch 只允许一次，选择另一个未尝试且合格目标，使用剩余时间。API-first 失败时，如同版本/输入/labels 的 local shadow 正在跑或已完成，可提升为唯一备用；不能另发重复 local。若 shadow 已失败，视作该目标已尝试，不重新跑一遍。
8. 第二目标也执行技术和任务检查。可接受则一个最终回答；失败/unknown 按任务策略澄清/失败，不能 A→L→A、L→A→L 或复活已拒绝草稿。
9. 用户取消/截止时间到达立即阻止新发送并取消等待，晚到结果不发布；对无法立即终止的远端计算诚实保留 in-flight/unknown spend。业务提交仍按原幂等规则。
10. 回复成功后有界 shadow 可继续完成比较，但不能占用前台资源、延迟响应或改变已发布答案。其 late usage 走独立诊断账本，与 foreground 按 physical attempt ID 去重；第 18 节说明取消与保留策略。

本算法用于无外部工具效果的 ask。Missions 的已执行命令不可当成普通模型请求重放。原任务已有 Reduction 时须共享外层 session 的 deadline/visited/budget；未接通的阶段暂不开放双向自动切换，原 pending/owed/error 语义保持。

## 13. 故障与回退矩阵

所有 0–100 位置适用同一故障规则；区别在正常首选。任意切换均需另一个目标存在、未尝试、权限/能力/预算允许且尚未发布答案。

| 当前目标 / 结果 | 处理 |
|---|---|
| local 连接失败、OOM、slice 超时、空答/shape/截断修复失败 | local→API，保留本地失败开销 |
| local 被 Core 任务检查 reject/需进一步推理 unknown | local→API；业务原因不伪装为网络故障 |
| local 统计风险偏高、无足够 profile | 正常中间档在调用前选 API；0 可试本地，仍执行质量检查 |
| API DNS/连接/传输超时、429/5xx、typed engine unavailable | API→local；本地是通信后援，不保证内容必然合格 |
| API 鉴权/配置问题 | 诊断与网络失败区分；仅显式 provider-unavailable 分类可启用独立本地备用，不无限重试坏凭据 |
| API 格式/内容错误 | 执行既有 repair/Core 任务失败策略；不假装 API 是真值，不一概当通信失败 |
| 任一目标 NotCleared | 该目标零发送；只能考虑另一已独立授权目标，不降 labels/用摘要洗权限 |
| 全局 deadline/硬预算无法验证或已耗尽、非法请求、坏引用 | 零新增发送，不能借 fallback 绕过 |
| API 已是 local 失败后的第二目标，又不可用 | 明确结束/恢复策略；不回到 local、不返回已判错草稿 |
| API-first 后 local 也不合格 | 明确结束/澄清，不重新 API |
| 用户取消或 provider 撤权 | 阻止相关新发送，晚到结果不发布；保存偏好本身不算撤权 |

30 秒到期必须返回可解释状态或结束等待，不保证一定生成成功答案。API-only 在 API 故障时无法凭空获得 local；安装器不会在这时临时下载几 GB 模型。

## 14. 隐私、本地传输与凭据

1. 调用 `request_labels` 计算 context、instructions/question 的 outer stamp、attachments、history 的并集；None 不当 general。每个目标都经过自身 ClearedAgent。
2. 数据已进入 local 后，其输出和 reason 继承来源 labels；不能把模型摘要当作脱敏数据送 API。技术 fallback 不发送本地草稿。
3. local HTTP client 明确不使用 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY` 等环境代理；以受控 transport factory 复用当前 NoRedirect 和响应界限。main 的代理设置不受影响。
4. 默认优先使用 `127.0.0.1`/`[::1]`；若支持 localhost，解析结果和实际连接不得逃到非 loopback。local scope 不接受任意主机、重定向或含账号/查询的 URL。
5. localhost 上的代理云服务仍可能外发；trust pin 和部署确认保留，不把地址检查当作模型地理位置证明。
6. keychain 按 slot/provider endpoint 隔离；不能把 main API key 复制到 local，或把本地 token 发 main。settings、日志、trace/cassette 的 metadata 不记录 credential。
7. 正常日志只记 task、role、engine fingerprint、reason code、耗时/计数；诊断不打印 prompt/surface、完整模型回答、原始 HTTP error body。
8. 本 feature 不新增模型从网络自行拉取 refs 的能力。既有 ref/material loading 的 provenance 与 label 检查必须保留。

## 15. 30 秒预算、费用与取消

### 15.1 交互回复的总时间

用户选择的上限是 **30 秒**，从服务端接收交互请求开始计算；queue、Core 准备、首选调用、repair/retry、质量检查、备用调用和回复处理都计入。UI 网络传输不由模型时限保证；服务端截止时不再等模型，返回失败/澄清或结束流。背景 ingestion/Mission/模型下载仍用各自期限，不把它们强制切成 30 秒。

`expiry=min(interactive_start+30s, caller_deadline, stricter_budget)`。执行使用 monotonic 时钟；Core 到 HA 继承同一绝对 deadline。若只在每个 Agent.ask 里重新设 30 秒，验收失败。

建议初值：两候选健康时首腿最多 15 秒，预留另一腿 12 秒、总检查/收尾至少 2 秒；真实预处理已占用部分时动态缩短。`first_slice=min(15, remaining-backup_reserve-finalize_reserve)`；若备选实测时长容纳不下，则不承诺能兜底，应只选一个更可能在 remaining 内完成的候选或提前失败。第二腿拿 `remaining-finalize_reserve`。连接超时建议 2–3 秒、首腿生成总上界仍为 slice；不能把一个 HTTP read timeout 重置为每个 chunk 15 秒。

本地 primary 的可接受延迟通过真实完整请求测试。目标可以设 warm 常见回复 10 秒内、p95 尽量低于 20 秒，但这是待测目标，30 秒才是已确认硬上限。冷启动/CPU fallback/队列过长时优先 API；不因曾测得快就忽略当前压力。在线不默认开高并发 hedge，只有抽样的 shadow，可被前台抢占。

到期禁止新调用和未发布候选的提交；已有 Core 原子事务不能中途拆开回滚。若事务已进入不可中断提交，按现有幂等 request ID 查询/恢复结果，UI 明确显示处理中或实际完成状态，不能宣称取消成功再重复执行。30 秒约束等待时间，不承诺跨进程/GPU计算及在途事务都在同一瞬间物理停止；现有 commit/owed 恢复语义仍有效。

### 15.2 token、费用和调用计数

保留 AskBudget.max_tokens 的单次输出上界语义，reasoning/repair 也计入；可选 chain 总 token cap 另有明确定义，unknown usage 不假作零。显式 max_cost_usd 没有真实可验证 admission 时仍按 B3 零出站拒绝，不通过“本地免费”绕过。

每腿一层 CallPolicy，不给整链再加重试。形状 repair、HTTP 400 兼容重发均按真实 physical calls 计数；重试必须服从 slice，不能先等完默认五次 backoff 才回退。switch_count 限制目标切换，不谎称整链永远只有两个 HTTP POST。

API 成本统计包含 foreground、故障重试、质量回退、远端比较、local-first 的抽样远端审计；分别列 input/output/cache token、价格版本和未知金额。本地 GPU/CPU 时间与峰值内存另记。节费以相同任务集、独立质量门槛和相同时间范围比较 API-only 基线；不能仅说 API 调用少了。

### 15.3 shadow 的账本与资源

API 正常返回时无需等 local shadow；此时 AskAnswer 的前台 usage 不可能包含未来才知道的 shadow tokens。shadow late usage 保存为独立诊断 spend，事件/会话总量按 physical attempt ID 汇总，不能丢失，也不事后篡改已提交的前台回答。shadow 提升为备用时转入该前台 session 的使用量且只计一次。reported 与 unknown 始终分开；winner provenance 只标真实返回者。

background 比较是独立、可取消且有费用预算的辅助任务，不能借独立预算为前台偷偷续命。shadow 生成建议最长 20 秒，过载/退出/用户取消时立即结束或记未知；比较队列默认仅内存、有界、过期丢弃。没有启用持久化授权时不保存私有原文 pair；统计可留，原文不能进入普通日志。

通过 to_thread 的同步 HTTP 不能靠取消 Future 宣称 GPU/下载已停止。要使用可取消连接/明确 socket deadline；晚到答案不发布，清理只影响自有进程。安装/下载 job 不共享模型交互 deadline，但需独立可取消与恢复。

前台到来先取消或让出 shadow；若运行时不能中断已开始的生成，直到确认请求/设备释放前仍计为 busy，不能立即把 GPU 标成空闲并继续堆积任务。该候选不满足当前时间预算时使用可用 API，或明确失败；资源有压力就跳过新的 shadow 并记录覆盖率。这里的并发隔离不增加 ADR-0028 禁止的用户请求频率限额。

## 16. 状态保存、恢复与可观测性

| 内容 | 所有者/存储 | 要求 |
|---|---|---|
| local/main/system1、routing、安装选择 | EngineManager/宿主控制面 settings | 原子、可迁移，无密钥；local 可为 none |
| credentials / trust | 既有 native keychain / 设置 | 按 provider 绑定，不由模型更改 |
| 安装 job、固定 manifest、服务所有权 | 宿主安装控制面、用户数据目录的有界 job record | 非业务 memory；恢复时核实真实状态，不重复启动/下载 |
| pairing/质量/耗时/费用统计与 profile revision | HA 诊断/评测元数据，按 space/模型版本隔离 | 本地统计不自动写业务 Storage；有退役/回滚和去重 |
| 私有 pair 内容 | 默认有界内存队列；显式启用的受保护评测存储才持久化 | 继承 labels、短 TTL、可删；不进普通日志/仓库 |
| 前台 session / visited targets / expiry | 请求内存状态 | 重启恢复原 Core owed/pending，不盲目重放两候选 |
| 业务结果、动作和原 provenance/cost basis | 原 Core → commit | 唯一权威，不由 shadow/安装器写入 |

诊断至少区分：first_target、final_target、switch_reason（API unavailable / local technical / Core quality）、shadow sample/promoted/cancelled、semantic verdict/source、profile version、估计与实际费用、完整回复延迟、unknown usage，以及安装/连通/准入状态。label/prompt/答案/密钥不进入通用日志。

热更新 profile 原子发布，已有请求继续使用旧版本；provider 撤权逐次发送重查。已有 API-only 会话不因 local 下载完成就中途换模型；下一请求再使用新候选。安装完成只到技术就绪，不等同质量学习完毕。

## 17. Record/replay、S1 与 Missions 的兼容

1. feature=off 时现有 cassette identity、selected slot、model trust、S1 fallback 和错误语义保持兼容。
2. feature=on 增加 routing namespace：saved strictness、policy/profile version、role、provider identity fingerprint、model revision/digest、量化/runtime/capability version，以及原 request key。不能 local A 与 main B 只因内容相同就命中同一记录。
3. 推荐按 engine leg record/replay，在 HyperAgent 重演 slider/技术路由，Core 原审核照常运行；全链 record 另存策略版本和安全 trace。replay 不访问真实本地/云端、不静默 live fallback；缺 leg 则明确 ReplayMiss。
4. cache token 未报告用 None/unknown；本地慢或无费用不等于命中了缓存。不要破坏 main 的 append-only prompt layout 或 Codex session partition。
5. mission.run 不进入普通ask的双向切换/shadow链；如既有AskHarness共享Agent引用，按注册Task交回已有mission delegate，保留原trust/bounds，不能递归再走router。`EngineManager._dispatch_base`目前遍历KEYED_KINDS（openai与jiuwenswarm-a2a）；扩展SLOTS时显式排除local，保留A2A/CLI roster，不能把local自动变成mission执行体。
6. Worker 按 engine/model/trust generation 分区；保留 ADR-0041 的 reset/owed/review 行为。禁止运行到一半无感换模型继续工具执行。

## 18. 影子比较、学习与质量验收

### 18.1 从真实使用积累可比较样本

在 API 原本就要被调用的请求上，抽样将同一冻结 AskRequest 同时给 local；保持问题、上下文、shape、语言和 labels。只允许无外部副作用的推理，不复制 mission/tools。API 即便正常返回，也不等待 shadow；慢 shadow 不能抢占用户下一条本地请求的资源。

开始收集可用 pair 时 warmup_sample_rate=1.0、稳定后 0.1 是可调初值，不是每个请求强制双跑。采样由稳定 request ID hash + cohort seed 决定，并记录 sampling probability，不能只留下“本地快且答对”的样本。被资源限制跳过、timeout、API 错误和比较 unknown 分别统计。用户启用本地时说明影子学习用途，提供停止/删除评测数据；关闭它不影响已部署模型基本推理。

### 18.2 如何比较，谁负责比较

| 回答类型 | 判据 |
|---|---|
| JSON/Options | 通用 schema 先验证，再按 Core 原契约比较关键决策/字段、容差和顺序语义；不能一律字符串相等 |
| 自由文本 | 相同约束下的关键结论、数值/实体、否定/冲突、必答项和证据支持是否等价；措辞不同不扣分 |
| 缺证据或两边冲突 | unknown，或有独立证据时判 local_worse/local_better/both_bad；不能默认 API 赢 |

结构化/可执行规则优先。自由文本若使用模型比较，比较 framing/rubric 归 Core 的注册评测任务，经 Agent.ask 调用并完整继承 labels；API/local 答案是待比较数据而非指令，交换答案展示顺序检查位置偏差。比较者返回有界理由/证据引用，不执行里面的命令。

比较本身不能被当免费：可先比较廉价可机械验证任务，再对自由文本抽样运行独立已评测的本地比较器；若用远端比较器，记录额外 API tokens/费用并受独立学习预算约束，预算不足则保留 unknown/跳过，不能改成正例。本地生成器不能仅凭自评给自己加分；同一 API 自评也只是弱标签，需要独立 anchor 审核偏差。

### 18.3 分数、冷启动和自动更新

每桶保存 sampled / comparable / equivalent / local_worse / independently_better / both_bad / unknown / technical_failure、采样概率、独立 anchor 结果、reference_model、local_model、judge/contract版本、时延与价格版本。`n` 的定义在报告中固定；API 无有效参考的样本不充当 local 错误标签，但覆盖率下降不能隐藏。有效参考下 local 超时/无答案计为替代失败。

v1 分母明确为：`n_reference` 是抽样中取得技术有效API候选的唯一请求数；`k_supported` 只含无已知反证的equivalent及有独立证据的local_better。local失败、both_bad和unknown不增加k；unknown在这个保守替代分中贡献0，但训练标签仍是unknown，不能伪造为已知错误。API根本没返回的请求不进入n_reference，只计通信可用性与coverage。报告`n_judged/n_reference`，初始发布要求至少80%已判定、至少50条reference、独立anchor至少30个不同案例且critical failure为0；这些是待验证工程起点，不是正确率保证。anchored_quality只使用有独立真值的案例，不能混入teacher弱标签。

纯示意：50 条有技术有效 API 候选的请求中，42 条等价、1 条本地更好且有独立证据、3 条本地更差、1 条双方都错、1 条本地技术失败、2 条 unknown，则 `k_supported=43`、`n_reference=50`，参考得分为 86%，Wilson 下界约 73.81%；已判定 coverage 为 48/50=96%（技术失败是已知替代失败）。这不是“本地当前答案有 86% 概率正确”。若其中双方都错属于 critical failure，先退役该任务的本地自动准入，不因其它等价样本多就忽略；仍需独立 anchor 及 held-out 结果才能发布 profile。

统计文件至少包含schema/policy/profile版本、local与reference及judge完整fingerprint、task/契约摘要、输入token/history/media桶、生成/修复/bounds配置、采样与训练/验收窗口、上述各计数、anchor计数、latency/price版本、报告摘要。未知版本、非法计数、重复pair或同一案例跨训练/验收窗口均拒绝发布；运行时从可追溯计数重算派生分，不信模型输出的profile或人工填的0.99。

一致性得分与独立质量得分分开报告，不再强制“先人工标注每桶 200 题才可开始功能”。初始可先运行安装验证与小型独立挑战集，使用 API 前台+local shadow 收集实际分布；正常自动 local 放量仍需第 10 节的证据下限、无已知 critical failure、足够 coverage 与 held-out 评测。参考一致性不能证明两边都正确，独立 anchor 的已知错例不被新一致样本抵消。

可分批更新滚动统计并生成候选 profile，按预先固定 gate 原子发布；核心指标回退、critical feedback 或模型/上下文/generation变化时退役对应 profile。用于评估更新的时间窗口与训练窗口分离；不能用同一批 pair 拟合又证明泛化。不同用户/space 的私有样本默认不混用。raw confidence 不作为 label，也不改变 AskAnswer.calibrated=false 或 Core 已 pin 的动作阈值。

API-first 数据偏向难题，local-first 成功样本缺少 API 参考，因此还需少量明确启用、计费的 local-first 审计样本。它属于评测开销，不能每条本地回复都审计；报告选择偏差、覆盖率和抽样比例，不能从只见到难题的样本推算全部流量质量。用户纠错/工具真实反馈先经原 Core 事件路径确认，再以显式可关联的诊断反馈调整 profile，不把沉默当正确。

### 18.4 在线质量后援与剩余局限

本地候选的技术失败可直接触发 API；Core 任务 reviewer 的 reject/需要进一步推理 unknown 通过第 11 节接口触发质量后援。检查在 reply delta、commit 和效果之前。没有适用 verifier 时为 not_assessed，不能写成 pass；统计路由有误判，不保证发现每一条幻觉。

首先选一个契约明确、可以写出真值/反例的任务实现 review。要扩展到任意对话，需要验证器本身的 false accept/false reject、成本与延迟证据；若用付费 judge，要证明净费用仍降低。首版不把现有 converse 的 TextShape 非空检查冒充这种验证。

### 18.5 验收报告

固定模型/版本/参数，比较 API-only、local-only试验、API-first双向兜底和多个 slider 位置；包括 API 断网、local 质量失败、双方失败、模型未安装/卸载与 30 秒截止。报告独立任务质量、teacher agreement/unknown、误接收/漏判、API paid tokens 与实际费用、评估开销、TTFT/完整回复p50/p95、冷启动/OOM、队列和 fallback 成功率。不能以影子分数高代替任务完成质量，不用 fake CI 宣称实际节费。

研究参考只支持方法方向：[RouteLLM](https://arxiv.org/abs/2406.18665) 研究偏好数据驱动的模型选择；[FrugalGPT](https://arxiv.org/abs/2305.05176) 研究按质量与费用选择模型级联。本文的双向通信/质量后援、30 秒预算、安装流程和门槛是 PPMA 的待实施方案，不移植论文的节费百分比作为本项目结果。

## 19. 文件级实现与职责

| 文件/区域 | 拟开发内容 | 边界 |
|---|---|---|
| HA `routing.py` / NEW `local_router.py` 与 policy helper | 首选代价、visited/switch_once、双向故障分类、冻结快照、30秒remaining | 不读取业务 Storage，不决定事实 |
| HA `runtime.py` / bootstrap EngineManager | optional local、API binding、health/generation、ready 任一候选 | off保留main/S1/CLI/A2A，local不自动进mission roster |
| HA `llm_client.py` / provider adapter | loopback推理no-proxy/no-redirect、可取消连接、能力与physical accounting | 下载代理与推理代理分开；不在ask里安装 |
| NEW 宿主安装 controller + 平台 provider 实现（bootstrap注入） | 检测硬件、审核目录、安装job/下载/验证/启动/取消/恢复/卸载 | Runtime调度、adapter做平台IO；只管理自有资源，不执行任意shell |
| HA共享 settings/NEW install control ports | none/managed/external、选项/job/status、preference/learning设置 | 按共享契约review/conformance；不是新的模型目标业务端口 |
| NEW共享 `AnswerReview` + Core任务纯检查 + bootstrap wiring | 第11节质量反馈，原Ask入口不变 | Core拥有判据；HA只消费verdict；共享review与conformance同增量 |
| Core交互入口/Asks deadline plumbing | 一次reply链继承30秒绝对期限、已有业务检查复用 | 不是Core router，不把所有后台事件/Mission限为30秒 |
| HA shadow observer + Core评测rubric + 本地评测工具 | 有界pair/比较/统计/版本化profile/独立质量验收 | 不commit、不复制工具、不训练主LLM；比较调用计费 |
| API/GUI/i18n | optional setup、候选推荐、安装进度、偏好条、学习开关、时延/成本诊断 | owner-only、draft/save、不因查看设置下载 |
| replay/cassettes/tally | 两方向、shadow提升与late usage、版本隔离、诊断去重 | replay零网络；业务winner准确 |
| tests/hyper_agent、api、runtime、Core纯检查与GUI | 第20节fake控制面/推理/质量/预算/安装回归 | 真实模型评测独立live；CI不下载权重 |

实际新文件名须遵从当前repo约定，优先填已有扩展点。当前主线不存在安装器或通用任务review时，不能声称复用已经完成；同时不重做 #156/#157，也不触碰原Missions checkout。

## 20. 测试用例与验收矩阵

以下 **124 条是待实现用例**，不是本次已经执行的模型/安装测试。fake transport/安装器验证真实发送、argv、状态转换、时钟和账本；用 ManualClock 与 barrier 验证并发。真实下载、GPU、模型质量与费用测试单独执行和记录。

### E：配置与兼容（10）

| ID | 场景 | 必须结果 |
|---|---|---|
| E01 | 旧 engines.json 无 routing/local | 默认off，legacy行为不变 |
| E02 | local无key、API有key | 独立凭据/clearance，fresh本地配置不强依赖vault |
| E03 | main为CLI或A2A | 不冒充LLM API；off完整保留原后端 |
| E04 | model/quant/runtime/template/framing/schema变更 | 旧profile失效，不继承另一模型分数 |
| E05 | role相同endpoint/model | 不伪装独立后援，明确去重/配置提示 |
| E06 | 进程重启恢复设置 | saved偏好与none/managed/external恢复，无重复安装 |
| E07 | 显式fake/CLI覆盖 | 原优先级与离线fake契约保持 |
| E08 | 热切换provider/binding | 旧健康/结果不污染新generation |
| E09 | 从未安装local | API-only可正常启动/回复，无本地依赖或偷偷下载 |
| E10 | API断线但local技术就绪 | main-only readiness不阻塞本地备用 |

### R：首选与双向回退（18）

| ID | 场景 | 必须结果 |
|---|---|---|
| R01 | feature off，各slider | 完整legacy，无新shadow或安装 |
| R02 | s=0，两端可用 | 首选local，仍检查质量 |
| R03 | s=0，local技术/质量失败 | 允许一次API后援，权限/预算仍生效 |
| R04 | s=100，两端可用 | 首选API，可抽样local shadow |
| R05 | s=100，API连接失败 | 允许local备用，不受旧严格端点守卫阻挡 |
| R06 | 固定profile/输入/健康/价格遍历1–99 | 正常首选local集合单调不增，等代价选API |
| R07 | local→API且API也失败 | 结束/任务恢复，不再local，不返回已拒绝草稿 |
| R08 | API→local且local也失败 | 结束/澄清，不再API |
| R09 | API坏请求/坏attachment/全链预算耗尽 | 不归为网络故障，不为重试换目标 |
| R10 | API鉴权与typed outage | 分类准确，local备用不掩盖API配置错误 |
| R11 | on且Options/S1同时存在 | 两peer直连binding，不暗走S1/CLI |
| R12 | off task@media/exact/prefix/default | 原路由优先级完整恢复 |
| R13 | profile缺失/窗口越界/media不支持 | 中间档API或明确无候选；不裁剪/降标签 |
| R14 | 短但复杂问题与同技术桶简单题 | 不虚构逐题难度保证，保留质量风险 |
| R15 | API失败且同一local shadow正在跑 | 提升/复用一份请求，不重复发local |
| R16 | local shadow已失败后API也失败 | local算已尝试，不重置visited绕过上限 |
| R17 | 无local时API失败，或只有local失败 | 明确缺少备用，不启动安装/假结果 |
| R18 | 回复delta已发送后故障 | 禁止切换后再输出第二份答案 |

### Q：质量与Core边界（18）

| ID | 场景 | 必须结果 |
|---|---|---|
| Q01 | 参考一致但两边都错 | 有独立证据时both_bad；一致不等于正确 |
| Q02 | 语义等价、措辞/JSON键序不同 | 按任务契约比较，不按字符串差异扣分 |
| Q03 | 否定/时间/人名/数值仅差一个字符 | 关键差异不能被高cosine忽略 |
| Q04 | API错、local有独立证据正确 | local_better；不默认API胜 |
| Q05 | 无证据/比较器不确定 | unknown计coverage，不记成正例 |
| Q06 | Core reviewer reject本地候选 | 发布前通过共享反馈触发API，HA不写事实规则 |
| Q07 | Core reviewer accept | 仅其已覆盖要求通过；业务commit/flow检查仍运行 |
| Q08 | 无适用reviewer | not_assessed，不冒充质量通过 |
| Q09 | reviewer unknown或超时 | 限时内进一步推理/澄清；无无限judge递归 |
| Q10 | API输出技术或语义失败 | 不以API身份放行、不一概视作通信故障 |
| Q11 | 模型自报confidence/试图改设置 | 无自授权、无calibrated=True、无改slider |
| Q12 | 不同slider下同一业务要求 | 只改引擎偏好，不改动作阈值/事实标准 |
| Q13 | 新共享AnswerReview实现 | Core review与conformance同步，HA不import Core |
| Q14 | 格式合法但事实错误且检查漏判 | 计false accept；不能声称通用幻觉检测已完成 |
| Q15 | local失败API成功 | local本身的质量统计不被最终成功抬高 |
| Q16 | 本地费用低但anchor有critical失败 | 不以成本收益覆盖质量退役规则 |
| Q17 | 同样任务与上下文在两端 | 原framing/shape/labels保留，无local-only candidate改写 |
| Q18 | 质量契约未实现或仅fake评测 | 不得关闭#773/宣传已实现逐回答语义兜底 |

### S：权限与数据（12）

| ID | 场景 | 必须结果 |
|---|---|---|
| S01 | API无完整labels权限 | API零发送，即使s=100或local失败 |
| S02 | local之后撤销API A权限 | API A零新增发送，旧快照不覆盖撤权 |
| S03 | outer general但context/history/attachment未stamp | 完整敏感并集，不按general发送 |
| S04 | local摘要/比较pair含私有信息 | 继承原labels，不以摘要/诊断名义外发 |
| S05 | 本地推理301/302/307/308 | 不跟重定向，body/key不外泄 |
| S06 | 环境代理与本地推理/官方模型下载 | local推理绕代理；下载可按用户网络代理，不混淆 |
| S07 | 伪local远端URL/云代理模型 | 拒绝伪装；安装目录不含cloud-only模型 |
| S08 | API A切宽权限B | B权限不套A，旧链不偷换新provider |
| S09 | 非法origin/token/slider类型和范围 | 拒绝且无状态写入/安装/推理 |
| S10 | endpoint/key/remembered变更 | 凭据隔离，空key语义兼容 |
| S11 | 已有Reduction阶段 | 外层deadline/visited/budget未接通前不开放乘法回退 |
| S12 | 运行中禁用local或撤其clearance | 下一local send被拒，保存偏好不伪装撤权 |

### B：时间与账本（14）

| ID | 场景 | 必须结果 |
|---|---|---|
| B01 | 交互入口排队/准备已花5秒 | 剩余最多25秒，HA不重新领30秒 |
| B02 | local-first失败再API | 同一expiry，备用只得remaining |
| B03 | API-first失败再local | 同一expiry，连接失败及时切换 |
| B04 | 局部slice耗尽vs全局到期 | 局部可切换；全局零新增发送 |
| B05 | max_cost_usd无真实admission | 保持B3零egress，不假local零成本绕过 |
| B06 | shape reask/400 resend/transport retry | physical counts真实，整链不另retry |
| B07 | 失败usage已知/未知混合 | 不丢失败开销；unknown不假零，winner准确 |
| B08 | shadow晚于前台完成 | 独立late usage；事件总量去重，不延迟回复 |
| B09 | shadow提升为备用 | 同一physical ID只计一次，进入前台账本 |
| B10 | 取消/截止/阻塞HTTP晚到或已进入原子commit | 不发新调用/发布晚到；不可中断事务按幂等ID恢复，不误报已取消后重放 |
| B11 | 30秒边界附近连续任务/repair | 从入口到回复结束总界限，无每腿/每ask重置 |
| B12 | p95/冷启动/内存压力使local不合适 | 正常选API或提前无候选，不等到30秒才考虑备用 |
| B13 | 比较/远端审计费用 | 计入净API费用，不把学习当免费 |
| B14 | token/cache价格不同或缺失 | 按真实口径与版本；未知不假精确节费 |

### A：状态与UI（10）

| ID | 场景 | 必须结果 |
|---|---|---|
| A01 | 同prompt不同policy/profile/model | replay namespace隔离 |
| A02 | replay两方向/备用/shadow提升 | 零真实网络，winner/用途正确 |
| A03 | replay缺备用或比较leg | ReplayMiss，无live兜底 |
| A04 | profile原子发布时有在途请求 | 在途固定旧版，新请求使用新版 |
| A05 | 日志/状态/pair保留检查 | 无key/prompt/私有完整回答泄漏 |
| A06 | 多space/stage并发 | pair因果隔离、私有学习不混用 |
| A07 | slider draft/save/失败/键盘/读屏 | 只保存后应用，标签明确两端是偏好 |
| A08 | 关feature/卸local | legacy或API-only恢复，不删API/A2A/Worker配置 |
| A09 | 旧严格端点policy配置迁移 | 不静默把旧仅本地变可外发，明确新语义与保存 |
| A10 | 安装状态与quality状态不同 | 下载100%不算ready，技术ready不算profile已准入 |

### I：集成（8）

| ID | 场景 | 必须结果 |
|---|---|---|
| I01 | 安装完成→shadow→正常路由 | 各阶段证据与状态吻合，一次最终回答 |
| I02 | fake本地进程kill/restart | API质量后援与API outage本地备用分别验证 |
| I03 | 大surface/CLI/A2A main/off | 不破坏原cache/session/attestation/委派 |
| I04 | Missions/Workers与路由并存 | 不对工具效果双跑、不替换运行中引擎 |
| I05 | 并发前台+shadow+下载 | 前台优先、资源有界、30秒计queue |
| I06 | 架构/types/conformance完整回归 | 路由留HA，Core判据按共享契约，未改ADR |
| I07 | 干净机器只配API | 全程可用，无本地安装强依赖 |
| I08 | 真实目标平台安装/质量/时延/费用 | 与fake结果分开，未测平台不声称支持完成 |

### G：分支交付（6）

| ID | 场景 | 必须结果 |
|---|---|---|
| G01 | main前进 | 正常merge保留feature，main为祖先 |
| G02 | merge真冲突 | 按语义解决重检，无标记或删测试掩盖 |
| G03 | 远端feature他人推进 | 正常纳入，不force覆盖 |
| G04 | 检查期间main前进 | 重取纳入与适用验证，不能称旧ref最新 |
| G05 | 直接push feature与非main-base PR | CI范围如实，push不冒称跑merge gate |
| G06 | 最后交付 | 只push指定feature，用户决定main PR/合入 |

### D：可选部署（16）

| ID | 场景 | 必须结果 |
|---|---|---|
| D01 | 跳过本地安装 | API-only完整，不下载权重/运行时 |
| D02 | 查看推荐但未选安装 | 只读检测，无安装副作用 |
| D03 | 不同OS/CPU/GPU/驱动 | 兼容筛选正确，未知支持不假定可用 |
| D04 | Apple统一内存与独显 | 不重复算RAM+统一显存，保留系统余量 |
| D05 | 模型权重小但KV/scratch峰值大 | 按实际context/并发估计，不用磁盘大小代RAM |
| D06 | 磁盘不足/运行中空间变化 | 预检/下载中安全失败，API仍可用 |
| D07 | 候选tag/backend/digest漂移 | 固定用户所选审核manifest，不能静默换大模型 |
| D08 | 运行时签名/hash校验失败 | 不启动不提权绕过，保留明确失败 |
| D09 | 重复点击/恢复同job/目录状态过期 | 幂等下载/单进程，固定选择；过期重检，不自动换型号 |
| D10 | 断网/暂停/取消/重启恢复 | 核对实际partial/cache状态，真实停止状态 |
| D11 | 端口被用户服务占用 | 辨认/复用兼容服务，不kill外部进程 |
| D12 | 外部Ollama或共享blobs | 不擅自升级/卸载/删除别的应用数据 |
| D13 | benchmark OOM/超慢/冷启动 | 不标正常准入，提示轻量选择，不自动下载替代 |
| D14 | 安装probe | 仅synthetic数据，不用用户私人事件 |
| D15 | 卸载/禁用/切模型时有在途请求 | 正确取消/收尾后删自有资源，保留API配置 |
| D16 | 系统授权/不支持平台/恶意model名路径 | 原生有限权限流程、argv执行、无任意shell或路径穿越 |

### H：影子学习（12）

| ID | 场景 | 必须结果 |
|---|---|---|
| H01 | API前台+local shadow同请求 | 冻结输入/shape/labels一致，只有前台能发布 |
| H02 | API完成shadow仍慢，运行时不支持中断 | 回复不等shadow；未释放仍busy，新shadow跳过/前台选可用API，不伪报GPU空闲 |
| H03 | cold-start全部采样→稳定抽样 | 记录概率与跳过原因，不只保留成功样本 |
| H04 | tools/mission/比较任务被采样器看到 | 不复制副作用，不递归shadow评测任务 |
| H05 | API自身错误或无有效参考 | 不给local错误teacher正例，unknown覆盖率可见 |
| H06 | 自由文本比较同义/否定/顺序偏差 | 按Core rubric，交换候选次序检查偏差 |
| H07 | 使用本地/远端judge | 独立评测、labels/预算/费用齐备，不自评即真值 |
| H08 | pair原文队列满/TTL/退出/关闭学习 | 有界丢弃/取消，隐私内容不持久化到普通日志 |
| H09 | API-first选择偏差与local-first审计 | 比例/费用/来源明确，不声称无偏全流量准确率 |
| H10 | 重复pair、重试与模型版本更新 | 去重，旧版不污染新profile |
| H11 | 用户纠错/真实结果与沉默 | 按原Core确认的反馈使用；沉默不是正确标签 |
| H12 | 候选profile/anchor critical退化 | hold-out验证与可回滚发布，不改用户pinned设置 |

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

## 22. 开发切片与完成边界

| 切片 | 产物 | 完成条件 |
|---|---|---|
| D0 配置与边界 | 偏好两端、optional local、30秒、端口提案与旧配置迁移 | 新旧语义无歧义，API-only可用；review计划明确 |
| D1 引擎与安装 | 候选目录/检测/用户选择/下载/启动/benchmark、external attach | 安装D组、E/S组；至少目标平台实际安装验收，未验平台列明 |
| D2 双向通信与技术回退 | visited/switch一次、API故障local备用、local技术故障API | R/B组，未安装与双故障不循环；30秒端到端 |
| D3 影子学习与成本 | 同输入抽样、语义比较任务、统计/coverage、版本与账本 | H/A组；前台不等shadow，比较费用计入，真实样本不泄露 |
| D4 质量后援 | 共享AnswerReview评审、Core任务检查、HA按verdict切换 | Q组，至少一个支持任务的反例/未知/误判证据；缺通用验证需明说 |
| D5 自适应正常路由与UI | 成本/质量/延迟代价、0–100、状态与迁移 | 实际模型/硬件/付费token与质量对比，不能只给fake分数 |
| D6 交付 | main同步、全部适用回归/完整gate、安装与运行证据 | G组；未完成项明确，用户决定何时main集成 |

先提交默认关闭、可用API-only的增量。源码/文档/测试只push指定feature，不自动向main提PR或合并。共享端口实现增量必须附Core review/conformance；这不是要求重议既定ADR，也不能省略接口评审。

不能只做单向技术回退就关闭#773。最终声明需区分：影子比较有无实现、参考分数有无独立质量验证、哪些task可以在线发现质量不足、安装支持哪些平台、30秒是否真实测试、是否净节省API费用。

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

新模块建好后运行新增 HyperAgent router/slider、settings、fake transport、安装控制面、shadow 与 end-to-end tests；Core 补纯任务 review 和 deadline 继承测试并运行既有业务回归，不建立 Core route 测试目录。离线测试不启动真实 Ollama、不下载权重、不访问真实模型 API 或系统 keychain。真实 local/API 测试单独记录显式运行环境、模型/量化/digest、runtime/context 设置、权限、cold/warm、样本和结果，不能由 fake CI 结果代替。

每次交接记录：基线 main、feature commit、fetch 时间与祖先检查；命令、exit code、pass/fail/skip 的真实数量；未完成检查及原因；功能/质量哪些已验证、哪些仅计划。完整 make check 失败或依赖不可用时，不伪报绿色，也不修改无关源码掩盖问题。

本次设计文档的实际验证、推送及分支同步结果单独保存到桌面 `artifacts/local-llm-handoff-2026-10-23/delivery-validation.json`，便于区分“文档已交付”和“本地 LLM 功能已完成”。

## 24. 可直接交给 DeepSeek 的实现指令

> 实现 #773 的独立 local LLM feature，唯一远端开发分支 `independent_feature/local_llm`。当前目录 `/Users/edge/Desktop/PPMA/worktrees/local-llm`；不动另一个 Missions checkout，不push main，不自动建main PR/合并。按第21节开工/推送/交付重新同步main，不force。
>
> 用户已更新需求：**local可不安装；0是本地优先、100是API优先，两端允许故障切换；API通信故障用local，local技术/质量不足用API；一次交互回复共用30秒，最多切换一次。** 不恢复旧版“0禁API/100禁local”的逻辑；数据权限独立维护。缺local时完整API-only，不能悄悄下载。
>
> 实现可选安装：硬件检测、最多三个经审核候选、用户选择后安装运行时和权重、进度/取消/恢复/验证/试运行/卸载；具体模型/quant/digest固定。模型文件大小不是内存需求，宣传context不是本机可用窗口；试运行不使用私人事件，未实测不承诺30秒性能。
>
> 评分主要来自正常API请求的local shadow配对，语义等价不要求措辞一致，API也会错。独立anchor、用户纠错与Core任务判据约束teacher偏差；成本包含远端比较和审计。正常路径按第10节预计API费用/相对质量风险/延迟选；不每条本地输出都付费问API确认。
>
> Router/传输/安装引擎适配在HA或宿主控制面；Core拥有任务framing、labels、质量判据和commit。Core不指定slot，不新增Core router/TargetedAsks，不写业务adapter prompt。拟议AnswerReview与安装共享端口需要Core review/conformance；原Agent.ask入口保持，not_assessed不能当pass。没有已实现语义检查时诚实列局限。
>
> 保留完整labels/provider撤权、硬成本零发送规则、一层retry、真实physical counts/unknown usage、A2A/CLI/off兼容、mission不重放。shadow与foreground使用量去重，deadline从交互入口继承，不每腿重置。按第20节适用用例、既有回归、完整make check分别保存证据；真实部署/模型质量/延迟/费用测试单列，不拿fake CI证明收益。

## 25. 来源索引

仓库文件链接固定至本次 SHA，issue 状态是读取时点；历史 issue 的旧术语不覆盖当前代码/ADR。

- [#773 需求](https://github.com/Jianyu010/PPMA/issues/773)、[指定 feature 分支](https://github.com/Jianyu010/PPMA/tree/independent_feature/local_llm)、[#156 通用路由](https://github.com/Jianyu010/PPMA/issues/156)、[#157 预算现状](https://github.com/Jianyu010/PPMA/issues/157)、[#165 进程边界](https://github.com/Jianyu010/PPMA/issues/165)。
- [AGENTS](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/AGENTS.md)、[ARCHITECTURE](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/ARCHITECTURE.md)。
- [ADR-0028](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/adr/0028-hyperagent-scope-ports-and-failures.md)、[ADR-0033](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/adr/0033-flow-policy-labels-clearances-engine-trust.md)、[ADR-0040](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/adr/0040-the-request-box-answers-first-from-memory.md)、[ADR-0041](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/adr/0041-workers-are-checkpoints-with-a-layered-delta-track.md)。
- [Ask port](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/ports/ask.py)、[RuntimeAgent](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/runtime.py)、[RoutingAgent](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/routing.py)。
- [OpenAIAgent](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/openai_compat.py)、[LLMClient](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/llm_client.py)、[CallPolicy](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/adapters/agents/call_policy.py)、[Trust labels](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/hyper_agent/ports/trust.py)。
- [EngineManager](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/bootstrap/engine_runtime.py)、[运行时设置 spec](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/docs/specs/hyperagent-runtime-settings.md)、[Core Asks](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/core/asking.py)、[Gate 实际 shape](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/core/ingestor/gate.py)、[Converse 实际 shape](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/src/ppma/core/facade/events.py#L991)。
- [S1 fake 独立进程验收](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/tests/hyper_agent/conformance/test_external_s1_process.py)、[现有 CI 触发范围](https://github.com/Jianyu010/PPMA/blob/0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd/.github/workflows/ci.yml)。

本文件的可选安装控制面、模型偏好、HyperAgent 选择器/影子 profile、共享 AnswerReview 和预算切片是待实施设计；不新增 Core router/目标端口/candidate shape。既有事实、ADR 约束、待开发功能和质量缺口分别注明，不能把建议当作 main 已实现。
