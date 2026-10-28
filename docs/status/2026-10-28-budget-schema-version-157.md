- 2026-10-28 — **What is now true (#157)**: the shared SQLite file says which layout wrote it.
  `PRAGMA user_version` is stamped in the same transaction as the schema (#157 B4), and
  `SCHEMA_VERSION` 2 names what layout 1 did not: the System-2 budget obligations
  (`budget_days`, `budget_dispatches`, `budget_reservations`) a backup must carry. Opening a file
  a newer PPMA wrote now raises `StorageSchemaError` instead of applying older DDL over it, and a
  backup carrying obligations names layout 2, so a build that reads only layout 1 refuses the
  restore (`BackupError`) rather than restoring promised money it cannot see. That number is read
  from the copied file rather than taken from the copying build; a file that predates the stamp
  but already holds budget obligations is named the least layout that reads them
  (`BUDGET_LAYOUT`, not whatever the current constant becomes); and backing up or checking a
  file, or a manifest, whose layout is newer is refused too, so a copy cannot claim a layout it
  cannot be read under. A file from an older build reads 0, is upgraded by the
  idempotent schema, and keeps every unknown, pending and settled obligation as it was; tests
  cover the upgrade in place, the refused newer file (whose journal mode a refused open leaves
  alone) and the refused newer backup on both the copy and the check.
