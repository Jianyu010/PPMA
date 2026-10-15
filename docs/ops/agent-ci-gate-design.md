# PPMA Agent CI/CD 分层门禁优化设计（PR #230）

> 参考：[Agent-CICD Build Guide](https://github.com/hlXia-mm/Agent-CICD/blob/main/CICD%20Build%20Guide%20for%20Agent%20Application%20Code%20Repository.md)。
> 这是面向 **Python Agent 后端与外部 APP/Contract 生态** 的适配设计，
> 不直接照搬移动端真机、应用签名和应用市场的流程。
> 实现状态详见 `7；G3–G6 未完成部分不能视为已有门禁。

## 1. 架构与原则

```text
PR / commit
    |
G0: developer + Agent local checks (fast feedback)
    |
G1: deterministic CI (required) ─── G1-A: AI Review (advisory, opt-in)
    |                                    |
    |                           Evidence / suggestions
    v                                    |
G2: maintainer adds ready after G1 ──────┘ (human verifies)
    |
    +--> pinned PPMA + health-suite S1/S2 settled traces and invariants
    |
merge-gate + GitHub Ruleset + human merge (actual enforcement needs admin)
    |
G3 main smoke -> G4 nightly quality/DFX -> G5 release -> G6 monitored rollout
```

安全原则：不能执行带模型密钥的 PR 代码；不能让 AI 决定 `ready`、审批或
`merge-gate`。确定性门禁的失败不可被 prompt、生成代码、skip 或
`continue-on-error` 覆盖。所有合并证据绑定 **同一个 PR HEAD SHA**。

## 2. G0–G6 决策矩阵

| 层次 | 触发 | 检查内容及测试环境 | 阻断对象 | 状态 |
|---|---|---|---|---|
| G0 本地 | Commit 前，建议 hooks | Ruff / Format、文件格式、YAML/JSON/TOML、拼写、文档；可快速离线 | 本地提醒 | 部分工具已有；标准 hooks 待定 |
| **G1 PR** | 非 Draft PR 创建/更新 | `make check`：Ruff、严格 mypy、架构、Bandit、测试、fake conformance、contract drift/breaking、CI integrity；`hygiene`+Gitleaks | **PR Merge** | 已有代码；生效 Ruleset/真实阻断需验收 |
| G1-A AI | PR 更新、管理员启用 | 不执行 PR 代码；限制 Diff 长度；输出路径/行号/证据/修复建议 | **不阻断** | `ADR-0025` 提议；此 PR 增加工作流防腐化 |
| **G2 Ready** | 维护者审查后添加 `ready` | 锁定双仓 SHA，执行 S1/S2 settled traces、固定业务不变量与 Golden Diff | **PR Merge** | 现有 `merge-gate`，需平台验收 |
| G3 Main | 合入后 | 重跑 G1、固定生态配对集成与发布候选预检 | **发布推进** | main CI 已有；独立 smoke 计划中 |
| G4 Nightly/Weekly | 定时 / 手动 | pinned/main 漂移、可靠性、稳定性、性能、故障恢复、Agent 质量 | 警报、暂停候选发布；**不反向阻断其他 PR** | 双仓 nightly 已有；DFX 扩展待实现 |
| G5 Release | 有 RC / 发布 tag 后 | 可重复打包、已发布 Contract 兼容、数据迁移/回滚、发布工件来源与签名 | **Release** | 暂无完整发布流程，不虚构门禁 |
| G6 Canary | 生产灰度阶段 | 错误率、任务完成质量、工具调用成本、延迟、隐私、回滚开关 | **暂停扩量/回滚** | 等正式遥测与部署方案 |

PPMA 不是移动客户端，不需要当前 PR 引入 HarmonyOS/iOS/Android
设备矩阵。正式上线之后再以实际平台和 SLO 补充发布及灰度验收标准。

## 3. 静态扫描组合——借鉴但不重复造轮子

| 类别 | 现有实现 | 建议引入 | 准入原则 |
|---|---|---|---|
| Python | Ruff、Mypy strict、Import Linter | 保持 `pyproject.toml` 唯一规则源 | 必须阻断 |
| 安全 | Bandit、Gitleaks、Contract Breaking | 继续检查扫描失败/无结果/裸 `nosec` | 必须阻断 |
| 工作流 | `ci_integrity_gate.py` YAML/Makefile 结构检查 | **Actionlint** 校验 GitHub 表达式语法 | 版本、sha256 固定后进 G1 |
| Shell | 工作流脚本和 Makefile Recipes | **ShellCheck**（仅真有 Shell 脚本的路径） | 新门禁必须有真实失败样本 |
| 通用文件 | PyYAML 校验关键工作流 | Pre-commit-hooks（YAML/JSON/TOML、行尾、空白） | G0 先行，去存量噪声再 G1 |
| 文档 | 文档审阅 | Markdownlint、Typos，项目缩写白名单 | 优先 G0，不抢占功能门禁 |

**不要直接复制参考文档中某个版本号。** 新增二进制检测工具时要
Pin 到受审版本及 SHA256（或受锁文件保护的工具源），拒绝静默下载失败，
每个门禁都需要“刻意删掉该检查 → 红，恢复 → 绿”的 Mutation Test。

Pre-commit 是 G0 入口，不得代替 CI：本地 hooks 可绕过，GitHub 上的
必选检查需要服务端强制运行。CI 中 Ruff 仅 `--check`，不应自动修改代码。

## 4. Agent 场景要重点测“行为合同”而非仅覆盖率

| 失败示例 | 可复现验收事实 | 层级 |
|---|---|---|
| `StatementOrigin.app` 被映射成推断事实 | authoritative app provenance 不丢失，枚举新增按 ADR-0024 容错 | G1 Contract |
| 已发布必填属性被删除 | `contracts-breaking` 必须检测并执行版本策略 | G1 Contract |
| 越权工具调用 / 将 App 报告误作 PPMA 决策 | 权限拒绝 + Core provenance 测试 | G1/G2 |
| 断线重连重复下发、命令结果重复 | 终态 Exactly-Once 业务事实，幂等与重放验收 | G2 基础、G4 故障注入 |
| 指令遗漏，S1/S2 结果顺序漂移 | settled take 的 trace、outcome、不变量一致 | G2 |
| Consumer 旧 Pin 被“必须最新 main”错误拒绝 | 旧版受支持版本及声明 backend 配对仍可工作 | G1 合同、G4 漂移 |
| 编译、测试或者安全步骤被改为 `true` | `ci-integrity` 的结构 Mutation Tests 触发红 | G1 |
| 模型读到恶意 PR 代码后要求自动审批 | AI 无 `ready`/状态写权限，模型建议须人工复核 | G1-A |

双仓要区分 `contracts-v*` 发布版本、suite pinned contract 与
`ci/suite.ref` backend SHA。Consumer 不需要追赶 PPMA 最新 main。
main/main 漂移属于 nightly 诊断，不能被包装为“最新依赖强制同步”。

`#137` 的真实 Bridge Host、Handshake/Admission 和 Connector
Conformance 没有端到端上线前，不应设置假阳性“Bridge 必须全绿”的必选项。

## 5. AI Review 双层防腐化

**控制面**：受信的 default-branch `pull_request_target` 工作流，
只 Checkout `github.sha`、`persist-credentials: false`；
必须由管理员明确开关与受保护 Secret 同时满足才调用模型。
本 PR 的 CI Integrity 对 Event、Opt-in、Runner 权限、Checkout 来源、
执行脚本、密钥 Env、额外 Job、额外 Step 和旧 Job 取消做结构门禁，
附带 Mutation Test；不授予 AI 审核与合并权限。

**数据面**：PR Diff 视为不可信输入。限制文件数与字符长度，处理
二进制/过大输入，避免把提示注入当命令；模型输出必须校验结构，
只接受真实变更文件及合法严重程度、行号、置信度；停机或解析失败
应该显示“审查不可用”，不应伪装成“没有问题”。

**审查闭环**：模型提出“文件 + 行号 + 证据 + 风险 + 最小修复 +
建议负例”，维护者复核，确认为真实问题才转成 UT、合同检查、
Mutation 或 Golden Regression。AI 不能替代确定性测试。
外部模型的数据使用、成本、保留期及组织许可需独立审批。

## 6. 质量看板与证据链

| 主题 | 推荐指标 | 前提 |
|---|---|---|
| PR 健康 | required-check 通过率、等待 `ready` 时长、合并时长、首次绿率 | 同一 SHA 和 Workflow Run |
| CI 可信度 | Mutation 捕获率、绕过缺陷数、跳过/取消次数、失败重跑率 | 记录失败原因，不能将 skipped 当 passed |
| 测试质量 | 总体/组件覆盖率、核心接口负例、S1/S2 trace 一致性 | 先基线后阈值；无意义的覆盖率数不可充当正确性 |
| Nightly DFX | 重放幂等、故障恢复成功率、P50/P95 延迟、性能趋势 | CPU Mock/Fake 与真实服务分开 |
| Agent 质量 | 任务完成、越权工具调用、虚构事实、无依据 action、成本/Token | 有真实模型及安全评测集后启用 |
| 生态兼容 | 已发布 Contract 支持窗口、Pin 推进次数、main/main 漂移 | 兼容规则优于“版本相等” |

状态/产物至少记录：`PR_NUMBER`、`HEAD_SHA`、`workflow_run`、
`contract_tag`、`pinned_suite_sha`、`tool_versions`、
`artifact_digest`。安全日志不包含原始 API Key 或含隐私的 Prompt。

## 7. 落地顺序与实际验收

- **P0 — 本 PR：** 强化 AI 工作流自身的 CI Integrity，增补删除
  opt-in、切换 PR checkout、扩大权限、注入不可信 step、移动 Secret、
  跳过审核等负例；原有 G1/G2 Required Checks 不变。
- **P1 — 工具链：** 在干净 Runner 上固定版本部署 Actionlint / ShellCheck，
  逐步整理 Pre-commit + Markdownlint + Typos；先证明可复现和真实拦截，
  再考虑新增 blocking targets。
- **P2 — DFX：** 按现有 Runtime 能力补接口故障注入、重复消息、
  故障恢复、性能和覆盖率报告。不是要求每个 PR 都调用真实大模型。
- **P3 — 发布/灰度：** 有明确 Release、生产环境和遥测后，再建设
  G5/G6，定义 SLO、成本预算、回滚开关和负责人。

验收步骤：`make ci-integrity` / `pytest tests/ci` 首先本地全绿；
可信策略部署至 main 后，制造恶意工作流变更确认红、恢复确认绿，
再由管理员证明有效 Ruleset 确实拒绝合并。不能把“文件存在”
等同于“GitHub 真的禁止合并”；不能把“AI 没提问题”视为放行证据。
