# vastai-mcp

**Vast.ai MCP for an agent's easy box operation, using the `vastai` CLI.**

A local [MCP](https://modelcontextprotocol.io) server that lets an agent (Claude Code, etc.) search, rent, monitor, and tear down [Vast.ai](https://vast.ai) GPU instances safely — with budget guards, reliable SSH, and live telemetry.

## Tools

| Tool | Purpose |
|---|---|
| `search_offers` | find GPU offers (storage-accurate pricing; `min_inet_down` filter in Mbit/s; returns `inet_down`/`inet_up` and `inet_down_cost`/`inet_up_cost`) |
| `budget_status` | credit · burn-rate · runway |
| `create_instance` | rent (guarded: spend caps; only `ALLOWED_IMAGES`; self-stop timer measured ineffective, destroy by hand) |
| `wait_for_running` · `creation_status` | watch provisioning (live `status_msg`) |
| `list_instances` · `instance_details` | status + telemetry |
| `gpu_telemetry` · `run_remote` | live GPU stats · run a command over SSH (`mcp-` instances only) |
| `get_logs` · `destroy_instance` | container logs · tear down, confirmed by a re-list (`mcp-` instances only) |
| `get_limits` | view the guard caps (read-only) |

Spend guards are **hard**: no override exists (no `force` on `create_instance`, no zero lifetime, no `set_limits`). Every refusal says: limits are set by JungIn in `state/mcp-config.json`; ask the lead.

**One slot per consumer (v1.11, JungIn D4 "We use our own slot. with name it mustbe separated"; AEMQ-00031 "1 slot each, 0.45 $/h"):** each MCP registration sets `VASTAI_MCP_CONSUMER` to exactly `master`, `limenet` or `hearth`; missing or unknown fails closed (every tool that creates or acts on an instance refuses; read-only tools and `get_limits`, which reports the problem, still run). `create_instance` labels `mcp-<consumer>-<label>`, and `max_concurrent` (1) counts only that consumer's own `mcp-<consumer>-` instances. `run_remote`, `gpu_telemetry`, `get_logs` and `destroy_instance` act only on the consumer's own prefix; another consumer's instance is refused naming its owner, and unprefixed instances are refused as before. `list_instances` lists everything with an `owner` per row. The owner match is exact: `^mcp-(master|limenet|hearth)-[A-Za-z0-9._-]+$`, no whitespace; anything else is legacy or foreign, and `create_instance` refuses a label outside `[A-Za-z0-9._-]+`. **Account-wide guards (v1.11.1):** a create is refused when the account already has 3 active instances of any label (unlabelled, website-rented and legacy included; `account_max_instances` in `get_limits`, a constant equal to the number of consumers, not configurable), and the runway is credit / (sum of every active instance's $/h + the new offer's $/h). `instance_details`, `creation_status`, `wait_for_running` and `list_instances` show status for every instance but remove SSH endpoints, public IP, ports and the progress message for any instance that is not this consumer's own (all of them when `VASTAI_MCP_CONSUMER` is unset). **Known limit:** the consumer identity is self-asserted through the env var and the Vast API key is shared, so a lane could claim another lane's slot; the account-wide ceiling and runway bound the damage. A legacy `mcp-<x>` label with no known consumer counts toward no slot and every consumer refuses it; only the watchdog (`watchdog.py`, any `mcp-` label, no consumer needed) still enforces its lifetime. The caps (`max_dph`, `min_runway_hours`, `max_lifetime_min`) stay global. The base prefix `mcp-` is fixed in code (no env override); the label is the whole identity, so an instance named `mcp-hearth-…` by hand on the website counts as Hearth's. `destroy_instance` has no `force` parameter: a refused instance is destroyed on the Vast.ai website. `create_instance` launches only images on the allowed-image list in `mcp-server/server.py` (`ALLOWED_IMAGES`: only `vastai/base-image:@vastai-automatic-tag`, the default; known bash-capable images only); JungIn edits that list in code. `destroy_instance` reports `destroyed: true` only after a re-list shows the instance gone. **v1.14:** an unknown create outcome is `created: null` (`outcome: "unknown"`), never `false`; recent own creates in the local ledger (10 min) that the list does not show yet count toward the slot, ceiling and burn; the cap uses the higher of base+storage and `dph_total`; `get_logs` and `run_remote` output is masked and `run_remote` stdout is capped at 64 KiB; ssh ignores `~/.ssh/config` and never forwards the agent; `budget_status` counts non-running instances (they bill storage).

> **After updating, reconnect the MCP server** (`/mcp` → reconnect `vastai`, or restart the client): a running server keeps the old code, including `destroy_instance(force=True)`, until it is restarted.

## Setup

Needs the [`vastai` CLI](https://pypi.org/project/vastai/) authenticated (`vastai set api-key <KEY>`), an SSH key registered, and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone git@github.com:jungin500/vastai-mcp.git
claude mcp add vastai -s user \
  -e VASTAI_MCP_CONSUMER=<consumer> \
  -e VASTAI_MCP_MAX_DPH=0.30 -e VASTAI_MCP_MAX_CONCURRENT=1 \
  -- uv run --project /ABS/PATH/vastai-mcp/mcp-server \
       python /ABS/PATH/vastai-mcp/mcp-server/server.py
```

Tools then appear as `mcp__vastai__*`. Start with `budget_status` / `search_offers`.

**Config** (env vars, or the limits file JungIn edits by hand, re-read on every call): `VASTAI_MCP_CONSUMER` (required, env only: `master`/`limenet`/`hearth`), `VASTAI_MCP_MAX_CONCURRENT`, `MAX_DPH`, `MIN_RUNWAY_HOURS`, `MAX_LIFETIME_MIN`, `SSH_KEY`. (`LABEL_PREFIX` is fixed to `mcp-` in code since v1.9.1; the per-consumer prefix is `mcp-<consumer>-` since v1.11.)

## Mac-side watchdog (v1.10, JungIn LNTQ-00016 round 2)

The in-container self-stop timer does not stop the container (Docker test 2026-11-05). The money backstop is a destroy-only job on the Mac: `mcp-server/watchdog.py`, run by launchd every 10 minutes. It lists instances through the server's own code and calls `server.watchdog_destroy` on every `mcp-` instance (every consumer and legacy `mcp-<x>`) older than its lifetime; it never touches any other instance and never creates one.

- Lifetime: the ledger `create` line's `max_lifetime_minutes` for that id, else the config `max_lifetime_min` (built-in 180 if the config is invalid).
- Age: the API `start_date` (seconds, ms or ISO 8601; rejected if before 2020-01-01, > 60 s ahead, or > 5 min before the ledger create ts) and the ledger `create` ts; if they disagree by > 10 min the older age wins (a stop/start must not reset the clock). With neither, the first time the watchdog saw the instance (`state/watchdog-seen.json`), plus an alert.
- **Alert file `state/watchdog.alert`**: one JSON line per problem (`ts`, `kind`, `instance_id`): 3+ consecutive failed runs, a failed destroy, an instance with no age, a rejected `start_date`, an age disagreement, an invalid id. **Heartbeat `state/watchdog.heartbeat`**: one JSON object (`ts`, `result`, counts) rewritten every run. The Master's hourly check reads both: an alert line or a heartbeat older than ~30 min means look now.
- Install puts the directory of `vastai` into the job's PATH (launchd's own PATH lacks `~/.local/bin`) and refuses without `vastai`. Installer tests: `scripts/test-install-watchdog.sh`.
- Writes `watchdog_destroy` / `watchdog_failed` ledger lines and one line per run to `state/watchdog.log`. A lock (`state/.watchdog.lock`) refuses overlapping runs. Exit 0 normally, 2 on API failure; it never raises.
- `mcp-server/.venv/bin/python -B mcp-server/watchdog.py --dry-run` prints what it would destroy.
- Installed on JungIn's Mac since v1.10 as launchd job `dev.dailylime.vastai-watchdog`; it is the only path that destroys legacy `mcp-<x>` instances. Install: `scripts/install-watchdog.sh` (idempotent; `--uninstall` removes it). Template: `scripts/launchd/dev.dailylime.vastai-watchdog.plist`.

## Docs

- [`AGENTS.md`](AGENTS.md) — agent how-to for the underlying `vastai` CLI (verified gotchas)
- [`docs/MCP-DESIGN.md`](docs/MCP-DESIGN.md) — tool surface & safety model
- [`CHANGELOG.md`](CHANGELOG.md)

> ⚠️ **Spends real money.** Guards cap price/concurrency/runway. The self-stop timer is NOT a safety: a timer is set, but a Docker test on 2026-11-05 showed it does not stop the container; destroy by hand (`destroy_instance`, then `list_instances` to confirm).
