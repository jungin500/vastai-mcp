# Vast.ai Search Commands Reference

> Verification tags: [verified-empirical] = confirmed by live CLI output; [from-help] = from `--help` text; [from-docs] = from docs/skill; [unverified] = inferred/not directly confirmed.

---

## Overview

The `vastai search` family of commands queries the Vast.ai marketplace. All commands support `--raw` for machine-readable JSON output (always use this in agents).

| Command | Purpose |
|---|---|
| `search offers` | THE main command — find GPU/CPU instance offers |
| `search templates` | Browse saved launch configurations |
| `search benchmarks` | Browse benchmark records (legacy, mostly empty data) |
| `search invoices` | Browse billing/payment history |
| `search volumes` | Find storage-only volume offers (no GPU) |
| `search network-volumes` | Find network volume offers |

---

## `search offers` — Definitive Reference

### Synopsis

```bash
vastai search offers [QUERY] [--type TYPE] [-o ORDER] [--limit N] [--storage GB] [-n] [--raw]
```

[from-help] Default query (applied unless `-n` is used): `external=false rentable=true verified=true`

Default sort: `score-` (descending by overall value score)

### Flags

| Flag | Default | Description |
|---|---|---|
| `-t / --type TYPE` | `on-demand` | Pricing type: `on-demand`, `bid` (interruptible/spot), or `reserved` |
| `-i / --interruptible` | — | Alias for `--type=bid` |
| `-b / --bid` | — | Alias for `--type=bid` |
| `-r / --reserved` | — | Alias for `--type=reserved` |
| `-d / --on-demand` | — | Alias for `--type=on-demand` |
| `-n / --no-default` | — | Disable the default query (`external=false rentable=true verified=true`). Use to find unverified or non-rentable offers, or to search external/consumer machines |
| `--limit LIMIT` | (server default) | Max number of results to return |
| `--storage GB` | `5.0` | Storage amount used in pricing calculations (affects `dph_total`); does not filter by disk size |
| `-o / --order ORDER` | `score-` | Comma-separated sort fields; append `-` for descending. Example: `-o 'num_gpus,total_flops-'` |
| `--raw` | — | Output JSON (always use in agents) |

### Query Syntax [from-help]

```
query = comparison comparison...
comparison = field op value
op = one of: =, !=, >, >=, <, <=, in, notin
value = bool | int | float | string | 'any' | [val0, val1, ...]
bool values: True, False  (capital T/F)
```

**String encoding rules:**
- Replace spaces with underscores for `gpu_name` values: `RTX_4090` not `RTX 4090`
- For `in`/`notin` operators, use bracket lists: `[TW,SE]` or `["RTX 4090", "RTX 3090"]`
- Quoted strings in lists work with spaces; unquoted values use underscores
- `>` and `<` operators must be inside quoted query strings (shell quoting)

**The `'any'` value:** [from-help] Matches any value; useful to override a default that excludes a field.

**Disabling default filters with `-n`:** [from-help] Without `-n`, every search implicitly adds `external=false rentable=true verified=true`. Pass `-n` to remove all three constraints — required when searching unverified machines or checking min_bid on bid offers that may not be currently rentable.

### Full Field Catalog [from-help]

These are all filterable/sortable fields for `search offers`:

#### Compute — GPU

| Field | Type | Description |
|---|---|---|
| `gpu_name` | string | GPU model name. No quotes; spaces → underscores (e.g. `RTX_4090`, `H100_SXM`). Supports `in`/`notin` |
| `num_gpus` | int | Number of GPUs in the offer |
| `gpu_ram` | float | Per-GPU VRAM in GB |
| `gpu_total_ram` | float | Total VRAM across all GPUs in GB |
| `gpu_mem_bw` | float | GPU memory bandwidth in GB/s |
| `gpu_arch` | string | GPU architecture vendor: `nvidia`, `amd` |
| `gpu_frac` | float | Fraction of GPUs in offer vs total on machine (e.g. `0.5` = half the machine) |
| `gpu_display_active` | bool | True if GPU has a display attached (avoid for ML workloads) |
| `gpu_max_power` | float | GPU power limit in watts |
| `gpu_max_temp` | float | GPU temperature limit in Celsius |
| `compute_cap` | int | CUDA compute capability × 100 (e.g. 890 = 8.9 for RTX 4090; 900 = 9.0 for H100) |
| `total_flops` | float | Total TFLOPs from all GPUs combined |
| `bw_nvlink` | float | NVLink bandwidth in GB/s (0 if no NVLink) |

#### Compute — CPU & RAM

| Field | Type | Description |
|---|---|---|
| `cpu_cores` | int | Total virtual CPUs on the host |
| `cpu_cores_effective` | float | Virtual CPUs allocated to this offer (what you actually get) |
| `cpu_ghz` | Float | CPU clock speed in GHz |
| `cpu_ram` | float | System RAM in GB |
| `cpu_arch` | string | CPU architecture: `amd64`, `arm64` |
| `has_avx` | bool | CPU supports AVX instruction set |

#### Storage & Network

| Field | Type | Description |
|---|---|---|
| `disk_space` | float | Available disk storage in GB |
| `disk_bw` | float | Disk read bandwidth in MB/s |
| `inet_up` | float | Internet upload speed in Mb/s |
| `inet_down` | float | Internet download speed in Mb/s |
| `inet_up_cost` | float | Upload bandwidth cost in $/GB |
| `inet_down_cost` | float | Download bandwidth cost in $/GB |
| `direct_port_count` | int | Number of open ports on the host's router (0 = no direct connections) |
| `static_ip` | bool | Whether the host has a stable/static IP address |

#### Pricing

| Field | Type | Description |
|---|---|---|
| `dph` | float | $/hour rental cost (alias; see pricing note below) |
| `dph_total` | float | Total $/hour including storage at `--storage` GiB (use this for price filtering) |
| `min_bid` | float | Current minimum bid in $/hr for interruptible pricing (only meaningful with `--type bid`) |
| `storage_cost` | float | Storage cost in $/GB/month |
| `dlperf_usd` | float | DL-perf score per dollar (higher = better value) |
| `flops_usd` | float | TFLOPs per dollar |

#### Software & Driver

| Field | Type | Description |
|---|---|---|
| `cuda_vers` | float | Machine's max supported CUDA version (derived from driver) |
| `driver_version` | string | NVIDIA/AMD driver version as dotted string (e.g. `"535.86.05"`) — supports `>=` |
| `ubuntu_version` | string | Host OS Ubuntu version (e.g. `"22.04"`) |

#### Host & Reliability

| Field | Type | Description |
|---|---|---|
| `reliability` | float | Machine reliability score 0–1 (uptime/responsiveness history) |
| `duration` | float | Max rental duration in days remaining |
| `geolocation` | string | Two-letter country code or region string. Use `in`/`notin` for multi-country: `geolocation in [TW,SE]` |
| `datacenter` | bool | Show only datacenter-grade offers |
| `external` | bool | Include external (consumer/non-datacenter) offers. Default query sets `external=false` |
| `verified` | bool | Host is verified by Vast.ai. Default query sets `verified=true` |
| `rentable` | bool | Offer is currently available to rent. Default query sets `rentable=true` |
| `vms_enabled` | bool | Machine is a VM instance |
| `pci_gen` | float | PCIe generation (e.g. 4.0, 5.0) |
| `pcie_bw` | float | PCIe bandwidth CPU↔GPU in GB/s |
| `id` | int | Offer/contract unique ID |
| `machine_id` | int | Physical machine ID |

### Sort Fields [from-help + verified-empirical]

Any filterable field can also be used as a sort key with `-o`. The most useful:

| Sort field | Meaning |
|---|---|
| `score` | Vast.ai's overall value composite (default, descending) |
| `dlperf_usd` | DL-perf per dollar — best value for ML |
| `dph_total` | Price ascending (cheapest first); use `dph_total-` for descending |
| `num_gpus` | GPU count |
| `total_flops` | Raw compute |
| `reliability` | Uptime score |
| `gpu_ram` | VRAM per GPU |

Multi-field sort: `-o 'num_gpus-,dph_total'` (most GPUs first, then cheapest)

### Example Queries [from-help + verified-empirical]

```bash
# Cheapest single RTX 4090, verified, with direct ports
vastai search offers 'gpu_name=RTX_4090 num_gpus=1 verified=true direct_port_count>=1 rentable=true' \
  -o 'dph_total' --raw

# Multi-GPU H100 SXM, best value
vastai search offers 'gpu_name=H100_SXM num_gpus>=4' -o 'dlperf_usd-' --raw

# 4-GPU machines in Taiwan or Sweden, high reliability
vastai search offers 'reliability>0.99 num_gpus=4 geolocation in [TW,SE]' --raw

# RTX 3090 or 4090, NOT in China or Vietnam
vastai search offers 'gpu_name in ["RTX 4090","RTX 3090"] geolocation notin [CN,VN]' --raw

# Machines with recent NVIDIA drivers and PCIe connectivity
vastai search offers 'disk_space>146 duration>24 gpu_ram>10 cuda_vers>=12.1 direct_port_count>=2 driver_version>=535.86.05' --raw

# Arm64 CPU architecture
vastai search offers 'cpu_arch=arm64' --raw

# Spot/interruptible pricing — disabling default filter to see all bids
vastai search offers -n 'gpu_name=H100_SXM' --type bid -o 'min_bid-' --raw

# Unverified machines (bypass default verified=true)
vastai search offers -n 'gpu_name=RTX_4090 num_gpus>=4 reliability>0.99' --raw

# All datacenter offers regardless of rentability
vastai search offers -n 'datacenter=True gpu_name=A100_SXM' --raw
```

---

## Pricing Types and Price Fields

### Pricing Modes [from-help + verified-empirical]

| `--type` | Description | Key price field |
|---|---|---|
| `on-demand` (default) | Standard rental; you pay `dph_total` per hour continuously | `dph_total` |
| `bid` (interruptible/spot) | You set a bid; if outbid you're paused (not destroyed); cheaper | `min_bid` |
| `reserved` | Long-term reserved capacity; typically discounted | `dph_total` |

### Price Field Disambiguation [verified-empirical]

The response JSON contains several price-related fields:

| Field | Source | Description |
|---|---|---|
| `dph_base` | response only | GPU-only hourly cost before storage added. This is the "raw" GPU price set by the host |
| `dph_total` | response + filter | Total hourly cost = `dph_base` + storage cost (at `--storage` GiB, default 5 GiB). **Use this for price comparisons and budget filters** |
| `dph_total_adj` | response only | Adjusted total; includes SLA premium and other adjustments |
| `discounted_dph_total` | response only | After any credits/discounts applied (often equals `dph_total` when discount_rate=0) |
| `dph` | filter field | Filter alias for $/hour — maps to on-demand price |
| `min_bid` | response + filter | Minimum bid required to win the slot under `--type bid`. Lower than `dph_base` |
| `storage_total_cost` | response only | Storage-only hourly cost (disk charge portion) |

**Important:** `dph_base` is the pure GPU cost. `dph_total` adds storage. `discounted_dph_total` is after credits. When filtering with `dph_total<=2.0`, you are filtering on the full storage-inclusive price. [verified-empirical]

**Spot pricing gotcha:** [from-docs] `search offers --type bid` shows `min_bid` but `create instance` defaults to **on-demand pricing** unless you explicitly pass `--bid_price`. Failing to pass `--bid_price` after a bid search creates an on-demand instance at `dph_total`, not the cheaper spot price.

**Storage pricing note:** The `--storage GB` flag (default 5 GiB) affects `dph_total` in the search results only — it simulates how much storage you plan to allocate for pricing display purposes. It does not create or filter storage. Use `disk_space>=N` to filter actual available disk.

---

## `search templates`

```bash
vastai search templates [QUERY_TEXT] [--raw]
```

[verified-empirical] Text search across template names. The argument is a keyword string, NOT the filter expression syntax used by `search offers`. Passing quoted text like `"pytorch"` causes a parse error ("Unknown operator"). Use bare words without quotes:

```bash
vastai search templates --raw          # All templates
# NOTE: text-filter argument triggers a CLI parse error; omit to get all results
```

### Template Response Fields [verified-empirical]

| Field | Description |
|---|---|
| `id` | Template numeric ID |
| `hash_id` | Template hash (used in `update template` and `create instance --template_hash`) |
| `name` | Template display name |
| `image` | Docker image (e.g. `pytorch/pytorch`) |
| `tag` | Docker image tag |
| `default_tag` | Tag used when no tag specified |
| `runtype` | `ssh`, `jupyter`, or `jupyter_direc` |
| `env` | Docker options string (env vars, port mappings) |
| `onstart` | Startup script content |
| `min_cuda` | Minimum CUDA version required |
| `extra_filters` | JSON object with additional machine filters applied at launch |
| `count_created` | How many times this template has been used to create instances |
| `recommended_disk_space` | Suggested disk size in GB |
| `use_ssh` | Whether SSH is enabled |
| `use_jupyter_lab` | Whether JupyterLab is used |
| `jup_direct` | Whether Jupyter uses direct connections |
| `private` | Whether template is private to owner |
| `public` | Whether template is publicly browsable |
| `creator_id` | User ID of template creator |

---

## `search benchmarks`

```bash
vastai search benchmarks [--raw]
```

[verified-empirical] Returns historical benchmark records. The live data is largely legacy/empty — all observed records had `value=0.0`, `gpu_name=null`, `num_gpus=null`. Fields: `id`, `machine_id`, `template_hash`, `value`, `last_update`, `contract_id`, `details`, `image`, `launch_args`, `type`. Not useful for offer selection; ignore for practical purposes.

---

## `search invoices`

```bash
vastai search invoices [--raw]
```

[verified-empirical] Returns billing transaction records. Fields:

| Field | Description |
|---|---|
| `id` | Transaction ID |
| `amount_cents` | Amount in cents (negative = payment/charge) |
| `is_credit` | True for credits/payments added to account |
| `service` | Payment processor (`stripe_payments`, etc.) |
| `paid_on` | Unix timestamp of payment |
| `when` | Unix timestamp of event |
| `failed` | Error details if payment failed |
| `refunded` | Refund status |
| `user_id` | User ID |
| `transfer_group` | Payment intent/group ID |
| `extra` | Card details (last4, network) |

Note: `show invoices-v1` is a newer paginated alternative with `--charges`, `--invoices`, `--start-date`, `--end-date`, `--limit`, `--latest-first` flags — prefer it over `search invoices`. [from-docs]

---

## `search volumes`

```bash
vastai search volumes [--raw]
```

[verified-empirical] Returns storage-only machine offers (no GPU, no instance). Use to find a machine to attach as a volume. Fields are a subset of offer fields, notably **missing** `gpu_name`, `num_gpus`, `gpu_ram`, `dlperf`, `dph_total` — these are storage-focused:

Key fields: `id`, `machine_id`, `disk_space`, `disk_bw`, `storage_cost`, `storage_total_cost`, `reliability`, `geolocation`, `inet_up`, `inet_down`, `duration`, `verification`, `cpu_arch`, `gpu_arch`, `driver_version`, `cuda_max_good`, `static_ip`, `vms_enabled`.

To create a volume from a result: `vastai create volume <id> -s <size_gb> -n <name>`

---

## `search network-volumes`

```bash
vastai search network-volumes [--raw]
```

[verified-empirical] Returns network-attached volume offers. Returned empty array (`[]`) in live test — may require specific account configuration or may have no available offers at the time of query.

---

## Template Mutation Commands (help-only, no execution)

### `create template` [from-help]

```bash
vastai create template \
  --name "my-template" \
  --image pytorch/pytorch \
  --image_tag 2.4.0-cuda12.4-cudnn9-runtime \
  --ssh \
  --direct \
  --env '-e TZ=UTC -p 8080:8080' \
  --onstart-cmd 'pip install -r requirements.txt' \
  --disk_space 50 \
  --desc "My training template" \
  --public
```

Notable flags:
- `--login` — Docker auth for private registries (surround with quotes)
- `--search_params` — Embedded offer filter (same syntax as `search offers` query)
- `-n` — Disable default search params on the embedded filter
- `--public` — Make visible to all users
- `--hide-readme` — Hide readme from users

### `update template HASH_ID` [from-help]

Same flags as `create template`. Takes `HASH_ID` (the `hash_id` field from `search templates` output) as positional argument. All fields are optional; only specified fields are updated.

### `delete template` [from-help]

```bash
vastai delete template --template-id <id>
# OR
vastai delete template --hash-id <hash_id>
```

Accepts either the numeric `id` or the `hash_id` string from template records.

---

## Gotchas and Caveats

1. **Default query is invisible but always active** [from-help]: Every `search offers` call implicitly adds `external=false rentable=true verified=true` unless you pass `-n`. This is why searches for unverified or non-rentable machines return 0 results without `-n`.

2. **gpu_name spaces → underscores** [from-help]: `gpu_name=RTX_4090` works; `gpu_name="RTX 4090"` or `gpu_name=RTX 4090` does NOT. For `in` lists you can use quoted strings with spaces: `gpu_name in ["RTX 4090","H100 SXM"]`.

3. **dph vs dph_base vs dph_total** [verified-empirical]: `dph_base` is the GPU-only cost. `dph_total` includes storage (at `--storage` GiB). Filter with `dph_total` for realistic budget comparisons. `dph` is a filter alias.

4. **--storage affects displayed price, not disk filter** [from-help]: `--storage 10` makes `dph_total` reflect 10 GiB of storage cost. Use `disk_space>=N` to filter actual disk availability.

5. **Bid type vs on-demand creation** [from-docs]: `search offers --type bid` shows `min_bid`, but you must also pass `--bid_price <amount>` to `create instance` or it creates an on-demand instance at full `dph_total` price.

6. **`search templates` text argument is broken** [verified-empirical]: Passing a keyword like `"pytorch"` triggers a CLI parse error ("Unrecognized field: pytorch / Unknown operator"). Use `vastai search templates --raw` without the text argument to get all templates, then filter client-side.

7. **`search benchmarks` data is empty** [verified-empirical]: All live records have `value=0.0` and null GPU fields. This endpoint appears legacy and is not useful for machine evaluation.

8. **`search network-volumes` may return empty** [verified-empirical]: Returned `[]` in live testing. May require specific account state or regional availability.

9. **geolocation format varies** [verified-empirical]: The `geolocation` field in response JSON contains region strings like `"Washington, US"` or `"Japan, JP"`, not bare two-letter codes. However, filter queries use ISO two-letter codes: `geolocation=US`, `geolocation in [TW,SE]`. [unverified: whether full state/city strings work as filter values.]

10. **`discounted_dph_total` vs `dph_total`** [verified-empirical]: When `discount_rate=0.0`, these are equal. With account credits, `discounted_dph_total` may be lower. The `search` sub-object in each offer mirrors the pricing breakdown.
