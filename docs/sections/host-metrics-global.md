# Host, Metrics & Global Flags Reference

> Generated 2026-06-13 from `vastai` v1.0.13 (authenticated).
> Verification tags: `[verified-empirical]` = actually executed and observed; `[from-help]` = from `--help` output; `[from-docs]` = from https://docs.vast.ai; `[unverified]` = inferred/assumed.

---

## 1. Metrics Commands

These three commands expose **platform-wide GPU market data** — supply, demand, pricing trends, and geographic distribution. They are among the most valuable commands for an agent that needs to price or choose GPUs intelligently.

> **Permission requirement** `[verified-empirical]`: All three commands return HTTP 401 with message `"Your key lacks the machine_read permission group"` on standard renter API keys. A host-tier or admin-tier API key with the `machine_read` permission scope is required.

---

### `vastai metrics gpu`

Get **current snapshot** of GPU metrics across the platform: counts, utilisation, performance, and pricing per GPU model.

```bash
vastai metrics gpu [--verified {true,false,all}] [--datacenter {true,false,all}] [--raw]
```

**Flags** `[from-help]`:

| Flag | Default | Description |
|------|---------|-------------|
| `--verified` | `all` | Filter by whether the host machine is verified by Vast.ai |
| `--datacenter` | `all` | Filter by datacenter vs. residential hosting type |
| `--raw` | off | Output machine-readable JSON |

**Use cases**: Snapshot pricing, availability counts per GPU model, current utilisation rates.

**Example**:
```bash
vastai metrics gpu --verified true --datacenter true --raw
```

**Raw capture**: `raw-captures/metrics_gpu.json` — 401 error (machine_read required) `[verified-empirical]`

**Docs**: https://docs.vast.ai/api-reference/machines/show-gpu-metrics.md | https://docs.vast.ai/cli/reference/metrics-gpu.md

---

### `vastai metrics gpu-trends`

Get **historical time-series** of GPU supply/demand and pricing. Defaults to RTX 5090, 4090, 3090 for the last 24 hours. Most powerful command for pricing analysis.

```bash
vastai metrics gpu-trends [NAME] [--verified ...] [--datacenter ...] [--start UNIX_TS] [--end UNIX_TS] [--step SECONDS] [--full] [--raw]
```

**Flags** `[from-help]`:

| Flag | Default | Description |
|------|---------|-------------|
| `NAME` (positional) | RTX 5090, 4090, 3090 | GPU name, comma-separated list, or `all`. Underscores accepted for spaces. |
| `--verified` | `all` | Filter by verification status |
| `--datacenter` | `all` | Filter by datacenter hosting type |
| `--start` | 24h ago | Start unix timestamp |
| `--end` | now | End unix timestamp |
| `--step` | auto | Seconds between data points (min 60s; server may raise it to cap total points) |
| `--full` | off | Show all data points instead of sampling ~20 |
| `--raw` | off | Output machine-readable JSON |

**Key gotcha** `[from-help]`: The server raises the `--step` value automatically if needed to cap the number of returned data points — do not assume the step you pass is honoured exactly.

**Examples**:
```bash
vastai metrics gpu-trends "RTX 4090" --raw
vastai metrics gpu-trends "RTX 4090,H100_SXM" --start 1773298800 --end 1773817200 --step 3600 --raw
vastai metrics gpu-trends all --verified true --datacenter true --raw
```

**Raw capture**: `raw-captures/metrics_gpu_trends.json` — 401 error (machine_read required) `[verified-empirical]`

**Docs**: https://docs.vast.ai/api-reference/machines/show-gpu-trends.md | https://docs.vast.ai/cli/reference/metrics-gpu-trends.md

---

### `vastai metrics gpu-locations`

Get **geographic distribution** of GPUs on the platform. Useful for latency-aware instance selection and understanding supply concentration by region.

```bash
vastai metrics gpu-locations [--gpu GPU] [--verified ...] [--datacenter ...] [--rented ...] [--raw]
```

**Flags** `[from-help]`:

| Flag | Default | Description |
|------|---------|-------------|
| `--gpu` | all | Comma-separated GPU name filter (underscores accepted) |
| `--verified` | `all` | Filter by verification status |
| `--datacenter` | `all` | Filter by datacenter hosting type |
| `--rented` | `all` | Filter by whether GPU is currently rented |
| `--raw` | off | Output machine-readable JSON |

**Important gotcha** `[from-help]`: Filtering is applied **client-side** — the server returns one shared full dataset and the CLI narrows rows locally. This means every call fetches the full dataset regardless of filters.

**Examples**:
```bash
vastai metrics gpu-locations --gpu "RTX 4090,H100_SXM" --rented false --raw
vastai metrics gpu-locations --verified true --datacenter true --raw
```

**Raw capture**: `raw-captures/metrics_gpu_locations.json` — 401 error (machine_read required) `[verified-empirical]`

**Docs**: https://docs.vast.ai/api-reference/machines/show-gpu-locations.md | https://docs.vast.ai/cli/reference/metrics-gpu-locations.md

---

## 2. Host Read-Only Commands (non-host account)

These commands are safe to run on any account but return machine data only when a `machine_read`-scoped API key is used. This account has no hosted machines.

---

### `vastai show machines`

List all machines owned by the account.

```bash
vastai show machines [-q] [--raw]
```

**Flags** `[from-help]`:

| Flag | Description |
|------|-------------|
| `-q, --quiet` | Output numeric IDs only (useful for piping into `list machines`) |
| `--raw` | Machine-readable JSON array of machine objects |

**Expected JSON fields** `[from-docs]` (per machine object):
- `id` — machine ID
- `gpu_name` — GPU model name
- `num_gpus` — total GPU count
- `listed` — whether currently listed on marketplace
- `reliability` — uptime reliability score
- `current_rentals_running` — active rental count
- `hostname` — machine hostname

**Raw capture**: `raw-captures/host_machines.json` — 401 error (machine_read required) `[verified-empirical]`

**Docs**: https://docs.vast.ai/api-reference/machines/show-machines.md | https://docs.vast.ai/host/cli/show-machines.md

---

### `vastai show maints`

List scheduled maintenance windows for specified machines.

```bash
vastai show maints --ids 'machine_id_1[,machine_id_2,...]' [-q] [--raw]
```

**Flags** `[from-help]`:

| Flag | Description |
|------|-------------|
| `-i, --ids IDS` | **Required.** Comma-separated machine IDs |
| `-q, --quiet` | Output only machine IDs that have active maintenance |
| `--raw` | Machine-readable JSON |

**Bug** `[verified-empirical]`: In v1.0.13, calling `show maints` without `--ids` raises `AttributeError: 'NoneType' object has no attribute 'split'` instead of a usage error. Always provide `--ids`.

**Expected JSON fields** `[from-docs]`:
- `machine_id` — machine ID
- `sdate` — scheduled start (unix timestamp)
- `duration` — duration in hours
- `maintenance_category` — one of: `power`, `internet`, `disk`, `gpu`, `software`, `other`

**Raw capture**: `raw-captures/host_maints.json` — CLI bug + machine_read required `[verified-empirical]`

**Docs**: https://docs.vast.ai/host/cli/show-maints.md

---

### `vastai show network-disks`

List network disks attached to the account.

```bash
vastai show network-disks [--raw]
```

No special flags beyond global options. `[from-help]`

**Expected JSON fields** `[from-docs]`:
- `id` — disk ID
- `machine_ids` — machines the disk is attached to
- `mount_point` — filesystem mount path
- `size` — disk size

**Raw capture**: `raw-captures/host_network_disks.json` — 401 error (machine_read required) `[verified-empirical]`

---

## 3. Host Mutation Commands (help only — do NOT execute)

These commands modify machine state, trigger billing, or affect renters. Documented from `--help` only.

> **Safety note**: Never run these on a non-host account or without explicit user intent.

---

### `vastai show machine <id>` `[from-help]`

Show details for a single machine by ID. Read-only but requires machine_read.

```bash
vastai show machine <id> [-q] [--raw]
```

---

### `vastai list machine <id>` / `vastai list machines <ids>` `[from-help]`

List machine(s) on the marketplace (MUTATING). Triggers the same action as pressing "LIST" on https://cloud.vast.ai/host/machines.

Key flags:
- `-g / --price_gpu PRICE` — per-GPU price in $/hr (active instances)
- `-s / --price_disk PRICE` — storage $/GB/month (default $0.10)
- `-u / --price_inetu` / `-d / --price_inetd` — bandwidth pricing
- `-b / --price_min_bid` — minimum bid floor (spot instances)
- `-r / --discount_rate` — max prepay discount fraction (default 0.4)
- `-m / --min_chunk` — minimum GPU chunk (default 1)
- `-e / --end_date` — listing expiry (unix timestamp or MM/DD/YYYY)
- `-l / --duration` — rolling duration (e.g. `30 days`; mutually exclusive with `--end_date`)
- `-v / --vol_size` / `-z / --vol_price` — volume contract offer

**Pricing-increase challenge** `[from-help]`: Raising `--price_gpu` above the current contract price sends clients an email; they must run `vastai accept price-increase <id>` to opt in. Until they accept, auto-extend stops at the old price.

---

### `vastai unlist machine <id>` `[from-help]`

Remove a machine from the marketplace. Existing contracts are unaffected.

---

### `vastai delete machine <id>` `[from-help]`

Permanently delete a machine registration.

---

### `vastai cleanup machine <id>` `[from-help]`

Delete all **expired** storage instances for the machine. Expired instances still accrue storage fees but cannot start; cleanup removes them. Use when low on disk or during maintenance.

---

### `vastai defrag machines <ids>` `[from-help]`

(CLI command is `defragment`, shown as `defrag` in docs.) Rearranges GPU assignments across the named machines to maximise multi-GPU offer availability.

---

### `vastai set min-bid <id> --price PRICE` `[from-help]`

Set the minimum bid floor for spot (interruptible) rentals on a machine. Price in $/GPU/hr.

---

### `vastai set defjob <id>` `[from-help]`

Configure a default background job to fill idle GPUs when no renter is present. Equivalent to creating a job at https://cloud.vast.ai/host/create.

Flags: `--price_gpu`, `--price_inetu`, `--price_inetd`, `--image`, `--args`.

---

### `vastai remove defjob <id>` `[from-help]`

Remove the default job from a machine.

---

### `vastai schedule maint <id>` `[from-help]`

Schedule a maintenance window. Notifies active renters to save their work.

```bash
vastai schedule maint 8207 --sdate 1677562671 --duration 0.5 --maintenance_category "power"
```

Categories: `power`, `internet`, `disk`, `gpu`, `software`, `other`.

---

### `vastai cancel maint <id>` `[from-help]`

Cancel all scheduled maintenance windows for a machine.

---

### `vastai add network-disk <machines> <mount_path>` `[from-help]`

Add a network disk to a physical cluster (same LAN). On first call, only machines + mount_path needed. On subsequent calls, pass `-d <disk_id>`.

---

### `vastai self-test machine <machine_id>` `[from-help]`

Run hardware self-tests before listing. Flags: `--debugging`, `--ignore-requirements`. Recommended before listing a machine.

---

### `vastai reports <id>` `[from-help]`

Retrieve performance/reliability reports for a machine by ID.

---

## Appendix A — Global Flags

Every `vastai` command accepts these flags. `[from-help]`

| Flag | Description |
|------|-------------|
| `--raw` | Output machine-readable JSON. **Always use this in agents/scripts.** |
| `--full` | Print full results without paging (bypasses `less`). Useful for piping. |
| `--explain` | Print the underlying REST API call (URL, method, headers, body) before executing. See below. |
| `--curl` | Print the equivalent `curl` command instead of (or before) executing. See below. |
| `--no-color` | Disable ANSI colour codes in output. |
| `--retry RETRY` | Number of retries on transient API failures. |
| `--url URL` | Override the server REST API base URL (default: `https://console.vast.ai/api/v0`). |
| `--api-key API_KEY` | Override the stored API key for this call only. Stored key location: `~/.config/vastai/vast_api_key`. |
| `--version` | Print CLI version and exit. |

### `--explain` — REST API introspection `[verified-empirical]`

Running `vastai search offers 'num_gpus=1' --explain` reveals:

```
request json:
{'verified': {'eq': True}, 'external': {'eq': False}, 'rentable': {'eq': True},
 'num_gpus': {'eq': '1'}, 'order': [['score', 'desc']], 'type': 'on-demand',
 'allocated_storage': 5.0}

Prepared Request:
POST https://console.vast.ai/api/v0/bundles/?api_key=<KEY>
Headers: {"Authorization": "Bearer <KEY>"}
Body: { "verified": {"eq": true}, "external": {"eq": false}, ... }
```

Key findings `[verified-empirical]`:
- **Search offers** hits `POST /api/v0/bundles/` with a structured JSON query body.
- Default filters applied automatically: `verified=true`, `external=false`, `rentable=true`, `type=on-demand`, `allocated_storage=5.0`.
- Sorting defaults to `[["score", "desc"]]`.
- The filter DSL uses operator objects: `{"eq": value}`, `{"gte": value}`, etc.
- API key passed both as query param (`?api_key=...`) and as `Authorization: Bearer` header.

### `--curl` — Equivalent curl command `[verified-empirical]`

Running `vastai search offers 'num_gpus=1' --curl` outputs:

```bash
curl \
   -d '{"verified": {"eq": true}, "external": {"eq": false}, "rentable": {"eq": true}, \
       "num_gpus": {"eq": "1"}, "order": [["score", "desc"]], "type": "on-demand", \
       "allocated_storage": 5.0}' \
   'https://console.vast.ai/api/v0/bundles/?api_key=<KEY>'
```

This is a `POST` with JSON body (no explicit `-X POST` flag, but `-d` implies it). The MCP server can reproduce any CLI call as a direct REST call using this pattern.

### REST API base URL

All endpoints are under `https://console.vast.ai/api/v0/`. Known endpoints:

| Endpoint | Method | CLI equivalent |
|----------|--------|---------------|
| `/bundles/` | POST | `search offers` |
| `/instances/` | GET/POST | `show instances` / `create instance` |
| `/asks/` | GET | offers data (legacy) |

Full OpenAPI spec: https://docs.vast.ai/api-reference/openapi.yaml

### Concrete read-only examples

```bash
# Show the REST call for any command without executing it:
vastai show instances --explain
vastai show user --curl

# Use a different API key for one call:
vastai show user --api-key <OTHER_KEY>

# Pipe full JSON output without paging:
vastai search offers 'gpu_name=RTX_4090' --raw --full | jq '.offers[].dph_total'

# Override server (e.g., staging):
vastai show user --url https://staging.vast.ai/api/v0
```

---

## Appendix B — Official Documentation Map

Source: `GET https://docs.vast.ai/llms.txt` `[verified-empirical]`

The Vast.ai documentation comprises 450+ resources. Structured map:

### Top-Level Sections

| Section | URL pattern | Contents |
|---------|-------------|----------|
| API Reference | `https://docs.vast.ai/api-reference/` | REST API operations (~80 endpoints), OpenAPI YAML specs |
| CLI Reference | `https://docs.vast.ai/cli/reference/` | 100+ CLI command pages |
| SDK Reference | `https://docs.vast.ai/sdk/python/reference/` | 150+ Python SDK methods |
| User Guides | `https://docs.vast.ai/guides/` | Concepts, instances, pricing, serverless, teams, templates |
| Host Docs | `https://docs.vast.ai/host/` | Host CLI, earnings, verification, market metrics, SDK |
| Examples | `https://docs.vast.ai/examples/` | AI agents, ML frameworks, LLM serving, video gen, etc. |
| Misc Topics | `https://docs.vast.ai/*.md` | CUDA, PyTorch, Ollama, vLLM, RTX 5 series, etc. |

### Key URLs

#### Getting Started
- Quickstart guide: https://docs.vast.ai/guides/get-started/quickstart.md
- Concepts: https://docs.vast.ai/guides/concepts.md
- API introduction: https://docs.vast.ai/api-reference/introduction.md
- CLI hello world: https://docs.vast.ai/cli/hello-world.md

#### Authentication & Permissions
- API auth: https://docs.vast.ai/api-reference/authentication.md
- CLI auth: https://docs.vast.ai/cli/authentication.md
- Permissions: https://docs.vast.ai/api-reference/permissions.md | https://docs.vast.ai/cli/permissions.md
- Rate limits & errors: https://docs.vast.ai/api-reference/rate-limits-and-errors.md

#### Instance Management (renter)
- Create instance (API): https://docs.vast.ai/api-reference/creating-instances-with-api.md
- Create instance (CLI): https://docs.vast.ai/cli/reference/create-instance.md
- Show instances: https://docs.vast.ai/cli/reference/show-instances.md | show-instances-v1.md
- Search offers: https://docs.vast.ai/api-reference/search/search-offers.md

#### Host / Machine Management
- Host overview: https://docs.vast.ai/host/hosting-overview.md
- Market metrics guide: https://docs.vast.ai/host/market-metrics.md
- Optimization guide: https://docs.vast.ai/host/optimization-guide.md
- Verification stages: https://docs.vast.ai/host/verification-stages.md
- Self-test guide: https://docs.vast.ai/host/how-to-self-test.md
- Earnings/payments: https://docs.vast.ai/host/earning.md | payment.md
- Host CLI reference: https://docs.vast.ai/host/cli/ (cancel-maint, cleanup-machine, defrag-machines, etc.)
- metrics gpu (API): https://docs.vast.ai/api-reference/machines/show-gpu-metrics.md
- metrics gpu-trends (API): https://docs.vast.ai/api-reference/machines/show-gpu-trends.md
- metrics gpu-locations (API): https://docs.vast.ai/api-reference/machines/show-gpu-locations.md

#### Serverless
- Overview: https://docs.vast.ai/guides/serverless/overview.md
- Quickstart: https://docs.vast.ai/guides/serverless/quickstart.md
- Architecture: https://docs.vast.ai/guides/serverless/architecture.md
- vLLM deployment: https://docs.vast.ai/guides/serverless/vllm.md

#### Billing
- Billing guide: https://docs.vast.ai/guides/reference/billing.md
- show invoices-v1 (CLI): https://docs.vast.ai/cli/reference/show-invoices-v1.md
- Pricing guide: https://docs.vast.ai/guides/pricing.md

#### Full OpenAPI Specification
- Master YAML: https://docs.vast.ai/api-reference/openapi.yaml
- Per-endpoint YAMLs: https://docs.vast.ai/api-reference/openapi/yaml/<command>.yaml

#### Notable Guides
- MCP integration example: https://docs.vast.ai/examples/mcp/dr-tulu.md
- RunPod migration: https://docs.vast.ai/examples/migrations/runpod-to-vast.md
- vLLM serving: https://docs.vast.ai/vllm-llm-inference-and-serving.md
- RTX 5 series: https://docs.vast.ai/rtx-5-series.md
