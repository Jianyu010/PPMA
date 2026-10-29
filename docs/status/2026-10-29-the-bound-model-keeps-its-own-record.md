- 2026-10-29 — **The bound local model keeps its own install record (#773 §20 R13)**: the
  settings view read its window, measured room, media classes and runtime build from the newest
  finished install, whose model it then had to reject whenever the bound model was an older one — so
  an owner who installed a second model and attached the first again lost every measurement PPMA
  had of the engine that answers. A router without a window holds no ask against one (§12), which
  is the cut-in-the-middle answer the measurement exists to prevent, and a text-only model could
  inherit the newer record's picture classes and take an image ask the API should have answered.
  The view now asks two questions of two records: the card's delete offer still names the newest
  bytes on disk, while the measurements come from the finished record whose model is the one bound
  now — and a record for a model that is no longer bound still speaks for nobody. Two cases pin it
  in `tests/hyper_agent/test_engine_routing_settings.py`, both red before the change.
