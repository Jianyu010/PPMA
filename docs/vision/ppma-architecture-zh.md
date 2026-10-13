# PPMA Core Architecture — original (zh, text extraction)

> **Historical (2025-09-25).** Superseded by `ARCHITECTURE.md` (whole-system map since 2026-10-13, #173). Domain packages were replaced by ADR-0013, memory became its own model (ADR-0016–0018), chat moved to agents (ADR-0020), the Agent Module became Missions, and the bridge and HyperAgent are new. Read it for history, not for current boundaries.

> Machine-extracted text of `ppma-architecture.html` (diagram page, 2025-09-25). Kept verbatim for fidelity.
> The maintained English architecture, updated with day-0 decisions, is `ARCHITECTURE.md`. Where they disagree, `ARCHITECTURE.md` + `docs/adr/` win.
> Name note: this document says "Persistent Proactive Memory Architecture"; the current name (since 2026-10-08) is "Persistent Proactive Management Agent".

PPMA Core Architecture
Persistent Proactive Memory Architecture
PPMA Core Architecture
以持续维护状态与记忆为主线；由门铃事件驱动运行时，按需调用隔离的目标驱动 Agent。
能力分层视图
运行时组件视图
应用层 · 面向不同角色的产品出口
LearningPal学习记录、笔记与复习
TeachingPal课程、作业与教学事务
ResearchingPal研究项目、分支与探索
↓ 每个应用必须绑定自己的 Domain Package；应用语义不塞进通用内核，也不藏在 Agent Hub 里
Domain Packages · 应用的直接运行依赖应用定义“什么是状态、事件和合格工作”
LearningPal Package学习领域包
概念、课程、学习目标与掌握度的领域模型
笔记/课件/练习的事件映射、复习触发与学习任务模板
学习地图、回顾卡片与提醒的界面投影
TeachingPal Package教学领域包
课程、班级、作业、课件、评分与学期节奏模型
教学来源与截止期映射、检查规则及备课/批改任务模板
课程进度、待办与教学报告的界面投影
ResearchingPal Package研究领域包
项目、假设、证据、分支、决策与风险模型
论文/数据/实验/Git 事件映射，研究审查与探索任务模板
项目拓扑、进度、分支及研究简报的界面投影
依赖关系：Domain Package 是 PPMA 的显式输入契约。它描述 schema、事件映射、触发/工作模板和界面投影；Persistent Runtime 与 Epistemic Core 据此解释事件，Autonomous Agent 据此取得任务定义。没有领域包，应用接入和领域任务都无法完整执行。
↓ 共享接口与状态维护能力 ↓
PPMA · Persistent Proactive Memory Architecture
内核关注持久运行、状态解释与演进；目标驱动的 ReAct 闭环是按需启动的执行部件
一级组件 01 · 驱动与调度
Persistent Runtime Core01
Doorbell-triggered daemon。维持进程与队列，接收自激活、输入激活和条件激活；先用轻量 System-1 分类与门控决定路由，不把每个事件都升级成大模型调用。
Doorbell & Event Ingress
接收用户操作、文件/服务变更、webhook、定时器和内部状态事件。
System-1 Router
去重、类型识别、优先级/置信门控、目标组件分发；复杂语义再交给 Epistemic Core。
Activation & Job Lifecycle
检查触发条件，创建队列项，调度、重试、暂停、超时和恢复受限工作。
Surface Delivery
向应用推送通知、进度、待审事项和状态刷新；支持用户响应回流为新事件。
一级组件 02 · 判断与权威状态变更
Epistemic Core02
维护“系统当前相信什么、根据是什么、哪些变化可以接受”。它返回有类型的决策和候选变更；只有经其裁决的变更才能成为权威状态。
Input Interpreter
先做确定性解析与校验；必要时用 LLM 抽取语义，输出带来源和置信度的候选事件，不直接写库。
State & Memory Maintainer
追加事件、更新版本化状态投影、维护引用/来源、去重与基础保留策略。
Context Compiler
按领域包与任务范围检索状态、拓扑、原始材料和产物，组装有来源的查询/任务上下文。
Decision & Commit Gate
裁决 no-op、状态更新、通知/追问或启动任务；验证产物、权限、来源和状态补丁后再提交。
慢线研究项：细粒度记忆分类、复杂巩固/遗忘与自动重写策略保持为可插拔实验，不作为当前内核的稳定前提；先以事件账本、当前状态投影、来源引用和简单保留规则落地。
一级组件 03 · 可选执行模块
Autonomous Agent Module03
按需承接有边界的小项目，运行目标驱动的 ReAct / 工作流闭环。不是 PPMA 的常驻主线，而是 Persistent Runtime 创建、监控和回收的受限执行单元。
Job Envelope
由 Runtime 按 Epistemic Core 的裁决组装：目标、领域任务模板、允许的上下文、工具范围、预算与停止条件。
Isolated Sandbox
隔离的文件空间、凭据与工具权限；Agent 仅访问显式挂载的输入和暂存目录。
Agent Worker
内部规划、ReAct、调用技能或第三方 Agent 适配器，执行 bounded goal-oriented work。
Result Staging
返回报告、证据引用、产物和 proposed state delta；所有输出先进入暂存区等待裁决。
写入边界：Agent Sandbox 对权威数据库/文件系统没有直接写权限。Epistemic Core 决定给它什么输入，并判断哪些输出可入库、落盘或呈现。
一级组件 04 · 持久化基底
Persistence Substrate04
State Database
权威状态、事件/版本索引、关系拓扑、任务与通知元数据。
File / Object Store
原始输入、用户文件、Agent 产物和审核通过的派生文件。
Derived Indexes
全文/向量/缓存等可重建索引；不取代权威状态与来源记录。
Runtime、Epistemic Core 经受控存储 API 读写；Agent 只接触沙箱暂存区。Epistemic Core 是权威状态的提交裁决者。
横向扩展接口 · 不属于状态真相源
Skills & Agent Extension Hub
技能/工作流注册、版本管理、第三方 Agent harness 适配（如 Codex、Claude Code、WorkSwarm）。由 Runtime/Agent 按任务契约调用。
Protocol Hub
可复用的执行规范/行为协议，以及 MCP、A2A、CLI 等通信适配。领域包声明使用哪些协议；沙箱与 Runtime 负责实际权限执行。
Domain Package 定义“这个应用的对象和工作是什么”；Hub 提供可复用执行扩展/协议。二者有明确依赖，不互相替代。
模型服务轻量分类器 · LLM 推理服务 · 本地或云端模型
运行基础设施桌面端 · 服务器 · NAS · HPC · 云端
外部数据与工具文件 · 日历 · LMS · Git · Web · ELN · 仪器
按运行边界拆成一级组件，再在组件内部定义模块。箭头表达调用/数据方向；存储是共享基底，Hub 是横向扩展接口，不与运行主链混成一层。
LearningPal学习工作区 / 笔记 / 复习卡片
TeachingPal课程 / 作业 / 教学进度面板
ResearchingPal项目拓扑 / 分支 / 研究简报
组件 00 · 应用边界
Application Integration Layer + Domain Package每个应用必需
Input & Event API
接收用户命令、数据源更新与应用内部事件；适配器将它们规范化后送到 Doorbell。
Contextual Query API
聊天/查询请求进入 Epistemic Core 的 Context Compiler，构建项目语境后生成回答。
State / Topology / Surface API
向产品界面提供经裁决的状态、关系拓扑、通知和进度视图，并接收用户确认或修正。
App-bound Domain Package
提供领域 schema、对象拓扑、事件映射、触发/工作模板与 UI 投影。Runtime、Epistemic Core、Agent Job Envelope 都显式读取同一版本。
所有权：应用拥有交互体验与领域包；共享内核拥有调度、状态裁决、执行隔离和持久化机制。领域包是应用对内核的直接运行依赖。
↓ 输入激活 / 定时激活 / 条件激活；Contextual Query 可沿独立 API 路径进入 ↓
一级组件 01 · 常驻运行主线
Persistent Runtime Coredoorbell-triggered daemon
1.1 Doorbell & Event Ingress
统一接收文件/服务变更、用户动作、日历/定时 tick、内部状态事件；签发 event id，做幂等和基础校验。
1.2 System-1 Classifier & Router
用轻量分类器/规则快速识别事件类型、紧急度、重复项和候选去向；简单事件直接短路，复杂语义转交 Epistemic Core。
1.3 Activation Policy & Scheduler
根据应用配置、用户偏好、时间窗、资源预算和当前工作状态，决定忽略、延迟、合并或创建 job。
1.4 Queue & Lifecycle Supervisor
维护工作队列和生命周期：排队、并发控制、重试、暂停/恢复、取消、超时、审计与崩溃恢复。
1.5 Surface Delivery
将通知、追问、状态摘要、Agent 进度送回对应应用接口；用户响应再作为新的 doorbell event 入站。
1.6 Integration Clients
调用 Epistemic Core、受控存储 API、Skills/Agent Extension Hub、Protocol Hub；不自行判断领域真相或提交状态。
组件输出：发送给 Epistemic Core 的 Normalized Event / Query Intent，或由 Core 返回的 Activation Decision（NOOP、UPDATE_STATE、NOTIFY/ASK、START_JOB）。Runtime 负责执行路由与生命周期。
↓ Runtime 将规范化事件、领域包版本和最小必要状态引用交给 Epistemic Core ↓
一级组件 02 · 认识与状态裁决
Epistemic Core所有权威状态变更的判断边界
2.1 Input Interpretation
确定性适配/校验优先；需要理解非结构化材料时调用语义模型，输出 typed candidate event、实体/关系候选、来源与置信度。
2.2 Context Compiler
结合 Domain Package，从数据库状态/拓扑、事件账本及文件引用中检索、裁剪并组装带 provenance 的查询或 Agent 输入包。
2.3 State & Memory Maintainer
维护事件、版本化当前状态、显式关系和来源指针；采用去重、冲突标记、简单 retention 等可验证的基础操作。
2.4 Decision & Output Gate
判断事件对状态的意义，选择 no-op/提交候选更新/通知追问/创建 job；审查 Agent 输出范围、证据、权限与 schema。
2.5 Commit & Projection Service
通过受控存储 API 原子提交被接受的事件/状态补丁、文件引用和 provenance；更新应用可读的 state/topology projection。
2.6 Answer & Surface Composer
为 contextual chat、进度卡片和 full report 生成带依据的表达；输出交给应用层呈现，语义内容仍受 Gate 约束。
当前可落地基线：事件账本 + 当前状态投影 + 明确拓扑/来源 + 基础去重与保留规则。慢线：MnemonicOS/MemoryOS 式细粒度分类、记忆巩固、自动遗忘与大规模语义重写作为可插拔实验策略，不阻塞稳定内核。
↓ Epistemic Core 返回有类型的 Activation Decision；Runtime 执行对应分支 ↓
A · NOOP / 延后
重复、低置信或当前不需干预的事件被记录/合并/延后；无需启动大模型或 Agent。
B · 状态 / 用户界面更新
Epistemic Core 提交被接受的状态补丁，Runtime 通过 Surface Delivery 更新通知、进度、问题或报告入口。
C · 启动有界 Agent Job
Runtime 排队并监督任务；Agent 获得受限输入与工具，结束后结果返回裁决，不直接成为事实。
↓ 仅 C 分支进入自主执行沙箱；Agent 输入由 Epistemic Core 编译，运行由 Runtime 监督 ↓
一级组件 03 · 受控的 goal-oriented execution
Autonomous Agent Moduleisolated sandbox
3.1 Job Admission & Envelope
校验任务模板与预算；Job Envelope 含 goal、完成标准、领域包/协议版本、允许上下文、工具 scope、截止时间和停止条件。
3.2 Sandbox Orchestrator
创建临时隔离环境，挂载白名单输入与暂存目录，注入短时凭据，限制网络/工具/算力并收集审计记录。
3.3 Goal-driven Worker
在沙箱中执行 ReAct、可复用工作流或第三方 Agent harness；它可产生中间步骤，但不访问内核的权威写接口。
3.4 Result Staging & Return
将报告、证据、产物、执行日志及 proposed state delta 打包返回 Runtime/Epistemic Core；结果处于 pending 状态。
强隔离契约：输入侧由 Epistemic Core 决定提供什么；输出侧由 Epistemic Core 决定接收、拒绝、要求补充证据或转人工审核。Agent 在沙箱内可写自己的工作目录和暂存产物，但不能写 PPMA 的权威数据库或正式文件区。
↓ Agent 返回 proposal/artifacts → Epistemic Core 验证 → 通过后提交权威状态并发布界面更新 ↓
一级组件 04 · Persistence Substrate保存真相与原始材料；不是 Agent 的工作内存
State & Event Database
事件历史、权威当前状态、版本、任务/通知元数据、领域对象与关系拓扑。
File / Object Store
原始输入、用户文件、已审核正式产物；隔离沙箱的暂存文件通过审批后才导入。
Search / Derived Index
全文/向量索引和缓存由权威数据派生，可重建；索引命中附回原始来源与权限上下文。
横向依赖 · Extension Hubs被 Runtime / Epistemic Core / Agent Module 按契约调用
Skills & Agent Extension Hub
子模块：Skill / Workflow Registry、版本与兼容性、Codex/Claude Code/WorkSwarm 等 Agent Harness Adapter。它提供可调用的执行能力，不决定领域状态是否成立。
Protocol Hub
子模块：可复用行为/操作协议（如研究核查规范、教学流程）、Agent 输入输出契约，以及 MCP/A2A/CLI 等接口适配器。领域包声明需要哪些协议；运行权限仍由 Sandbox/Runtime 强制执行。
模型服务轻量 System-1 分类 · 语义模型 · 生成模型
计算与部署本地 · 服务器 · NAS · HPC · 云端
外部事件 / 能力源文件 · 定时器 · API / MCP · LMS · Git · Web · ELN
认识论与项目语义
项目知识与长期记忆
执行与分布式运行
产品边界与基础服务
