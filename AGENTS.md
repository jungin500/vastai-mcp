# AGENTS.md — Operating Vast.ai's `vastai` CLI as an Agent

> Practical, agent-facing playbook for renting and managing GPU instances on **Vast.ai** via the `vastai` CLI.
> Built from the vendor's official skill **plus a live paid experiment** (one GTX 1080, ~10 min, total cost **$0.0069**). Every non-trivial claim is tagged with how it was verified.
>
> CLI version this was validated against: **`vastai` 1.0.13** (PyPI/pipx).

## Verification legend
- `[E]` **verified-empirical** — we ran it and observed the result (this session).
- `[H]` **from `--help`** — stated in the command's own help text.
- `[D]` **from docs** — Vast.ai official docs / SKILL.md.
- `[?]` **unverified** — plausible but not confirmed; test before relying on it.

Detailed per-command references live in [`docs/sections/`](docs/sections/). Raw evidence (help dumps + JSON samples) is in [`raw-captures/`](raw-captures/). The official vendor skill is mirrored at <https://raw.githubusercontent.com/vast-ai/vast-cli/master/vastai/SKILL.md>.

---

## 0. Golden rules (read first)

1. **Always pass `--raw`** for machine-readable JSON. The human tables are not stable to parse. `[D]`
2. The command is **`vastai`** (lowercase). The stored API key lives at `~/.config/vastai/vast_api_key`. `[E]`
3. **GPU billing starts only at `actual_status == running`; storage billing starts at creation.** Destroy to stop *all* billing. `[D]`
4. **`destroy` is irreversible and deletes the disk.** Always pass **`-y`** in automation or it hangs on a prompt. `[D][E]`
5. **Use SSH for anything inside a running instance.** `vastai execute` is broken (§6.3) and `vastai copy` local↔instance failed (§6.4) — use `ssh`/`scp`. `[E]`
6. **Single-controller rule for fleets:** exactly one actor should create/destroy instances and own a ledger; label everything and reconcile, or you get "I made 1 VM but see 2." See [`state/CONVENTIONS.md`](state/CONVENTIONS.md). Via the MCP (v1.11), each consumer (`VASTAI_MCP_CONSUMER` = `master`/`limenet`/`hearth`) labels `mcp-<consumer>-<label>` and has one slot; v1.11.1 adds an account-wide ceiling of 3 instances of any label (see README).
7. **Never assume — verify.** If a fact is `[?]`, test it on a cheap instance before depending on it.

---

## 1. Auth & one-time setup

```bash
vastai set api-key <KEY>                 # stored at ~/.config/vastai/vast_api_key   [D]
vastai show user --raw                    # verify auth + read balance                [E]
vastai show ssh-keys --raw                # list registered SSH keys                  [E]
vastai create ssh-key ~/.ssh/id_xxx.pub   # register BEFORE creating instances        [D]
```

**SSH key types — ECDSA works.** `[E]` We registered an `ecdsa-sha2-nistp256` key and authenticated successfully over **both** proxy and direct SSH. Vast's docs only *demonstrate* ed25519, but ECDSA is **not** rejected (unlike legacy AWS/Oracle). ed25519/RSA also fine. `[E]` for ECDSA, `[D]` for ed25519.

> `show api-keys` always returns `key: null` — the secret is shown **only at creation**. Save it then. `[E]`

---

## 2. The core lifecycle (verified end-to-end)

```bash
# 1. SEARCH — cheapest verified single-GPU with a direct port, sorted by total $/hr
vastai search offers 'num_gpus=1 rentable=true verified=true direct_port_count>=1 reliability>0.97' \
  -o 'dph_total' --raw                                          # note an offer "id"

# 2. CREATE — --cancel-unavail so a failed schedule costs nothing; label it
vastai create instance <OFFER_ID> --image vastai/base-image:@vastai-automatic-tag \
  --disk 10 --ssh --direct --cancel-unavail --label myjob-1 --raw
# -> {"success": true, "new_contract": <INSTANCE_ID>, "instance_api_key": "<SECRET>"}   [E]

# 3. POLL until running (base-image on a GTX 1080 reached running in < 1 min)          [E]
vastai show instance <INSTANCE_ID> --raw    # read .actual_status

# 4. CONNECT / WORK  (see §6 — SSH, telemetry, scp)
vastai ssh-url <INSTANCE_ID>                # ssh://root@<ip>:<port>                    [E]

# 5. DESTROY — stops all billing; verify it's gone
vastai destroy instance <INSTANCE_ID> -y
vastai show instances --raw                 # should no longer list it                 [E]
```

The create response includes an **`instance_api_key` secret** — do not log/commit it. `[E]`

### Instance status state-machine `[D]` + `[E]` notes

| `actual_status` | Meaning | Billing |
|---|---|---|
| `null` / `created` | provisioning, not yet placed | storage |
| `loading` | image downloading / container starting | storage |
| `running` | active | **GPU + storage** |
| `exited` | container halted — **also the state after you `stop` an SSH instance** `[E]` | storage |
| `stopped` | halted by platform | storage |
| `frozen` | paused w/ memory | GPU + storage |
| `offline` / `unknown` | host unreachable / no heartbeat | — |

> **Poll-loop safety** `[D]`: during *provisioning*, `exited`/`offline`/`unknown` are terminal-bad — they will never reach `running`, so bound your loop with a timeout and destroy+retry. **Context matters:** `exited` *after a deliberate `stop`* is expected, not a failure. `[E]`

---

## 3. Searching & selecting GPUs

Full query reference: [`docs/sections/search.md`](docs/sections/search.md).

**Query syntax** `[H]`: `field op value`, space-separated. Operators: `=  !=  >  >=  <  <=  in  notin`.
- Encode spaces in bare strings as `_` → `gpu_name=RTX_4090`; inside lists use quotes → `gpu_name in ["RTX 4090","RTX 3090"]`. `[H]`
- A **default filter is silently injected**: `external=false rentable=true verified=true` (+ on-demand, 5 GiB storage). Pass **`-n`/`--no-default`** to disable. `[E]`

**Pricing fields** `[E]`:
- `dph_base` = GPU only · `dph_total` = GPU + storage (scales with `--storage`) · `dph` = filter alias · `discounted_dph_total` = after account credit.
- **Filter and budget on `dph_total`.** `[E]`

**Sort:** `-o 'dph_total'` (cheapest), `-o 'dlperf_usd-'` (best perf/$, `-`=desc), `-o 'reliability-'`, default `score-`.

High-value offer fields: `id, gpu_name, num_gpus, gpu_ram, gpu_total_ram, dph_total, reliability, geolocation, direct_port_count, cuda_max_good, disk_space, inet_up/inet_down, verified, rentable, cpu_cores_effective, gpu_frac`. Full catalog in the section doc.

> **Bid (spot) trap** `[D]`: a `--type bid` search shows `min_bid`, but `create instance` **defaults to on-demand `dph_total` unless you pass `--bid_price <floor>`**. Forgetting it means you pay full price.

---

## 4. Creating instances

Key `create instance` flags `[H]`:
`--image`, `--disk <GB>`, `--ssh` / `--jupyter`, `--direct` (faster direct conn), `--label`, `--env '-e K=V -p 8080:8080'`, `--onstart-cmd '<script>'` / `--onstart <file>`, `--bid_price <$/hr>` (spot), `--template_hash`, `--cancel-unavail` (fail instead of creating a phantom `stopped` instance) `[D]`.

**Images** `[D]` — `@vastai-automatic-tag` auto-resolves the right tag per machine:
- `vastai/base-image:@vastai-automatic-tag` — minimal Ubuntu, **fastest to load** (used in our test; **has no `/workspace` dir** — use `/root` or `/tmp`, or `mkdir`) `[E]`
- `vastai/pytorch:@vastai-automatic-tag`, `vastai/vllm:…`, `vastai/comfy:…` — heavier, model-ready Vast images (raw CLI only; the MCP refuses them).

**Via the MCP**, `create_instance` accepts only the images in `ALLOWED_IMAGES` (`mcp-server/server.py`, edited by JungIn): today only `vastai/base-image:@vastai-automatic-tag`. The pytorch, vllm and comfy images above are refused.

**Self-stop timer:** the MCP's onstart sets a `kill -9 1` timer, but a Docker test on 2026-11-05 showed it does not stop the container (`kill -9 1` from inside a container is ignored by PID 1; Agentic-Engineering `openspec/changes/open-items-gpu-window/evidence/stop-timer-docker-test.md`). Destroy by hand; do not count on it.

`nvidia-smi` is available regardless of image (driver is mounted by the host) — our base-image showed driver 580.126.20 / CUDA 13.0. `[E]`

---

## 5. Connecting, telemetry & data transfer

### 5.1 SSH (the primary channel) — ECDSA verified
`ssh-url`/`scp-url` return the **direct** endpoint when created with `--direct`: `ssh://root@<public_ipaddr>:<direct_port>`. `[E]`
- **Proxy** endpoint: `ssh_host` = `ssh<N>.vast.ai`, `ssh_port`. Works on all machines. `[E]`
- **Direct** endpoint: `public_ipaddr` + `direct_port_start` (== `ports["22/tcp"][].HostPort`). Needs `--direct` + open ports. `[E]`

```bash
# Both worked with an ECDSA key. Use BatchMode to fail fast instead of prompting.
ssh -i ~/.ssh/id_ecdsa -o StrictHostKeyChecking=no -o BatchMode=yes \
    -p <port> root@<host> 'nvidia-smi'
```
First-connection banner: `Welcome to vast.ai. If authentication fails, try again after a few seconds…` — transient; retry if auth races the sshd start. `[E]`

### 5.2 Live telemetry — two sources

**(a) API fields, no SSH needed** — `vastai show instance <id> --raw` already returns: `[E]`
`gpu_util, gpu_temp, mem_usage, cpu_util, cpu_cores, cpu_cores_effective, cpu_ram, disk_usage, disk_space, gpu_frac, dph_total`.
This is the cheapest way to monitor a fleet (one call lists all instances + their utilization).

**(b) In-instance via SSH** — for process-level detail: `[E]`
```bash
ssh … 'nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw --format=csv,noheader'
ssh … 'nproc; cat /proc/loadavg; free -m; df -h /; ps -eo pid,pcpu,pmem,comm --sort=-pcpu | head'
```

> **Two critical telemetry caveats** `[E]`:
> 1. **In-container `nproc`/`free`/`top` report the HOST's totals** (our 1-GPU rental showed 56 cores / 64 GB — the whole node), **not your quota.** For your actual allocation use the API's `cpu_cores_effective` and `gpu_frac` (e.g. `gpu_frac=0.167` ⇒ you have 1/6 of the GPU). GPU memory/util from `nvidia-smi` and disk (`overlay` = your `--disk`) *are* correctly scoped.
> 2. **`docker ps` inside the instance is empty** — your instance *is* a container; the host's Docker isn't visible. "Top docker containers" is a host-side metric you cannot see as a renter.

### 5.3 `vastai execute` is broken — don't use it `[E]`
- On a **running** instance: `Failed with error 400: Execute command only avail on stopped instances. Use ssh…`
- It is also **command-whitelisted** (`nvidia-smi`/`free`/`top` → `Invalid command given`; `cat` is allowed).
- On a **stopped/exited** instance it **crashes** the CLI: `AttributeError: 'str' object has no attribute 'get'`.
- ⇒ **Treat `execute` as non-functional in 1.0.13. Use SSH for all remote commands.**

### 5.4 File transfer — use `scp`, not `vastai copy` `[E]`
- `vastai copy local:./f <id>:/path/` **failed**: `@ERROR: Unknown module '<id>'` (rsync-daemon module not available for the instance).
- **`scp` over the SSH endpoint works both ways** (verified upload + download):
```bash
scp -i ~/.ssh/id_ecdsa -P <direct_port> ./local.txt root@<ip>:/tmp/        # upload
scp -i ~/.ssh/id_ecdsa -P <direct_port> root@<ip>:/tmp/out.txt ./          # download
```
`vastai copy` may still be the right tool for **instance↔instance** and **cloud** copies (see [`docs/sections/storage-copy.md`](docs/sections/storage-copy.md)) — but local↔instance, prefer `scp`. Also: **never `vastai copy` into `/root` or `/`** — it can break the instance's SSH-folder permissions. `[D]`

### 5.5 Logs
`vastai logs <id> --tail N [--filter PATTERN]` — works on running instances; shows the onstart/provisioning output. `[E]`

---

## 6. Budget, burn-rate & "when do we run out?"

This is **derived logic the CLI does not provide** — it's the core value-add of any wrapper/MCP.

**Balance** — `vastai show user --raw` `[E]`:
- `credit` = spendable balance (this account: credit-only, **`billing_creditonly: 1`** ⇒ **cannot overspend past credit**). `balance` stays `0`. `[E]`

**Burn rate & time-to-empty** (compute it yourself):
```
burn_rate ($/hr) = Σ dph_total  over instances with actual_status == "running"
hours_remaining   = credit / burn_rate          # ∞ if nothing running
```
A ready-made helper is provided: [`scripts/budget.py`](scripts/budget.py) → prints credit, per-instance burn, total burn, and projected runway.

**Historical spend** — `vastai show invoices-v1 --charges --raw [-s YYYY-MM-DD -e YYYY-MM-DD]` `[E]`
- The flag **`--charges` (or `--invoices`) is mandatory**; default window is **7 days** — always set dates for burn analysis. `show invoices` (no `-v1`) is deprecated. `[E]`

> Billing lags a little: our 10-min run moved `credit` 10.335719 → 10.328831 (**$0.0069 total**). Don't expect the credit delta to be instant or exact to the second. `[E]`

---

## 7. Stopping vs destroying

| Action | Effect | Billing after |
|---|---|---|
| `stop instance <id>` | halts container → goes to **`exited`** `[E]` | storage only |
| `start instance <id>` | resumes a stopped/exited instance `[D]` | GPU + storage |
| `destroy instance <id> -y` | **deletes instance + disk (irreversible)** `[E]` | none |
| `reboot` / `recycle` | stop+start / destroy+recreate `[D]` | — |

To preserve data across a stop, put it on a **volume** ([`docs/sections/storage-copy.md`](docs/sections/storage-copy.md)) — instance disk is destroyed with the instance.

---

## 8. Full command surface (map → detailed docs)

| Area | Commands | Detailed doc |
|---|---|---|
| Instances & lifecycle | `show instances-v1`, `create/destroy/start/stop/reboot/recycle/label/update instance`, `logs`, `ssh-url`, `scp-url`, `attach/detach ssh` | [instances.md](docs/sections/instances.md) |
| Search & templates | `search offers/benchmarks/templates/invoices/volumes`, `create/update/delete template` | [search.md](docs/sections/search.md) |
| Billing & account | `show user/invoices-v1/earnings/deposit/audit-logs/ipaddrs/env-vars`, `transfer credit` | [billing-account.md](docs/sections/billing-account.md) |
| Storage & copy | `search/show/create/clone/delete volume`, `network-volume`, `copy`, `cloud copy` | [storage-copy.md](docs/sections/storage-copy.md) |
| Serverless | `endpoints`, `workergroups`, `deployments`, `*-logs` | [serverless.md](docs/sections/serverless.md) |
| Auth, keys, teams, 2FA | `api-key`, `ssh-key`, `tfa *`, `team*`, `member*`, `subaccount*` | [auth-teams.md](docs/sections/auth-teams.md) |
| Host, metrics, global flags | `show machines`, `metrics gpu*`, `list/unlist machine`, global flags, docs map | [host-metrics-global.md](docs/sections/host-metrics-global.md) |

---

## 9. Gotchas & CLI bugs (v1.0.13) — quick table

| Gotcha | Detail | Tag |
|---|---|---|
| `vastai execute` unusable | stopped-only + whitelisted on running; tracebacks on stopped → use SSH | `[E]` |
| `vastai copy` local↔instance fails | `Unknown module` → use `scp` | `[E]` |
| In-container CPU/RAM = host totals | use `cpu_cores_effective`/`gpu_frac` for quota | `[E]` |
| `execute`/`stop` → `exited` not `stopped` | status semantics differ from SKILL table | `[E]` |
| `show instances` deprecated | use `show instances-v1` | `[E]` |
| `show invoices-v1` needs `--charges`/`--invoices` | mandatory; 7-day default window | `[E]` |
| `search templates "text"` errors | positional arg breaks; use `--raw` + client filter | `[E]` |
| `--order-by start_date desc` errors | `desc` token unrecognized | `[E]` |
| `metrics gpu` / `show machines` → 401 | host-only; renter keys can't read market metrics → aggregate `search offers` instead | `[E]` |
| `show subaccounts`/`show members` → 400/401 | team/subaccount features need a team-scoped key | `[E]` |
| `tfa --help` invalid | spell out subcommand: `tfa status --help` | `[E]` |
| bid search w/o `--bid_price` | silently rents at on-demand price | `[D]` |
| `run benchmarks` | rents real GPUs = real money, no dry-run | `[H]` |
| Default search filter hidden | `external=false rentable=true verified=true` unless `-n` | `[E]` |

---

## 10. Safe fleet operations (for the future MCP / multi-agent use)

- **Least-privilege API keys** `[D]`: `create api-key --permissions '{"api": {…}}'`; `instance_read+instance_write+user_read` covers the lifecycle without billing/team access. Mint a scoped key for any automation. (See [auth-teams.md](docs/sections/auth-teams.md).)
- **Label + ledger** every instance; reconcile `show instances-v1 --raw` against your ledger so concurrent agents never confuse ownership.
- **Deadman switch**: a timer that force-destroys instances by label prefix bounds worst-case spend if a controller dies. (We used one this session; it never had to fire.)
- **Credit-only accounts** can't exceed `credit` — a useful hard ceiling, but top-ups via auto-bill are off by default here.

---

*Provenance: this document combines Vast.ai's official `SKILL.md` with a live experiment run on 2026-06-13 (instance 40790851, GTX 1080 @ $0.0547/hr, South Korea). Total spend to produce all empirical findings: **$0.0069**.*
