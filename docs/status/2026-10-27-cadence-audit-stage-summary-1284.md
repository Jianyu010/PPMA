- 2026-10-27 — **#1284 the cadence audit summary names every promotion stage's own
  evidence**: The `audit` job's inspectable summary used to print a fixed "BLOCKED /
  NOT AUTHORIZED" line for the weekly checkpoint, Tuesday candidate and Friday release whatever
  the audit found. Each stage now renders from the report itself — its state, a 40-hex SHA and a
  plain tag when the evidence carries one, and its reason — so a checkpoint or candidate the
  audit proves appears in the job summary and `audit.json` instead of a hardcoded line, and a
  blocked stage shows the failure that blocked it. Text is flattened, bounded and only validated
  fields are printed, so no token, prompt or raw exception text can reach the summary. Nothing
  creates a tag or authorizes a checkpoint or release.
