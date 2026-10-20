- 2026-10-20 — **Google sign-in reads Windows static system proxy**: with
  `PPMA_GOOGLE_PROXY` unset, the Google-only bridge consults the current user's Windows
  WinINET proxy registry (including bypass) as well as macOS system settings. It does not
  inherit general `HTTPS_PROXY`, resolve PAC scripts, proxy non-Google/local traffic or
  disable TLS verification; PAC users can explicitly configure `PPMA_GOOGLE_PROXY`.
