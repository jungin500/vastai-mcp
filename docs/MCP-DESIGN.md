# MCP Design — `vastai-mcp` (local GPU-infra management server)

Design for a local MCP server that wraps the `vastai` CLI into safe, agent-friendly tools. This is the **design appendix**; implementation follows. Every tool maps to verified CLI behavior from [`AGENTS.md`](../AGENTS.md).

> Implementation note: build with a Python MCP SDK (e.g. `fastmcp`). Tools shell out to `vastai … --raw` (or call the REST API directly — `vastai --curl` prints the exact request; e.g. `search offers` is `POST /api/v0/bundles/`). Confirm SDK specifics via Context7 at build time.

## Design principles
1. **Read-vs-mutate split.** Read tools are always safe; mutate tools (`create`/`destroy`/`start`/`stop`) pass through a **policy guard**.
2. **The CLI's gaps are the MCP's value.** Two things the CLI lacks and the MCP must add: **(a) budget burn-rate / runway**, **(b) normalized live telemetry** (CPU/RAM/VRAM/top-procs), since `vastai execute` is broken and in-container counters report host totals.
3. **Single source of truth.** All mutations append to `state/ledger.jsonl` and set a label prefix, so concurrent agents never lose track of ownership.
4. **Never leak secrets.** Strip `instance_api_key` from any create response before returning.

## Tool surface

### Read / discovery
| Tool | Params | CLI mapping | Notes |
|---|---|---|---|
| `search_offers` | `query, sort='dph_total', type='on-demand', limit` | `search offers '<q>' -o <sort> --type <type> --limit N --raw` | normalize to `{id,gpu,num_gpus,gpu_ram,dph_total,reliability,geo,direct_port_count,cuda}`; expose the default-filter / `-n` toggle |
| `list_instances` | `status?, with_telemetry=true` | `show instances-v1 --raw` | returns utilization fields inline (no SSH) |
| `get_instance` | `id` | `show instance <id> --raw` | full record incl. connection endpoints |
| `instance_telemetry` | `id, deep=false` | shallow: API fields; **deep**: `ssh … 'nvidia-smi …; top; free; ps'` | normalize CPU/RAM/VRAM/topN; use `cpu_cores_effective`+`gpu_frac` for **quota** (in-container `nproc`/`free` = host totals) |
| `budget_status` | – | `scripts/budget.py` logic | `{credit, burn_rate_usd_per_hr, runway_hours, per_instance[]}` |
| `spend_history` | `start, end` | `show invoices-v1 --charges --raw -s <start> -e <end>` | `--charges` mandatory; default window 7d |
| `get_logs` | `id, tail=200, filter?` | `logs <id> --tail N --filter P` | running instances |

### Mutate (through policy guard)
| Tool | Params | CLI mapping | Guard |
|---|---|---|---|
| `create_instance` | `offer_id, image (allowlist), disk=10, ssh=true, direct=true, label, env?, onstart_cmd?, bid_price?, max_lifetime_minutes?` | `create instance <id> --image … --disk N --ssh --direct --cancel-unavail --label <prefix>-<label> --raw` | enforce label prefix; **image must be on `ALLOWED_IMAGES`** (in code, JungIn edits; v1.9); **always `--cancel-unavail`**; **reject if** `running_count >= max_concurrent` **or** projected `burn × min_runway_h > credit` (no bypass); ledger `create`; strip `instance_api_key` |
| `destroy_instance` | `id` | `destroy instance <id> -y` | label-prefix check only (NOT a ledger lookup); **no override** (v1.9, LNTQ-00021): unmanaged → refused, "destroy it on the Vast.ai website"; `destroyed: true` only after a re-list shows the id gone (v1.9.1); ledger `destroy` on a confirmed destroy, else `destroy_failed` with the reason |
| `run_remote` | `id, command` | **`ssh …` (NOT `vastai execute`)** | execute is broken in 1.0.13; **label-prefix only** (v1.9, LNTQ-00019), no override |
| `gpu_telemetry` | `id` | `ssh … nvidia-smi` | runs a command on the instance, so the same label-prefix rule as `run_remote` (v1.9) |

**Planned (not yet implemented):**
| Tool | Notes |
|---|---|
| `destroy_all_labeled` | bulk teardown / deadman — planned |
| `stop_instance` / `start_instance` | `stop|start instance <id>`; note: stop → `exited` — planned |
| `copy_files` | `scp -P <direct_port> …`; `vastai copy` local↔instance fails (`Unknown module`) — planned |

## Policy guard (config)
```
max_concurrent_instances   # per consumer (v1.11): counts only its own mcp-<consumer>- instances (no override; JungIn edits the limits file)
account_max_instances      # v1.11.1: whole account, any label, = number of consumers (3); constant in code
max_burn_usd_per_hr        # refuse create that pushes total burn above this (no override)
min_runway_hours           # refuse create if credit / (all active instances' $/h + new offer's $/h) < this (no override)
label_prefix               # "mcp-<consumer>-" (v1.11; consumer from VASTAI_MCP_CONSUMER = master|limenet|hearth); base "mcp-" fixed in server.py
deadman_ttl_minutes        # optional self-stop timer per instance; it does NOT stop the container (Docker test 2026-11-05), destroy by hand
require_credit_only        # (planned) refuse to run against a card-billable account
```
On every `create`, recompute `budget_status` first and **fail closed** if a limit is exceeded. A failed API check (instances list, balance) also refuses. There is no override path; every refusal says: limits are set by JungIn in `state/mcp-config.json`; ask the lead.

## Override model (v1.8: spend-guard overrides removed)

Spend guards are **hard** (JungIn, LNTQ-00017, 2026-11-04). `create_instance` has no `force`; the `set_limits` tool is gone; `max_lifetime_minutes` outside 1..cap is refused. Only JungIn edits the limits file.
- `create_instance` takes no price argument: the price comes from the API (search cache or id lookup); if it cannot be determined the create is refused.
- v1.9.1 (review round 1, 2026-11-05): `get_logs` gets the same label gate as `run_remote` (logs can hold secrets). `LABEL_PREFIX` is fixed to `mcp-` in code (no env override); the label is the whole identity, so an instance named `mcp-…` by hand on the website counts as tool-rented. `ALLOWED_IMAGES` is only `vastai/base-image:@vastai-automatic-tag` (pytorch dropped: no recorded run). A `show instance` result that is not a dict refuses cleanly.
- v1.9 (JungIn LNTQ-00019..21, 2026-11-05): `destroy_instance` has no `force`; `run_remote` and `gpu_telemetry` refuse any instance whose label lacks the prefix; `create_instance` refuses any image not on `ALLOWED_IMAGES` (a tuple in `server.py`, edited by JungIn; an env `VASTAI_MCP_IMAGE` must also be on it). An empty prefix manages nothing (fail closed). `instance_details`, `creation_status` and `wait_for_running` only read the Vast.ai API and run nothing on the instance, so they keep working for any instance id (`get_logs` was in this list until v1.9.1).

When a guard fires, the error message says: limits are set by JungIn in `state/mcp-config.json`; ask the lead.

## Auth model
Mint a **least-privilege API key** for the server `[D]`:
`create api-key --permissions '{"api": {"instance_read": true, "instance_write": true, "user_read": true}}'`
— enough for the full lifecycle + budget reads, without billing mutations or team access. Keep the key out of tool outputs.

## Known CLI behaviors the server must encode (from the experiment)
- `execute` → unusable; route remote commands to SSH.
- `copy` local↔instance → broken; route to `scp`.
- `show instances` deprecated → `show instances-v1`.
- `metrics gpu` / `show machines` → 401 for renter keys → derive market stats by aggregating `search offers`.
- live CPU/RAM from inside the container = **host totals**, not quota.
- `stop` → `exited` (not `stopped`); `exited` during provisioning is terminal-bad — disambiguate by tracking intent in the ledger.

## Phasing
- **v1 (renter core):** `search_offers`, `list_instances`, `instance_telemetry`, `budget_status`, `create_instance`, `destroy_instance`, `run_remote`, `copy_files`, `get_logs`. Covers the user's four requirements end-to-end.
- **v2:** volumes/templates, `spend_history` analytics, deadman/TTL automation, multi-account.
- **v3:** serverless endpoints/workergroups (only if workloads need autoscaled inference).

## Operational safety & recovery (v1.1)

### 1. Disconnect recovery

A real field incident (see [`docs/FIELD-REPORT-2026-06-13.md`](FIELD-REPORT-2026-06-13.md)) hit a mid-session MCP disconnect while a paid instance was live. When the MCP connection dropped, the `mcp__vastai__*` tools became unavailable to the client. Recovery procedure:

```bash
vastai show instances --raw        # locate the running instance id
vastai destroy instance <id> -y    # tear it down without the MCP layer
```

The MCP server is **stateless** and reconnects cleanly on restart. Client auto-reconnect (e.g. reconnecting a dropped stdio transport) is a Claude Code concern, not the server's responsibility.

**Key principle:** a server-side watchdog is NOT a sufficient safety mechanism — it dies with the server. The teardown safety must be independent of both the client and the server.

### 2. Self-stop timer (NOT a money safety: measured ineffective)

`create_instance` now accepts a `max_lifetime_minutes` parameter (default `180`; configurable via env `VASTAI_MCP_MAX_LIFETIME_MIN`; accepted range `1..max_lifetime_min` from the limits file; `0`, negative or above the cap is refused, so it cannot be disabled; a limits-file/env value below 1 falls back to 180). It bakes a **detached timer** into the instance's `onstart` script that runs `kill -9 1` after the TTL.

> **Measured ineffective:** a timer is set, but a Docker test on 2026-11-05 showed it does not stop the container; destroy by hand. Inside a PID namespace PID 1 ignores a SIGKILL sent from inside the container (`kill` returns 0, nothing happens); only an outside kill (host or Vast API) stops it. Evidence: Agentic-Engineering `openspec/changes/open-items-gpu-window/evidence/stop-timer-docker-test.md` (ubuntu:24.04, three PID 1 shapes; a real Vast container is not tested). There is therefore no teardown safety independent of client and server today. The timer stays until JungIn decides (LNTQ-00016).

### 3. Storage-accurate pricing

`search_offers` now takes a `disk_gb` parameter (default `10`) and prices storage via the CLI `--storage` flag. Each offer in the response includes:

| Field | Meaning |
|---|---|
| `price_per_hour` | Total hourly cost (GPU + storage) |
| `gpu_per_hour` | GPU-only component |
| `storage_per_hour` | Storage component for the requested `disk_gb` |
| `priced_for_disk_gb` | The `disk_gb` value used in the calculation |
| `inet_down` / `inet_up` | Download / upload speed in Mbit/s, as measured by Vast (v1.13) |
| `inet_down_cost` / `inet_up_cost` | Bandwidth price in $/GB (says nothing about speed) |

`min_inet_down` (v1.13; Mbit/s, a number 0..100000, None = no filter) adds `inet_down>=N` to the CLI query; the value is sent as a plain decimal (v1.13.1).

**Create outcome (v1.13.1).** A failed create is re-listed 4 times, 4 s apart, under the create lock. `refused_by_vast: true` (`outcome_certain: false`) only for a final 400/403/404/410/422 with four successful empty re-lists; everything else is "create outcome unknown". The vastai CLI retries the create PUT on 429/5xx/timeouts, so an empty re-list is never proof that nothing was rented: every hint says to call `list_instances` before any retry. The whole call is budgeted at 55 s; the create is not attempted with less than 38 s left.

`create_instance` computes the price for the **actual** `disk_gb` requested as `gpu_per_hour + storage_cost × disk_gb / 730`. Both the policy guard and the returned `price_per_hour`/`storage_per_hour` reflect real billing, not the CLI default.

This fixes the field-report pricing delta: `$0.1547` quoted at the CLI default 5 GiB vs `$0.1644` actually billed at 40 GiB.

### 4. Creation visibility (v1.3)

Watching a `create_instance` call complete requires a dedicated polling tool — `get_logs` returns a CLI traceback before the instance is running, and `cur_state` in the API record only ever reflects the *intended* state (`running`), not the live provisioning progress.

**`creation_status(instance_id)`** is the right tool to poll during a create. It returns:

| Field | Meaning |
|---|---|
| `actual_status` | Raw API value: `null` → `loading` → `running` |
| `phase` | Human label: `scheduling` / `pulling image & building` / `running` |
| `progress` | Live `status_msg` — docker layer lines, buildkit steps, "success, running \<image\>/ssh" |
| `intended_status` | Always `running` for a freshly created instance (not useful for progress) |
| `elapsed_seconds` | Seconds since the MCP create call |
| `ready` | `true` once `actual_status == "running"` |

**`wait_for_running`** uses `creation_status` internally and now times out after **600 s** (was 240 s). Its return value includes `last_progress`. On timeout it distinguishes two failure modes:
- *"still provisioning (last: …)"* — the instance is in `loading` but took too long; may still come up.
- *"never started loading → host wedged, destroy & retry"* — `actual_status` never left `null`/`scheduling`; the host is stuck and billing is live; destroy immediately and retry on a different offer.

**`get_logs` pre-running behavior** — before `actual_status` reaches `running`, `get_logs` now returns a `note` field ("logs not available yet … use `creation_status()`") instead of a raw Python traceback from the CLI.

### 5. Still queued (planned, not yet implemented)

Future work — not present in v1.2:

- **`ssh_command` in `instance_details`** — a ready-to-paste SSH command string so the user never has to reconstruct port/key args manually.
- **`run_remote` long/background builds** — a `timeout_seconds` param plus a `nohup`-based pattern for fire-and-forget commands that outlive the MCP call.
- **`cost_so_far_usd` in `instance_details`** — real-time cost accrued: `uptime_hours × dph_total`, surfaced alongside instance metadata.
