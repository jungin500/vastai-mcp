# Instances

Vast.ai instances are rented GPU containers. This document covers listing, inspecting, creating, and managing instances via the `vastai` CLI.

---

## Instance State Machine

Every instance has an `actual_status` field. Poll this field (via `show instance <id> --raw`) until it reaches `running` or a terminal error state.

| `actual_status` | Meaning | Terminal? | Charges |
|-----------------|---------|-----------|---------|
| `null`          | Provisioning in progress (API has no container status yet) | No | Storage only |
| `created`       | Instance record created; host not yet confirmed | No | Storage only |
| `loading`       | Docker image downloading / container initialising | No | Storage only |
| `running`       | Container active and accepting connections | No | **GPU + Storage** |
| `stopped`       | Container halted; disk preserved | No | Storage only |
| `frozen`        | Container paused in memory | No | **GPU + Storage** |
| `exited`        | Container process exited unexpectedly | **Yes** | Storage only |
| `rebooting`     | Transient; in the middle of a reboot | No | Storage only |
| `unknown`       | No recent heartbeat from host | **Yes** | Storage only |
| `offline`       | Host disconnected from Vast servers | **Yes** | Storage only |

[from-docs, from-help]

**Terminal state warning:** If `actual_status` is `exited`, `unknown`, or `offline` it will never reach `running` on its own. Add a timeout and error branch to any poll loop; otherwise the script loops forever while storage charges accrue. Destroy and retry with a different offer.

### Typical happy-path transitions

```
null / created  →  loading  →  running
running         →  stopped              (after stop instance)
stopped         →  loading  →  running  (after start instance — subject to resource availability)
running         →  rebooting  →  loading  →  running  (after reboot instance)
any             →  (deleted)            (after destroy instance)
```

---

## Charge Model

[from-docs, from-help]

- **Storage charges begin at creation** — from the moment an instance is created (even when `stopped`), the disk reservation costs money.
- **GPU charges begin when `actual_status` == `running`** — GPU charges also apply when `actual_status` == `frozen`.
- **`dph_total`** in the instance JSON is the combined rate (GPU + storage) in USD/hr.
- **`dph_base`** is the GPU-only rate.
- To stop all billing: `destroy instance <id> -y` (irreversible).
- To stop only GPU billing: `stop instance <id>` (disk still charges).

**Interruptible (spot) billing:** When outbid, the instance moves to `stopped` (not destroyed) and storage charges continue. Resume by raising the bid via `change bid`.

**prepay discount** (from help): 0.2 discount for ~1 month prepay, 0.3 for ~3 months.

---

## Read-only Commands

### `show instances-v1` (current, preferred)

[verified-empirical]

**Purpose:** List all your instances with filters, sorting, and pagination.

**Syntax:**
```
vastai show instances-v1 [OPTIONS]
```

**Key flags:**

| Flag | Description |
|------|-------------|
| `-s / --status STATUS [STATUS ...]` | Filter by one or more statuses: `running`, `loading`, `exited`, etc. |
| `--gpu-name GPU [GPU ...]` | Filter by GPU model name (space-separated values, quotes needed for names with spaces) |
| `--label LABEL [LABEL ...]` | Filter by label; pass `''` (empty string) to get unlabeled instances |
| `--verification VERIF [VERIF ...]` | Filter by host verification status |
| `-l / --limit LIMIT` | Max instances per page (1–25, default 25) |
| `-t / --next-token NEXT_TOKEN` | Resume from a pagination cursor |
| `--order-by COL [asc\|desc]` | Sort by column (see note below) |
| `--cols COLS` | Override displayed columns (comma-separated: `id,status,label,gpu,disk,volumes,dph,image,age,verified,machine,net,location,template,ssh,msg`) |
| `-q / --quiet` | Print only instance IDs, one per line |
| `-v / --verbose` | Show additional columns (SSH, location, template, etc.) |
| `-a / --all` | Fetch all pages automatically (scripting) |
| `--raw` | Machine-readable JSON output (agents should always use this) |

**Gotcha — `--order-by` with direction:** The help text shows `--order-by start_date desc`, but passing `desc` as a separate token causes `unrecognized arguments: desc`. [verified-empirical — observed exit code 2 when run]. The safe form is `--order-by start_date` (ascending). [unverified] whether there is an alternative syntax for descending.

**Copy-pasteable examples:**
```bash
# List all instances (JSON)
vastai show instances-v1 --raw

# Poll only running or loading instances
vastai show instances-v1 --status running loading --raw

# Filter by GPU type
vastai show instances-v1 --gpu-name 'RTX 4090' --raw

# Filter by label
vastai show instances-v1 --label my-job --raw

# Unlabeled instances only
vastai show instances-v1 --label '' --raw

# Custom columns for minimal output
vastai show instances-v1 --cols id,status,gpu,dph --raw

# Fetch all pages at once (no pagination loop needed)
vastai show instances-v1 --all --raw

# Quiet: IDs only — useful for piping to other commands
vastai show instances-v1 -q
```

**Output shape (`--raw`):**

```json
{
  "success": true,
  "instances": [ ...instance objects... ],
  "instances_found": 2,
  "total_instances": 2,
  "label_counts": { "training": 1 },
  "next_token": null
}
```

Pagination: when `next_token` is non-null, pass it with `--next-token` to get the next page. When `-a / --all` is used, pagination is handled automatically.

**Agent-relevant fields on each instance object:**

[verified-empirical — all field names confirmed from `lifecycle_instance_running.json` (live GTX 1080 instance, id=40790851). See `raw-captures/instances_show-instances-v1.schema.json` for the full field inventory.]

| Field | Type | Example | Meaning |
|-------|------|---------|---------|
| `id` | int | `40790851` | Instance ID — used in all per-instance commands |
| `actual_status` | string | `"running"` | Container state; poll until `running` or terminal. Also appears as `cur_state`. |
| `status_msg` | string | `"success, running ..."` | Human-readable status; useful for diagnosing loading/error states |
| `gpu_name` | string | `"GTX 1080"` | GPU model name |
| `num_gpus` | int | `1` | Number of GPUs allocated |
| `gpu_frac` | float | `0.167` | Fraction of GPU allocated; <1.0 means multi-tenant sharing |
| `dph_total` | float | `0.0561` | Current charge rate USD/hr (GPU + storage combined) |
| `dph_base` | float | `0.0533` | GPU-only charge rate USD/hr |
| `gpu_util` | float\|null | `null` | GPU utilisation % 0–100. May be null if not yet reporting. |
| `cpu_util` | float | `0.0` | CPU utilisation % |
| `mem_usage` | float\|null | `null` | RAM used in MB; null if not yet reporting |
| `vmem_usage` | float\|null | `null` | GPU VRAM used in MB; null if not yet reporting |
| `disk_space` | float | `10.0` | Allocated disk in GB |
| `disk_usage` | float | `-1` | Disk used in GB. -1 if not yet reported. |
| `start_date` | float | `1781330419.9` | Unix timestamp when instance entered running. Uptime = now - start_date. |
| `ssh_host` | string | `"ssh4.vast.ai"` | Hostname for SSH connections |
| `ssh_port` | int | `30850` | SSH port (non-standard). |
| `ports` | object | `{"22/tcp": [{"HostIp":"0.0.0.0","HostPort":"52313"}]}` | Docker port mappings; keys are `"<port>/<proto>"` |
| `public_ipaddr` | string | `"203.0.113.45"` | Public IP of the host |
| `direct_port_start` | int | `-1` | First direct-connect port. -1 if `--direct` not used. |
| `direct_port_end` | int | `-1` | Last direct-connect port. -1 if `--direct` not used. |
| `label` | string\|null | `"vastdoc-probe-1"` | User-defined label; null if unlabeled |
| `image_uuid` | string | `"vastai/base-image:cuda-13.0.3-auto"` | Docker image UUID |
| `is_bid` | bool | `false` | true = interruptible (spot) instance |
| `min_bid` | float | `0.04` | Minimum winning bid $/hr at time of offer |

---

### `show instances` (DEPRECATED)

[verified-empirical — prints deprecation warning to stderr when run]

**Purpose:** Legacy list command. Will be removed in a future release. Use `show instances-v1` instead.

**Syntax:**
```
vastai show instances [--quiet] [--raw]
```

**Deprecation warning observed:**
```
DEPRECATED: `vastai show instances` will be removed in a future release. Use `vastai show instances-v1` for the new paginated command.
```

The `--raw` output is a flat JSON array (not the envelope object returned by `show instances-v1`).

---

### `show instance <id>`

[from-help]

**Purpose:** Fetch the current state of a single instance by ID. Primary tool for polling status.

**Syntax:**
```
vastai show instance ID [--quiet] [--raw]
```

**Positional:** `ID` — integer instance ID (returned as `new_contract` from `create instance`).

**Copy-pasteable example:**
```bash
# Poll until running (bash)
while true; do
  STATUS=$(vastai show instance 12345 --raw | python3 -c "import sys,json; print(json.load(sys.stdin)['actual_status'])")
  echo "Status: $STATUS"
  [[ "$STATUS" == "running" ]] && break
  [[ "$STATUS" =~ ^(exited|unknown|offline)$ ]] && echo "ERROR: terminal state $STATUS" && exit 1
  sleep 5
done
```

**Output shape (`--raw`):** Single instance object (same fields as listed above in `show instances-v1`). [from-docs]

**Gotcha:** The `id` field in the response is the instance ID, not the offer ID. Always save the `new_contract` value from `create instance`.

---

## Mutating Commands (--help only, do not run)

### `create instance <OFFER_ID>`

[from-help]

**Purpose:** Rent an instance from an offer ID returned by `search offers`. Equivalent to pressing "RENT" in the web UI. Each offer ID can only be used once.

**Syntax:**
```
vastai create instance ID [OPTIONS] [--args ...]
```

**Minimum required flags:** `--image IMAGE` (and `ID` positional).

**Full flag reference:**

| Flag | Type | Description |
|------|------|-------------|
| `ID` | positional int | Offer ID from `search offers` |
| `--image IMAGE` | string | Docker image. Use `@vastai-automatic-tag` to pick the right tag automatically (resolved server-side). |
| `--disk DISK` | float | Local disk in GB |
| `--ssh` | flag | Launch as SSH instance |
| `--jupyter` | flag | Launch as Jupyter instance (mutually exclusive with `--ssh`) |
| `--direct` | flag | Use direct (faster) connections for SSH/Jupyter |
| `--label LABEL` | string | Tag the instance |
| `--env ENV` | string | Env vars and port mappings, e.g. `'-e TZ=UTC -p 8080:8080'`. Surround with single quotes. |
| `--onstart ONSTART` | string | Path to a startup script file |
| `--onstart-cmd ONSTART_CMD` | string | Startup script as inline string |
| `--entrypoint ENTRYPOINT` | string | Override container entrypoint (args launch mode) |
| `--args ...` | list | Arguments to container ENTRYPOINT. **Must be last argument.** |
| `--bid_price BID_PRICE` | float | Create interruptible (spot) instance at this $/hr bid |
| `--template_hash TEMPLATE_HASH` | string | Create from template hash (replaces most other flags) |
| `--create-volume VOLUME_ASK_ID` | int | Create and attach a new volume (ID from `search volumes`) |
| `--link-volume EXISTING_VOLUME_ID` | int | Attach an existing volume (ID from `show volumes`) |
| `--volume-size VOLUME_SIZE` | float | Size of new volume in GB (default 15). Only with `--create-volume`. |
| `--mount-path MOUNT_PATH` | string | Mount path inside container, e.g. `/root/volume`. Only with `--create-volume`. |
| `--volume-label VOLUME_LABEL` | string | Label for new volume. Only with `--create-volume`. |
| `--login LOGIN` | string | Docker login args for private registries, e.g. `'-u user -p pass docker.io'` |
| `--user USER` | string | Docker user. Breaks some images — only use if certain. |
| `--jupyter-dir JUPYTER_DIR` | string | Directory to launch Jupyter from. Defaults to image working dir. |
| `--jupyter-lab` | flag | Launch Jupyter Lab instead of Jupyter Notebook |
| `--lang-utf8` | flag | Workaround for locale issues: install/generate locales before launch |
| `--python-utf8` | flag | Workaround for locale issues: set Python locale to C.UTF-8 |
| `--force` | flag | Skip sanity checks (when creating from existing instance) |
| `--cancel-unavail` | flag | Return error if scheduling fails, instead of creating a stopped instance |

**Return value:**
```json
{"success": true, "new_contract": 7835610}
```
Save `new_contract` — this is your instance ID for all subsequent commands.

**Examples (from help):**
```bash
# On-demand SSH instance
vastai create instance 6995713 \
  --image pytorch/pytorch --disk 40 \
  --ssh --direct \
  --env '-p 8081:8081/udp -h billybob' \
  --onstart-cmd "env | grep _ >> /etc/environment; echo 'starting up'"

# Spot (interruptible) instance
vastai create instance 384826 \
  --template_hash 661d064bbda1f2a133816b6d55da07c3 \
  --disk 64 --bid_price 0.10

# vLLM with model via env vars
vastai create instance <OFFER_ID> \
  --image vastai/vllm:@vastai-automatic-tag \
  --disk 40 --ssh --direct \
  --env '-e MODEL_NAME=Qwen/Qwen2.5-3B-Instruct -e HF_TOKEN=hf_xxx'
```

**Gotchas:**
- `--args` must be the last argument; all subsequent tokens are consumed into the args list.
- Without `--bid_price`, the instance is always on-demand even if found via `search offers --type bid`.
- Without `--cancel-unavail`, a scheduling failure creates a `stopped` instance (storage charges begin immediately).
- `--ssh` and `--jupyter` are mutually exclusive. Omitting both creates an args-launch container.

---

### `create instances <ID0> <ID1> ...`

[from-help]

**Purpose:** Batch-rent multiple instances from multiple offer IDs in one call. Accepts the same flags as `create instance`.

**Syntax:**
```
vastai create instances [OPTIONS] ID0 ID1 ID2... [--args ...]
```

---

### `launch instance`

[from-help]

**Purpose:** Convenience wrapper that searches offers and rents the top match in one step. Equivalent to `search offers` + `create instance`.

**Syntax:**
```
vastai launch instance -g GPU_NAME -n NUM_GPUS -i IMAGE [OPTIONS]
```

**Key flags:**

| Flag | Type | Description |
|------|------|-------------|
| `-g / --gpu-name` | enum | GPU model with underscores. Accepts a fixed set of known GPU names. |
| `-n / --num-gpus` | enum | Number of GPUs: `{1,2,4,8,12,14}` only |
| `-i / --image` | string | Docker image |
| `-r / --region` | string | Geographic region, e.g. `North_America` |
| `-d / --disk` | float | Disk in GB |
| `-o / --order` | string | Comma-separated sort fields. Postfix with `-` for descending. Default: `score-` |
| `--template_hash` | string | Template hash (replaces most other config flags) |

**Gotcha:** `--num-gpus` only accepts the discrete set `{1,2,4,8,12,14}` — arbitrary counts fail. [from-help]

---

### `destroy instance <id>`

[from-help]

**Purpose:** Permanently delete an instance. Stops all billing. Irreversible. Equivalent to pressing "DESTROY" in the UI.

**Syntax:**
```
vastai destroy instance ID [-y]
```

**Flags:** `-y / --yes` skips the confirmation prompt. Always pass `-y` in non-interactive / agent contexts; without it the command blocks waiting for stdin.

---

### `destroy instances <id1> <id2> ...`

[from-help]

**Purpose:** Batch destroy multiple instances. Same flags as `destroy instance`.

**Syntax:**
```
vastai destroy instances [--raw] [-y] <id> [<id> ...]
```

---

### `start instance <id>`

[from-help]

**Purpose:** Bring a `stopped` instance back to `running`. Subject to resource availability on the host machine.

**Syntax:**
```
vastai start instance ID
```

**Gotcha:** If the instance is stuck in `scheduling` for more than ~30 seconds after `start instance`, the host's resources are unavailable. Consider destroying and re-creating on a different offer.

---

### `start instances <id0> <id1> ...`

[from-help]

**Purpose:** Batch start multiple instances.

**Syntax:**
```
vastai start instances [OPTIONS] ID0 ID1 ID2...
```

---

### `stop instance <id>`

[from-help]

**Purpose:** Halt a `running` instance. Container is stopped; disk is preserved; GPU billing stops; storage billing continues.

**Syntax:**
```
vastai stop instance ID
```

---

### `stop instances <id0> <id1> ...`

[from-help]

**Purpose:** Batch stop multiple instances.

**Syntax:**
```
vastai stop instances [OPTIONS] ID0 ID1 ID2...
vastai stop instances $(vastai show instances -q)   # stop all instances
```

---

### `reboot instance <id>`

[from-help]

**Purpose:** Stop and start the container without losing GPU priority on the host.

**Syntax:**
```
vastai reboot instance ID [--schedule {HOURLY,DAILY,WEEKLY}] [--start_date ...] [--end_date ...] [--day ...] [--hour ...]
```

Scheduling flags allow the reboot to run on a cron-like schedule (useful for automatic overnight restarts).

---

### `recycle instance <id>`

[from-help]

**Purpose:** Destroy and recreate the container in-place (re-pulling the image) without losing GPU priority.

**Syntax:**
```
vastai recycle instance ID
```

**Difference from reboot:** `reboot` restarts the existing container; `recycle` pulls a fresh image and re-creates the container. Use `recycle` to pick up image updates.

---

### `update instance <id>`

[from-help]

**Purpose:** Update the template, image, args, env vars, or onstart script associated with an instance.

**Syntax:**
```
vastai update instance ID [OPTIONS]
```

**Flags:**

| Flag | Description |
|------|-------------|
| `--template_id` | New template ID |
| `--template_hash_id` | New template hash ID |
| `--image` | New image UUID |
| `--args` | New arguments |
| `--env` | New environment variables |
| `--onstart` | New onstart script |

---

### `label instance <id> <label>`

[from-help]

**Purpose:** Set or update the label on an instance. Labels are used for filtering in `show instances-v1 --label`.

**Syntax:**
```
vastai label instance <id> <label>
```

Both positionals are required. To clear the label: [unverified — no documented empty-string behavior].

---

### `prepay instance <id> <amount>`

[from-help]

**Purpose:** Deposit credits into a reserved instance for a discount.

**Syntax:**
```
vastai prepay instance ID AMOUNT
```

Discount rates (from help): ~0.20 for 1-month prepay, ~0.30 for 3-month prepay.

---

### `change bid <id> [--price PRICE]`

[from-help]

**Purpose:** Change the bid price on an interruptible (spot) instance. If `--price` is omitted, a winning bid price is used as the default.

**Syntax:**
```
vastai change bid ID [--price PRICE] [--schedule ...] [--start_date ...] [--end_date ...] [--day ...] [--hour ...]
```

**Typical use:** When outbid (instance moves to `stopped`), raise the bid to resume.

---

### `accept price-increase <id> [<id> ...]`

[from-help]

**Purpose:** When a host raises the rental price, auto-extend stops. This command accepts the new price so the instance keeps auto-extending.

**Syntax:**
```
vastai accept price-increase ID [ID ...] | --host HOST_ID
```

**Flags:**
- `--host HOST_ID` — accept all pending increases from a specific host (mutually exclusive with individual IDs).
- Server-side limit: max 64 IDs per call.

---

### `logs <id>`

[from-help]

**Purpose:** Retrieve container logs.

**Syntax:**
```
vastai logs INSTANCE_ID [--tail TAIL] [--filter FILTER] [--daemon-logs]
```

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--tail TAIL` | 1000 | Number of lines from the end of the log |
| `--filter FILTER` | — | Grep filter string |
| `--daemon-logs` | — | Fetch host daemon system logs instead of container logs |

---

### `execute <id> 'COMMAND'`

[from-help]

**Purpose:** Run a command on a running instance via the Vast API (not via SSH). Returns output when complete. May take a few seconds.

**Syntax:**
```
vastai execute id 'COMMAND' [--schedule {HOURLY,DAILY,WEEKLY}] [...]
```

**Gotcha:** The COMMAND must be surrounded by single quotes and must be the last argument. Only a limited set of commands is supported by the API executor (`ls`, `rm`, `du`). For arbitrary shell commands, prefer SSH.

**Scheduling:** Like `reboot` and `change bid`, `execute` supports `--schedule HOURLY|DAILY|WEEKLY` with `--start_date`, `--end_date`, `--day`, `--hour` for cron-like scheduling.

---

### `ssh-url <id>`

[from-help]

**Purpose:** Print the SSH connection URL for an instance.

**Syntax:**
```
vastai ssh-url ID [--raw]
```

Returns a connection string like `ssh://root@hostname:port`. Does NOT open an interactive session. With `--raw`, returns JSON.

---

### `scp-url <id>`

[from-help]

**Purpose:** Print the SCP connection URL for an instance.

**Syntax:**
```
vastai scp-url ID [--raw]
```

---

### `attach ssh <instance_id> <ssh_key>`

[from-help]

**Purpose:** Attach an SSH public key to a running instance, allowing SSH login with that key.

**Syntax:**
```
vastai attach ssh instance_id ssh_key
```

`ssh_key` can be:
- A literal key string (`AAAA...`)
- A file path (`~/.ssh/id_rsa.pub`)
- A command substitution (`$(cat ~/.ssh/id_rsa.pub)`)

---

### `detach ssh <instance_id> <ssh_key_id>`

[from-help]

**Purpose:** Remove an SSH key from an instance. `ssh_key_id` comes from `show ssh-keys`.

**Syntax:**
```
vastai detach instance_id ssh_key_id
```

---

### `take snapshot <instance_id>`

[from-help]

**Purpose:** Snapshot a running container and push the image to a container registry.

**Syntax:**
```
vastai take snapshot INSTANCE_ID \
  --repo REPO \
  --docker_login_user USER \
  --docker_login_pass PASS \
  [--container_registry REGISTRY] \
  [--pause true|false]
```

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--repo` | (required) | Registry repo to push to |
| `--docker_login_user` | (required) | Registry username |
| `--docker_login_pass` | (required) | Registry password/token |
| `--container_registry` | `docker.io` | Registry host |
| `--pause` | `true` | Pause container during commit. `true` = safer, slower; `false` = faster, riskier |

---

### `run benchmarks`

[from-help]

**Purpose:** Automatically rent instances for each specified GPU, run a benchmark workload from a template, then destroy them. **Costs real money.**

**Syntax:**
```
vastai run benchmarks \
  --template_hash HASH | --template_id ID \
  [--gpus GPUS] \
  [--num_gpus NUM] \
  [--timeout SECONDS] \
  [-y]
```

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--template_hash` | (required if no `--template_id`) | Template hash |
| `--template_id` | (required if no `--template_hash`) | Template ID |
| `--gpus` | auto | Comma-separated GPU names. Supports `Nx` prefix: `"2x RTX_4090"` |
| `--num_gpus` | 1 | GPUs per instance for entries without an `Nx` prefix |
| `--timeout` | 3600 | Max seconds per benchmark before giving up |
| `-y / --yes` | — | Skip cost confirmation prompt |

**Gotcha:** This command **rents and destroys real instances**. Always use `-y` only after verifying the template and GPU list.

---

## Quick Reference

```bash
# --- Read-only ---
vastai show instances-v1 --raw                           # All instances (preferred)
vastai show instances-v1 --status running loading --raw  # Filter by status
vastai show instances-v1 --gpu-name 'RTX 4090' --raw     # Filter by GPU
vastai show instances-v1 --label my-job --raw            # Filter by label
vastai show instances-v1 --all --raw                     # All pages at once
vastai show instance <id> --raw                          # Single instance (poll loop)

# --- Create ---
vastai create instance <OFFER_ID> --image pytorch/pytorch:latest --disk 20 --ssh --direct
# Response: {"success": true, "new_contract": <INSTANCE_ID>}

# --- Lifecycle ---
vastai start instance <id>           # stopped → running
vastai stop instance <id>            # running → stopped (disk charges continue)
vastai reboot instance <id>          # restart without losing GPU priority
vastai recycle instance <id>         # re-pull image + restart without losing GPU priority
vastai destroy instance <id> -y      # PERMANENT delete; stops all billing

# --- SSH ---
vastai ssh-url <id>                  # Get connection string
vastai attach ssh <id> ~/.ssh/id_ed25519.pub   # Attach SSH key

# --- Spot pricing ---
vastai change bid <id> --price 0.50  # Raise bid to resume outbid instance

# --- Monitoring ---
vastai logs <id> --tail 200          # Recent container logs
vastai execute <id> 'du -d2 -h'      # Disk usage via API
```
