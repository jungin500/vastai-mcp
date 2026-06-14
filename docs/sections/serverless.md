# Vast.ai Serverless — Command Reference

## Architecture Overview

Vast.ai serverless is a three-layer system that turns raw GPU marketplace offers into autoscaling HTTP endpoints [from-docs]:

```
Endpoint (routing + autoscale policy)
  └── WorkerGroup (hardware config + Docker image)
        └── Workers (individual running instances)
              └── Deployment / Deployment Version (app lifecycle tracking)
```

### Layer 1 — Endpoint

An **endpoint** is the top-level policy object. It owns a stable public URL and controls the overall autoscaling budget shared across all workergroups attached to it.

Key parameters [from-help]:
- `endpoint_name` — human name; also used to bind multiple workergroups to the same endpoint
- `target_util` — target capacity utilization (fraction ≤ 1.0, default 0.9)
- `cold_mult` — ratio of cold/stopped standby capacity to hot capacity (default 2.5)
- `cold_workers` — minimum workers to keep cold even at zero load (default 5)
- `max_workers` — hard cap on total workers across all attached workergroups (default 20)
- `min_load` / `min_cold_load` — floor throughput in perf units/s (tokens/s for LLMs)
- `max_queue_time` — max seconds a request may queue per worker (default 30.0)
- `target_queue_time` — autoscaler target for queue drain time (default 10.0)
- `inactivity_timeout` — seconds without traffic before scaling to zero workers
- `endpoint_state` (update only) — `active`, `suspended`, or `stopped`

### Layer 2 — WorkerGroup

A **workergroup** is an autoscaling pool of identically-configured GPU instances. One or more workergroups attach to a single endpoint. This separation lets you run the same model across different GPU tiers (e.g., RTX 4090 and H100) under one endpoint URL.

Key parameters [from-help]:
- `template_hash` — required; encodes the Docker image and launch configuration. When provided, `search_params` are automatically inferred.
- `search_params` — Vast.ai search filter string (e.g., `"gpu_ram>=23 num_gpus=2 gpu_name=RTX_4090 inet_down>200 direct_port_count>2 disk_space>=64"`)
- `launch_args` — full `create instance` argument string (image, env, onstart, disk, etc.)
- `endpoint_name` / `endpoint_id` — binds this workergroup to an endpoint
- `test_workers` — number of trial workers spun up to measure throughput before full autoscaling starts (default 3)
- `gpu_ram` — GPU RAM hint for scheduling (independent of `search_params`)
- `cold_workers` — minimum cold workers for this specific workergroup

**Important caveats** [from-help]:
- `min_load`, `target_util`, and `cold_mult` at the workergroup level are documented as "not currently used at the workergroup level" — autoscaling policy is controlled at the endpoint level.
- Deleting a workergroup does NOT automatically destroy the underlying instances. Workers must be destroyed separately.

### Layer 3 — Workers

Workers are the actual running GPU instances managed by the autoscaler. They are not directly created via `create instance`; the autoscaler launches and destroys them as load changes.

- `update workers <wg_id>` — triggers a rolling update cycle across all workers in the workergroup (replaces instances one at a time to maintain capacity). Can be cancelled with `--cancel`.

### Deployments and Deployment Versions

**Deployments** are a higher-level tracking concept that wraps one or more workergroup configurations with versioning [from-help]. Each deployment can have multiple **versions** (analogous to image tags or release tags), allowing rollback and blue/green-style updates.

- `show deployments` supports `-q` (quiet, IDs only)
- `show deployment <id>` — includes endpoint state and worker count
- `show deployment-versions <id>` — version history for a deployment
- `delete deployment` — accepts either numeric ID, or `--name` + optional `--tag` for name-based deletion

The relationship between deployments and workergroups/endpoints is [unverified] — the CLI help does not make the exact binding explicit.

---

## Command Reference

### Read-Only Commands

#### `show endpoints`

```bash
vastai show endpoints [--raw]
```

Lists all endpoint groups. No filter options. [verified-empirical: returns `[]` when no endpoints exist]

#### `show workergroups`

```bash
vastai show workergroups [--raw]
```

Lists all workergroups. No filter options. [verified-empirical: returns `[]` when no workergroups exist]

#### `show deployments`

```bash
vastai show deployments [--raw] [-q]
```

Lists all deployments. `-q` outputs numeric IDs only. [verified-empirical: returns `[]` when no deployments exist]

#### `show deployment <id>`

```bash
vastai show deployment <id> [--raw] [-q]
```

Detailed info for one deployment including endpoint state and worker count. [from-help]

#### `show deployment-versions <id>`

```bash
vastai show deployment-versions <id> [--raw]
```

Version history for a deployment. [from-help]

#### `get endpt-logs <id>`

```bash
vastai get endpt-logs <id> [--level 0-3] [--tail N] [--raw]
```

Fetch logs for an endpoint group. `--level` controls verbosity (0 = minimal, 3 = most verbose). [from-help]

#### `get endpt-workers <id>`

```bash
vastai get endpt-workers <id> [--raw]
```

Lists all workers (instances) currently attached to an endpoint group. [from-help]

#### `get wrkgrp-logs <id>`

```bash
vastai get wrkgrp-logs <id> [--level 0-3] [--tail N] [--raw]
```

Fetch logs for a workergroup. [from-help]

---

### Mutating Commands (--help only; do not execute)

#### `create endpoint`

```bash
vastai create endpoint \
  --endpoint_name "LLama" \
  --target_util 0.9 \
  --cold_mult 2.0 \
  --cold_workers 5 \
  --max_workers 20 \
  --min_load 0 \
  --max_queue_time 30.0 \
  --target_queue_time 10.0 \
  --inactivity_timeout <seconds>
```

Creates the top-level policy object. All parameters are optional with defaults shown above. [from-help]

#### `update endpoint <id>`

```bash
vastai update endpoint <id> \
  --endpoint_state active|suspended|stopped \
  --min_load <tokens/s> \
  --target_util 0.9 \
  [... same flags as create ...]
```

Updates an existing endpoint. `--endpoint_state` is only available here (not on create). [from-help]

#### `delete endpoint <id>`

```bash
vastai delete endpoint <id>
```

Deletes the endpoint group. [from-help]

#### `create workergroup`

```bash
vastai create workergroup \
  --template_hash <HASH> \
  --endpoint_name "LLama" \
  --test_workers 3 \
  --cold_workers 2 \
  --gpu_ram 24 \
  [--search_params "gpu_ram>=23 num_gpus=2 gpu_name=RTX_4090 inet_down>200 direct_port_count>2 disk_space>=64"] \
  [--launch_args "--image my/image --disk 64 --env '-e KEY=val'"]
```

When `--template_hash` is used, `--search_params` is auto-inferred. `--test_workers` spins up trial instances to measure throughput before enabling autoscaling. [from-help]

#### `update workergroup <id>`

```bash
vastai update workergroup <id> \
  --template_hash <NEW_HASH> \
  --endpoint_id <ep_id> \
  [... same flags as create workergroup ...]
```

Updates hardware config, image, or search parameters. [from-help]

#### `update workers <id>`

```bash
vastai update workers <id>           # start rolling update
vastai update workers <id> --cancel  # cancel in-progress update
```

Rolling replacement of all workers in a workergroup while maintaining capacity. [from-help]

#### `delete workergroup <id>`

```bash
vastai delete workergroup <id>
```

Removes the workergroup metadata. Does NOT destroy the worker instances — those must be cleaned up separately with `vastai destroy instance`. [from-help]

#### `delete deployment`

```bash
vastai delete deployment <id>
vastai delete deployment --name my-deployment
vastai delete deployment --name my-deployment --tag prod
```

Supports deletion by ID or by name+tag. When using `--name` without `--tag`, all tags are deleted. [from-help]

---

## Typical Setup Sequence [from-help, unverified order]

```bash
# 1. Create the endpoint (routing + autoscale policy)
vastai create endpoint --endpoint_name "my-llm" --target_util 0.9 --max_workers 10

# 2. Create a workergroup bound to that endpoint
vastai create workergroup \
  --template_hash abc123 \
  --endpoint_name "my-llm" \
  --test_workers 3

# 3. Monitor
vastai show endpoints --raw
vastai show workergroups --raw
vastai get endpt-workers <endpoint_id>
vastai get endpt-logs <endpoint_id> --level 2
```

---

## Serverless vs Plain Instances

| Use case | Recommendation |
|----------|---------------|
| Bursty / unpredictable inference traffic | Serverless endpoint + workergroup — autoscaler handles cold start and scale-to-zero |
| Batch training job | Plain instance — fixed cost, no cold-start overhead |
| Always-on LLM API with cost control | Serverless with `inactivity_timeout` and `max_workers` cap |
| Experimentation / dev | Plain instance — faster iteration, no workergroup scaffolding |
| Multi-GPU-tier serving (4090 + H100) | Multiple workergroups attached to one endpoint |

[from-help + unverified for nuanced cost claims]

---

## Gotchas

1. **Workergroup-level autoscale params are stubs** [from-help]: `min_load`, `target_util`, and `cold_mult` on `create/update workergroup` are documented as "not currently used at the workergroup level." Set these on the endpoint instead.

2. **`delete workergroup` leaves orphan instances** [from-help]: After deleting a workergroup, manually destroy worker instances with `vastai destroy instance <id> -y` or charges accrue.

3. **`test_workers` delay** [from-help]: On workergroup creation, the system spins up `test_workers` (default 3) trial instances to benchmark throughput. Autoscaling does not begin until this benchmarking phase completes.

4. **`endpoint_name` as a shared key** [from-help]: Multiple workergroups bind to the same endpoint via matching `endpoint_name` or `endpoint_id`. Name collisions could inadvertently merge workergroups under one endpoint.

5. **`inactivity_timeout` enables true scale-to-zero** [from-help]: Without this, the autoscaler keeps `cold_workers` warm even at zero load. Setting a timeout allows full scale-to-zero, but cold starts increase latency on the next request.

6. **`get wrkgrp-logs` help text shows wrong example** [from-help / verified-empirical]: The `--help` output for `get wrkgrp-logs` displays `vastai get endpt-logs 382` as its example — a copy-paste error in the CLI source.

7. **`delete deployment --name` without `--tag` deletes all versions** [from-help]: When using name-based deletion without `--tag`, all deployment tags under that name are removed. Use `--tag` to target a specific version.

8. **Current state: no active serverless resources** [verified-empirical]: `show endpoints`, `show workergroups`, and `show deployments` all returned `[]` as of 2026-06-13 for this account.
