# LESSONS_LEARNED — vastai-mcp

## 2026-10-30 — A child process killed the MCP server by reading its stdin
- **Failure:** `run_remote` with `sleep 40; tail …` returned `ssh timed out/failed`; the next call
  returned "Connection closed" and every `mcp__vastai__*` tool was gone. Instance 58328656 kept billing
  until it was destroyed by hand over the CLI.
- **Cause:** `subprocess.run(["ssh", …])` had no `stdin=`, so ssh inherited the stdio MCP transport and
  forwarded the client's JSON-RPC frames to the remote shell. The earlier "never raise" fix
  (v1.x) was correct but did not cover this: the server did not crash, it lost its input.
- **Generalises to:** in a stdio MCP server, EVERY child process gets `stdin=subprocess.DEVNULL`.
  Test it with a fake binary that tries to read stdin (`mcp-server/test_offline.py`, check 3).
- Also: a tool call must fit the client's ~60 s limit including its API lookups. `show instance`
  with 2×20 s retries plus a 30 s ssh could reach ~72 s; budgets are now summed per call.

## 2026-10-30 — "price not known in this session" after finding the offer with the CLI
- The price cache was filled only by this session's `search_offers`; an offer id found with the CLI
  was refused. `vastai search offers 'id=X'` returns `[]` (also with `-n`, measured), so the lookup
  fetches all rentable offers (`-n rentable=true`, 2250 rows, 3.5 s) and picks the id.

## 2026-10-30 — "datacenter only": measured prices sit on the cap
- RTX 3090, datacenter=true, 1 GPU (cap `max_dph` 0.45 from `state/mcp-config.json`):
  without `--storage`: 0.44986 $/h (CZ, 3 offers); priced for 10 GB disk: 0.41 / 0.41 / **0.4508**
  (the last is OVER the cap and would be refused). With `verified=any` a 0.2327 offer appears.
- Lesson: compare prices only at the disk size you will rent; the storage share decides a cap edge.
- `verified=true` hides unverified datacenter hosts; `search_offers(verified=False)` includes them.

## 2026-11-05 — A "money safety" that was never measured, and an exit 0 that was not success
- **Failure 1:** the self-stop timer (`kill -9 1` in onstart) was documented as the money safety in the
  create result, docstrings, README and MCP-DESIGN.md, with only an "[UNVERIFIED]" footnote. A local Docker
  test (Agentic-Engineering `openspec/changes/open-items-gpu-window/evidence/stop-timer-docker-test.md`)
  showed the container keeps running in all three PID 1 shapes: SIGKILL from inside a PID namespace is
  dropped for PID 1, and `kill` still returns 0.
- **Failure 2:** `destroy_instance` returned `destroyed: true` for a CLI exit 0 whose output was
  `failed: 401 unauthorized` (review probe, 197176d), and wrote a ledger `destroy` line even for exit 1/124/125.
- **Generalises to:** never name a mechanism a safety in a user-facing field until a run proves it; an
  "[UNVERIFIED]" note does not travel with the field. Confirm a destructive action by reading the state back
  (re-list), not by the tool's exit code, and write the ledger from the confirmed state.


## 2026-11-06 — A launchd job ran with a PATH that had no `vastai`, so the watchdog could never destroy anything
- **Failure:** v1.10's plist set no `EnvironmentVariables`; launchd runs jobs with `/usr/bin:/bin:/usr/sbin:/sbin`, `vastai`
  is in `~/.local/bin`. Review probe: `env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin … exp2.py` → `rc 125 could not run vastai`,
  every run exit 2, logged only to a file nobody reads.
- **Generalises to:** a scheduled job must be tested under the scheduler's environment (`env -i PATH=<the plist's PATH>`),
  and a backstop that fails must write somewhere a reader checks (v1.10.1: `state/watchdog.alert` + heartbeat).

## 2026-11-09 — The log kept the first line of the error, and the first line was noise
- **Failure:** 25 watchdog runs in a row (15:50–19:53 KST) logged `could not list instances: ... failed: DEPRECATED: ...
  Traceback (most recent call last): File ...`, cut at 400/300 characters. The exception line, which named the cause
  (an API/network outage), was never written, so the outage first looked like a CLI deprecation.
- **Generalises to:** for a failing child process, log the LAST non-empty stderr line (a traceback's last line is the
  exception), masked, on one line. Never log only a prefix of stderr. Test it with a fake stderr whose first line is noise
  (`test_watchdog.py` G, `test_offline.py` U4).

## 2026-11-12 — "exit 0, no output" was the API's error, printed to stderr; and offer ids are not stable
- **Failure 1:** a paid create returned "create outcome unknown (stdout is not JSON: (no output) … exit 0)" four times
  (Hearth, 2026-11-11). vastai 1.0.13 `cli/main.py` catches `requests.HTTPError` and under `--raw` prints
  `{"error": true, "status_code": N, "msg": …}` to stderr, then exits 0. We read only stdout. Measured read-only with
  `vastai search offers -n 'rentable=true id=1' --new --raw`: rc 0, 0 bytes stdout, the 400 on stderr.
- **Failure 2:** offer ids found with the CLI were "not in the rentable lookup". `search offers` bundles one ask per machine and
  GPU count and picks a different one per call: the same query twice shared 34 of 65 ids; a 2099-row scan held 26 of 65.
  `-n ask_contract_id=<id>` finds the exact ask (31 of 31 fresh 3090 ids in a dated
  re-check, against 13 of 31 for the scan; ids churn per call, so this is a sample, not a rate).
- **Generalises to:** exit 0 is not success and stdout is not the whole answer; read stderr on every non-JSON result. A
  listing of a market is a sample, not a catalogue: look an item up by its own key before concluding it is gone.

## 2026-11-12 — A "refused" verdict built on the last HTTP status of a client that retries
- **Failure (review r1 of v1.13):** v1.13 called a create `refused_by_vast` when the API's final status was 4xx and ONE
  immediate re-list was empty. vastai 1.0.13 retries the create PUT itself on 429/502/503/504 and timeouts
  (`api/client.py:24`, `:102-137`), so attempt 1 can rent and attempt 2 get a 404 "no longer available"; the caller was then
  told to search again: a double rent. The same version wrote "Hearth's three ids now show rentable false" into the review
  record; at review time one of them (48386187) was rentable.
- **Generalises to:** the status a retrying client reports is the LAST attempt's, never proof about the first. Before
  calling a paid action "not done", read the state back over a settle window and still say it is not proof. Offer
  states change by the minute: write a dated observation with the ids, never "now show".

