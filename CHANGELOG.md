# Changelog — vastai-mcp

A local **MCP server + agent docs** for renting and managing Vast.ai GPU instances safely from Claude (or any MCP client).

---

## v1.14.1 — 2026-11-14 — fresh verifier's rejection of v1.14 (docs/reviews/v1.14-range-review-r1.md) fixed
Fixer ln-vastai-fix-r4.
- 🔒 S4 (major): `run_remote` stdout/stderr and `get_logs` output are cut to the tail FIRST (window = kept size + 4096 chars, so a secret at the edge is still masked whole), then masked, then cut to the kept size (64 KiB for run_remote, 4000 for get_logs, unchanged). New `stderr_truncated`/`stderr_total_chars`, `logs_truncated`/`logs_total_chars`. URL userinfo/query masking is a linear scanner (`_mask_urls`) instead of regexes that rescanned from every `://` (80 000 chars of `://x`: 28 s → ~0.01 s); the JWT shape needs no class char before `eyJ` (was quadratic on `eyJ-eyJ-…`). 1 MB of hostile output now returns in well under 1 s.
- 🔒 Over-masking (minor): `-p <port spec>` (`-p 8080:80`, `-p 127.0.0.1:8080:80/tcp`, `-p 5`) is kept; any other `-p` value and every `--password` value are still masked. A URL query param is kept only when its name is not secret- or identity-like (token, key, secret, pass, pwd, auth, sig, cred, session, code, jwt, bearer, user, login, email, account, u, uid) AND its value is a 1-12 digit number or boolean (`?b=1`, `?page=2`); every other value (e.g. `?q=qs999`, `?b=QV8`) and a part with no `=` stay masked. Trade-off: a purely numeric `-p` value of up to 5 digits (a port shape) is not treated as a password.
- 🧪 E5: watchdog checks that a ledger create line written with string id "8"/"9" is found for int id 8/9 (fails if `_ledger_creates` stops keying by `_norm_id`).
- 🧪 `test_offline.py` 515 PASS, `test_watchdog.py` 70 PASS, stub `vastai` called 0 times. New checks fail on 533190e (see FIX-r2.md).

## v1.14 — 2026-11-14 — range review r1 (6a06145..6581e80) fixes
Reviewers ln-vastai-review-money-r1 / -sec-r1 / -exec-r1; lead's classification JUDGE-r1.md. DECISION (M4) and DEFERRED items untouched.
- 💰 X1 (major): the price cap uses the HIGHER of `dph_base + storage_cost*disk/730` (only when both are finite numbers) and a valid `dph_total`; a missing `storage_cost` no longer counts as free (0.01 base vs 0.9 total was created under a 0.50 cap). Neither valid → refused.
- 💰 M3 (major): `create_instance` counts this checkout's own ledger `create` lines (and `create_failed` lines not refused by Vast) from the last 10 min that the list does not show yet toward `max_concurrent`, the account ceiling and the burn (`PENDING_CREATE_WINDOW_S`). A lagging list right after a create no longer admits a second rent.
- 💰 M2/M7: an unknown create outcome returns `created: null`, `outcome: "unknown"`, `outcome_certain: false` (was `created: false`); a Vast refusal adds `outcome: "refused_by_vast"`. A create body that is not a dict with `success: true` and an instance id goes through the settle/re-list path (ledger `create_failed`, `outcome` field) instead of raising.
- 🔒 S1 (major): masking covers `Authorization: Basic|Bearer|Token|Digest|Negotiate <value>` (the credential, not just the scheme), `-p X` / `--password X|=X`, and bare `ghp_/gho_/ghu_/ghs_/ghr_`, `github_pat_`, `hf_`, `sk-` and JWT shapes.
- 🔒 S2 (major): ssh to rented hosts runs with `-F /dev/null -o IdentitiesOnly=yes -o ForwardAgent=no -o ClearAllForwardings=yes -o PermitLocalCommand=no -o ForwardX11=no`.
- 🔒 S3: the create lock and the watchdog log, alert, heartbeat, fails, seen and lock files are 0600 (also when they existed).
- 🔒 S4/E7: `get_logs` output and `run_remote` stdout/stderr are masked; `run_remote` stdout keeps the last 64 KiB (`stdout_truncated`, `stdout_total_chars`); the create-failure error text is masked.
- 🧱 E4/E5: ids are normalised by `_norm_id` (int or 1-18 digit string; floats/bools are no id): `_same_id` no longer matches 1.9 or True to 1, and the watchdog destroys an `mcp-` instance listed with a string id.
- 📝 M9: `budget_status` no longer says "unlimited — nothing is running" while non-running instances exist (they bill storage); new `non_running_instances`.
- 📝 S7: `e2e/mcp.json` drops the stale `VASTAI_MCP_LABEL_PREFIX` (the prefix is fixed in code).
- 🧪 `test_offline.py` 463 PASS (R1-* checks), `test_watchdog.py` 68 PASS; every R1 item has a check that fails on 875fff2 (see FIX-r1.md). Updated existing checks: unknown outcome `created is None`, get_logs masked, watchdog accepts id "1", tests that run several creates reset the ledger.

## v1.13.1 — 2026-11-12 — review r1 of v1.13: a failed create is never "refused" on one re-list; hints per status; lookup errors surfaced

- 🧱 money F1 (major): the vastai CLI retries the create PUT on 429/502/503/504 and timeouts (vastai 1.0.13 `api/client.py:24`, `:102-137`), so a final 4xx can hide an earlier attempt that rented. After a failed create the server now re-lists `SETTLE_RELISTS`=4 times, `SETTLE_GAP_S`=4 s apart, under the create lock. `refused_by_vast: true` (now with `outcome_certain: false`, worded "most likely refused") only for a final 400/403/404/410/422 AND four successful empty re-lists; 401, 408, 409, 425, 429, 5xx, timeouts or any failed re-list stay "create outcome unknown". Every failure text says the empty re-list is NOT proof that nothing was rented, and every hint starts "call list_instances before ANY retry". A create is still never retried.
- 🧱 money F2 / evidence F3: hints by final status (401 API key, 403 forbidden, 429 rate-limited, 404/410 offer gone, 400/422 request rejected, 5xx server error, other: see the ledger).
- 🧱 money F3: `_lookup_offer` returns `(offer, why)`; an API error in either query is returned as "lookup failed: … Vast API error N: msg" instead of "not found among rentable offers".
- 🧱 money F4: a row counts as rentable only with `rentable: true` AND `rented: false` (a missing flag is not rentable, both queries); a non-numeric row id is skipped, never raised; cached offers carry a time and are used by create only for `OFFER_CACHE_MAX_AGE_S`=300 s, after which the offer is looked up again.
- 🧱 money F5: `_is_num` catches OverflowError (an int ≥ 2**1024 was a tool error); `min_inet_down` is capped at 100000 Mbit/s; query values are plain decimals, never exponents (`_query_num`).
- 🔒 money F6 / evidence F5(d): `_mask_full` uses unbounded value patterns, so a secret longer than 512 chars (e.g. inside an `--onstart-cmd` body) is masked whole; the ledger is created and kept at mode 0600.
- ⏱️ money F7: one budget for the whole `create_instance` call (`CREATE_DEADLINE_S` 55 s). The id lookup gets ≤ 10 s (both queries share it, one attempt each), the guard list and balance run against a deadline that leaves `CREATE_RESERVE_S` 38 s for the create (timeout 20 s) and the settle window; if less is left, the call is refused and the create is NOT attempted.
- 📝 evidence F1 (major): the v1.13 review record claimed Hearth's three ids "now show rentable false"; at review time 48386187 was rentable. Offer states change minute to minute; the record now gives the dated observation instead.
- 📝 evidence F2: "60 of 60 vs 19" had no recorded command; replaced with the r1 re-check (31/31 vs 13/31, command named in v1.13 below).
- 📝 evidence F6: README and docs/MCP-DESIGN.md document `min_inet_down` and the inet fields.
- 🧪 evidence F4 and per-fix tests: `test_offline.py` 405 checks (V7 fallback `--limit 10000`/`--storage`; V9 missing flags, odd ids, cache age; V10 lookup errors; V11 huge ints, no exponents; V12 401/403/429/404/410/400/422/409/408/500/503/timeout, late instance on the 3rd re-list, failed re-list; V13 budget; V14 >512-char masking, ledger 0600; V15 plain RuntimeError, null msg, status 0). `test_watchdog.py` all pass.

## v1.13 — 2026-11-12 — create failures logged in full, Vast refusals named, offer lookup by ask id, inet fields and filter

Reported by Hearth (ledger `docs/ledger/rentals.md`, 2026-11-11 A2): two offer ids refused as "not in its rentable lookup", one create "outcome unknown (stdout is not JSON: (no output) … exit 0)".

- ✅ Fail-closed part was already in v1.12.1: an unknown create outcome re-lists by label under the create lock and returns `created: false`; a create is never retried. The `--disk ` with no value in the message was the 80-char cap of `_cmd_text`, not a missing argument (the argv carries `--disk <n>`).
- 🔎 Cause of "exit 0, no output" (read from vastai 1.0.13 `cli/main.py`): on a `requests.HTTPError` the CLI, under `--raw`, prints `{"error": true, "status_code": N, "msg": ...}` to **stderr** and exits **0** with empty stdout. v1.12.1 read only stdout, so the API's own reason was dropped. Measured read-only: `search offers --new` returned a 400 that way (rc 0, 0 bytes stdout). `_vastai_json` now parses that stderr object and raises with `api_status`/`api_msg`; other exit-0 non-JSON errors now include the stderr summary.
- 🧱 `create_instance`: on any create failure the ledger gets a `create_failed` line with the FULL argv (masked, no length cap), rc, stderr summary, API status/msg and the re-list result. If the API answered **4xx** and the re-list shows no instance with the label, the result is `refused_by_vast: true` with the status and message (not "unknown"). 5xx, timeouts and no-error cases stay "create outcome unknown". Every failure text says whether the re-list found nothing (or failed) and that no retry was made.
- 🔎 Lookup misses (measured 2026-11-12): `search offers` returns one bundled row per machine and GPU count, and which ask represents a machine changes between identical calls (same RTX 3090 query twice: 34 of 65 ids shared). The v1.12 `-n rentable=true --limit 10000` scan (2099 rows) held 26 of 65 current 3090 ids. Not a row cap (`--limit 100000` gave 2094), not default filters (`verified=any`, `external=any` same), not `--storage`.
- 🧱 `_lookup_offer` now asks for the id first with `-n ask_contract_id=<id>` (the CLI warns "Unrecognized field" and still sends it; it returns exactly that ask with `rentable`/`rented`), then falls back to the scan. `rentable: false` or `rented: true` -> not rentable. Price still comes only from the API. Read-only re-check by the r1 evidence review (2026-11-12, 31 fresh RTX 3090 1-GPU ids from a `--limit 100` search): the id lookup priced 31 of 31, identical to the search row; the old `-n rentable=true --limit 10000 --storage 60` scan held 13 of 31. Ids churn per call, so these counts are a dated sample, not a rate.
- ➕ `search_offers`: each row has `inet_down`, `inet_up` (Mbit/s) and `inet_down_cost`, `inet_up_cost` ($/GB); `min_inet_down` (Mbit/s) adds `inet_down>=N` to the CLI query (invalid values refused).
- 🧪 `test_offline.py` 351 checks (V1–V8). `test_watchdog.py` unchanged, all pass (the exception type in its log stays `RuntimeError`).

## v1.12.1 — 2026-11-09 — instance list fails closed on short, inconsistent or changed listings (review r1 of v1.12)

- 🧱 A listing is complete only when its length equals the last page's `total_instances` (now required, an int) and every page's `instances_found` equals its length. A short or empty `success:true` list, or the same `id` on two pages, re-runs the whole listing once (rows can move during paging), then raises. `next_token: ""` is treated as the end; the count check guards it.
- 🧱 Every element must be a dict with `id`, `label`, `actual_status`, `dph_total` present (values may be null); a non-dict or a missing key raises. `list_instances` no longer returns "unparsed" rows for non-dict entries; it returns an error row. `start_date` is not required (a missing one falls back to the ledger / first-seen age).
- ⚠️ The v1 per-instance field set is still unconfirmed on a real, non-empty account (the live capture was empty). The v1.12 note "per the schema in `raw-captures/`" overstated this. The key check makes a change fail loudly instead of silently disabling the watchdog.
- 🪵 Errors put the cause first and the command last, with `--next-token` replaced by `<token>` and the command capped at 80 chars, so the 600-char ledger cap never cuts the exception. Exit 0 with non-JSON stdout (e.g. `failed: 401 unauthorized`) now names the masked text. The watchdog masks `{e}` for every exception type.
- ⏱️ The whole listing has a deadline: `LIST_DEADLINE_S` 45 s for the MCP tools, 120 s for the watchdog.
- 🧪 `test_offline.py` 330 checks (U5: empty/short listing, instances_found mismatch, missing total, mid-paging retry, missing label/actual_status, non-dict, duplicate id, `""` token, page-2 failure, token-free message, cause inside 600 chars, exit-0 non-JSON, deadline, destroy on page-2 failure). `test_watchdog.py` 57 (H: page-2 failure exits 2 with no destroy, masked).

## v1.12 — 2026-11-09 — instance list on `show instances-v1`, failure cause logged

From 15:50 to 19:53 KST the watchdog failed 25 runs in a row with "could not list instances". The cause was a Vast.ai API/network outage, not a CLI change. The log showed only the DEPRECATED notice and the word "Traceback", never the exception. Agreed by the Master, 2026-11-09.

- 📄 `_instances_list` uses only `vastai show instances-v1 --raw`, with no fallback to the deprecated `show instances`. It follows `next_token` with `--next-token` for at most `INSTANCES_PAGE_CAP` (40) pages; more pages, or a repeated token, is an error, never a short list. Instance objects pass through unchanged: per the schema in `raw-captures/`, they are the `show instance` objects (`label`, `dph_total`, `actual_status`, `status_msg`, ...).
- 🧱 A page is accepted only when it is a dict with `success` exactly `true`, `instances` a list, and `next_token` null or a non-empty string. Everything else is an error, including a bare list or the old `results`/`data` wrappers (keeps the v1.11.3 rule).
- 🔇 On exit 0 with parseable stdout, stderr (the DEPRECATED notice, warnings) is ignored.
- 🪵 A CLI failure keeps the first AND the last non-empty line (`... last: <exception>`), each one masked by `_mask_msg`. The watchdog logs `<ExceptionType>: <message>` on one line (cap 900 chars; 600 in the ledger).
- 🧪 `test_offline.py` 311 checks (U1–U4 new: pagination, page cap, repeated token, success=false/missing/"true", bare list, non-list, bad token, unparseable stdout, stderr noise, last line masked). Every instance-list mock now returns the v1 envelope. `test_watchdog.py` 56 (G: one-line log with the last traceback line, masked). Before the fix, G and the offline suite fail.
- ⚠️ This takes effect only after JungIn reloads the running MCP server and the watchdog launch agent `dev.dailylime.vastai-watchdog` (OI-10). The live account had 0 instances, so the per-instance v1 fields are confirmed from the schema capture only, not from a live non-empty page.

## v1.11.3 — 2026-11-06 — slot review round 3

- 🧱 NEW-1: a successful instance-list call whose body is not a list (nor the `instances`/`results`/`data` wrapper holding one) is an error, never an empty account. `create_instance` refuses ("could not verify running instances"); `list_instances` and `budget_status` report the error.
- ⏱️ NEW-2: `status_msg` is cut to 512 characters with a `[truncated]` marker BEFORE any regex; the masking patterns are literal-anchored with bounded quantifiers (64k letters + a token: from 25.9 s to under 0.2 s).
- 🙈 NEW-3: masked case-insensitively: the value after token, api[-_]?key, key, secret, passw(or)?d, authorization or bearer followed by `=` or `:` (optional quotes/spaces, JSON form included), a bare `Bearer x`, URL userinfo (`ssh://user:pw@host`) and URL query strings. Over-masking is accepted.
- 🧩 NEW-4: `list_instances` and `instance_details` no longer crash on a string `dph_total` or a non-dict list entry: the row stays, unknown fields are null, marked `unparsed`.
- 🧪 `test_offline.py` 294 checks (T1–T4, 33 new; 28 fail on v1.11.2), `test_watchdog.py` 55.

## v1.11.2 — 2026-11-06 — slot review round 2

- 💸 B1/B2: in the account-wide burn sum an instance whose `dph_total` is missing, null, non-numeric, NaN, infinite or negative counts at `max_dph` (the per-GPU cap), not $0 or its raw value. A negative price can no longer cancel a real one.
- 🔢 A1: every entry of the instance list counts toward the account-wide ceiling, dict or not.
- 🙈 C1: `status_msg` (creation_status, wait_for_running) masks any URL query string and any `token=`, `key=`, `password=` value, for own instances too (other consumers' stays withheld).
- 🏷️ D1: the label suffix given to `create_instance` is at most 48 characters, refused with the reason.
- 🧪 `test_offline.py` +16 checks (R1–R4 of v1.11.2; 8 fail on v1.11.1).

## v1.11.1 — 2026-11-06 — slot review round 1

- 🧱 Account-wide ceiling: `create_instance` refuses when the account already lists `ACCOUNT_MAX_INSTANCES` (= number of consumers, 3) instances of any label or status, so unlabelled, website-rented and legacy `mcp-<x>` instances can no longer bill beside three slots. Constant in code; `get_limits` reports `account_max_instances`. The per-consumer slot (`max_concurrent` 1, own prefix) stays.
- ⏳ Runway is account-wide: credit / (sum of `dph_total` of every listed instance + the new offer's $/h) >= `min_runway_hours` ($0.50 credit, two others at $0.30/h, new $0.30/h is refused).
- 🙈 `instance_details`, `creation_status`, `wait_for_running` and `list_instances` keep status for every instance but drop SSH endpoints / public IP / ports and the progress message (can carry urls, tokens) for any instance not this consumer's own; with no consumer, for all. Chosen over refusing so status and listing keep working.
- 🎯 Owner match is exact (`^mcp-(master|limenet|hearth)-[A-Za-z0-9._-]+$`, no whitespace/newline); `create_instance` refuses a label outside `[A-Za-z0-9._-]+`, which would otherwise escape its own slot count.
- 🧪 `test_offline.py` 245 checks (S7–S10 new; 14 of them fail on v1.11), `test_watchdog.py` 55 (E: the real `watchdog_destroy` path with only the CLI layer mocked).
- 📝 Docs: `-e VASTAI_MCP_CONSUMER=<consumer>` in the README example, `e2e/mcp.json`, selftest/smoke run lines; MCP-DESIGN guard table; AGENTS.md; README states the watchdog is installed (launchd `dev.dailylime.vastai-watchdog`) and is the only path that destroys legacy `mcp-<x>`.
- ⚠️ Known limit: the consumer identity is self-asserted through `VASTAI_MCP_CONSUMER` and the Vast API key is shared, so a lane could claim another lane's slot. The account-wide ceiling and runway bound the damage.

## v1.11 — 2026-11-06 — one slot per consumer

JungIn D4 (Hearth session): "rental slot is not single. We use our own slot. with name it mustbe separated". AEMQ-00031 (Master session): "1 slot each, 0.45 $/h (Recommended)".

- 🪪 `VASTAI_MCP_CONSUMER` = `master` | `limenet` | `hearth`, read on every call. Missing/unknown: `create_instance`, `run_remote`, `gpu_telemetry`, `get_logs`, `destroy_instance` refuse before any API call; `get_limits` reports `consumer_problem`.
- 🏷️ Labels `mcp-<consumer>-<label>`; `max_concurrent` (still 1, config unchanged) counts only the consumer's own prefix. Create lock and no-retry + label lookup unchanged.
- 🔒 Acting tools refuse another consumer's instance naming the owner (`owner` field); legacy `mcp-<x>` (no known consumer) counts toward no slot and is refused by every consumer.
- 📋 `list_instances` rows carry `owner` (consumer or null).
- 🛡️ Watchdog calls the new `server.watchdog_destroy` (any `mcp-` label, every consumer and legacy, no consumer env needed) instead of the consumer-gated tool.
- 🧪 `test_offline.py` 226 checks (S1–S6), `test_watchdog.py` 53 (V11: mcp-hearth-/limenet-/master-/legacy past lifetime destroyed).
- ⚠️ Each MCP registration must add `VASTAI_MCP_CONSUMER` before reconnecting, or it refuses every acting tool.

## v1.10.1 — 2026-11-06 — watchdog review round 1

- 🛠️ launchd PATH: `scripts/install-watchdog.sh` resolves `command -v vastai`, refuses without it, and writes `EnvironmentVariables` PATH (that dir + `/usr/bin:/bin:/usr/sbin:/sbin`). The watchdog itself fails the run (exit 2, alert after 3) when `vastai` is not on PATH.
- 🚨 Visibility: `state/watchdog.alert` (one JSON line per problem: `ts`, `kind`, `instance_id`; kinds `consecutive_failures` (≥3), `destroy_failed`, `no_age`, `bad_start_date`, `age_disagreement`, `invalid_id`), `state/watchdog.heartbeat` every run, every kept id named with its reason in `watchdog.log`.
- 📏 `start_date` bounds: after 2020-01-01, ≤ now+60 s, ≥ ledger create ts − 5 min; bool/non-int/non-positive ids rejected. API vs ledger age gap > 10 min → the older (ledger) age wins, logged (a stop/start reset must not make an instance young).
- 🕰️ `start_date` in seconds, ms (by magnitude) or ISO 8601; no age at all → first-seen time in `state/watchdog-seen.json` + alert.
- 📝 Invalid config logs `config invalid …, using 180`.
- 🧰 Installer: plist rendered by `scripts/launchd/render_plist.py` (plistlib, XML-escaped, no sed), linted in a temp file before bootout; refuses a repo directly in `$HOME`; `--render <out>` for tests. New `scripts/test-install-watchdog.sh` (11 checks, never calls launchctl).
- 🧪 `test_watchdog.py` 17 → 48 checks. Fixture change: `cre()` writes a ledger `ts` only when given (the old default ts=now with a start 61 min earlier is the inconsistent input the new bound rejects); "one log line per run" now counts `run:` lines (kept lines are logged too).

## v1.10 — 2026-11-06 — Mac-side watchdog (JungIn LNTQ-00016 round 2)

- 🛡️ New `mcp-server/watchdog.py`: destroy-only, run by launchd every 10 min; destroys `mcp-` instances past their lifetime through `destroy_instance`. Lifetime from the ledger create line, else config; age from API `start_date`, else ledger ts. Ledger `watchdog_destroy`/`watchdog_failed`, `state/watchdog.log`, lock against overlap, `--dry-run`, exit 2 on API failure.
- 🧪 `mcp-server/test_watchdog.py` (mocks only, 17 checks).
- 🔧 `scripts/launchd/dev.dailylime.vastai-watchdog.plist` + `scripts/install-watchdog.sh` (idempotent, `--uninstall`). Not installed by this change.

## v1.9.2 — 2026-11-06 — Verifier round 1 fixes

- 🛡️ `destroy_instance` has ONE 50 s wall-clock deadline for the whole call (first list, destroy CLI, re-lists). Each CLI call gets `min(remaining, 10)` s; no re-list starts after the deadline. Unconfirmed: `destroyed: false`, reason "could not confirm within 50 s", `destroy_failed` ledger line. Before, 15 s calls could take 75–80 s (fake-clock tests, new `(R5)` checks).
- 📝 Correction: the v1.9.1 entry (and AGENTS.md / MCP-DESIGN.md / SELF-HALT-LIVE-TEST.md) described the onstart `kill -9 1` timer as a working self-stop or auto-destroy. That was wrong: the 2026-11-05 Docker test showed it does not stop the container. Wording fixed; the v1.9.1 history below is left as written.

---

## v1.9.1 — 2026-11-05 — Review round 1 fixes

- 🔒 `get_logs` gets the same label gate as `run_remote`: one `show instance`, then refused unless the label starts with `mcp-` (logs can hold env dumps and tokens).
- 🛡️ `destroy_instance` reports `destroyed: true` only after a re-list shows the instance gone (up to 3 re-lists, bounded to stay under the client's ~60 s); a CLI exit 0 with an error text (e.g. `failed: 401`) is not success. The ledger gets `destroy` only on a confirmed destroy, otherwise `destroy_failed` with the reason.
- 🛡️ `run_remote`, `gpu_telemetry`, `get_logs`: a `show instance` result that is not a dict refuses cleanly (no `AttributeError`).
- 🛡️ `destroy_instance`: list entries with a missing or non-numeric id are skipped, not fatal.
- 🔒 `vastai/pytorch:@vastai-automatic-tag` dropped from `ALLOWED_IMAGES` (no recorded run shows it bash-capable); the server.py comment no longer overstates AGENTS.md §4.
- 🔒 `LABEL_PREFIX` is fixed to `mcp-` in code (no `VASTAI_MCP_LABEL_PREFIX`). The label is the whole identity: an instance named `mcp-…` by hand on the website counts as tool-rented.
- ⚠️ Self-stop timer is no longer called a money safety (result field `auto_destruct`, docstrings, README, MCP-DESIGN.md, AGENTS.md): a timer is set, but a Docker test on 2026-11-05 showed it does not stop the container; destroy by hand. The timer itself stays (LNTQ-00016, JungIn's call).
- 🧪 `test_offline.py`: get_logs gate, confirmed destroy + ledger, non-dict lookups, malformed list entries, allowlist, fixed prefix, pinned ssh arguments for `run_remote`/`gpu_telemetry`.
- ⚠️ A running MCP server keeps the old code until it is reconnected.

## v1.9 — 2026-11-05 — Tool-rented instances only; image allowlist (JungIn LNTQ-00019..21)

- 🔒 `run_remote` acts only on instances whose label starts with the tool prefix (`mcp-`); any other instance is refused (LNTQ-00019 "Only tool-rented machines").
- 🔒 `gpu_telemetry` follows the same rule: it runs `nvidia-smi` on the instance over SSH. `get_logs`, `instance_details`, `creation_status`, `wait_for_running` only read the Vast.ai API and are unchanged.
- 🔒 `create_instance` refuses any image not on `ALLOWED_IMAGES` in `server.py` (LNTQ-00020 "Allowed-image list"): `vastai/base-image:@vastai-automatic-tag` (default) and `vastai/pytorch:@vastai-automatic-tag`. The list is code, edited by JungIn; an env default image off the list refuses every create.
- 🔒 `destroy_instance` loses `force` (LNTQ-00021 "Remove force"): an unmanaged instance is refused with "destroy it on the Vast.ai website". The `forced` result and ledger field are gone.
- 🔒 An empty `LABEL_PREFIX` manages nothing (fail closed).
- 🧪 `test_offline.py`: refusal/allow cases for each tool, "no force parameter on destroy_instance", the image allowlist (incl. env default).
- ⚠️ A running MCP server keeps the old code until it is reconnected.

---

## v1.8 — 2026-11-04 — Spend-guard overrides removed (JungIn LNTQ-00017)

- 🔒 `create_instance` loses `force`: the concurrency, max $/hr and runway guards refuse unconditionally; a failed API check (instances list, balance) refuses too. The "bypassed with force=True" warnings and the `forced` result/ledger field are gone.
- 🔒 `max_lifetime_minutes` accepts only `1..max_lifetime_min`; `0`, negative or above the cap is refused, so the self-destruct timer cannot be disabled. A limits-file or env `max_lifetime_min` below 1 (or non-integer) is invalid and falls back to the built-in 180.
- 🔒 `set_limits` tool deleted; `get_limits` stays, read-only. Every refusal now says: limits are set by JungIn in the limits file; ask the lead. `destroy_instance(force=)` (unmanaged labels) is unchanged.
- 🧪 `test_offline.py` covers all of the above.
- 🔒 (review round 1) The concurrency guard counts EVERY instance the API lists, whatever its status (None, scheduling, exited, stopped, offline too).
- 🔒 `create_instance` holds an exclusive `flock` on `state/.create.lock` from the concurrency check through the create call and ledger write; if it cannot be taken within ~10 s the create is refused. 4 parallel creates with max_concurrent=1 produce exactly 1.
- 🔒 Limits are validated fail-closed: max_concurrent int 1..4, max_dph >0 and <=5, min_runway_hours 0..1000, max_lifetime_min int 1..1440; bool, NaN, inf rejected. An unparseable config or any invalid config/env value refuses creates naming the key and shows in `get_limits` under `problems`; no silent fallback (this replaces the "invalid lifetime -> 180" fallback noted above). Bad env values no longer crash the import.
- 🔒 `disk_gb` accepts only an int 1..500.
- 🔒 `create_instance(price_per_hour=)` removed; an offer whose price the API cannot give, or a computed price that is not finite or not >0, is refused.
- 🔒 `search_offers` accepts `gpu_name` and `region` only as `[A-Za-z0-9 _.-]{1,40}` (no query smuggling).
- 🧪 Tests added for all of the above plus an allowed-create test (args, ledger line, result fields).

---
- 🔒 (review round 1, verifier) `create instance` runs exactly once: `_vastai_json(retries=1)`. A timeout/failure after a possible server-side success no longer retries (double-rent risk, and the retry held the lock past its 10 s wait). On failure the server lists instances (still under the create lock) and looks for a NEW one with this call's label: found -> returned as created and written to the ledger; not found or list fails -> refused "create outcome unknown; check list_instances before retrying". `destroy` keeps its single `_run` call (never retried, already idempotent-safe); `show`/`search` keep the 2-attempt retry.
- 🔒 `search_offers` gpu_name/region class no longer allows a space (`^[A-Za-z0-9_.-]{1,40}$`; docstring: use underscores), closing "RTX 3090 verified any" query smuggling. Empty `gpu_name=""`/`region=""` = no filter again.

## Pending — for the next session

Carried-over, not-yet-done items:

- 🧪 **Live-verify the self-destruct TTL halt.** The onstart `kill -9 1` halt (v1.1) ships but is **not yet live-verified** — needs one ~5-min paid test in a free concurrency slot.
- 🧪 **Live-verify the tmux auto-heal** (v1.6 `_ssh` self-fix) against an instance created before the onstart marker existed.
- 🧰 **Queued tools:** `cost_so_far_usd`; `run_remote` support for long/background builds; ready-to-paste ssh endpoint (`ssh_command`) in `instance_details`.

---

## v1.7 — 2026-10-30 — Server survives ssh timeouts; offer lookup by id; datacenter filter

- **Fix (root cause of today's MCP death):** `ssh` and `vastai` children inherited the server's
  stdin, which is the MCP JSON-RPC pipe. A long `run_remote` (`sleep 40; tail …`) let ssh read the
  client's next frames and forward them to the remote shell → "Connection closed", all tools gone.
  Children now get `stdin=/dev/null` (ssh also `-n`). Offline test proves stdin is untouched.
- `run_remote(timeout_seconds=30, max 40)`: whole call stays under ~50 s; a timeout returns
  `{"timed_out": true, "hint": "nohup … & then poll"}`. ssh adds ServerAlive 5 s × 2, ConnectTimeout 8.
- `create_instance`: an offer not seen by this session's `search_offers` is looked up by id
  (`vastai search offers -n rentable=true --storage <disk>`, ~2.2k rows, ~3.5 s) before refusing;
  `search offers id=X` returns `[]` (measured). All caps still apply.
- `search_offers(datacenter=False, vms_enabled=None, verified=True)`; each offer returns
  `datacenter` (hosting_type==1) and `vms_enabled`.
- **No VM create path:** vastai CLI 1.0.13 `create instance` has no VM flag (only `--template_hash`,
  `--ssh/--jupyter`, `--args`); `vms_enabled` is informational only.
- `mcp-server/test_offline.py`: 11 offline checks. Live e2e still needs a paid instance (not run).

## v1.6 — 2026-06-14 — Auto-disable Vast tmux (SSH commands run cleanly)

**Root cause of `run_remote`/`gpu_telemetry` command failures:** Vast wraps SSH logins in a tmux session that needs a TTY, so non-interactive commands die at the tmux step (`open terminal failed: not a terminal`; a stale session makes it `duplicate session: ssh_tmux`). Fix: `touch ~/.no_auto_tmux`.

- 🧩 **Onstart marker.** Every MCP-created instance runs `touch /root/.no_auto_tmux` at boot, so SSH commands are never wrapped in tmux.
- 🔧 **Auto-heal in `_ssh`.** If a command fails with the tmux signature, the server disables auto-tmux via a one-shot PTY (`ssh -tt` → `touch ~/.no_auto_tmux` + `tmux kill-server`) and retries — self-fixing instances created before this (or outside the MCP). Result includes `tmux_auto_disabled: true` when it heals.

## v1.5 — 2026-06-14 — Fix MCP disconnections (stability)

**Root cause (found in the real Claude Code MCP session log):** an SSH command in `_ssh` ran ~61 s and hit `subprocess.run(timeout=60)`, raising an **uncaught `subprocess.TimeoutExpired`**; the exception propagated into fastmcp's tool dispatch and **closed the stdio session** (`-32000 Connection closed`), forcing a reconnect. (Not stdout pollution; not event-loop blocking — fastmcp runs sync tools in a worker thread.)

- 🩹 **No subprocess exception can close the session anymore.** `_run` and `_ssh` catch `TimeoutExpired`/`OSError` and return a structured non-zero result instead of raising; `create_instance`/`destroy_instance` wrap their CLI calls too.
- ⏱️ **Every tool is capped under the client's ~60 s tool-timeout.** `_run`/`_vastai_json` 20 s (2 attempts); `_ssh` ≤45 s total (short per-attempt + wall-clock budget); `wait_for_running` default **600 → 30 s** — call it in a loop, or poll the fast `creation_status()`, for long image pulls instead of one long blocking wait.

_Diagnosed by 3 parallel investigators (transport / event-loop-timeouts / logs)._

## v1.4 — 2026-06-13 — No hard dead-ends + resilience

**Principle: every safety measure is soft and overridable — never a hard block.**

### Override model (no hard dead-ends)
- `create_instance` gains `force: bool=False` — bypasses spend-cap guards (`max_concurrent` / `max_dph` / `min_runway`) for that one call. Every refusal message now names the exact way through: the `set_limits(...)` call to raise the cap, AND/OR `force=True`.
- `create_instance` gains `price_per_hour: float|None` — supply a price when the offer isn't in the session cache (avoids a hard "price unknown" rejection).
- `destroy_instance` gains `force: bool=False` — destroys an instance whose label does not carry the server prefix (e.g. a manually-created box the ledger never saw).

### Graceful degradation (resilience)
- `_vastai_json` retries transient CLI failures (3 attempts, exponential back-off).
- `budget_status`, `instance_details`, `creation_status` return structured `{error/found/phase}` dicts instead of raising on a bad id or API blip.
- `wait_for_running` tolerates up to 3 consecutive poll failures before aborting a long wait.
- `run_remote` does a status pre-check — returns immediately if the instance is not running, preventing the previous 84 s SSH retry storm.
- `gpu_telemetry` and `run_remote` include actionable `hint` fields when they cannot complete.
- `_instances_list` no longer masks a total API failure as an empty list.

### Security
- `create_instance` now **explicitly** strips `instance_api_key` from the response (was implicit/undocumented).

## v1.3 — 2026-06-13 — Creation visibility

- 🔭 **New tool `creation_status(instance_id)`** — returns `{actual_status, phase, progress, intended_status, elapsed_seconds, ready}`. `phase` is one of `scheduling / pulling image & building / running`; `progress` is the live `status_msg` (docker layer pulls, buildkit steps, "success, running …"). Use this — not `get_logs` — to watch a create in progress.
- ⏱️ **`wait_for_running` upgraded** — default timeout raised `240 → 600 s`; return value now includes `last_progress` (the final `status_msg`). On timeout it distinguishes "still provisioning (last: …)" from "never started loading → host wedged, destroy & retry".
- 🪵 **`get_logs` pre-running guard** — instead of propagating a raw Python traceback from the CLI, returns a clean `note` field: "logs not available yet … use `creation_status()`" when the instance isn't running yet.

## v1.2 — 2026-06-13 — Runtime-adjustable spend guards

- 🎚️ **On-the-fly limits.** Guard caps (`max_concurrent`, `max_dph`, `min_runway_hours`, `max_lifetime_min`) are now read from a runtime config file (`state/mcp-config.json`) on **every** call — change them **without restarting the server**. Precedence: config file > env > defaults.
- 🛠️ **New tools:** `get_limits` (show effective caps) and `set_limits(...)` (change them live, persisted to the file). Operator control — raising a cap is a deliberate spend authorization.
- ℹ️ *One-time:* you must restart the MCP once to load this version; after that, all limit changes are live (no restart). Surfaced by a real multi-agent session where `max_concurrent` couldn't be bumped on the fly.

## v1.1 — 2026-06-13 — Hardening from first real billable session

Triaged from a real field report (`docs/FIELD-REPORT-2026-06-13.md`).

- 🛡️ **Money-safety self-destruct.** `create_instance` now accepts `max_lifetime_minutes` (default **180**) and bakes a timer into the instance so it **halts itself after the TTL** — a disconnected/crashed client *or* server can no longer leave a GPU quietly billing. Env: `VASTAI_MCP_MAX_LIFETIME_MIN`; pass `0` to disable.
  - ⚠️ *The halt mechanism is shipped but not yet live-verified — one ~5-min test pending a free concurrency slot.*
- 💲 **Storage-accurate pricing.** `search_offers(disk_gb=…)` now prices storage for the disk you'll actually rent and returns a breakdown (`price_per_hour` = `gpu_per_hour` + `storage_per_hour`, plus `priced_for_disk_gb`). `create_instance` quotes/guards on the real billed rate. Fixes a quoted-vs-billed mismatch (e.g. $0.1547 → $0.1644).
- 📄 **Docs.** Added the field report, an "Operational safety & recovery" section in `docs/MCP-DESIGN.md`, and a README pointer.
- 🔌 **Disconnect recovery (documented).** If the MCP drops while an instance is live, tear it down with the standalone CLI: `vastai show instances --raw` → `vastai destroy instance <id> -y`.

_Queued for next:_ ready-to-paste `ssh_command` in `instance_details`; `run_remote` support for long/background builds; `cost_so_far_usd`.

## v1.0 — 2026-06-13 — Initial release

- ⚙️ **MCP server** (fastmcp, **10 tools**): `search_offers`, `list_instances`, `instance_details`, `budget_status`, `gpu_telemetry`, `run_remote`, `get_logs`, `create_instance`, `wait_for_running`, `destroy_instance`.
- 🔒 **Guarded spend** (fail-closed): label prefix, max-concurrent, max-$/hr, runway floor — refuses anything that would overspend.
- 📊 **Value over the raw CLI:** budget burn-rate / runway math, and live GPU telemetry over SSH.
- 🐞 **Fixed the big SSH gotcha:** Vast injects your key into `authorized_keys` with non-root ownership, so sshd silently rejects it — we re-own/inject via onstart, making SSH telemetry reliable.
- 📚 **Docs:** `AGENTS.md` agent cheatsheet, per-command-group references (`docs/sections/`), and a `scripts/budget.py` helper.
- ✅ **Verified** end-to-end via a headless Haiku usability test (full search→create→telemetry→destroy).

---

### How to use

Register it once (global / your account):
```bash
claude mcp add vastai -s user \
  -e VASTAI_MCP_MAX_DPH=0.30 -e VASTAI_MCP_MAX_CONCURRENT=1 \
  -- uv run --project /ABS/PATH/vastai-mcp/mcp-server \
       python /ABS/PATH/vastai-mcp/mcp-server/server.py
```
Verify with `claude mcp list`; tools appear as `mcp__vastai__*`. Start read-only: `budget_status`, `search_offers`. Requires the `vastai` CLI authenticated (`vastai set api-key …`) and an SSH key registered.

> 💸 It spends real money. The guards cap per-instance price, concurrency, and runway, and instances self-destruct after their TTL — but always confirm teardown (`destroy_instance`) when done.
