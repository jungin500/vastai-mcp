# Vast.ai MCP — Field Report & Triage (real billable session, 2026-06-13)

Real end-to-end use: search → create → run → destroy one RTX 3090 ($0.15/hr, ~50 min, sm_86) for an ML engine-optimization task. Credit-only account, ~$10.

## ✅ Working well (keep as-is)
`search_offers` (clean structured output, filters behave), `budget_status` (credit/burn/runway/credit_only flag), `create_instance` (first try, refusal-if-exceeds-max-$/runway framing praised), `wait_for_running` (ready in ~196s), and the overall safety posture (destroy only touches server-created instances).

## 🔴 Critical — disconnect stranded a LIVE, BILLING instance
MCP server dropped mid-session; all `mcp__vastai__*` tools vanished with a paid instance still running. No reconnect/re-attach; couldn't monitor/destroy via MCP. Recovered only via the standalone `vastai` CLI + SSH.

**Design consequence (important):** a *server-side* watchdog is NOT sufficient — it dies with the server on disconnect. The teardown safety must be **independent of both client and server**. Options:
- **(A) Instance self-destruct via onstart TTL** — bake `(sleep <max>; halt) &` into onstart so the container exits itself after N minutes → stops GPU billing regardless of client/server state. Always-on floor. *(Stops the expensive GPU charge; storage continues until a real destroy.)*
- **(B) External deadman** — a separate host process/cron (independent of the MCP server) that destroys stale `mcp-` instances past a TTL/cost. Ship as `scripts/deadman.sh` + launchd/cron snippet.
- **(C) Native Vast feature** — investigate whether Vast supports a scheduled auto-stop / max-runtime / `--end-date`. If so, cleanest.
- **Recovery doc** — "server down → drive teardown with standalone `vastai show instances` / `destroy instance <id> -y`".
- Client auto-reconnect is largely a Claude Code concern; the server is stateless and restarts cleanly. The real money-fix is independent teardown, not reconnect.

## 🟠 Medium
1. **Quoted vs actual price** ($0.1547 quoted → $0.1644 billed). Cause: `dph_total` from `search_offers` uses the default **5 GiB** storage; renting a bigger disk (40 GB) adds storage cost. **Fix:** `search_offers` accept `disk_gb` and pass `--storage <disk_gb>`; price `create_instance`'s response for the actual disk; expose `dph_base` + `storage_per_hour` breakdown.
2. **No ready-to-use SSH endpoint** from the tools reached (had to scrape host:port). `instance_details` *does* return `ssh_direct`/`ssh_proxy`, but the reporter disconnected before using it. **Fix:** add a copy-paste `ssh_command` (+ scp form) and surface it prominently.

## 🟡 Minor / unverified
- `instance_details`, `gpu_telemetry`, `get_logs`, `run_remote` weren't exercised before the drop. **Confirm `run_remote` handles long/background builds** (e.g. a 5-min TRT engine build) without blocking/truncating — common GPU-research pattern (they fell back to `nohup` over SSH). **Fix:** add `timeout_seconds` + a background/`nohup` pattern (or a `run_remote_background` + poll).
- **`cost_so_far_usd`** (uptime × dph) in `instance_details` so clients enforce per-task caps without tracking start-time. `start_date` is already in the instance JSON.

## TL;DR
Read + create + wait + budget/safety framing are solid. Must-fix: **connection resilience → client/server-independent auto-teardown**; pair with accurate (storage-inclusive) pricing and a clean SSH-endpoint field.
