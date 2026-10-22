- 2026-10-22 — **PPMA can be allowed to change events in chosen calendars (#1094)**: Settings →
  Privacy has a card "What PPMA may change" listing the Mac's calendars by account, each off until
  you switch it on. A switched-on calendar lets PPMA move and add events there through
  `connectors/eventkit`; PPMA's own calendar stays always writable and a write anywhere else is
  still refused (`NotPpmaItem`). The switch lives in PPMA (owner-only
  `GET /v0/spaces/{space}/write-scope`, `PUT …/write-scope/{app}/targets[/{target}]`, ADR-0037
  Amendment 1) and the connector reads it every few seconds; events now carry `writable`.
  Deleting still asks first. Live Apple Calendar behaviour is not covered by tests.
