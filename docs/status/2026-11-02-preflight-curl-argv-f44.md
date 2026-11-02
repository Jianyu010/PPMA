- 2026-11-02 — **Nightly preflight token safety (#2098, #1287)**: the candidate-tree
  fetch supplies GitHub authorization through curl's stdin configuration, not its process argv.
  An offline workflow assertion guards the preflight step; remote make check and OpenCode review
  remain required, and real runner environment pins are not yet independently verified.
