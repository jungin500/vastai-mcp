# Vast.ai Storage & Copy Reference

> Verification tags: [verified-empirical] = confirmed by live CLI run; [from-help] = from `--help` output; [unverified] = inferred, not confirmed by CLI.

---

## Overview: Three Storage Concepts

Vast.ai has three distinct storage abstractions that are easy to confuse:

| Concept | Description | Backed by | Attached to |
|---------|-------------|-----------|-------------|
| **Instance disk** | Ephemeral local storage allocated at `create instance --disk <GB>` | Host machine NVMe/SSD | Single instance; destroyed with instance |
| **Local volume** | Persistent storage carved from a host machine's disk; survives instance destroy | Host machine disk (same host) | One instance at a time; must be on same machine as instance |
| **Network volume** | Persistent storage accessible over the network; can attach to any instance | Network-attached storage | Any instance (cross-host) |

Key distinction [from-help]:
- `search volumes` — search **local** volume offers (tied to a specific host machine)
- `search network-volumes` — search **network** volume offers (host-independent)
- `show volumes --type local|network|all` — list your own contracted volumes by type

---

## Commands: Read-Only (Safe to Execute)

### `vastai search volumes`

```bash
vastai search volumes [QUERY] [--raw] [-n] [--limit N] [--storage GiB] [-o FIELD[-]]
```

[from-help] Default query: `external=false verified=true disk_space>=1`. Pass `-n`/`--no-default` to disable.

Key response fields [verified-empirical]:
- `id` — the offer ID to use in `create volume`
- `machine_id` — host machine; volume will be physically bound to this machine
- `disk_space` — available GB on this offer
- `storage_cost` — $/GB/month
- `storage_total_cost` — $/GB/hour (derived)
- `inet_up` / `inet_down` — MB/s network speed of the host
- `disk_bw` — disk read bandwidth MB/s
- `geolocation` — two-letter country code or "City, CC" string
- `reliability` — 0–1 score
- `verification` — `"verified"` or `"unverified"`
- `duration` — max rental duration in seconds
- `end_date` — Unix timestamp when offer expires

Filter examples:
```bash
vastai search volumes "disk_space>50 inet_up>500 inet_down>500"
vastai search volumes "geolocation=DE storage_cost<0.2"
vastai search volumes -o "storage_cost"   # sort cheapest first
```

### `vastai search network-volumes`

```bash
vastai search network-volumes [QUERY] [--raw] [-n] [--limit N] [--storage GiB] [-o FIELD[-]]
```

[from-help] Same query syntax as `search volumes` but fewer filterable fields: `duration`, `geolocation`, `id`, `inet_down`, `inet_up`, `reliability`, `storage_cost`, `verified`.

[verified-empirical] Returned empty array `[]` for this account — no network volume offers available at time of capture.

### `vastai show volumes`

```bash
vastai show volumes [--raw] [-t local|network|all]
```

[from-help] Lists your **owned/contracted** volumes (not marketplace offers). `-t` filters by type.

[verified-empirical] Returned `[]` — no volumes currently rented on this account.

### `vastai show connections`

```bash
vastai show connections [--raw]
```

[from-help] Lists cloud storage connections configured on your account (Google Drive, S3, etc.). These connection IDs are required for `cloud copy`.

[verified-empirical] Returned `[]` — no connections configured on this account.

Example output when connections exist (from `--help` docs) [from-help]:
```
ID    NAME      Cloud Type
1001  test_dir  drive
1003  data_dir  drive
```

---

## Commands: Mutating (--help Only, Do Not Execute)

### `vastai create volume <offer_id>`

[from-help]
```bash
vastai create volume <OFFER_ID> [-s SIZE_GB] [-n NAME]
```

- `OFFER_ID` comes from `search volumes` → `id` field
- Default size: 15 GB; must not exceed the offer's available `disk_space`
- Multiple volumes can be created from the same offer ID as long as total size stays within offer capacity
- Volume is bound to the specific host machine of the offer

### `vastai clone volume <source_id> <dest_id>`

[from-help]
```bash
vastai clone volume <SOURCE_CONTRACT_ID> <DEST_OFFER_ID> [-s SIZE_GB] [-d]
```

- `SOURCE_CONTRACT_ID` — your existing volume (from `show volumes`)
- `DEST_OFFER_ID` — target offer (from `search volumes`)
- New size must be >= source size and <= dest offer's available space
- `-d`/`--disable_compression` skips compression during transfer

### `vastai delete volume <id>`

[from-help]
```bash
vastai delete volume <CONTRACT_ID>
```

**All instances using the volume must be destroyed first.** The `id` is your volume contract ID (from `show volumes`), not the offer ID.

### `vastai create network-volume <offer_id>`

[from-help]
```bash
vastai create network-volume <OFFER_ID> [-s SIZE_GB] [-n NAME]
```

- `OFFER_ID` from `search network-volumes`
- Default size: 15 GB
- Network volumes can attach to instances on any host (unlike local volumes)

### `vastai list volume <machine_id>` (host operator only)

[from-help]
```bash
vastai list volume <MACHINE_ID> [-p PRICE_$/GB/mo] [-e END_DATE] [-s SIZE_GB]
```

- Used by **hosts** to allocate a portion of their machine disk as a volume offer on the marketplace
- Default price: $0.10/GB/month; default expiry: 3 months; default size: 15 GB
- `END_DATE` accepts Unix timestamp or `MM/DD/YYYY`

### `vastai list network-volume <disk_id>` (host operator only)

[from-help]
```bash
vastai list network-volume <DISK_ID> [-p PRICE_$/GB/mo] [-e END_DATE] [-s SIZE_GB]
```

- Used by **hosts** to list a network disk on the marketplace
- Default price: $0.15/GB/month (higher than local volume default)

### `vastai unlist volume <id>`

[from-help] Removes a local volume offer from the marketplace. Takes the volume ID.

### `vastai unlist network-volume <offer_id>`

[from-help] Removes a network volume offer from the marketplace. Takes the offer ID.

---

## File Copy: `vastai copy`

### Path Format Reference

[from-help] The `copy` command supports multiple source/destination formats:

| Format | Example | Notes |
|--------|---------|-------|
| `local:path` | `local:./data/` | Explicit local path (preferred) |
| `C.instance_id:path` | `C.11824:/workspace/` | Container (instance) — preferred structured form |
| `instance_id:path` | `6003036:/workspace/` | Legacy format — still works |
| `instance_id:path` (no prefix) | `12345:./data` | Legacy, also works |
| `cloud_service:path` | `drive:/folder/` | Named cloud service (Drive, S3, etc.) |
| `cloud_service.connection_id:path` | `s3.101:/bucket/` | Cloud service + specific connection ID |
| `V.volume_id:path` | `V.1234:/file` | Volume copy |

### Copy Direction Examples

```bash
# Local → instance (upload)
vastai copy local:./data/ C.11824:/workspace/data/

# Instance → local (download)
vastai copy C.11824:/workspace/results/ local:./results/

# Instance → instance (cross-instance sync)
vastai copy 6003036:/workspace/ 6003038:/workspace/

# Google Drive → instance
vastai copy drive:/folder/file.txt C.6003036:/workspace/

# S3 (connection ID 101) → instance
vastai copy s3.101:/data/ C.6003036:/workspace/

# Volume → instance
vastai copy V.1234:/file C.5678:/workspace/

# Legacy format (no local: prefix, instance_id:path)
vastai copy 12345:./data ./local-data
```

### Important Restrictions [from-help]

- **Never copy to `/root` or `/`** — overwrites SSH folder permissions, breaking all future copy operations
- **Volume (`V.`) copy** only works to other volumes or instances — NOT to cloud services or local paths
- `-i`/`--identity` flag accepts path to SSH private key if needed

### Cancel Copy / Cancel Sync

```bash
vastai "cancel copy" <INSTANCE_ID>    # Cancel all copy ops targeting this instance
vastai "cancel sync" <INSTANCE_ID>    # Cancel all cloud sync ops targeting this instance
```

[from-help] Both commands take the **destination instance ID** (not a path). They cancel all in-progress operations into that instance.

---

## Cloud Copy: `vastai cloud copy`

Cloud copy uses a **connection** (pre-configured cloud storage account) to sync between an instance and cloud storage (S3, Google Drive, etc.).

### Prerequisites

1. Add a cloud connection in the Vast.ai web console (Settings page) — the CLI cannot create connections
2. Get the connection ID: `vastai show connections --raw`
3. Run the copy with all required flags

### Command Syntax

```bash
vastai "cloud copy" \
  --src <PATH>           \   # Source path (plain path, no prefix)
  --dst <PATH>           \   # Destination path (plain path, no prefix)
  --instance <ID>        \   # Instance ID
  --connection <CONN_ID> \   # Connection ID from 'show connections'
  --transfer <TYPE>          # "Instance To Cloud" or "Cloud To Instance"
```

[from-help] Note: `--src` and `--dst` are **plain paths** without instance/service prefixes. The `--instance` flag provides context for which instance's filesystem is involved.

### Example

```bash
# Upload /workspace on instance 6003036 to Google Drive connection 1001
vastai "cloud copy" \
  --src /workspace \
  --dst /backup \
  --instance 6003036 \
  --connection 1001 \
  --transfer "Instance To Cloud"

# Download from Drive to instance
vastai "cloud copy" \
  --src /backup \
  --dst /workspace \
  --instance 6003036 \
  --connection 1001 \
  --transfer "Cloud To Instance"
```

### Scheduling Cloud Copy [from-help]

```bash
vastai "cloud copy" ... --schedule DAILY --hour 16 --day 0
```

- `--schedule`: `HOURLY`, `DAILY`, or `WEEKLY`
- `--hour`: 0–23 UTC
- `--day`: 0–6 (0=Sunday), or `*` for every day
- `--start_date` / `--end_date`: `'YYYY-MM-DD HH:MM:SS PM'` format (UTC)

### Transfer Options [from-help]

| Flag | Behavior |
|------|----------|
| `--dry-run` | Preview what would be transferred |
| `--size-only` | Compare by size only (skip mod-time/checksum) |
| `--ignore-existing` | Skip files already at destination |
| `--update` | Skip files newer at destination |
| `--delete-excluded` | Delete excluded files at destination |

---

## Gotchas & Key Findings

1. **`cloud copy` connections must be created in the web UI** — there is no CLI command to add a cloud connection; `show connections` is read-only. [from-help]

2. **Local volumes are host-bound** — a local volume (from `search volumes`) is physically tied to the `machine_id` of the offer. An instance must run on that same machine to use it. [verified-empirical / from-help]

3. **Network volumes are host-independent** — `search network-volumes` offers can attach to instances on any host, but the marketplace was empty during capture (may be less common). [verified-empirical]

4. **`delete volume` requires destroying all using instances first** — the API will reject deletion if any instance still has the volume attached. [from-help]

5. **Volume copy (`V.`) is restricted** — `V.volume_id:path` as source/dest only works for volume-to-volume or volume-to-instance copies; cloud and local paths are not supported. [from-help]

6. **Legacy copy format still works** — `vastai copy 12345:./data ./local` (no `local:` prefix, no `C.` prefix) is accepted alongside the structured `C.instance_id:path` / `local:path` forms. [from-help]

7. **`cancel copy` and `cancel sync` take an instance ID, not a path** — pass just the numeric instance ID as DST; cancels ALL in-progress operations into that instance. [from-help]

8. **`search volumes` default query filters to verified, non-external offers** — use `-n`/`--no-default` to see all offers including unverified or external ones. [from-help]

---

## Raw Capture Files

| File | Contents |
|------|----------|
| `raw-captures/help_storage.txt` | `--help` output for all storage/copy commands |
| `raw-captures/storage_search_volumes.json` | 3-item sample from `search volumes --raw` |
| `raw-captures/storage_search_network_volumes.json` | Empty `[]` — no network volume offers found |
| `raw-captures/storage_show_volumes.json` | Empty `[]` — no volumes rented on account |
| `raw-captures/storage_show_connections.json` | Empty `[]` — no cloud connections configured |
