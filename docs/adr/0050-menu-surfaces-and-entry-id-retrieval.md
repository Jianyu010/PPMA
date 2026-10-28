# ADR-0050: Surface 使用菜单，详情按 Entry ID 检索读取

- Status: Proposed
- Date: 2026-10-28
- Issues: #1887（发布本提案）；#1403（原讨论，第 6 节第 3、4 项）；#1767（Stage A 实现，未改变其范围）
- 源码基准：main `4910019cb0dd2422e97c0efe031b448eae428be7`，2026-10-28 核对。
- 提议修订：ADR-0025 中模型可见 surface 的表示；ADR-0026 Decision 1 中普通 Commander 决策的一次 ask 约束，仅增加本文规定的有界补读。
- 保留：Entry 权威状态及生命周期、external/internal 划分、Core 唯一决策入口、Committer 唯一提交权限、统一 ask 边界、既有来源与权限规则。
- 本文件只记录设计提案；没有修改 Accepted ADR 的状态，也不表示菜单检索或补读已经实现。

## Context

PPMA 当前通过 Entry 保存记忆，模型读取 surface 后作出摄入或动作提案。记忆增长时，即便启用了 prompt cache，重复携带大量正文仍会增加输入量、缓存读取费用和本地模型窗口压力。

本次核对的 main 已有相关性切片：`command.decide` 和 jurisdiction 类请求的 surface 软预算为 32,000 Core 计数 token。它们在预算内携带完整条目，超出预算时选择相关条目。这个机制已有价值，但尚未把“目录、命中 ID、详情”明确分离。

#1403 建议先给 Commander 一个菜单：每条只列 ID、类别、app 和约 100 字预览；Core 根据 wake 的精确引用、app handles、links 等选中少量条目，将其全文放进第一问，需要更多信息时再补读。jurisdiction 随后再接入，并须保证不修改未展示完整内容的条目。

这里需要决定：surface 如何精简、谁检索、如何准确读取、何时补读，以及怎样避免压缩上下文后漏掉关键事实或读到不一致版本。

本文讨论的是模型输入中的 surface。权威 Entry、用户可见的记忆页面和 north memory API 不因这份提案自动改成短摘要。

## Decision

### 1. 权威 Entry 保存完整内容，模型可见 Surface 默认为菜单

Entry 继续保存在现有权威状态中。claim、data、origin、confidence、tier、until、links、handles、holder、来源和生命周期由现有 Core 规则维护。

external/internal 仍按现有规则划分。菜单是某个允许读取的 surface 的派生表示，不是第三类记忆，不改变 Entry 的真假、置信度或 active 状态。

开启菜单策略后，无论 surface 大小，模型看到的默认表示都是菜单。完整内容仅按需进入独立的 details 块。不能先做一份目录，再把所有正文附在另一个块、附件或初始化会话中。

每行默认仅包含四个字段：

```json
{
  "id": "<existing-entry-id>",
  "category": "fact",
  "app": "calendar",
  "preview": "<first up to 100 Unicode characters of claim.text>"
}
```

预览由确定性规则生成，不调用 LLM 总结；按 Unicode 字符截取，顺序稳定。app 缺失时保留原意，不根据本次 wake 猜一个来源。

版本、敏感标签和完整来源依赖保存在 Core 的元数据中，不给每个菜单行重复附上一套长 JSON。必要的 challenge/unplaced 等提示可用短标志表达；完整语义在详情中读取。

菜单不是完整事实。即使 preview 不足 100 字，也不能认为 claim.data、links、holder 等均已提供。只出现菜单行不算“已读全文”。

### 2. 检索返回确定的 Entry IDs，读取详情只按这些 ID 进行

Core 提供内部的两步读取能力，以下名称为设计名称：

```text
search_entries(query, allowed_view) -> EntryHit[]
lookup_entries(entry_ids, same_view) -> DetailsBundle
```

`EntryHit` 至少记录 entry ID、权威记录版本及匹配原因；可以包含检索相关度，不返回长正文。`DetailsBundle` 返回选中条目的完整可渲染内容及实际读取依赖。

“确定 ID”指唯一定位某个权威条目，不表示检索器证明它一定相关或内容一定为真。检索得分不是事实置信度，也不是本地模型质量评分。

| 引用 | 处理规则 |
|---|---|
| Entry ID | 在当前 space、任务可见范围和生命周期内精确定位 |
| app item ID / handle | 先按 `(app, item_id)` 映射到真实 Entry ID |
| event / message ID | 按既有事件关联解析，不能当作 Entry ID 拼接 key |
| work / command / plan ID | 按原类型解析，再取得其绑定条目和已有工作内容 |
| 索引 key | 先验证是允许的 Entry key，再回权威状态检查记录 |

不以菜单行号、文本 hash、名称或向量相似度生成或替换 Entry ID。同名、同预览的条目仍保留各自 ID；Entry 修改文字不更换其原有 ID。

lookup 不再做模糊搜索。指定 ID 不存在、退役、越权或版本不一致时返回明确的不可用结果，不能自动换成相似条目，也不能悄悄将旧 ID 当作 replaced_by 指向的新对象。

现有命令前提还允许引用真实 waking user.request、已回答的 ask、work 等对象。它们继续使用原引用类型与规则，不强制先制造一个 Entry；全文保护应区分 Entry 详情与实际提供过的事件/工作内容。

### 3. 常规流程由 Core 在首问前检索并预取，不增加模型选菜单调用

```mermaid
flowchart TD
    W[Commander wake] --> V[Read allowed Core view and versions]
    V --> M[Build compact menu]
    V --> S[Search references and related content]
    S --> I[Exact entry IDs]
    I --> L[Lookup selected details]
    M --> A[Ask with Menu and selected Details]
    L --> A
    A --> D{Answer type}
    D -->|Final| G[Validate premises and permissions]
    D -->|Need more| R[Core checks and reads requested details]
    R --> B[One continuation ask]
    B --> G
    G --> C[Recheck versions and commit through Committer]
```

search 按以下信息定位候选：

1. wake 明确引用的 Entry IDs。
2. 带 app 命名空间的 item IDs、真实 handles。
3. 既有 Entry/skeleton links、open work 绑定，以及当前处理链已经取得的 gate 选中 IDs。
4. 完整 claim/data 上的内容匹配，复用当前 `closeness` 等规则。

首问应预取 wake 必需条目、现有规则保护的 open work/holder 条目，以及会改变其含义的冲突、纠正等关联内容。现有 must 保护不能在最终预算收尾时丢失。

可选命中项只展开少量相关详情。候选 ID 数量、展开全文数量、menu 大小和可选 details 大小分别限额；不能为了填满 token 配额继续展开无关正文。

检索必须能匹配完整字段，而非只搜 100 字 preview。比如“周六不能来”位于第 100 字以后，仍应能通过真实对象关联和内容匹配命中其 Entry ID。

首版可直接使用本轮 Core 内存视图和已有相关性规则，不要求向量数据库或 embedding 服务。若使用 Storage Index，它只返回候选，过时 snippet 不作为权威正文。Core 扫描本机完整数据不会消耗模型输入 token；发送给模型的内容仍限于菜单和选中详情。

### 4. Menu 和 Details 都有明确范围，必需内容完整保留

每个允许读取的条目均能生成菜单项。菜单总量可以容纳时显示全部；超出预算时提供有界窗口，并告知总量、已展示量和 `menu_incomplete`。

检索范围是整个已授权视图，不受当前菜单窗口列出了哪些行的限制。目录没有列出某条，不等于该条不存在或任务不能通过 Core 检索它。

must 详情超过软预算时，先减少可选详情，保留必需完整内容。若最终请求仍超过合规引擎容量，按既有能力/失败路径处理，不能截掉关键字段或降低敏感标签以塞进模型。

details 使用当前任务有权读取的完整 surface renderer，不直接导出 Entry.model_dump、replicas、原始 ledger 或内部证据。

预算与 top-k 属于可配置和待测参数，不作为本 ADR 中固定的产品保证。菜单本身可能大于当前切片，应与实际 baseline 比较，而非以历史全量 surface 宣称固定节省倍数。

### 5. 缺关键资料时允许有界补读；补读是 Core 业务流程

这是本 ADR 对 ADR-0026“一次 ask”的明确提议变更。**本提案接受并落实前，现行单问预取版本不能擅自开启该循环。**

本节的多轮许可仅针对 `command.decide`。后续 jurisdiction/intake 接入菜单时仍须在既有调用次数内完成预取与判断；若也需要业务补读，另行提出对应 ADR 修订，不能把 Commander 的许可自动扩展过去。

常规路径仍是一次业务 ask。只有确有缺失信息时，模型才能返回类型化的 `NeedMore`，与最终决策互斥：

```json
{
  "kind": "need_more",
  "entry_ids": ["<existing-entry-id>"]
}
```

没有具体 ID 时，可以定义一个受限的 search_query 变体，由 Core 先检索成 ID，再选中并读取必要详情；不是把任意数据库、文件或网络检索权限给模型。

规则如下：

- NeedMore 与 commands、dispatch、plans、filters、Mission 操作等最终提案不能混在同一回答中。混合回答按无效结构处理，零副作用。
- Core 校验请求范围、ID、版本、字节和条目数量，执行 search/lookup，重新计算实际材料的标签，再经原 ask 边界继续判断。
- 同一份一致视图最多一次补读业务轮次，即通常最多两次业务 ask；第二次仍缺资料则停止补读，记录上下文不足或向用户询问，不继续无限尝试。
- 版本冲突仍沿用现有有限 stale 重判。若 facade 允许三个尝试，每个尝试最多两次业务 ask，则该逻辑 wake 最多六次业务 ask；调用方更小的预算优先，不能重判后重置累计成本。传输 retry、格式修复另按现有上限计数并一并记账。
- 补读自身不产生权威状态修改或工具动作；最终提案仍经原 Committer 提交，不新增决策入口或第二条提交路径。
- 缺少业务资料不能被伪装成 HyperAgent 的格式修复重试。Core 拥有新的回答形状和业务状态机；适配器只负责既有技术职责。

模型主动补读是发现遗漏的兜底，不能保证召回所有潜在约束。不能把“本轮没有检索到冲突”当作“证明不存在冲突”。

### 6. 模型驱动的已有记忆修改必须有完整读取依据

Commander 对动作、dispatch、plan、授权及其他改变行为的提案，必须验证其真实前提已提供足够完整内容，并继续既有权限、holder、flow、发送确认和命令校准规则。

jurisdiction/intake 接入菜单后，模型不能仅凭目录对已有条目执行 reinforce、replace、contradict、supersede、promote、link、resolve、deactivate 等修改。需检查最终实际目标及相关前提已在该轮完整可见集内。

特别需要覆盖 Core 的隐式 identity/handle/holder redirect：模型写 observe，最终可能落到已有条目。检查必须跟随实际目标，不能仅检查模型显式填写的 ID。

Core 基于真实 typed holder/app facts 或明确用户 correction 执行的既有确定性规则继续有效；它们不因“模型未读全文”被错误阻断。这个保护针对模型驱动的判断，不创建一个能取消 Accepted ADR 固定规则的新门槛。

Core 记录实际渲染的完整 ID、记录版本和必要依赖。菜单 ID 不计入完整可见集；模型自报“我看过”不构成读取证明；clearance reduction 移除内容后，相应完整覆盖也要同步移除。

### 7. 菜单、命中与详情来自一致版本，提交前重验

menu、search hits、lookup 详情使用同一轮一致的 Core 视图。初版优先从现有 SpaceView 等已读取数据精确查找，避免引入新的权威存储。

真实依赖不仅是 Entry.version，还包括影响渲染/授权的 app changeability reports、manifest、flow、holder、open work 等 `(space, key, version)`。当前代码会把最新 app report 应用到 Commander 视图，不能只比较旧 Entry 版本就判断内容未变。

StateReader.list/get 不是跨多次调用的事务快照 API。一致性通过现有 facade 读取、版本验证和必要的有界重建实现；不能跨模型调用持有数据库写事务。

提交前复用现有依赖重验和 CAS：关键条目、权限或实际前提改变，旧提案不能直接提交，完整覆盖凭据失效后重新建立视图。

对“没有冲突”等否定结论，要监测本次搜索范围的集合变化，覆盖推理期间新增的相关条目。初版可保守采用授权搜索范围的集合版本/指纹，而不能只复核检索时已存在的几个 IDs。

事件已入 ledger、尚未完成 ingestion 时，不能在 retrieval 中伪造它已经成为权威 Entry。现有事件调度、pending 和 ingestion 次序继续生效；这项优化不会自动解决尚未提交事实的所有同步问题。

### 8. 隐私标签覆盖目录、详情和实际会话历史

菜单 preview 本身可能敏感。其来源标签与详情、固定块、附件、链接传播来源一起纳入请求；不能因为没有发正文就将 menu 标为 general。

Commander 只检索其本来允许读取的 external；jurisdiction 根据原权限读取两面。模型猜中某个 ID 不扩大 space、surface 或引擎 clearance。

HyperAgent 对每次实际请求重新检查目标引擎的 clearance 和容量。补读新增敏感详情时必须重算标签，不能沿用第一问较低标签。

现有信息流限制，包括 limited 参数缩减、plan 的来源追踪与发送确认，继续对最终动作生效。知道详情不等于得到对外发送或修改工具的授权。

### 9. 旧完整 Surface 不得残留在新菜单布局中

从旧完整表示切到 menu-v1 或回滚时，显式隔离不兼容的 layout/session。不能在旧长 base 后追加菜单，却继续支付全部旧正文的上下文成本。

首版采用有界菜单和所选详情的直接渲染，不为 menu 另建一套不断增长的长日志。adapter 可以做纯技术的表示版本/会话隔离，不决定检索哪些记忆。

同格式后续调用可以复用现有缓存；先前合法详情若仍在会话历史中，必须有界保留并计入真实输入与标签。历史旧版本不自动算当前版本已完整读取。

这项 ADR 不同时调整全部任务的 instructions/surface 顺序以追求跨任务缓存，那属于独立实验。

### 10. 组件边界保持清晰

| 组件 | 在本设计中的职责 |
|---|---|
| Core | 菜单投影、候选选择、ID 解析、详情读取、业务补读、完整可见集、前提和权限检查、最终提案 |
| 纯 core.surface | 给定数据后的确定性渲染，不做 I/O，不 import 其他 Core 模块 |
| HyperAgent | ask 传输、技术路由、结构校验、格式修复、引擎 clearance、usage 和技术会话管理 |
| Storage | 权威状态的既有 ports，以及可重建的派生索引；不决定事实真假 |
| Runtime | 调度、队列、取消、现有业务期限；不在 Core 前做相关性推断 |
| Missions | 只使用原有授权和 Host/Core 边界；不直接读取 Core/Storage，也不提交权威记忆 |

不新增公开 HTTP/MCP 查询入口，不要求新的 vendor 工具协议或新 task。若后续必须改变 south port，按 ADR-0028 的 Core review 与 conformance 要求办理，不能由适配器自行扩展业务。

### 11. 与本地模型开关、评分解耦

本设计对本地和 API 引擎使用相同的 Core 材料语义，不根据路由比例减少事实。菜单优化在纯 API 模式也应生效。

用户已另行明确：本地参与由一个开关控制；开启本地优先，关闭纯 API；目前取消本地质量评分、历史分数路由和本地/API 并行对照评测。本文不重新引入这些功能，也不把 retrieval 的相关性排序变成本地模型评分。

API 不增加人为固定回复时限；明确的业务期限、预算、取消和最终授权检查继续有效。补读的次数/字节限制是业务循环边界，不是 API 回复超时。

### 12. 分阶段落地

1. **第一阶段：Commander 菜单 + Core 预取。** 建立 search IDs 与 lookup 契约，接入一次 ask、完整可见集、标签、版本重验和缓存隔离。旧表示只用于研发回滚，不新增一个本地参与度控制。
2. **第二阶段：有界 NeedMore。** 本 ADR 被接受并同步 ADR-0026 引用、Core 回答形状和 prompt spec 后，接入最多一次补读；不提前以格式修复替代。
3. **第三阶段：jurisdiction/intake。** 先验证完整读取和隐式 redirect 保护，再接入菜单。gate 保留现有切片、extract 不新增 surface，其他 task 单独验证后推广。

本文不是实现过程记录。源码文件、参数实验、迁移与详细测试仍放在配套开发交接/spec 中；实现 issue/PR 应关联 #1403，不能仅做完第一阶段就关闭整个讨论 issue。

## Example: 聚餐能否改到周六

以下是合成示例，E101 等是为了阅读方便使用的 ID 别名；运行时使用原有真实 entry IDs，不使用菜单行号定位。

模型看到的 menu：

| ID | category | app | preview |
|---|---|---|---|
| E101 | fact | calendar | 本周五项目聚餐的安排 |
| E102 | fact | chat | Alex 本周的可参加时间 |
| E103 | fact | mail | 餐厅对本次聚餐的变更通知 |
| E104 | goal | notes | 论文第三章的修改要求 |
| E105 | fact | calendar | 下周牙科预约 |

用户问：“聚餐改到周六行不行？”

Core 根据本次聚餐引用、真实参与人关联和既有条目链接，命中：

```json
["E101", "E102", "E103"]
```

随后 `lookup_entries(["E101", "E102", "E103"], same_view)` 精确取得详情：

| ID | 本轮取回的完整内容要点 |
|---|---|
| E101 | 原定周五 18:00，六人参加，其中包括 Alex；有对应日历记录 handle |
| E102 | Alex 周六全天无法参加，周日晚上可以 |
| E103 | 餐厅取消了周五包间，周六有空位，但尚未预订 |

表中是给读者看的内容说明；实际 details 沿用完整 surface renderer 的字段，不把这些说明另做一层模型摘要。所有内容从同一版本的权威视图取得。

本次第一问已经带齐这些详情时，Commander 一次业务 ask 即可判断：

> 周六餐厅有位置，但 Alex 无法参加，需要确认是否换时间或调整参与人。

如果首问只预取到 E101/E103，而从菜单发现仍缺 Alex 的完整安排，可在本文有界补读流程获接受并实施后，申请 E102 的详情，再作最终决定；不得仅凭“Alex 本周的可参加时间”这个 preview 判断周六可行。

E104、E105 只有短菜单行，完整正文不进入这次请求。节省来自省去无关正文的重复输入；菜单本身仍按真实内容标注敏感标签。这个例子不证明任何固定 token 或费用下降比例。

## Consequences

- 无关长正文不反复进入每次请求，可能降低 API 费用和本地模型上下文压力；实际收益需对比当前切片，不能直接沿用历史“约 9 倍”作为结果。
- Entry 继续完整保存，首版不改 SQLite schema、不做记忆重导入、不引入第二套模型摘要真相，也不要求新向量服务。
- 检索召回成为质量关键点。必须覆盖长文本后部否定、同名不同人、矛盾/纠正、holder 和开放工作，且保留资料充分时的正向行动能力。
- NeedMore 增加少量有界调用和延迟；总输入/成本必须包含补读、格式修复、技术回退、stale 重判和缓存历史。
- 推理期间频繁变更可能使保守的搜索范围重验导致更多重新判断，应测量并优化，不能为通过率跳过新增约束检查。
- “已读全文”只能证明明确材料已提供，不能证明找到所有相关事实，也不能为外部动作提供额外权限。
- 关闭菜单策略可以回到旧模型输入路径，并清理不兼容会话；无须删除权威记忆或卸载本地模型。

## Alternatives considered

| 方案 | 结论 |
|---|---|
| 只降低 32K/6K 全文切片预算 | 保留为已有能力，但不能代替菜单与 ID lookup；更容易漏掉未选中条目的存在 |
| 每次给全部 Entry 正文，依赖 cache | 仍有缓存读取费用和窗口压力，不能满足按需读取 |
| LLM 为全部记忆生成摘要后替换原文 | 增加生成费用和事实丢失风险，不作为权威记忆方案 |
| 每条事件先问模型选菜单，再问模型决策 | 常规事件增加一次串行模型调用；优先 Core 规则预取，模型补读仅作兜底 |
| HyperAgent 自动选择/删减记忆 | 越过 ADR-0028 的 context selection 边界 |
| 索引 snippet 直接作为权威详情 | 可能过时或省略否定、权限、来源；命中后仍需按 ID 读取 |
| 先强制引入向量库和 embedding | 首版无必要，后续可在相同权限与 ID 契约下独立评估 |

## Verification

默认测试使用 fake Agent/Storage/Clock，验证设计契约；不自动在生产并行跑 API 与本地来评分。

| 验收项 | 必须证明 |
|---|---|
| 菜单精简 | 默认四字段、规则生成、真实稳定 ID；未展开正文不出现在其他块/附件/初始化历史 |
| ID 正确性 | 同名不同 ID 不合并，app item ID 不跨命名空间混用；未知 ID 不模糊替换 |
| 检索与 lookup 分离 | search 返回 IDs，lookup 只展开所选 ID；检索候选数和展开数独立受控 |
| 关键约束 | 第 100 字后的“不能”、真实对象关系、用户 correction 和冲突能够进入必要详情 |
| 必需材料 | must 全文不因 soft budget 被裁断；无合规容量时明确失败 |
| 补读边界 | 一次补读后停止；混合 NeedMore/effect 零副作用；业务与技术 retry 分开记账 |
| 写入保护 | 显式修改和隐式 identity/handle/holder redirect 均检查实际已有目标；固定 Core 事实规则继续有效 |
| 引用类型 | waking user.request、answered ask、work 等合法前提不被错误当成 Entry ID 拒绝 |
| 版本并发 | 已读条目修改、权限变更及新增相关冲突均阻止旧决定提交；不持写事务等待模型 |
| 隐私 | menu、details、补读和历史均正确标注；跨 space/internal/任意 key 不能越权读取 |
| 缓存切换 | 从完整表示切换后不携带旧 full base；同格式可复用且历史成本有界 |
| 功能质量 | 有足够信息时仍能提出正确行动，不以总是 noop/ask 制造零错误 |
| 整次成本 | 同口径对比旧切片与 menu+details，计入真实缓存、补读、重判和回退；无价格时不编造节省金额 |

验收记录必须区分提案、代码实现和实际测试结果。本 ADR 当前为 Proposed，以上项目是待满足要求，不是已通过声明。

## References

- [ADR-0025：Entry 与 surface](https://github.com/Jianyu010/PPMA/blob/4910019cb0dd2422e97c0efe031b448eae428be7/docs/adr/0025-entries-and-surfaces-replace-items-and-hubs.md)
- [ADR-0026：Ingestor、Commander、统一 ask 边界](https://github.com/Jianyu010/PPMA/blob/4910019cb0dd2422e97c0efe031b448eae428be7/docs/adr/0026-ingestor-commander-and-ask-replace-deliberation.md)
- [ADR-0028：HyperAgent 的职责与限制](https://github.com/Jianyu010/PPMA/blob/4910019cb0dd2422e97c0efe031b448eae428be7/docs/adr/0028-hyperagent-scope-ports-and-failures.md)
- [ADR-0033：标签、信息流和引擎 clearance](https://github.com/Jianyu010/PPMA/blob/4910019cb0dd2422e97c0efe031b448eae428be7/docs/adr/0033-flow-policy-labels-clearances-engine-trust.md)
- [当前 prompt/cache 行为](https://github.com/Jianyu010/PPMA/blob/4910019cb0dd2422e97c0efe031b448eae428be7/docs/specs/prompt-cache.md)
- [Commander 上下文读取](https://github.com/Jianyu010/PPMA/blob/4910019cb0dd2422e97c0efe031b448eae428be7/src/ppma/core/commander/call.py)
- [只读 Storage ports](https://github.com/Jianyu010/PPMA/blob/4910019cb0dd2422e97c0efe031b448eae428be7/src/ppma/storage/ports/read.py)
