- 2026-10-27 — **What is now true (#1287)**: every regression report declares `basis:
  deterministic_measurement`, and its Markdown names the same distinction, so a reader can tell a
  measured breach from a #594 nightly soft finding without inspecting the tool. The separation is
  structural rather than editorial: the comparator projects only the numeric allowlist out of a
  run, and an offline test attaches a finding-shaped record at run, scenario, case and attempt
  level, including a non-metric `finding_severity`, and requires the extracted records to stay
  identical and every report and summary to contain none of its prose. Nothing in this channel can
  block a release until #1283 approves a policy.
