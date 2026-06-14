# Auth, API Keys, SSH Keys, Teams & 2FA

**CLI version:** 1.0.13  
**Captured:** 2026-06-13  
**Tags:** [verified-empirical] = observed from live CLI/API; [from-help] = from --help output; [from-docs] = from docs.vast.ai

---

## Overview

Vast.ai authentication is API-key-based. Every CLI command and API call requires a Bearer token (`Authorization: Bearer $KEY`). Keys can be **full-rights** (all operations) or **scoped** (least-privilege, defined by a JSON permissions object). SSH keys are account-level registrations that must exist before — or be attached after — instance creation.

Teams are separate account entities: creating a team does NOT convert your personal account. Personal and team keys are distinct; team endpoints require keys issued under a team context.

---

## API Keys

### Key Types

From `show api-keys --raw` [verified-empirical]:

| `key_type` | Meaning |
|------------|---------|
| `primary`  | The original account key, created at registration |
| `api`      | Named API key created via `create api-key` (use for automation) |
| `session`  | Short-lived browser/console session key (has `deleted_at` set) |

Key fields of note:
- `id` — numeric; used with `show api-key`, `delete api-key`
- `key` — **null in all list/show responses**; key material is only returned at creation and never again [verified-empirical]
- `name` — human label; only set for `api`-type keys
- `params` — JSON permission constraints; `null` means the key inherits full rights from `rights_id`
- `rights_id` — internal permission level; `1` = full rights
- `created_from` — ID of the key that minted this one (audit trail)
- `deleted_at` — non-null means key has been revoked

### Commands

#### `show api-keys` [READ-ONLY]
```bash
vastai show api-keys --raw
```
Lists all keys. Key material is always null. [verified-empirical]

#### `show api-key ID` [READ-ONLY]
```bash
vastai show api-key 19445295 --raw
```
Show a single key by ID. [from-help]

#### `create api-key` — MUTATING (help only for agents)
```bash
vastai create api-key --name "mcp-agent" --permission_file perms.json
```
- `--name` — required; human label
- `--permission_file` — path to a JSON file defining the permission scope (see Permissions Schema below)
- `--key_params` — optional wildcard params for advanced constraint keys [from-help]

**The key material is shown once at creation and cannot be retrieved again.** [from-help]

#### `delete api-key ID` — MUTATING
```bash
vastai delete api-key 19445295
```
Removes key by numeric ID. Irreversible. [from-help]

#### `reset api-key` — MUTATING (DANGEROUS)
```bash
# --help only; do not run
vastai reset api-key --help
```
Resets the **primary** account key. The old key is immediately invalidated. New value must be retrieved from the console. [from-help]

#### `set api-key APIKEY` — local config only
```bash
vastai set api-key <key>
```
Writes key to `~/.config/vastai/vast_api_key`. Does not call the API. [from-help]

---

## Permissions Schema (for `create api-key` and `create team-role`)

The permissions JSON structure is the same for both API keys and team roles. [from-docs: https://docs.vast.ai/api-reference/permissions-and-authorization.md]

### Top-level structure
```json
{
  "api": {
    "<category>": {},
    "<category>": { ... }
  }
}
```
The top-level key is always `"api"`. The value is an object of permission categories.

### Permission Categories

| Category         | Grants access to |
|-----------------|-----------------|
| `instance_read`  | `show instances`, `show instance`, `logs`, `show ssh-keys` (instance scope), `show volumes`, `show deposit` |
| `instance_write` | `create instance`, `destroy instance`, start/stop/reboot/recycle/update instance, `attach ssh`, `detach ssh`, `copy`, `execute`, `prepay instance`, volume create/delete |
| `user_read`      | `show api-keys`, `show ssh-keys` (account scope), `show user`, `show env-vars`, `show connections`, `show ipaddrs`, `show subaccounts`, `search templates` |
| `user_write`     | `create/delete api-key`, `create/update/delete ssh-key`, `create/update/delete env-var`, `create subaccount`, `set user`, `create/delete team`, `create/update/delete template` |
| `billing_read`   | `search invoices`, `show invoices`, `show earnings` |
| `billing_write`  | `transfer credit` |
| `machine_read`   | `show machines`, `show reports` (host operators) |
| `machine_write`  | Maintenance, listing/unlisting, min-bid, default job (host operators) |
| `misc`           | `search offers`, `search benchmarks`, `search volumes`, serverless endpoints/workergroups |
| `team_read`      | `show members`, `show team-role`, `show team-roles` |
| `team_write`     | `invite member`, `remove member`, `create/update/remove team-role` |

### Example: Minimal MCP/agent key for instance lifecycle + search

```json
{
  "api": {
    "misc": {},
    "user_read": {},
    "instance_read": {},
    "instance_write": {}
  }
}
```
Save as `perms.json`, then:
```bash
vastai create api-key --name "mcp-agent" --permission_file perms.json
```

### Example: Read-only monitoring key

```json
{
  "api": {
    "instance_read": {},
    "user_read": {},
    "misc": {}
  }
}
```

### Example: Instance lifecycle + billing visibility

```json
{
  "api": {
    "misc": {},
    "user_read": {},
    "instance_read": {},
    "instance_write": {},
    "billing_read": {},
    "billing_write": {}
  }
}
```

### Constraints (fine-grained narrowing)

Constraints narrow a category to specific resource IDs. They must be created via CLI or API (not the console). [from-docs]

```json
{
  "api": {
    "instance_read": {
      "api.instance.request_logs": {
        "constraints": {
          "id": { "eq": 1227 }
        }
      }
    }
  }
}
```
Supported operators: `eq`, `lte`, `gte`. Useful for keys that must only touch a specific instance.

**`--key_params`** is an additional CLI flag for wildcard params in advanced constraint keys. [from-help] [unverified — schema not documented in public docs]

---

## SSH Keys

### Flow

```
1. Register key with account:  vastai create ssh-key ~/.ssh/id_ed25519.pub
2. Launch instance (key is available):  vastai create instance <offer_id> --ssh ...
3. Get connection URL:  vastai ssh-url <instance_id>
4. Attach additional key to running instance:  vastai attach ssh <id> "$(cat ~/.ssh/other.pub)"
5. Detach key:  vastai detach ssh <instance_id> <ssh_key_id>
6. List account keys (get IDs):  vastai show ssh-keys --raw
```

**Critical:** Register the SSH key BEFORE creating an instance, or use `attach ssh` afterward. Forgetting this causes `Permission denied` errors. [from-docs]

### Commands

#### `show ssh-keys` [READ-ONLY]
```bash
vastai show ssh-keys --raw
```
Returns array of key objects. Key field: `id` (used in detach/delete), `public_key` (full OpenSSH string). [verified-empirical]

Live output shows: `id`, `created_at`, `deleted_at`, `default`, `private_key` (always null), `public_key`, `user_id`.

#### `create ssh-key` — MUTATING
```bash
# From existing file:
vastai create ssh-key ~/.ssh/id_ed25519.pub

# Inline string:
vastai create ssh-key "ssh-ed25519 AAAA..."

# Generate new key pair (saved to ~/.ssh/id_ed25519):
vastai create ssh-key
```
If no argument: generates an Ed25519 key pair locally. Existing `~/.ssh/id_ed25519` is backed up as `.backup_<timestamp>`. [from-help]

#### `delete ssh-key ID` — MUTATING
```bash
vastai delete ssh-key 963097
```
Removes key from account by numeric ID. Does not affect running instances. [from-help]

#### `update ssh-key ID KEY` — MUTATING
```bash
vastai update ssh-key 963097 "ssh-ed25519 AAAA..."
```
Replaces the public key value in-place. [from-help]

#### `attach ssh INSTANCE_ID KEY` — MUTATING
```bash
# Inline string:
vastai attach ssh 12345 "ssh-ed25519 AAAA..."

# From file via subshell:
vastai attach ssh 12345 "$(cat ~/.ssh/id_ed25519.pub)"

# File path (CLI reads it):
vastai attach ssh 12345 ~/.ssh/id_ed25519.pub
```
Attaches an SSH key to a **running** instance. Key does not need to be pre-registered with the account — the raw key string is accepted. [from-help]

#### `detach ssh INSTANCE_ID SSH_KEY_ID` — MUTATING
```bash
vastai detach ssh 12345 963097
```
Detaches by **SSH key ID** (from `show ssh-keys`), NOT by key string. [from-help]

---

## Teams

### Architecture

- Teams are **separate accounts**, not sub-roles of a personal account. [from-help]
- Creating a team: you become owner; default roles (owner, manager, member) are created automatically.
- You can be a member of multiple teams.
- Team operations require keys issued under the **team** account context, not a personal key.
- Personal account keys with `rights_id=1` (full rights) **cannot** access team endpoints. [verified-empirical — show members/team-roles returned 401]

### Team Read-Only Commands (require team_read permission)

#### `show members` [READ-ONLY — requires team context]
```bash
vastai show members --raw
```
Returns 401 if called with a non-team key. [verified-empirical]

#### `show team-roles` [READ-ONLY — requires team context]
```bash
vastai show team-roles --raw
```
Returns 401 if called with a non-team key. [verified-empirical]

#### `show team-role NAME` [READ-ONLY]
```bash
vastai show team-role "manager"
```

### Team Mutating Commands (help only)

#### `create team`
```bash
# CLI uses 'create-team' (hyphenated) as the actual invocation:
vastai create-team --team-name "myteam" [--transfer-credit 25.00]
```
**Note:** The help was retrieved via `vastai create team --help` but the actual command alias is `create-team`. Optional: transfer credit from personal account to new team. [from-help]

#### `destroy team`
```bash
vastai destroy team
```
Destroys the current team account. No positional arg — operates on the team of the authenticated key. [from-help]

#### `create team-role`
```bash
vastai create team-role --name "readonly-viewer" --permissions perms.json
```
`--permissions` takes a file path to a JSON permissions object (same schema as API key permissions). [from-help]

#### `update team-role ID`
```bash
vastai update team-role 456 --name "new-name" --permissions perms.json
```
Updates role by numeric ID. [from-help]

#### `remove team-role NAME`
```bash
vastai remove team-role "readonly-viewer"
```
Takes the role **name** (string), not numeric ID. [from-help]

#### `invite member`
```bash
vastai invite member --email user@example.com --role "member"
```
Both `--email` and `--role` are required. Role must match an existing role name. [from-help]

#### `remove member ID`
```bash
vastai remove member 12345
```
Takes numeric user ID, not email. [from-help]

---

## Two-Factor Authentication (2FA)

### Safe read-only command

#### `tfa status` [READ-ONLY — safe to call]
```bash
vastai tfa status --raw
```
Returns: `tfa_enabled`, `methods[]`, `backup_codes_remaining`, `new_method_authorized`. [verified-empirical]

Sample output (2FA not enabled):
```json
{
  "backup_codes_remaining": 0,
  "methods": [],
  "new_method_authorized": false,
  "success": true,
  "tfa_enabled": false
}
```

### All other `tfa` subcommands — MUTATING (help only)

| Command | What it does |
|---------|-------------|
| `tfa totp-setup` | Generates TOTP secret + QR code; does NOT activate 2FA |
| `tfa auth-new` | **Required prerequisite** before `tfa activate`; authorizes adding a new method |
| `tfa activate CODE --secret S` | Completes 2FA setup; shows backup codes once |
| `tfa send-sms` | Initiates SMS flow; returns a secret token |
| `tfa resend-sms --secret S` | Resends SMS using same secret |
| `tfa send-email` | Initiates email flow; returns a secret token |
| `tfa login` | Completes 2FA login; used after API sets a 2FA challenge |
| `tfa update METHOD_ID` | Rename or set-primary on a method |
| `tfa delete --id-to-delete ID` | Removes a 2FA method; requires live 2FA verification |
| `tfa regen-codes` | Regenerates backup codes; **invalidates all existing codes** |

**Important gotchas:**
- `vastai tfa --help` is invalid syntax and errors. Always use `vastai tfa <subcmd> --help`. [verified-empirical]
- `tfa activate` requires running `tfa auth-new` first (authorization window). [from-help]
- Backup codes are shown **only once** at initial 2FA activation and at `regen-codes`. [from-help]
- `tfa delete` without `--id-to-delete` deletes whichever method you authenticate with — dangerous if you have one method. [from-help]

---

## Subaccounts

`show subaccounts --raw` returned a 400 error:
```json
{"error": true, "status_code": 400, "msg": "owner: Extra inputs are not permitted"}
```
This likely means no subaccounts exist on this personal account, or the endpoint requires a team context. [verified-empirical]

---

## Gotchas & Safety Notes

1. **Key material is never retrievable after creation.** `show api-keys` always returns `key: null`. Save keys at creation time. [verified-empirical]
2. **Personal account keys cannot access team endpoints**, even with `rights_id=1`. The `team_read` / `team_write` permission groups only apply to team-context keys. [verified-empirical]
3. **`create team` vs `create-team`**: The CLI help is reached via `vastai create team --help`, but the actual command token appears to be `create-team` (hyphenated). Verify with `--explain` flag. [from-help]
4. **`remove team-role` takes a name, not an ID**, unlike most other delete-style commands. [from-help]
5. **`reset api-key` resets the PRIMARY key** (the original account credential), not just a named key. This is irreversible without visiting the console. [from-help]
6. **SSH `attach ssh` accepts a raw key string** — the key does not need to be pre-registered. But `detach ssh` requires the **numeric ssh_key_id** from `show ssh-keys`. [from-help]
7. **`tfa regen-codes` invalidates all existing backup codes immediately.** [from-help]
8. **`show subaccounts` errors on this account** with a 400. May be a team-only feature or require existing subaccounts. [verified-empirical]

---

## Quick Reference: Least-Privilege Keys for Automation

### MCP/agent key (instance lifecycle only, no billing)
```json
{
  "api": {
    "misc": {},
    "user_read": {},
    "instance_read": {},
    "instance_write": {}
  }
}
```
```bash
vastai create api-key --name "mcp-readonly-agent" --permission_file perms.json
```

### Read-only monitoring key
```json
{
  "api": {
    "instance_read": {},
    "user_read": {},
    "misc": {}
  }
}
```

### CI/CD key (search + spin up + destroy, no billing changes)
```json
{
  "api": {
    "misc": {},
    "user_read": {},
    "instance_read": {},
    "instance_write": {},
    "billing_read": {}
  }
}
```

---

## Related Documentation

- Permissions reference: https://docs.vast.ai/api-reference/permissions-and-authorization.md
- API keys management: https://console.vast.ai/manage-keys/
- Teams quickstart: https://vast.ai/docs/teams-quickstart
- OpenAPI spec: https://docs.vast.ai/api-reference/openapi.json
