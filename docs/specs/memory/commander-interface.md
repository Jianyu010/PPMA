# Memory ↔ Commander 接口设计

**接口草案，2026-11-02。** 对齐 [codex/linkie-transition 的检查基线](https://github.com/Jianyu010/PPMA/tree/25badfa6e487f6f9de96cd9cd9e4ec5c0620e7f4)。
本文承接龙博的 [consumer → Memory submission v1](observation-submission.md)，
细化 roadmap 的 MEM-02、MEM-04、MEM-05，以及 Commander 经 Backend 下发命令的内部接口。
正文和图中的新增字段、路由、状态与机制均为设计提案；未实现，也未做运行验证。

本轮已接受的范围只有动作一致性原则：**基于已提交记忆决策，下发前复核；
接受复核后到下发前仍可能有新变化。** submission v1 的既有接受状态不变。
该原则的接受不等于本文整套接口已接受。

建议阅读顺序：职责图 → 正常时序 → 接口清单 → 各接口字段 → 竞态与恢复。
架构依赖仍遵循 [Memory boundary](../../protocols/memory-service.md)、
[data ownership](../../protocols/data-ownership.md) 和
[package dependencies](../../protocols/package-dependencies.md)。

## 1. 谁拥有什么，谁调用谁

```mermaid
flowchart LR
    A["App / Connector"]
    subgraph H["Linkie Host 进程"]
        B["Backend<br/>入口、授权、可靠路由与交付"]
        C["Proactivity / Commander<br/>决策、行动账本、完成条件"]
        X["Missions<br/>执行尝试与证据"]
        C -->|"交付意图"| B
        B -->|"wake / outcome / 下发前复核"| C
        B -->|"受控执行"| X
        X -->|"报告"| B
    end
    subgraph S["Memory 服务进程"]
        M["公开 Memory 接口"]
        K["权威知识、回执、处理义务"]
        P["独立 action-status 区域<br/>行动状态的读取投影"]
        M --> K
        M --> P
    end
    A -->|"来源事件 / outcome"| B
    B -->|"获授权命令"| A
    B -->|"submit / changes"| M
    C -->|"menu / details / validate / publish status"| M
    D["DM Backend"] -->|"相同 API 契约"| DM["DM 的 Memory 实例<br/>独立数据，无 Commander"]
    M -.->|"共享包与契约"| DM
```

实线表示调用方向，虚线表示包/契约复用，不表示共享实例或双向实现依赖。
DM 可以只部署 Memory；Memory 不导入
Commander、Backend、Bridge 或 Missions。Commander 是 Proactivity 内的受控决策路径，
不表示模型输出本身拥有写权限。Missions 不直接取得 Memory 客户端。

| 状态或规则 | 权威所有者 | 其他方通过什么获取 |
|---|---|---|
| 收到的事件、附件、去重回执、异步处理义务 | Memory | submission 回执 |
| 知识、证据关联、来源解释、知识 revision | Memory | menu、精确 details、受限来源说明 |
| 行动、计划、完成条件、决策依据、业务 work key | Proactivity | Host ports；Memory 只公开状态投影 |
| 当前授权、入口、路由、交付记录、校准后的发出策略 | Backend | 注入的 Host ports |
| 执行尝试、检查点、执行证据 | Missions / 相应执行者 | 受绑定的 outcome |
| 提醒时间、计划截止、取消行动 | Proactivity | 行动转换和交付意图 |
| 知识有效期、整理、保留 | Memory | 已提交视图变化 |

“活动已被删除”是 Memory 的证据；“停止提醒”是 Commander 的行动。
Memory 不发应用命令，Commander 不直接改 Memory 的私有表或把计划写成事实。
行动状态可见也不等于取得行动的认领权。

## 2. 一条完整调用路径

沿用 submission 的 EventKit 删除 `calendar-event-219` 示例。
**补充场景假设：**此前已存在该活动的提醒；用它检验接口，不新增日历专用 API。

```mermaid
sequenceDiagram
    participant A as App / Connector
    participant B as Backend
    participant M as Memory
    participant C as Proactivity / Commander
    A->>B: 日历删除事件与稳定来源身份
    B->>B: 持久 ingress 和投递义务
    B->>M: submit_event（原 key、原载荷）
    M->>M: 持久事件、附件、回执和处理义务
    M-->>B: 202 received；重复为 200 原回执
    Note over B,M: 回执不表示知识已更新
    M->>M: 异步处理；提交知识与可恢复 change
    B->>M: follow_changes(after)
    M-->>B: changes + next_cursor
    B->>C: enqueue_wake（持久去重）
    C-->>B: recorded
    B->>B: 再保存消费 cursor
    C->>M: get_menu（收齐所有页）
    C->>M: get_details（精确 refs）
    M-->>C: 允许详情 + context_token
    C->>C: 结合行动账本与当前能力<br/>形成提议
    C->>M: validate_context
    M-->>C: current（否则重读或暂停）
    C->>C: 条件提交行动、依据和两个 outbox
    C->>B: deliver_command
    B-->>C: 持久接手交付
    B->>C: 实际发送前 prepare_delivery
    C->>M: 再次 validate_context
    M-->>C: current
    C-->>B: ready（登记本次尝试）
    B->>B: 当前授权、期限、发出策略检查
    B->>A: 稳定 command_id 与目标前置条件
    A->>B: outcome
    B->>B: 持久 outcome 和独立分发义务
    B->>C: accept_outcome
    C->>C: 按完成条件结算行动
    C->>M: publish_action_status（outbox 可重试）
    opt 结果还包含应提交的来源证据
        B->>M: submit_event（保留 outcome lineage）
    end
```

两个 outbox 分别承载命令意图和行动状态投影，随 Proactivity 本地状态一起提交。
图把最终投影画在结果之后；行动首次登记、开始、等待时也可发布新版本。
投影与命令异步送达，不要求跨 Memory/Proactivity/Backend 原子提交。

一份 outcome 可以同时送往 Proactivity 结算和 Memory 处理证据。
Backend 先持久记录入口及两路投递责任；一方已成功、另一方失败时只重试未完成的责任。
结果入账、Memory 接收、知识形成和行动成功分别判断。

## 3. 接口总表与共同类型

| 调用方 → 提供方 | 逻辑操作 | 建议绑定 | 成功保证 |
|---|---|---|---|
| Backend → Memory | `submit_event` | **已接受** `POST /api/memory/v1/submit` | 事件、文件及处理义务可恢复 |
| Commander / DM → Memory | `get_menu` | `GET /api/memory/v1/menu` | 本轮允许菜单的一页；收齐才算完整 |
| Commander / DM → Memory | `get_details` | `POST /api/memory/v1/details` | 精确 ID 的完整允许详情或明确 unavailable |
| Commander → Memory | `validate_context` | `POST /api/memory/v1/validate-context` | 检查时刻上下文仍适用 |
| Backend / DM → Memory | `follow_changes` | `GET /api/memory/v1/changes` | 可恢复的已提交变化及继续位置 |
| Proactivity → Memory | `publish_action_status` | `PUT /api/memory/v1/action-status/{action_id}` | 已接收或已有更新的行动投影 |
| Backend → Proactivity | `enqueue_wake` | Host 内部 port | wake 已持久登记 |
| Proactivity → Backend | `deliver_command` | Host 内部 port | Backend 已持久接手交付责任 |
| Backend → Proactivity | `prepare_delivery` | Host 内部 port | 本次尝试复核结果；不是长期许可 |
| Backend → Proactivity | `accept_outcome` | Host 内部 port | 结果已去重记录并按证据转换状态 |

只有 submit 沿用既有 wire contract。Host ports 不新增公开 HTTP 入口。
`read_context` 是消费者内部的“菜单 → 选 ID → 取详情 → 组装上下文”，不是另一套 Memory 查询 API。

### 3.1 身份、版本和时间不得混用

| 字段 / 类型 | 生产者和范围 | 保存责任 |
|---|---|---|
| `(source_id, event_id)` | 来源 namespace + Backend 的稳定事件身份 | Backend 首发前持久化；重试保留原载荷 |
| `MemoryRevision = {epoch, sequence}` | Memory；沿用 submission 的 UUID epoch 和十进制 sequence | 消费者作为读取依据保存；不解释为事件处理水位 |
| `EntryRef = {kind: "entry", id}` | Memory 的真实条目 ID | 调用者原样回传；不拿 item_id 或预览代替 |
| `ActionRef = {kind: "action_status", owner_id, id}` | owner_id 由配置绑定，id 由行动 owner 生成 | 身份终身不复用；不作为 Memory Entry ID |
| `menu_token / context_token` | Memory；绑定实例、读者、允许范围、格式、revision 和覆盖信息 | 客户端原样回传；不是凭证、历史查询权限或锁 |
| `cursor` | Memory；绑定实例 epoch、订阅视图与变更位置 | Backend 在可靠接手后保存；不能用 revision 代替 |
| `action_version` | Proactivity；同一行动/owner epoch 内的正十进制版本 | 状态转换与版本一起持久化；同版内容不变 |
| `owner_epoch` | 配置绑定的行动 owner 恢复代际 | 普通重启不变；恢复旧备份必须先受控对齐 |
| `command_id / attempt_id` | Proactivity 生成命令，Backend 生成交付尝试 | 发送前持久化；重试保留 command_id |
| `updated_at / projected_at` | 前者为 owner 状态变更时间，后者为 Memory 首次接收该版本时间 | 各自保留；均不证明 owner 此刻仍在线 |

序号使用无前导零的十进制字符串，按数值比较。token/cursor 只能作 opaque 值使用。
当前认证独立检查；曾获得 token 或猜中 ID 均不能扩大访问范围。

### 3.2 新接口的建议 wire 默认值

为让首版提案可评审，建议默认页大小 100、最大 500；精确 refs 每批 0–64 个；
一次复核最多 64 个 context token；details 响应预算默认及上限为 1 MiB。
这些数值是设计建议，未经过负载验证，不改 submission 自己的大小限制。

新增接口使用 UTF-8 JSON；ID、UTC 时间及 JSON 基本编码约束沿用 submission。
请求未知顶层字段拒绝；响应允许增加字段。除明确写“可选”的字段外，下文均为必填。
token/cursor 过期时间由服务返回，具体部署保留期限见第 10 节；不能暗示永久可读。

通用错误体如下；`message` 供人阅读，调用方依据 `code` 处理：

```json
{"error":{"code":"menu_changed","message":"Read the menu again."}}
```

| HTTP / code | 调用方行为 |
|---|---|
| `401 unauthenticated` / `403 forbidden` | 修复认证/授权；不复用旧凭证绕过 |
| `422 invalid_request` | 修正字段、类型、数量或未知 kind；不原样无限重试 |
| `413 request_too_large` | 缩小请求；服务不截断后接受 |
| `409 menu_changed` | 丢弃该轮菜单/详情，重新读取 |
| `422 required_context_too_large` | 增加允许预算或拆批；不能把截断文本标作完整 |
| `409 resync_required` | 重新取完整菜单并可靠登记恢复 wake |
| `409 owner_epoch_mismatch` | 停止投影重试，进入受控 owner 恢复 |
| `429 overloaded` / `503 temporarily_unavailable` | 按 Retry-After（如有）退避；保留原身份和载荷 |

权限过滤先于菜单预览、详情、通知和来源说明的暴露。
`validate_context` 的业务结果使用 200 的 status，区别于认证或服务失败。
本表不覆盖或重新定义 submission 的错误行为。

## 4. get_menu → get_details：先完整菜单，再精确读取

### 4.1 get_menu

请求：`GET /api/memory/v1/menu?view=external&page_size=100`。
`view` 可省略，默认 external，首版只定义此视图；它不是授权选择器。
`page_size` 可选；后续请求携带返回的 `page_token`，保持原 view 和 page_size。

```json
{
  "format": "menu-v1",
  "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"42"},
  "menu_token": "opaque-menu-42",
  "expires_at": "2026-11-02T08:10:00Z",
  "resume_cursor": "opaque-position-42",
  "cursor_expires_at": "2026-11-03T08:00:00Z",
  "items": [
    {
      "ref": {"kind":"entry","id":"entry-219"},
      "category": "episode",
      "app": ["eventkit"],
      "preview": "该日历活动已由来源删除"
    }
  ],
  "action_statuses": [
    {
      "ref": {"kind":"action_status","owner_id":"linkie-proactivity","id":"reminder-219"},
      "preview": "该活动提醒已登记，尚未交付",
      "action_version": "3",
      "state": "pending",
      "updated_at": "2026-11-02T07:59:00Z",
      "projected_at": "2026-11-02T07:59:02Z"
    }
  ],
  "complete": true
}
```

Memory 生产所有响应字段；行动预览来自第 7 节的已接收投影。
`items` 和 `action_statuses` 是两个独立区域；不用假造 Entry 表示行动。
不启用行动发布的独立 Memory 实例返回空 `action_statuses`，无须运行 Commander。
`category` 沿用 Entry 分类，不意味着完整 fact/act 改造已完成；
`app` 保留允许暴露的多来源关联，无法暴露或没有关联时为空数组。

分页覆盖两区的**全部允许项**，每页总项数受 page_size 限制；顺序由 Memory
固定在该轮菜单内。未到末尾时 `complete=false` 且提供 `next_page_token`；
到末尾时省略 next_page_token。只有从首页收齐同一 menu_token 下的全部页，
才能声明 complete coverage，不能把 top-k 当作全菜单。

建议首版只读当前状态，不保存历史快照：同一轮保持相同 revision、读者允许范围、
format、menu_token 和 resume_cursor。当前 revision、可见性或格式变化，或 token
过期时返回 menu_changed；调用者重开一轮。持续写入可能反复打断大菜单读取，
这是该方案的成本，不能声称性能已达标。

menu_token 绑定完整允许菜单的成员集合；resume_cursor 与该菜单基点在同一次一致
读取中取得，表示“从这个基点之后继续”。cursor_expires_at 是该位置最早允许失效的
时间；正常保留期不得提前淘汰，restore/epoch 或权限变化可明确要求 resync。

### 4.2 get_details

```json
{
  "menu_token": "opaque-menu-42",
  "refs": [{"kind":"entry","id":"entry-219"}],
  "max_bytes": 65536
}
```

refs 不重复，只能选择本轮菜单允许的真实引用；Memory 检查成员和当前权限。
空菜单或只依赖菜单成员的判断可传空 refs，返回空 details/unavailable 及绑定该菜单的
context_token；它不表示读过任何完整详情，但仍能复核“此前没有相关条目”的依据。
`max_bytes` 可选，限制整个成功响应体，而不只是 text；服务不生成额外的模型摘要。

```json
{
  "format": "details-v1",
  "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"42"},
  "context_token": "opaque-context-42-a",
  "expires_at": "2026-11-02T08:10:00Z",
  "details": [
    {
      "ref": {"kind":"entry","id":"entry-219"},
      "text": "来源 EventKit 报告 calendar-event-219 已删除。这表示来源记录已移除，不能单凭它断言所有相关安排均已取消。",
      "sensitivity": ["personal"]
    }
  ],
  "unavailable": []
}
```

成功时，details 与 unavailable 两组恰好覆盖请求 refs，且没有重复。
`EntryRef` 对应完整允许渲染 `text` 和有效 `sensitivity`；
text 保留该条目允许公开的来源归属、限定、有效期及冲突说明，不暴露私有 Skeleton。
示例文本仅示意载荷，不能反推 ingestion 的必然结果。

`ActionRef` 的 detail 具有 `ref`、`projection`、`projected_at` 和有效 `sensitivity`；
projection 为第 7 节完整投影请求体。客户端按 ref.kind 区分两种 detail，
不把 owner 报告的行动状态当成 Memory 推断的事实。

未知、不允许或不可用的引用进入 `unavailable`（Ref 数组），不泄露具体原因、
相近 ID 或私有历史。先做菜单整体一致性检查：菜单后条目变化/退役导致 revision
变化时返回 menu_changed，不静默换成新详情，也不跳到“继任条目”。

必需详情装不下时整个请求失败，返回 required_context_too_large。
可在同一菜单基点拆成多批读取，保存各批 context_token；不能用最后一批覆盖此前依据。
读操作只访问已提交数据，不调用模型、不等待 pending ingestion，不公开通用语义 search。

Commander 可以只把菜单的部分内容送给模型，但必须记录实际提供的菜单片段、
完整详情 refs、版本与实际文本/不可变副本。短预览不算完整详情覆盖。
若裁剪丢失了行动所需依据，应缩小决策或补读，不能在审计记录中声称模型已读全文。

## 5. validate_context 与已接受的竞态窗口

请求支持多批详情的 token，一次按同一当前状态复核：

```json
{"context_tokens":["opaque-context-42-a","opaque-context-42-b"]}
```

```json
{
  "status": "current",
  "checked_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"42"}
}
```

| status | 含义 | Commander 行为 |
|---|---|---|
| `current` | 全部 token 在检查时刻有效，且来自同一菜单基点/读者/视图 | 可继续当前决策或本次下发复核 |
| `changed` | token 可识别，但任一依赖、可见范围或当前 revision 已变；也包括混用菜单基点 | 重读并重新判断，不能只替换 token |
| `unavailable` | token 失效、不可识别、过期或属于旧 epoch | 重新获取依据；无法读取时暂停依赖该依据的新外部动作 |

只有 current 返回 checked_revision。权限不足仍独立返回 401/403，不解释旧 token 的细节。

**建议机制：**首版保守校验整个 Memory revision，加上当前读取权限、表示版本和
时间有效性。它能发现新增条目带来的新约束，避免“旧 ID 都没变，所以不存在新限制”
这一错误。代价是无关 submission 回执或行动投影提交也会触发重读。
已知的定时可见性边界到来时必须使 token 失效；不能仅靠未变化的 sequence 放行。

Memory 无须保存历史视图，但需能检验 token 的签发上下文、允许集合和覆盖信息。
token 只证明 Memory 交付过哪些允许内容，不证明模型实际使用了它们；
实际决策依据由 Proactivity 保存。

```mermaid
sequenceDiagram
    participant C as Proactivity
    participant M as Memory
    participant B as Backend
    participant A as App
    C->>M: 读取 R；形成命令意图
    C->>B: 持久交付意图
    Note over C,B: 排队期间 R 可能已变化
    B->>C: prepare_delivery(command_id, attempt_id)
    C->>M: validate_context
    alt 检查时已变化
        M-->>C: changed
        C-->>B: stale；暂停本次发送
        C->>M: 重读，重新判断该行动
    else 检查时仍为 R
        M-->>C: current(R)
        C->>C: 检查行动并登记本次尝试
        C-->>B: ready
        M->>M: 可能提交 R+1
        Note over C,B: 已接受的窗口：复核后仍可能有新变化
        B->>B: 当前授权与目标前置条件检查
        B->>A: 交付稳定 command_id
    end
```

已接受的原则不承诺把 Memory commit 与动作放行原子排序。
共同排序/原子放行协议是另一种选择，需要协调、恢复和可用性成本；
首版没有这个保证。把两次检查写进一个函数，也不能获得跨服务原子性。

Memory 已接收但未处理的日历删除事件，可能还未反映在知识中；
receipt revision 不是 ingestion 完成屏障。若某个动作必须受即时来源状态约束，
应把可由目标验证的来源版本/前置条件带到命令，不能靠本接口虚构该保证。
授权撤销和安全停止走 Host 的授权控制路径，不等待 Memory 语义处理。

## 6. follow_changes：提交后通知与断线恢复

请求：`GET /api/memory/v1/changes?after=opaque-position-42&limit=100`。
after 必填，首个值来自 get_menu；limit 可选，建议默认 100、最大 500。

```json
{
  "changes": [
    {
      "change_id": "change-43",
      "cursor": "opaque-position-43",
      "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"43"},
      "kind": "knowledge_changed",
      "refs": [{"kind":"entry","id":"entry-219"}],
      "origin": {"kind":"memory"}
    }
  ],
  "next_cursor": "opaque-position-43",
  "cursor_expires_at": "2026-11-03T08:01:00Z",
  "has_more": false
}
```

Memory 生成稳定 change_id；同一实例 epoch 内唯一，重放保持身份。
cursor 表示位置，memory_revision 表示对应提交；两者不能互换。
knowledge_changed 的 origin 为 `{kind:"memory"}`；
action_status_changed 的 origin 为 `{kind:"action_owner",owner_id,owner_epoch}`，
其中 owner 来自已认证的投影。refs 仅是重读提示，不是完整 delta 或行动指令。

每条 refs 最多提供 64 个允许提示，可为空或仅为子集；消费者仍须重读完整允许菜单，
不能据提示列表断言其他条目未变。
通知与对应可见状态在 Memory 的同一次提交中形成可恢复记录。
无 surface 变化的接收/处理不要求发 knowledge_changed，因此 revision 可以跳跃。
通知允许至少一次，排序以 cursor 所指服务顺序为准；不据其推断来源发生顺序。
权限过滤后 refs 可以为空；不允许暴露的信息不出现在 origin、计数或预览中。

Backend 的消费规则：

1. 首次收齐菜单后，用其 resume_cursor 建立继续位置；需初始决策时先可靠登记一次初始 wake。
2. 每条 change 生成稳定 wake_id（包含 Memory 实例身份、epoch 和 change_id）。
3. 调用 enqueue_wake，得到持久接收后才保存相应 cursor；不能先保存再尽力发 wake。
4. 批量处理完才保存 next_cursor。持久 wake 后崩溃可重放，Proactivity 按 wake_id 去重。
5. 后续分页从 next_cursor 继续；允许过滤后空页并推进 cursor，has_more 不表示未公开条目总数。
6. cursor 过期、epoch 改变、授权视图改变或日志缺口返回 resync_required。
   重新收齐菜单、登记稳定身份的恢复 wake，再保存新的 resume_cursor；不可当作“没有变化”。

普通运行在 cursor_expires_at 前保留相应位置；超期不承诺仍可用。
通知保留与 submission 回执无限期保留是两套责任。
首版建议 pull 分页，不增加 SSE 或逐 submission 完成查询。

Proactivity 消费者可跳过**仅由自己发布的行动状态**触发的决策 wake，
但 Backend 仍推进消费位置。知识变化和其他 owner 的状态不因此一并丢弃。
通知仅触发重读；不能直接据变化列表构造外部动作。

## 7. publish_action_status：给 Memory 的行动投影

`PUT /api/memory/v1/action-status/reminder-219`：

```json
{
  "owner_epoch": "proactivity-generation-1",
  "action_version": "4",
  "state": "running",
  "summary": "正在撤销该活动的提醒",
  "about": [{"kind":"entry","id":"entry-219"}],
  "sensitivity": ["personal"],
  "updated_at": "2026-11-02T08:02:00Z"
}
```

Proactivity 生产全部请求字段，action_id 来自路径；owner_id 只从配置绑定的发布身份取得。
summary 为非空状态说明，about 为允许关联的 EntryRef 数组（可空、不可重复）；
不能用该数组授权读取本来不允许的条目。所有字段组成完整替换投影，不是部分 patch。

sensitivity 是有效限制集合：general 单独使用，或 personal/health/financial 的非空子集。
无法确定时按后三种全部需要 clearance 保守处理，不断言事实属于全部类别。
发布者传播实际决策依据的限制；Memory 合并已知来源限制，不能因请求只标 general
就降级。summary 也受限制；只隐藏 about 不足以保护摘要中的敏感内容。
无法安全确定暴露范围时不向该读者展示，不能先公开后补校验。

成功或旧版重复均返回 200：

```json
{
  "result": "applied",
  "ref": {"kind":"action_status","owner_id":"linkie-proactivity","id":"reminder-219"},
  "owner_epoch": "proactivity-generation-1",
  "stored_action_version": "4",
  "projected_at": "2026-11-02T08:02:01Z",
  "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"44"}
}
```

result 为 applied 或 ignored；后者表示同版或更高版本已存在，返回所存版本和该版本首次
发布时的 projected_at、memory_revision，不再递增 revision。两个 revision 的语义不同：
这里是投影发布提交；get_menu/details 顶层是整个读取基点。

同一已配置 owner_epoch 内只接受更高 action_version；旧版后到不能覆盖新版。
同版不同载荷仍 ignored，保持载荷一致由发布者保证；这不是行动修改或纠错接口。
owner_epoch 不匹配则拒绝；请求不能自己切换恢复代际。
投影、revision 与 change 同时持久提交后才确认，不经过模型提取。

### 7.1 投影状态及转换

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> active: 开始受控执行或交付
    pending --> cancelled: 确认未发出且已停止
    pending --> failed: 已确认无法完成
    state "执行与核实阶段（分组）" as active {
        [*] --> running
        running --> waiting: 等待结果或停止确认
        waiting --> running: 继续执行
        running --> unknown: 可能有副作用但结果丢失
        waiting --> unknown: 无法确认执行结果
        unknown --> running: 确认仍在执行
    }
    active --> succeeded: 有证据满足完成条件
    active --> failed: 有证据确认失败
    active --> cancelled: 有证据确认已停止
    succeeded --> [*]
    failed --> [*]
    cancelled --> [*]
```

这是建议的对外投影状态，不要求 Commander 内部只用这些状态。
图中的 active 外框只是分组，不是 wire 状态；其中任一状态须有对应证据才能转入终态。
pending 表示工作已登记；running 表示开始受控执行/交付；waiting 表示等待依赖或确认；
unknown 明确保留结果不确定。相同状态的进展可发布更高版本。

只有满足完成条件的证据才能到 succeeded；ACK、answered、settled 不能直接映射成功。
取消请求本身不是 cancelled；超时也不直接证明 failed。
终态不重新打开为运行态；新的业务尝试使用新 action_id，保留与原行动的关联解释。
此规则由 Proactivity 执行，Memory 不取得行动结算权，也不要求收到每个中间版本。

### 7.2 投影延迟、互斥和自身失效

行动状态及 projection outbox 在 Proactivity 的同一次本地提交中写入。
Memory 不可用时继续保留 outbox；不能回滚已经发生的行动。
Memory 中的 updated_at/projected_at 只能说明“何时报告了什么”，不能证明这是 owner
的最新状态、估算全部排队延迟或保证 owner 在线。读者不得据它声称“此刻一定在执行”。

防止重复行动依赖 Proactivity 对同一业务 work key 的条件认领，
不依赖 Memory 投影是否已经显示 pending。多个独立 actor 的跨 owner 认领不在本版保证内。

全局 revision 复核会被自身的投影更新打断：例如读 R → 提交行动并发布投影到 R+1 →
下发前发现 stale。应针对**已存在的行动**重读、重新评估，必要时仅更新决策依据；
单纯刷新依据不递增行动业务版本、不再次发布相同状态，避免无限自激。
若读写压力仍使放行饥饿，应测量后改进校验粒度，不能静默跳过复核。

本版没有 action-status DELETE、通用 Memory mutation 或任意私有 provenance API。
终态保留和 owner 恢复属于第 10 节后续生命周期设计。

## 8. Host 内部 ports：连接 Commander、交付与结果

这些是逻辑签名；共享 payload 放契约定义，消费者依赖注入的 port，
不导入另一个包的实现。调用返回均区分“已可靠接手”和“业务完成”。

| 操作 | 主要输入及生产者 | 返回和恢复规则 |
|---|---|---|
| `enqueue_wake` | Backend：wake_id、cause、refs；cause 为 memory_change/user_request/outcome/schedule/resync 之一及来源身份 | recorded/duplicate + wake_id；持久去重，重复不再次创建 wake |
| `deliver_command` | Proactivity：下方完整意图 | accepted/duplicate + command_id；Backend 持久存交付记录后确认 |
| `prepare_delivery` | Backend：command_id、attempt_id（两者先持久化） | ready/held/stale + 相同两个 ID；只有本次 ready 可继续 |
| `accept_outcome` | Backend：outcome_id、action_id、command_id、attempt_id、source_id、report，以及来源时间或完整观察时间归属 | recorded/duplicate/rejected + outcome_id；拒绝未绑定来源/尝试，不改变行动 |

cause 的来源身份使用其对应稳定事件/change/occurrence ID；schedule 重试不得生成新 occurrence。
Host 去重键分别为 wake_id、command_id、outcome_id；scope 为对应 Host 实例。
同 key 不同意图应返回 identity_conflict 并保持原记录，不能修改已接手的命令。
这条 Host 规则不改变 submission 的 identity-only、重复载荷忽略行为。

deliver_command 的建议载荷：

```json
{
  "command_id": "command-219-cancel",
  "action_id": "reminder-219",
  "action_version": "4",
  "target": {"source_id":"eventkit-account-1","operation":"cancel_reminder"},
  "args": {"reminder_id":"source-reminder-219"},
  "basis": {
    "decision_id": "decision-219-4",
    "context_tokens": ["opaque-context-42-a"],
    "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"42"},
    "detail_refs": [{"kind":"entry","id":"entry-219"}]
  },
  "authority": {"grant_id":"grant-calendar-1","observed_version":"12"},
  "expires_at": "2026-11-02T08:05:00Z",
  "preconditions": {"source_item_version":"7"}
}
```

command_id/action_id/action_version 由 Proactivity 保存；target 与 args 来自已校验意图。
operation、args 和目标 preconditions 由对应工具契约定义，此处只是示例。
authority 是 Backend 权威授权的引用和观测版本，Proactivity 不得据此自授权限。
basis 引用已提交的决策记录；实际提供给模型的内容在该记录中留存。
不依赖 Memory 的确定性控制命令可省略 basis 的 Memory 三个字段；
是否可省略由可信 Host 规则决定，不能由模型自行声称无依赖。decision_id 仍必填。

Proactivity 的本地条件提交包含：消费 wake、决策依据、行动/计划变化、
同一 work key 的认领、命令 outbox 与投影 outbox。并发失败的一方重读权威账本。
Backend 自己条件认领交付记录，防止多个 worker 同时启动同一发送尝试。

prepare_delivery 的责任：

- 检查命令仍对应当前行动版本、未取消、未过期，且没有另一个冲突尝试；
  对记忆依据调用 validate_context，再以 Proactivity 的本地条件操作登记尝试。
- changed 或行动已被替代返回 stale，并可靠登记重评义务；Backend 停止本次发送。
  不能让 Backend 自己换 token/参数后继续同一命令。
- 暂时不可复核返回 held；恢复后复用命令身份，重新检查。
  ready 不储存为可无限期重放的许可；worker 重启或重新调度后重新调用。
- 取消在登记尝试之前到达则阻止发送；登记之后可能与在途交付竞争，
  保留尝试并核实结果，不能把发送记录抹掉后声称已停止。

Backend 在实际发送边界检查当前授权、目标能力、期限和校准后的发出策略；
目标执行者也执行其契约中的授权与源对象前置条件。
Memory 的读取许可和 context_token 均不能代替执行授权。

结果不明不自动生成新 command_id。提供方支持幂等时按其契约用稳定 ID 重投；
不支持时先查询/核实，保留 unknown，不能声称跨任意应用 exactly-once。
accept_outcome 必须验证来源、命令和尝试绑定；旧尝试报告不得完成后来新建的行动。
可信报告先作为证据保存，Proactivity 按完成条件判断，Memory 独立处理其事实意义。

## 9. 失败路径与选择成本

| 时间线 | 应观察到的行为 | 谁负责 |
|---|---|---|
| submit 已持久接受，回执丢失 | 同 source/event 重试恢复原回执；不再次 ingestion | Backend / Memory；沿用 v1 |
| 读菜单后 E 改变或退役 | details 返回 menu_changed，重读；不混合新旧正文 | Memory / 消费者 |
| 读取或推理期间新约束出现 | validate changed；不能只检查旧 ID 是否变化 | Memory / Proactivity |
| validate current 后 Memory 提交新变化 | 允许出现旧依据命令；这正是已接受窗口 | 不宣称分布式原子放行 |
| 来源删除已 received，尚未处理 | 菜单可能仍旧；不能把回执当完成屏障 | 需要时由目标前置条件约束 |
| change 已提交，通知丢失 | cursor 重放；过期明确 resync | Memory / Backend |
| wake 已持久登记，cursor 保存前崩溃 | 同 wake_id 重放去重，不漏 wake | Backend / Proactivity |
| 两个 wake 竞争同一工作 | 本地 work key 条件认领只允许一个生效 | Proactivity |
| 命令排队时知识、行动或授权变化 | prepare/最终授权检查拦截；重评或停止 | Proactivity / Backend |
| 投影乱序或 reply 丢失 | 重试原版本；低版不覆盖高版 | Proactivity / Memory |
| outcome 结算成功，Memory 暂不可用 | 行动不回滚；证据提交/投影各自恢复 | Backend / Proactivity |
| 应用可能执行但 outcome 丢失 | 保留 unknown，查询或核实后结算 | 交付 owner / Proactivity |

| 本轮建议 | 选择理由 | 可行替代方案及本轮代价 |
|---|---|---|
| 当前 revision 内分页，变化则重读 | 不引入历史快照的保留责任 | 稳定分页快照可降低重读，但需设计保留、权限变更和过期 |
| 整体 revision + 当前权限复核 | 覆盖新条目/负面判断的变化，首版语义清楚 | 细粒度依赖集效率更好，但必须覆盖集合成员、渲染及时间/权限依赖 |
| 显式 action-status 投影 | 无模型等待，状态 owner 清楚，独立 Memory 可复用 | 每次状态走 submit 会引入提取延迟；Memory 直接拥有行动则改变权威边界 |
| 本地事务 + 可恢复交付责任 | 故障后可重放，保持各 owner 独立 | 跨服务共同排序可提供更强放行保证，但不是当前接受的一致性目标 |

## 10. 与分支的衔接、待定项和验证范围

| 分支事项 | 本文提供的接口设计 | 仍需收敛 |
|---|---|---|
| MEM-01 submission | 直接引用，不修改原契约 | 按原规范另行实现 |
| MEM-02 menu/details | 独立行动区域、分页、精确读取、完整覆盖、复核 | 新字段/路由及数值上限整体接受；大菜单/高写入成本验证 |
| MEM-04 changes | pull、稳定身份、cursor、可靠 wake、resync | 部署保留窗口；备份恢复与权限 epoch 的具体传播 |
| MEM-05 action status | owner 绑定、版本覆盖、终态、时效、outbox | owner restore 对齐；终态保留/删除；多 actor 协调另案 |
| Commander / Backend | 四个 Host ports、决策依据、最终复核、结果绑定 | 与具体工具/授权契约对接，完成条件的产品实例 |
| MEM-08 lifecycle | token/cursor/owner epoch 的失效责任 | 启动、drain、兼容升级、资源上限配置及恢复流程 |

具体 token 寿命、change log 保留期由服务配置并在响应中公开实际失效时间；
部署必须选择能够覆盖预期重连时间的值。owner epoch 切换需要生命周期协议，
不允许实现时偷偷按“新到请求覆盖配置”处理。

后续可验证场景：菜单中 E 读取前改变/退役；空菜单签发的依据遇到新增条目后失效；
新增条目使旧“没有限制”结论失效；
自身投影使依据失效但不产生无限循环；wake 登记与 cursor 保存之间崩溃；
两个 worker 竞争同命令；取消与已放行尝试竞争；outcome 丢失后核实；
cursor 过期恢复；owner 恢复后拒绝旧 outbox；权限变化后旧 token 不能扩大读取。

以上是未来 conformance 用例，**不是已执行测试**。
本次交付是接口文档和图。已解析 10 个 JSON 示例、检查 112 处本地链接及 Markdown
结构，并用 Mermaid CLI 12.0.0 成功渲染 4 张图、检查图面；git diff --check 通过。
这些是文档验证，不是协议实现、运行正确性或性能证明。
不修改 AGENTS、submission v1 或运行代码，也不表示远程分支已经更新。
