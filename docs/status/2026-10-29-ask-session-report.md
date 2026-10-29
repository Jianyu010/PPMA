We can now measure the one #1279 "done when" item no existing tool covered: how often
`ingest.jurisdiction` and `command.decide` asks start a fresh model session instead of resuming
one. `scripts/report_ask_sessions.py` reads only `core ask completed` lines, treats a trace token
seen earlier in the log as a resumption and a new token as a start, and reports each task's
`restarted_share` beside the cache-hit ratio of its started and resumed asks, so a session the
Core restarted where the cache would have carried it is visible as low-hit asks with a high start
count. An ask whose line carries no token (`token=none`, or an older line without the field) is
unknown and stays out of the share rather than counting as a start. `--before` compares two
windows. Like `scripts/report_soak_cache.py`, the report keeps no prompts, event text, refs or
trace tokens, and the offline tests make no model calls. The number itself still needs the
owner's install: a window that begins mid-session over-counts starts, so before and after windows
must be of the same kind. A line that says it completed an ask but does not parse is counted, not
dropped: any such line makes the run warn that the report is partial, and a log with none of them
readable exits non-zero before writing `--out`, so an empty or partial report can never pass for a
measurement. Zero parsed asks fails the same way whether the completion lines were unreadable or
absent at all: an empty window, a truncated log and a renamed message all read as "nothing to
measure", never as a measured zero.
