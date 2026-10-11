# Memory kernel (PPMA#54, slice 2): `ppma.memory`

Status: **in progress on `feat/demo-memory-kernel`** (2026-10-11). Owner-approved design:
`ARCHITECTURE.md` §4–5 and **Proposed** ADR-0013, ADR-0016, ADR-0017, ADR-0018, ADR-0019. This
document is the public API contract the integration slice (`epistemic.{intake,action,commit,views}`,
`bootstrap`) codes against. The ADRs stay Proposed: this PR implements their rules, it does not
accept them.

## Scope

Pure, in-process kernel for memory items and the surface. **No I/O**, no clock, no model calls. It
imports neither `ppma.gateway`, `ppma.persistence`, `ppma.epistemic`, `ppma.agents` nor any adapter;
it may import `ppma_contracts` (ids only). Every function is deterministic given its inputs and an
injected id factory.

Delivered here:

1. Typed boundary models: `MemoryItem`, `Claim`, `Replica`, `Link`, `Observation`, the nine
   lifecycle `MemoryOperation`s, `Hub` and the surface operations.
2. The category socket: `Category` Protocol, `CategorySpec`, `CategoryRegistry`, the ten generic
   nouns of ADR-0017, authority, promotion, TTL and support policies.
3. Pure reducers: `apply_operations` (memory) and `maintain_surface` (surface). Each returns the
   new state, the applied/proposed operation history, view deltas, and (surface) timer intents.

Out of scope (root/integration owns): bootstrap registration, intake/action/commit/views wiring,
storage layout, wire views, the scheduler that consumes timer intents, suite-guide loading.

## Module map

| module | responsibility |
|---|---|
| `memory/types.py` | `JsonValue`, enums (`Tier`, `Lifecycle`, `Origin`, `LinkRelation`), `Provenance`, `SourceRef`, UTC validators |
| `memory/item.py` | `Claim`, `Replica`, `Link`, `MemoryItem` |
| `memory/observation.py` | `Observation` (one typed interpret output) |
| `memory/operations.py` | the nine verb operations + `MemoryOperation` union + `MemoryKernelError`s |
| `memory/categories.py` | `Authority`, `PromotionPolicy`, `Category` Protocol, `CategorySpec`, `CategoryRegistry`, `DEFAULT_REGISTRY` |
| `memory/policies.py` | `SupportEstimator` Protocol, `BetaSupportEstimator`, `PromotionEvidence`, `due_for_deactivation` |
| `memory/reducer.py` | `apply_operations` + `ReductionResult`, `AppliedOperation`, `ViewDelta`; validation and dispatch |
| `memory/support.py` | shared reducer support: result models, evidence/authority helpers, item builders |
| `memory/verbs.py` | observe-family handlers (create, reinforce, replace, supersede, contradict) |
| `memory/mutations.py` | explicit-verb handlers (reinforce, replace, promote, link, resolve, deactivate) |
| `memory/hub.py` | `Hub`, `HubItem`, attention policies, lazy decay/bands/crossings, `TimerIntent` |
| `memory/surface_types.py` | surface operations, `SurfaceChange`, `SurfaceReduction` |
| `memory/surface.py` | `maintain_surface` and the surface application helpers |

## 1. Types and provenance

```python
class Tier(StrEnum):
    STM = "stm"
    LTM = "ltm"


class Lifecycle(StrEnum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    RESOLVED = "resolved"
    DEACTIVATED = "deactivated"


class Origin(StrEnum):
    USER = "user"
    APP_FACT = "app_fact"
    INFERRED = "inferred"
    GUIDE = "guide"


class LinkRelation(StrEnum):
    CONTRADICTS = "contradicts"
    SUPPORTS = "supports"
    DERIVED_FROM = "derived_from"
    RELATED = "related"


JsonValue = str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]


class SourceRef(BaseModel):
    app: str
    event_id: str
    kind: Literal["event", "outcome", "timer", "dispatch", "user"] = "event"


class Provenance(BaseModel):
    at: datetime  # aware UTC
    actor: str = "epistemic.commit"
    trigger: str = ""
    decision_id: str | None = None
    event_ids: tuple[str, ...] = ()
    basis: tuple[str, ...] = ()
```

All `datetime` fields are timezone-aware UTC; a `field_validator` rejects naive values. All ids are
ULID strings.

## 2. The item, its face and replicas (ADR-0016 §2)

```python
class Claim(BaseModel):
    text: str
    data: Mapping[str, JsonValue] = Field(default_factory=dict)
    def value_key(self) -> str: ...            # canonical JSON of data; the conflict/support value
    def equivalent(self, other: "Claim") -> bool
    def quantity(self, field: str) -> float | None   # reads a number or {"value": n, "unit": ...}

class Replica(BaseModel):
    replica_id: str
    event_id: str            # dedupe key: one ledger event yields at most one replica per item
    source: SourceRef
    observed_at: datetime
    claim: Claim             # the value this observation asserted
    supports: bool = True    # vs the item's current claim; a contrary statistical data point is False
    confidence: float = 0.5  # the source's self-report (provenance only; never the item confidence)
    origin: Origin = Origin.APP_FACT
    created_at: datetime

class Link(BaseModel):
    relation: LinkRelation
    target_id: str
    note: str | None = None

class MemoryItem(BaseModel):
    item_id: str
    category: str
    identity_key: str
    identity: Mapping[str, str]      # the category's identity parts
    claim: Claim
    replicas: tuple[Replica, ...] = ()
    confidence: float                # computed from evidence (policies.BetaSupportEstimator)
    tier: Tier
    lifecycle: Lifecycle = Lifecycle.ACTIVE
    supersedes: tuple[str, ...] = () # plural: a settled contested pair is superseded by one survivor
    superseded_by: str | None = None
    links: tuple[Link, ...] = ()
    pinned: bool = False
    origin: Origin
    created_at: datetime
    last_reinforced_at: datetime
    promotion_evidence: PromotionEvidence | None = None
    provenance: Provenance
    @property
    def active(self) -> bool
    def has_replica(self, event_id: str) -> bool
    def with_replica(self, replica: Replica, at: datetime) -> "MemoryItem"
    def with_claim(self, claim: Claim, at: datetime) -> "MemoryItem"
    def with_link(self, link: Link) -> "MemoryItem"
    def transition(self, lifecycle: Lifecycle, *, superseded_by: str | None = None) -> "MemoryItem"
```

Semantics fixed by ADR-0016: importance is **not** on the item; `confidence` is belief support, not
P(command correct); a replica from the same `event_id` is never counted twice.

## 3. Observations (ADR-0017 §2)

```python
class Observation(BaseModel):
    category: str
    claim: Claim
    source: SourceRef
    observed_at: datetime
    origin: Origin = Origin.APP_FACT
    confidence: float = 0.5
    assertion: bool = False  # an eligible explicit user assertion; only honored with origin=USER
    request: bool = False  # a user request; its item always surfaces (ADR-0019 §4)
    resources: tuple[str, ...] = ()
```

`assertion` alone is **not** authority: the reducer decides verification from the item's known
identity/source metadata (§5), never from a model-supplied flag.

## 4. The nine verbs (ADR-0016 §4)

Every operation carries a `provenance`. `MemoryOperation` is a discriminated union on `op`.

```python
class Observe(_Op):
    observation: Observation


class Reinforce(_Op):
    item_id: str
    observation: Observation


class Replace(_Op):
    item_id: str
    observation: Observation


class Contradict(_Op):
    item_id: str
    observation: Observation


class Promote(_Op):
    item_id: str
    evidence: tuple[str, ...]  # replica ids / event ids actually recorded


class Supersede(_Op):
    item_id: str
    observation: Observation


class LinkOp(_Op):
    item_id: str
    relation: LinkRelation
    target_id: str


class Resolve(_Op):
    item_id: str
    reason: str
    evidence: tuple[str, ...] = ()


class Deactivate(_Op):
    item_id: str
    reason: str


MemoryOperation = Annotated[
    Observe
    | Reinforce
    | Replace
    | Contradict
    | Promote
    | Supersede
    | LinkOp
    | Resolve
    | Deactivate,
    Field(discriminator="op"),
]
```

`Observe` is the decomposition's main socket and applies the whole contradiction rule. The other
verbs are explicit and are still subject to the same enforcement (pin, authority, tier, stats).

## 5. Categories, authority, policies (ADR-0016 §5, ADR-0017 §3a)

```python
class Authority(BaseModel):
    identity_source_field: str | None = None   # claim field naming the authoritative app (e.g. "source")
    user_assertion_verifies: bool = True

class PromotionPolicy(BaseModel):
    min_replicas: int = 2
    min_distinct_days: int = 0
    min_confidence: float = 0.0
    authority_promotes: bool = False   # an identity-bound authoritative observation (or a user assertion) promotes now
    def qualifies(self, *, replicas: int, distinct_days: int, confidence: float) -> bool

class CategorySpec(BaseModel):
    name: str
    identity_fields: tuple[str, ...]
    single_valued: bool = True
    statistical_origins: frozenset[Origin] = frozenset()
    pinnable: bool = True
    authority: Authority = Authority()
    promotion: PromotionPolicy = PromotionPolicy()
    ttl: timedelta | None = None
    salience: float = 1.0
    def identity_parts(self, claim: Claim) -> dict[str, str]
    def identity_key(self, claim: Claim) -> str
    def is_statistical(self, origin: Origin) -> bool

class CategoryRegistry(BaseModel):
    specs: Mapping[str, CategorySpec]
    def get(self, name: str) -> CategorySpec          # raises UnknownCategoryError
    def __contains__(self, name: str) -> bool

DEFAULT_REGISTRY: CategoryRegistry
```

`Category` is a `Protocol` documenting the socket; `CategorySpec` is the built-in implementation.
The ten nouns (ADR-0017 §3a): `fact`, `goal`, `preference`, `pattern`, `relation`, `commitment`,
`episode`, `decision`, `procedure`, `concept`. Only generic, domain-free identity fields are used
(e.g. `subject, predicate, scope`; `owner, source, goal_id`), so a health name never enters the
kernel. A `goal`'s identity binds `source` (the authoritative app); a `procedure` is never
`pinnable` (ADR-0013); `pattern` and a non-user `preference` are statistical.

Support and TTL are separate from command calibration:

```python
class SupportEstimator(Protocol):
    def confidence(self, *, supports: int, contrary: int) -> float: ...

class BetaSupportEstimator(BaseModel):
    prior_supports: float = 1.0
    prior_contrary: float = 1.0
    # 34/36 -> (1+34)/(2+36) = 0.921. This is belief support, never P(command correct).

class PromotionEvidence(BaseModel):
    policy: str                    # "<category>/promote"
    replica_ids: tuple[str, ...]   # evidence actually recorded, never an arbitrary model score
    distinct_days: int
    supports: int
    contrary: int
    authority: str | None = None   # the authoritative source, when promotion was authority-bound

def due_for_deactivation(item: MemoryItem, spec: CategorySpec, at: datetime) -> bool
```

## 6. Memory reducer (ADR-0016, ADR-0017)

```python
def apply_operations(
    items: Sequence[MemoryItem],
    operations: Sequence[MemoryOperation],
    *,
    categories: CategoryRegistry = DEFAULT_REGISTRY,
    estimator: SupportEstimator = DEFAULT_ESTIMATOR,
    ids: Callable[[], str] = new_ulid,
) -> ReductionResult
```

Returns:

```python
class AppliedOperation(BaseModel):
    index: int
    requested_op: str
    effective_op: str  # the verb actually applied (e.g. replace -> contradict when unverified)
    item_ids: tuple[str, ...]
    note: str | None = None


class ViewDelta(BaseModel):
    item_id: str
    category: str
    identity_key: str
    op: Literal["added", "updated", "retired"]
    text: str
    confidence: float
    origin: Origin
    pinned: bool
    tier: Tier
    contested: bool = False
    always_surface: bool = False  # a user.request: the surface must not consult the spawn policy
    goal_linked: bool = False
    links: tuple[str, ...] = ()  # active link target item ids
    superseded_by: str | None = None


class ReductionResult(BaseModel):
    items: tuple[MemoryItem, ...]
    applied: tuple[AppliedOperation, ...]
    view_deltas: tuple[ViewDelta, ...]
```

Enforced in the reducer (the point of the slice):

- **Atomic reference validation.** An operation naming an unknown item id, or a link to one, raises
  `UnknownItemError` before anything is applied. An explicit verb on a non-active item raises
  `InactiveItemError`; `Observe` instead creates a new active item linked `derived_from` to the
  inactive predecessor (no silent reactivation).
- **Verified replacement.** A conflicting value from the item's authoritative source — the app
  named by `Authority.identity_source_field` in the item's identity, matched to `observation.source`
  — `replace`s an STM item or `supersede`s an LTM item. An explicit user assertion verifies too.
  The replaced history stays as replicas; the old item keeps its id and lifecycle history.
- **Unverified conflict.** Both values stay active; the pair is linked `contradicts` both ways and
  is `contested` in the view delta.
- **Pins.** Ordinary evidence never changes a pinned item's claim, confidence, tier or lifecycle.
  A conflicting observation creates a separate unpinned item and links it `contradicts`; a support
  observation only adds a replica. Only an explicit user assertion (or a user revision targeting the
  pin) can `replace`/`supersede`/`resolve`/`deactivate` it.
- **Procedural exception.** A `procedure` is never pinned, even when a user asserts it; it stays
  learnable STM.
- **Statistical claims.** A contrary observation for `pattern` (or a non-user `preference`) is a
  data point: a `supports=False` replica on the same item, not a contradiction.
- **Duplicate evidence.** A replica whose `event_id` already exists on the item is not added, so
  evidence never inflates confidence. Promotion days are counted from distinct replica dates.
- **Promotion.** `Promote` requires recorded evidence and a passing policy; an identity-bound
  authoritative observation records `observe` then `promote` in the same transaction. Promotion
  never pins.

## 7. Hubs and the surface reducer (ADR-0018, ADR-0019 §4)

```python
class Band(StrEnum): HIGH="high"; MEDIUM="medium"; LOW="low"; RESOLVED="resolved"
class HubStatus(StrEnum): OPEN="open"; WATCHING="watching"; WAITING_ON_USER="waiting_on_user"; RESOLVED="resolved"
class HubItemRole(StrEnum): SUBJECT="subject"; SUPPORTING="supporting"; CONTESTED="contested"; GOAL="goal"

class HubItem(BaseModel):
    item_id: str
    role: HubItemRole = HubItemRole.SUBJECT

class AttentionPolicy(BaseModel):
    half_life: timedelta
    band_high: float = 0.7
    band_medium: float = 0.4
    band_low: float = 0.15
    resolve_floor: float = 0.15
    bump_new_evidence: float = 0.3
    bump_ignored_ask: float = 0.2

class SpawnPolicy(BaseModel):
    min_priority: float = 0.0
    goal_bonus: float = 0.2

class SurfacePolicies(BaseModel):
    attention: AttentionPolicy = AttentionPolicy(half_life=timedelta(hours=36))
    spawn: SpawnPolicy = SpawnPolicy()

class Hub(BaseModel):
    hub_id: str
    summary: str
    status: HubStatus = HubStatus.OPEN
    items: tuple[HubItem, ...] = ()
    i0: float                   # importance at t0
    t0: datetime
    policy_id: str = "default"
    open_command_ids: tuple[str, ...] = ()
    dispatch_ids: tuple[str, ...] = ()
    hold_until: datetime | None = None
    crossing_generation: int = 0   # bumped whenever crossings are recomputed (stale timers inspectable)
    next_crossing_at: datetime | None = None
    provenance: Provenance
    def importance_at(self, at: datetime, policy: AttentionPolicy) -> float
    def band_at(self, at: datetime, policy: AttentionPolicy) -> Band
    def with_bump(self, delta: float, at: datetime, policy: AttentionPolicy) -> "Hub"   # clamps to [0,1]
    def with_item(self, item_id: str, role: HubItemRole) -> "Hub"
    def without_item(self, item_id: str) -> "Hub"
    @property
    def pending(self) -> bool   # open commands or dispatches: blocks resolution
```

Importance decays lazily: `i0 * 0.5 ** ((t - t0)/half_life)`, clamped to `[0, 1]`. Only threshold
crossings are emitted, never per-tick work. Crossing helpers are methods named `crossing_at(at,
policy)` and `crossing_kind(at, policy)` (the `next_crossing_at` field is the last computed value);
`with_crossings(at, policy)` recomputes it and increments `crossing_generation`. The surface
reducer's default policy is the module singleton `DEFAULT_SURFACE_POLICIES`.

```python
class TimerKind(StrEnum): BAND_DOWN="band_down"; RESOLVE_FLOOR="resolve_floor"; HOLD_UNTIL="hold_until"
class TimerIntent(BaseModel):
    hub_id: str
    kind: TimerKind
    crossing_at: datetime
    generation: int

class ItemDeltaChange(BaseModel): kind: Literal["item"]="item"; delta: ViewDelta
class CommandOpened(BaseModel): kind: Literal["command_opened"]="command_opened"; command_id: str; hub_id: str
class CommandSettled(BaseModel): kind: Literal["command_settled"]="command_settled"; command_id: str; status: str
class DispatchOpened(BaseModel): kind: Literal["dispatch_opened"]="dispatch_opened"; dispatch_id: str; hub_id: str
class DispatchSettledChange(BaseModel): kind: Literal["dispatch_settled"]="dispatch_settled"; dispatch_id: str
class AttentionSignal(BaseModel): kind: Literal["attention_signal"]="attention_signal"; command_id: str
                                  effect: Literal["ignored","dismissed","no_outcome"]
SurfaceChange = Annotated[ItemDeltaChange|CommandOpened|CommandSettled|DispatchOpened|DispatchSettledChange|AttentionSignal, Field(discriminator="kind")]

class SurfaceReduction(BaseModel):
    hubs: tuple[Hub, ...]
    operations: tuple[SurfaceOperation, ...]   # the proposed/applied diff
    timer_intents: tuple[TimerIntent, ...]

def maintain_surface(
    hubs: Sequence[Hub],
    changes: Sequence[SurfaceChange],
    *,
    at: datetime,
    policies: SurfacePolicies = SurfacePolicies(),
    categories: CategoryRegistry = DEFAULT_REGISTRY,
    ids: Callable[[], str] = new_ulid,
) -> SurfaceReduction
```

Surface rules (ADR-0018 §4–9, ADR-0019 §4):

- **Pointers only.** A hub holds item ids and roles; summaries are re-rendered by the caller.
  `maintain_surface` never reads or mutates memory items.
- An active item attaches to the hub holding a linked/contradicting item or the same identity;
  otherwise it spawns one when `spec.salience * item.confidence` (plus `goal_bonus` when
  goal-linked) clears `spawn.min_priority`. A `contested` item and a `user.request`
  (`always_surface`) bypass the spawn policy.
- A new relevant `added`/`updated` active item bumps its hub by `bump_new_evidence`; duplicate
  support, promotion alone and bookkeeping alone never bump.
- `retired` items (resolve/deactivate/supersede) detach without bumping. A hub resolves only when
  it has no active items **and** no pending work (`open_command_ids`/`dispatch_ids` are empty); an
  unrelated outcome settles only its own command.
- A `contradicts` pair always attaches as `contested` and blocks hub resolution while it stands.
- **Attention never resolves memory.** A band/`resolve_floor` crossing only changes hub status and
  band; it emits no memory operation.
- `AttentionSignal(ignored|dismissed)` bumps per `bump_ignored_ask`; `no_outcome` settles command
  tracking without touching importance.
- Timer intents carry `crossing_generation`; the caller discards an intent whose generation no
  longer matches the hub.

## 8. Worked example (integration shape)

```python
from ppma.memory import Observation, Observe, Provenance, apply_operations
from ppma.memory.types import Origin, SourceRef

op = Observe(
    provenance=Provenance(at=t0),
    observation=Observation(
        category="goal",
        claim=Claim(
            text="70 kg by Dec 31",
            data={
                "owner": "user",
                "source": "health",
                "goal_id": "g1",
                "target": 70,
                "by": "2026-12-31",
            },
        ),
        source=SourceRef(app="health", event_id=ulid),
        observed_at=t0,
        origin=Origin.APP_FACT,
    ),
)
result = apply_operations((), (op,))
item = result.items[0]
assert item.tier is Tier.LTM and item.pinned is False  # observe + promote in one transaction
assert item.promotion_evidence.authority == "health"
```

## 9. Test-first steps

1. `tests/memory/test_types.py`, `test_item.py`: UTC validation, `value_key` order-insensitivity,
   quantity parsing, replica dedup, item helpers.
2. `tests/memory/test_categories.py`, `test_policies.py`: identity/keys per noun, the exact ten
   categories, authority config, `BetaSupportEstimator` (34/36 ≈ 0.921), `PromotionPolicy`, TTL.
3. `tests/memory/test_reducer.py` (semantic core): goal authoritative observe→promote; same-source
   update replaces STM / supersedes LTM; different-source conflict leaves both contested; pin
   protections (support, conflict, promote, deactivate) unless an explicit user revision; procedure
   never pinned; statistical contrary observation is a data point; duplicate event_id no-op; atomic
   unknown-id and inactive-item failures; lifecycle constraints (`replace` STM-only, no
   reactivation); view deltas.
4. `tests/memory/test_hub.py`, `test_surface.py`: lazy decay and bands, clamped bumps, crossing
   times and generations, spawn policy + goal bonus, user.request bypass, contested bypass,
   detach-without-bump, resolve blocked by pending work, outcome settles only its command,
   attention-decay never removes a memory pointer.
5. `tests/test_layout.py`: add the memory package and modules.
6. `pyproject.toml`: `ppma.memory` joins the bottom layer; add forbidden contracts memory→other
   ppma layers + SDKs, and agents→memory; never weaken an existing rule.

## 10. Verification

```bash
uv sync --frozen
make check RUN="uv run --frozen"     # lint, types, arch (new memory contracts), tests, conformance, contracts
```

## Progress log

- 2026-10-11: plan written; tests written first (RED: 7 collection errors, `No module named
  ppma.memory`), then modules implemented to GREEN. Shipped: `ppma.memory` (types, item,
  observation, operations, categories, policies, support, verbs, mutations, reducer, hub,
  surface_types, surface), 14 modules, each < 300 lines; 88 memory tests.
- 2026-10-11: boundaries wired. import-linter now has 8 contracts: memory joined the bottom layer,
  a new "Memory is pure" forbidden contract, `ppma.memory` added to Inv 4 (agents), Inv 5 (SDKs)
  and Inv 6 (adapters). `tests/test_layout.py` lists the package and its modules.
- 2026-10-11: full gate green — `uv run --frozen ruff check/format`, `mypy --strict`, `lint-imports`
  (8 kept, 0 broken), 672 tests, 31 conformance-fake, contracts up to date, no breaking change vs
  `contracts-v0.1.0`.
