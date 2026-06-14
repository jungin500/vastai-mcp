# Billing & Account — Vast.ai MCP Reference

> Canonical billing command: `vastai show invoices-v1` (`show invoices` is **DEPRECATED**).
> This account is **credit-only** (`billing_creditonly: 1`). No on-demand card charges are made — all spending draws from the pre-purchased credit balance.

---

## Overview

Vast.ai billing revolves around two concepts:

- **Credit** (`credit`) — pre-purchased funds held on the platform (this account's primary balance).
- **Balance** (`balance`) — legacy cash/card balance; `0` on this account.

Charges (GPU time, storage, serverless) are deducted from `credit` in real time. Top-ups arrive as stripe/bitpay/etc invoices and add to `credit`.

---

## Budget / Burn-rate / Time-to-empty

| Field | Source command | What it tells you |
|-------|---------------|-------------------|
| `credit` | `show user --raw` | **Current available budget** (USD). This is the number to watch. [verified-empirical] |
| `balance` | `show user --raw` | Legacy balance; always `0` on credit-only accounts. [verified-empirical] |
| `balance_referrals` | `show user --raw` | Referral credit balance. [verified-empirical] |
| `total_spend` | `show user --raw` | Cumulative lifetime spend (negative = money out). [verified-empirical] |
| Charge rows in `results[]` | `show invoices-v1 --charges --raw` | Per-period burn — sum `amount` across a window to compute burn rate. [verified-empirical] |

**To compute burn rate:** run `show invoices-v1 --charges --raw -s <start> -e <end>` and sum all `amount` values, divide by the window duration. Multiply by period to get **time-to-empty** = `credit / hourly_burn_rate`.

**Current snapshot (as of query, 2026-06-13):**

- `credit`: $10.3357 [verified-empirical]
- `balance`: $0 (credit-only, expected) [verified-empirical]
- `billing_creditonly`: 1 (no auto-card charging) [verified-empirical]
- `got_signup_credit`: 0 (no signup credit received) [verified-empirical]
- Active charges in last 7 days: 0 (no running instances) [verified-empirical]

---

## Commands

### `vastai show user --raw`

Shows full account state including all balance/credit/billing fields. Does **not** expose the API key value.

**Key billing fields:**

| Field | Type | Description |
|-------|------|-------------|
| `credit` | float | Pre-purchased credit remaining (USD). Primary budget figure. [verified-empirical] |
| `balance` | int/float | Legacy cash balance. Zero on credit-only accounts. [verified-empirical] |
| `balance_referrals` | float | Referral credit earned. [verified-empirical] |
| `balance_threshold` | float | Low-balance alert threshold (default $5.00). [verified-empirical] |
| `balance_threshold_enabled` | bool | Whether low-balance alert is active. [verified-empirical] |
| `autobill_threshold` | float/null | Auto-topup trigger threshold. null = disabled. [verified-empirical] |
| `autobill_amount` | float/null | Auto-topup amount when threshold hit. null = disabled. [verified-empirical] |
| `billing_creditonly` | int | 1 = credit-only mode (no card auto-charge for usage). [verified-empirical] |
| `billed_expected` | float | Accumulated charges not yet reconciled (in-flight). [verified-empirical] |
| `billed_verified` | float | Verified/reconciled charges total. [verified-empirical] |
| `paid_expected` | float | Expected payments not yet confirmed. [verified-empirical] |
| `paid_verified` | float | Confirmed payments total. [verified-empirical] |
| `got_signup_credit` | int | 1 if signup bonus credit was applied; 0 otherwise. [verified-empirical] |
| `total_spend` | float | Lifetime cumulative spend (negative = outflows). [verified-empirical] |
| `has_billing` | bool | True if account has billing configured. [verified-empirical] |
| `can_pay` | bool | True if account can currently process payments. [verified-empirical] |
| `last4` | str/null | Last 4 digits of saved card. null = no card saved. [verified-empirical] |

**Note:** `billed_expected` and `billed_verified` reflect instance/volume charge accounting; both are `0.0` when no instances have run in the current reconciliation window. `total_spend` is the reliable lifetime figure. [verified-empirical]

**Example:**
```bash
vastai show user --raw | python3 -c "import sys,json; u=json.load(sys.stdin); print(f'Credit: \${u[\"credit\"]:.4f}')"
```

---

### `vastai show invoices-v1 --raw`

**Canonical billing history command.** `show invoices` (no `-v1`) is deprecated — always use `invoices-v1`.

Requires exactly one of `--charges` or `--invoices` (mutually exclusive; omitting both raises an error). [verified-empirical]

**Flags:**

| Flag | Description |
|------|-------------|
| `-c / --charges` | Show usage charges (instances, volumes, serverless). Required or use `--invoices`. [from-help] |
| `-i / --invoices` | Show payment invoices (stripe, bitpay, transfers, etc.). [from-help] |
| `-ct / --charge-type` | Filter charges: `i` or `instance`, `v` or `volume`, `s` or `serverless`. [from-help] |
| `-it / --invoice-type` | Filter invoices: `transfers`, `stripe`, `bitpay`, `coinbase`, `crypto.com`, `reserved`, `payout_paypal`, `payout_wise`. [from-help] |
| `-s / --start-date` | Start date (YYYY-MM-DD or Unix timestamp). [from-help] |
| `-e / --end-date` | End date (YYYY-MM-DD or Unix timestamp). [from-help] |
| `-l / --limit` | Results per page (default 20, max 100). [from-help] |
| `-t / --next-token` | Pagination token from previous response's `next_token`. [from-help] |
| `--latest-first` | Sort newest first. [from-help] |
| `-f / --format` | Output format: `table` (default) or `tree`. Applies to human-readable output only. [from-help] |
| `-v / --verbose` | Full charge details + invoice metadata (tree view only). [from-help] |

**Default window:** 7-day period ending today (if no `--start-date`/`--end-date` given). [from-help]

**Response envelope (`--charges`):**
```json
{
  "count": <int>,          // items in this page
  "next_token": <str|null>, // pass to --next-token for next page; null = last page
  "results": [...],         // charge/invoice objects
  "success": true,
  "total": <int>            // total matching records (across all pages)
}
```

**Charge object fields:**
```
amount        float   Cost in USD (positive = charge to you)
description   string  Human-readable charge description
start         float   Unix timestamp charge period start
end           float   Unix timestamp charge period end
type          string  Charge type ("instance", "volume", "serverless")
items         array   Line items (detailed breakdown)
metadata      object  Additional context (instance id, etc.)
```

**Invoice object fields (--invoices):**
```
amount        float   Payment amount (negative = credit added to account)
description   string  E.g. "Manual Billing from VISA ...XXXX"
start/end     float   Unix timestamps
source        string  Payment source: "stripe", "bitpay", etc.
type          string  "credit"
metadata      object  invoice_id, last4, network, service, transfer_group
```

**Pagination note:** When paginating, all filter flags (`--start-date`, `--end-date`, `--charge-type`, etc.) MUST match the initial request or results will be incorrect. [from-help]

**Examples:**
```bash
# All charges in a date range (burn-rate analysis)
vastai show invoices-v1 --charges --raw -s 2026-06-01 -e 2026-06-13 -l 100

# Latest payment invoices
vastai show invoices-v1 --invoices --raw --latest-first -l 5

# Instance charges only, tree view with details
vastai show invoices-v1 --charges --raw -ct instance -f tree -v
```

---

### `vastai show earnings --raw`

For **host** accounts (those renting out machines). Shows host-side revenue breakdown.

**Key fields:**
```
current.credit   float   Current credit balance (mirrors show user credit)
current.balance  float   Current balance
current.total    float   Total earnings this period
per_day          array   Daily earnings breakdown (empty if no hosting)
per_machine      array   Per-machine earnings (empty if no hosting)
summary.*        floats  Aggregates: total_gpu, total_stor, total_bwd, total_bwu, total_sla
sday / eday      int     Start/end day (days since epoch) of the report window
```

This account has no hosting activity; `per_day` and `per_machine` are empty. [verified-empirical]

**Flags:** `-s / --start_date`, `-e / --end_date`, `-m / --machine_id`

---

### `vastai show subaccounts --raw`

Lists child accounts under this account. Returns `400 "owner: Extra inputs are not permitted"` on this account — likely a client-type account without subaccount support, or a CLI version mismatch. [verified-empirical]

---

### `vastai show ipaddrs --raw`

Returns the full login IP history for the account. No filtering or pagination flags. [from-help]

**Fields per entry:** `id`, `ip`, `user_agent`, `first_seen` (Unix timestamp), `first_location` (API endpoint of first request from this IP), `user_id`. [verified-empirical]

---

### `vastai show audit-logs --raw`

Full action history for the account — all API calls (instance create/destroy, payments, key management, etc.). No filtering or pagination flags. [from-help]

**Fields per entry:**
```
id           int     Log entry ID
created_at   float   Unix timestamp
api_route    string  Internal route name, e.g. "api.instance_DELETE", "api.credit.pay_POST"
args         object  Route-specific arguments (instance_id, contract_id, etc.)
ip_address   string  IP that made the call
api_key_id   int     Key ID used (0 = browser session / OAuth)
user_id      int     Account ID
```

Useful for auditing past spend events (`api.credit.pay_POST`) and instance lifecycle (`api.ask_PUT` = create, `api.instance_DELETE` = destroy). [verified-empirical]

---

### `vastai show scheduled-jobs --raw`

Lists scheduled execution jobs (`vastai execute <id> "cmd" --schedule DAILY`). Returns `[]` array when no jobs exist. [verified-empirical]

---

### `vastai show env-vars --raw`

Lists user-level environment variables (auto-injected into new instances). Returns `{}` when none exist. Values are hidden by default; use `--show-values` to reveal them (CAUTION: may expose secrets). [verified-empirical]

---

### `vastai show deposit <id>` (read-only; requires instance ID)

Shows prepaid deposit info for a reserved instance. Requires an active reserved instance ID as a positional argument. [from-help]

---

## Mutating Commands (HELP ONLY — do not execute)

### `vastai transfer credit`

Transfers credit to another account by email or ID. **Irreversible.** Prompts for confirmation unless `--skip` is passed.

```
vastai transfer credit --recipient user@example.com --amount 25.50
```

### `vastai set user --file FILE`

Updates account settings from a JSON file. Settable billing-related fields:
- `balance_threshold`, `balance_threshold_enabled` — low-balance alert
- `autobill_threshold` — auto-topup threshold
- `billaddress_*` — billing address fields

### `vastai create subaccount`

Creates a child account. Types: `host` or `client`.

### `vastai create env-var <name> <value>`

Creates a user-level env var injected into all new instances.

### `vastai update env-var <name> <value>`

Updates an existing env var value.

### `vastai delete env-var <name>`

Deletes a user-level env var.

### `vastai delete scheduled-job <id>`

Removes a scheduled execution job by ID.

---

## Gotchas

1. **`show invoices-v1` requires `--charges` or `--invoices`** — omitting both causes a hard error (`error: one of the arguments -i/--invoices -c/--charges is required`). The old `show invoices` (no flags required) is deprecated. [verified-empirical]

2. **Credit-only accounts have `balance = 0` always** — the spendable budget is `credit`, not `balance`. Treat `credit` as the single source of truth for available funds. [verified-empirical]

3. **`show subaccounts --raw` returns 400** on this account — appears to reject the `owner` parameter the CLI sends internally. May be a client-account restriction or a CLI bug for accounts without subaccounts. [verified-empirical]

4. **`billed_expected` / `billed_verified` are `0` when idle** — these reflect real-time accruing charges. They reset after reconciliation; `total_spend` is the durable cumulative figure. [verified-empirical]

5. **`show audit-logs` and `show ipaddrs` return the full unfiltered history** — no date range or limit flags exist. For large accounts, these calls may be slow or return large payloads. [from-help]

6. **Default invoice window is 7 days ending today** — always pass explicit `--start-date`/`--end-date` for burn-rate calculations to avoid window drift. [from-help]

7. **Pagination requires exact flag matching** — when using `--next-token` to page through results, all filter flags on subsequent calls MUST be identical to the first call. [from-help]

8. **`got_signup_credit` = 0** on this account — no signup credit was applied. If non-zero, it represents a one-time promotional credit that should not be counted toward recurring budget. [verified-empirical]
