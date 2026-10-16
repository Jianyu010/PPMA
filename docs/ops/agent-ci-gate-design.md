# PPMA CI 门禁架构（PR #230）

设计参考：[Agent-CICD Build Guide](https://github.com/hlXia-mm/Agent-CICD/blob/main/CICD%20Build%20Guide%20for%20Agent%20Application%20Code%20Repository.md)。
本页是设计入口；执行与部署见 [CI enforcement](ci-enforcement.md)，
指标口径见 [模块质量看板](module-quality-dashboard.md)，
外部模型配置见 [真实外部验收](quality-and-live-e2e.md)。

## 1. 决策链与信任边界

```mermaid
flowchart TD
    Candidate[PR HEAD：不可信候选代码] --> G1[G1 离线确定性检查]
    Main[受信默认分支策略] --> Integrity[只读解析候选工作流与 Makefile]
    G1 --> Human[维护者审查并添加 ready]
    Integrity --> Human
    Main --> AI[可选 AI 审查：只把 Diff 当数据]
    AI -.建议.-> Human
    Human --> G2[G2 固定双仓 SHA：S1/S2 场景与独立证据]
    G2 --> Gate[同一 HEAD 的 merge-gate]
    Gate --> Ruleset[服务端 Ruleset 与人工合并]
    Ruleset --> Nightly[G4 main 与 pinned/main 配对诊断]
    Main --> Live[受保护手动验收：真实模型和第三方服务]
    G1 --> Dashboard[UT 覆盖率与 Issue 闭环看板]
    Nightly --> Dashboard
```

候选代码只在无模型密钥的离线任务中执行。`pull_request_target` 仅运行默认分支
策略，候选内容只读；AI 不批准 PR、不设置 `ready` 或合并状态。
新提交使旧审查失效；合并证据必须绑定当前 HEAD，不能沿用历史绿灯。

## 2. 分层门禁及阻断对象

| 层次 | 触发与检查 | 决策权限 / 实现边界 |
|---|---|---|
| G0 本地 | Ruff、格式、`make check`，可复现 CI | 开发反馈；不能代替服务端检查 |
| G1 PR | 静态类型、导入边界、安全、测试覆盖率、性能、合同、fake conformance、hygiene、可信 integrity | `check`、`hygiene`、`ci-integrity`；确定性失败阻断 |
| G1-A 辅助 | 管理员启用后，受信脚本调用模型审查有限 Diff | 仅建议，见 ADR-0025；无合并权限 |
| G2 Ready | 维护者添加 `ready` 后，PR HEAD + `ci/suite.ref` 跑真实 App 的 fixture S1/S2 | 独立核对 ledger、trace、golden、配对 SHA；由 `merge-gate` 汇总 |
| G3 Main | main push 重跑 G1 | 独立发布候选 smoke 尚未实现 |
| G4 Nightly | PPMA main 配对 Suite pinned/main，重复场景并维护失败 Issue | 诊断依赖漂移，不反向阻断其他 PR；故障注入待扩展 |
| 外部验收 | 默认分支手动调度，Environment 审批，真实模型 + 只读第三方服务 | 独立红绿结果；当前不是 PR 必选检查 |
| G5/G6 | 发布、迁移回滚、灰度遥测与 SLO | 待正式发布/部署设计，本 PR 未实现 |

## 3. 每层的证据与失败语义

| 风险 | 验收证据 | 失败处理 |
|---|---|---|
| 测试通过但路径未覆盖 | 全量离线行/分支覆盖率 90/85；独立 UT 模块分母与逐模块 floor | 缺报告、未测源码、低于预算均红；N/A 不写成 100% |
| 聚合均值掩盖模块欠账 | 显式 UT 目录、逐模块不回退、90/85 目标差距 | 修改目录或 floor 需人工审查；Issue 时长只观察 |
| API 性能回退 | fake 推理下 API→Runtime→Core→SQLite：200 样本、20 预热 | P95 >100ms、总耗时 >30s、丢事件/触发失败均红 |
| 场景伪绿或篡改 trace | 从原始 ledger 重建完整 trace，再对 supplied trace/golden；证据含 SHA 和摘要 | 缺产物、同数量不同语义、非确定性均红；不变量失败不能 bless |
| 删除门禁或带密钥执行 PR | 可信策略验证事件、权限、checkout、执行命令、条件与失败传播 | Mutation Tests 覆盖跳过、软失败、错误来源与密钥扩散 |
| 模型/第三方不可用 | 真实调用 provenance、memory、SSE、唯一 outcome、受限预算与脱敏回执 | 缺配置、超时、失败均红；不能回退 fixture 变绿 |

`make test` 生成全量覆盖率；`make coverage` 依赖它并校验新报告，
`make check` 和 CI 各只跑一次全量测试。独立 UT 仍另跑，保证它的口径不受集成测试抬高。
模型 smoke 不代表完整 health S1/S2、视觉、真实邮件/日历写入或恢复验收。

## 4. 部署顺序与已知边界

先合入可信策略并确认能在默认分支报告，再由管理员审计/部署 Ruleset，
以当前 HEAD 的故意失败、拒绝合并、修复后成功完成平台验收（#163）。
[#277 已确认](https://github.com/Jianyu010/PPMA/issues/277#issuecomment-6189277514)
沿用维护者 `ready`，暂不增加 GitHub/CODEOWNER approval；ADR Decision、模板和 validator 已对齐。
CODEOWNERS 仅用于审阅路由；线上策略及实际阻断仍须管理员验收。
本地验证、工作流文件存在、一次真实模型通过，都不等于 hosted 门禁已经生效。
GitHub billing/spending-limit 曾阻止 Job 启动，须恢复后验证最终 HEAD。

后续按实际失败样本引入固定版本 Actionlint/ShellCheck、改动行覆盖率与故障恢复测试；
Bridge 协议准入仍属 #137。发布和灰度门禁需另行定义预算、遥测、回滚及负责人。
