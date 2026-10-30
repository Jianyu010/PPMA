- 2026-10-30 — **Legacy Missions retain their outputs before cleanup (#2128)**: completed
  dispatch artifacts are saved through Core and their references committed before review.
  Patch/base files remain discoverable and publishable after workspace cleanup. Persistence
  failures become failed results instead of silently completed work without saved artifacts.
