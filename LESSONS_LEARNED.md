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
