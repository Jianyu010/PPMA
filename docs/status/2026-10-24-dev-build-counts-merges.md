- 2026-10-24 — **`devN` counts merges into `main` (#1337, ADR-0021 Amendment 15)**: a build's
  `N` is `git rev-list --first-parent --count` from the newest ancestor `ppma-v*` tag, through git
  or a first-parent walk of the compare API's commits, so a PR's own commits no longer count;
  `main @ 7bdce94` reads `0.1.1.dev175`, not `0.1.1.dev1028`. Release notes use the same count.
