# One-shot action appears to run again: local evidence procedure (#1851)

This is an **owner-operated**, read-only investigation, not a recurring task. It is for the case
where a one-time Obsidian instruction on 2026-10-27 appeared as a new success notification on
2026-10-28. The Feed claim is not on its own proof of a second disk write.

1. Identify the PPMA SQLite file used by **that instance** (its `--data-dir`; do not guess a
   second installation's DB). **Prefer a consistent, closed SQLite backup** obtained through
   PPMA's existing backup procedure; do not copy a live database file without its WAL. A
   read-only open can fail when a live WAL requires recovery or lacks a usable `-shm` file.
   Do not upload the DB or note contents.
2. From the PPMA repository checkout, run the following read-only command, replacing the path:

   ```powershell
   uv run --locked python scripts/diagnose_one_shot.py --database "C:\path\to\ppma-backup.sqlite" --start 2026-10-26 --days 3
   ```

   Dates are UTC, so use a 3-day window around the local calendar dates. The script does not
   contact a model or network, modify the file, or inspect an Obsidian vault. Its output includes
   only opaque correlation IDs, hashes and timestamps, status/coverage flags and counts—not
   note text, raw command args, notification body, vault paths or prompt content. Review even
   this metadata before sharing.
3. First inspect `coverage` to confirm the selected space contains records. Compare
   `obsidian_writes` command IDs and `outcomes`, their `verified_on_disk` flags,
   `issued_in_window`, `waking_event_ids`, `trigger_hash`, `event_receipts`,
   `notifications` and `recurring_plans`. The daily counts and ordering use **UTC** even
   if original timestamps contain local offsets; `write_outcomes` counts completions by day.

   - Two distinct write command IDs may mean a **new** command, but do not prove it was caused
     by the *same* intent. Check whether the owner sent a new request between the two times.
   - Two outcomes for the same ID are a possible *redelivery/reconciliation* path, not two
     independent commands; verify the connector's actual disk receipt.
   - A command from before the selected window may still appear when it has an outcome in the
     window (`issued_in_window: false`). A new outcome does not imply a new command.
   - Receipt records use `receipts/<event_id>/<digest>` as keys, but their stored values carry
     `command_id`; `event_receipts` counts those values for the command (not actual disk writes).
   - A second-day notice without a new write command may mean a *new generated message about
     old work* or a delayed notification. The `text_hash` lets the owner compare exact notices
     without publishing their content.
   - A `recurring_plans` entry only proves a recurring plan exists somewhere in the space;
     inspect locally whether it targets this note and who authorized it. Its presence does not
     retroactively authorize this request.

This report cannot prove file modification. Only on the owner's computer, compare vault-relative
path, on-disk hash/mtime and Obsidian connector's `verified_on_disk` result for each command.
Never test by overwriting `2026-10-27-已合并PR.md`; use a disposable test note after explicit
`--allow-writes` opt-in. Preserve `agent/human-only` and the ordinary PR gates.

If the report errors on a malformed historical event, preserve the error rather than treating
an empty result as proof that no second command existed. Such events need separate investigation;
the script deliberately does not silently discard uncertain evidence.

Once classified A/B/C/D in #1851, implement a narrow fix with a deterministic reproduction.
Do not globally suppress legitimate updates or treat a `user.request` as a schedule without
an explicit recurrence plan.
