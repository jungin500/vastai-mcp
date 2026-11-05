# vastai-mcp

**Vast.ai MCP for an agent's easy box operation, using the `vastai` CLI.**

A local [MCP](https://modelcontextprotocol.io) server that lets an agent (Claude Code, etc.) search, rent, monitor, and tear down [Vast.ai](https://vast.ai) GPU instances safely — with budget guards, reliable SSH, and live telemetry.

## Tools

| Tool | Purpose |
|---|---|
| `search_offers` | find GPU offers (storage-accurate pricing) |
| `budget_status` | credit · burn-rate · runway |
| `create_instance` | rent (guarded: spend caps; only `ALLOWED_IMAGES`; self-stop timer measured ineffective, destroy by hand) |
| `wait_for_running` · `creation_status` | watch provisioning (live `status_msg`) |
| `list_instances` · `instance_details` | status + telemetry |
| `gpu_telemetry` · `run_remote` | live GPU stats · run a command over SSH (`mcp-` instances only) |
| `get_logs` · `destroy_instance` | container logs · tear down, confirmed by a re-list (`mcp-` instances only) |
| `get_limits` | view the guard caps (read-only) |

Spend guards are **hard**: no override exists (no `force` on `create_instance`, no zero lifetime, no `set_limits`). Every refusal says: limits are set by JungIn in `state/mcp-config.json`; ask the lead.

**Tool-rented instances only (v1.9, JungIn LNTQ-00019..21; `get_logs` since v1.9.1):** `run_remote`, `gpu_telemetry`, `get_logs` and `destroy_instance` act only on instances whose label starts with the tool's prefix `mcp-`; any other instance is refused. The prefix is fixed in code (no env override). The label is the whole identity: an instance you name `mcp-…` by hand on the Vast.ai website counts as tool-rented. `destroy_instance` has no `force` parameter: an unmanaged instance is refused with "destroy it on the Vast.ai website". `create_instance` launches only images on the allowed-image list in `mcp-server/server.py` (`ALLOWED_IMAGES`: only `vastai/base-image:@vastai-automatic-tag`, the default; known bash-capable images only); JungIn edits that list in code. `destroy_instance` reports `destroyed: true` only after a re-list shows the instance gone.

> **After updating, reconnect the MCP server** (`/mcp` → reconnect `vastai`, or restart the client): a running server keeps the old code, including `destroy_instance(force=True)`, until it is restarted.

## Setup

Needs the [`vastai` CLI](https://pypi.org/project/vastai/) authenticated (`vastai set api-key <KEY>`), an SSH key registered, and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone git@github.com:jungin500/vastai-mcp.git
claude mcp add vastai -s user \
  -e VASTAI_MCP_MAX_DPH=0.30 -e VASTAI_MCP_MAX_CONCURRENT=1 \
  -- uv run --project /ABS/PATH/vastai-mcp/mcp-server \
       python /ABS/PATH/vastai-mcp/mcp-server/server.py
```

Tools then appear as `mcp__vastai__*`. Start with `budget_status` / `search_offers`.

**Config** (env vars, or the limits file JungIn edits by hand, re-read on every call): `VASTAI_MCP_MAX_CONCURRENT`, `MAX_DPH`, `MIN_RUNWAY_HOURS`, `MAX_LIFETIME_MIN`, `SSH_KEY`. (`LABEL_PREFIX` is fixed to `mcp-` in code since v1.9.1.)

## Mac-side watchdog (v1.10, JungIn LNTQ-00016 round 2)

The in-container self-stop timer does not stop the container (Docker test 2026-11-05). The money backstop is a destroy-only job on the Mac: `mcp-server/watchdog.py`, run by launchd every 10 minutes. It lists instances through the server's own code and calls `destroy_instance` on every `mcp-` instance older than its lifetime; it never touches any other instance and never creates one.

- Lifetime: the ledger `create` line's `max_lifetime_minutes` for that id, else the config `max_lifetime_min` (built-in 180 if the config is invalid).
- Age: the API `start_date`, else the ledger `create` ts; with neither, the instance is kept (never guessed).
- Writes `watchdog_destroy` / `watchdog_failed` ledger lines and one line per run to `state/watchdog.log`. A lock (`state/.watchdog.lock`) refuses overlapping runs. Exit 0 normally, 2 on API failure; it never raises.
- `mcp-server/.venv/bin/python -B mcp-server/watchdog.py --dry-run` prints what it would destroy.
- Install: `scripts/install-watchdog.sh` (idempotent; `--uninstall` removes it). Template: `scripts/launchd/dev.dailylime.vastai-watchdog.plist`.

## Docs

- [`AGENTS.md`](AGENTS.md) — agent how-to for the underlying `vastai` CLI (verified gotchas)
- [`docs/MCP-DESIGN.md`](docs/MCP-DESIGN.md) — tool surface & safety model
- [`CHANGELOG.md`](CHANGELOG.md)

> ⚠️ **Spends real money.** Guards cap price/concurrency/runway. The self-stop timer is NOT a safety: a timer is set, but a Docker test on 2026-11-05 showed it does not stop the container; destroy by hand (`destroy_instance`, then `list_instances` to confirm).
