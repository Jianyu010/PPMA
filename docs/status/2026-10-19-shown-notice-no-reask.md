- 2026-10-19 — **A shown notice no longer makes the Commander ask again (#834)**: a
  `ui.notify`/`ui.deliver_brief` the Commander saw open and that is answered `executed` while
  it decides no longer discards its answer as a relied-on change; `failed`/`expired` still do.
  Live (#688 scenario B) the thrown-away decide was 7.7–36 s, 19% of all measured request time.
