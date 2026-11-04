# vastai-mcp

**Vast.ai MCP for an agent's easy box operation, using the `vastai` CLI.**

A local [MCP](https://modelcontextprotocol.io) server that lets an agent (Claude Code, etc.) search, rent, monitor, and tear down [Vast.ai](https://vast.ai) GPU instances safely — with budget guards, reliable SSH, and live telemetry.

## Tools

| Tool | Purpose |
|---|---|
| `search_offers` | find GPU offers (storage-accurate pricing) |
| `budget_status` | credit · burn-rate · runway |
| `create_instance` | rent (guarded: spend caps + auto-destruct TTL) |
| `wait_for_running` · `creation_status` | watch provisioning (live `status_msg`) |
| `list_instances` · `instance_details` | status + telemetry |
| `gpu_telemetry` · `run_remote` | live GPU stats · run a command over SSH |
| `get_logs` · `destroy_instance` | container logs · tear down (stops billing) |
| `get_limits` | view the guard caps (read-only) |

Spend guards are **hard**: no override exists (no `force` on `create_instance`, no zero lifetime, no `set_limits`). Every refusal says: limits are set by JungIn in `state/mcp-config.json`; ask the lead. `destroy_instance(force=True)` still exists: it destroys an instance without the `mcp-` label (not a spend guard; agent rule: never use it on a rental the tool did not make).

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

**Config** (env vars, or the limits file JungIn edits by hand, re-read on every call): `VASTAI_MCP_MAX_CONCURRENT`, `MAX_DPH`, `MIN_RUNWAY_HOURS`, `MAX_LIFETIME_MIN`, `LABEL_PREFIX`, `SSH_KEY`.

## Docs

- [`AGENTS.md`](AGENTS.md) — agent how-to for the underlying `vastai` CLI (verified gotchas)
- [`docs/MCP-DESIGN.md`](docs/MCP-DESIGN.md) — tool surface & safety model
- [`CHANGELOG.md`](CHANGELOG.md)

> ⚠️ **Spends real money.** Guards cap price/concurrency/runway and instances self-destruct after a TTL — but always confirm teardown when you're done.
