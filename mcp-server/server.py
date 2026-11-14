#!/usr/bin/env python3
"""vastai-mcp — a local MCP server wrapping the Vast.ai `vastai` CLI.

Agent-friendly tools for renting and managing GPU instances: search offers,
budget/burn-rate, live telemetry, and a *guarded* create/destroy lifecycle.

Why this exists (the CLI's gaps): it adds (a) budget burn-rate / runway math and
(b) normalized live telemetry over SSH — because `vastai execute` is broken in
1.0.13 and in-container counters report host totals, not your quota.

Safety: `create_instance` enforces a label prefix, an image allowlist, a
max-concurrent cap, a max-$/hr cap, and a min-runway check; `run_remote`,
`gpu_telemetry` and `destroy_instance` act only on instances whose label carries
the prefix (tool-rented; no override). Tune limits via env vars (see below).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import re
import subprocess
import time
from pathlib import Path

from fastmcp import FastMCP

# ---- config (override via environment) ----
# Fixed in code, no env override (the docs say none exists). The label is the whole identity:
# an instance named "mcp-..." by hand on the Vast.ai website also counts as tool-rented.
LABEL_PREFIX = "mcp-"
# v1.11 (JungIn D4 "We use our own slot. with name it mustbe separated"; AEMQ-00031 "1 slot each"):
# every consumer has its own slot, prefix f"mcp-{consumer}-". Identity from VASTAI_MCP_CONSUMER,
# read on every call; missing/unknown = fail closed for every tool that creates or acts on an instance.
CONSUMERS = ("master", "limenet", "hearth")
# v1.11.1: the owner match is exact (no whitespace/newline); anything else is legacy or foreign.
_OWNER_RE = re.compile(r"mcp-(" + "|".join(CONSUMERS) + r")-[A-Za-z0-9._-]+")
# v1.11.1 account-wide ceiling: total active instances on the account, ANY label (unlabelled, website,
# legacy mcp-<x>), never exceed the number of known consumers. A constant, not configurable.
ACCOUNT_MAX_INSTANCES = len(CONSUMERS)
BUILTIN_MAX_LIFETIME_MIN = 180
TIMER_NOTE = ("a timer is set, but a Docker test on 2026-11-05 showed it does not stop the "
              "container; destroy by hand")


def _env_num(name, default, cast):
    """Parse one env limit. Never raises: an unparseable value becomes None plus a problem
    note, so the key is INVALID and creates are refused (no silent fallback to a number)."""
    raw = os.environ.get(name)
    if raw is None:
        return default, None
    try:
        return cast(raw), None
    except (ValueError, TypeError, OverflowError):
        return None, f"{name}={raw!r} is not a number"


ENV_PROBLEMS: dict = {}
MAX_CONCURRENT, _p = _env_num("VASTAI_MCP_MAX_CONCURRENT", 1, int)
if _p: ENV_PROBLEMS["max_concurrent"] = _p
MAX_DPH, _p = _env_num("VASTAI_MCP_MAX_DPH", 0.50, float)
if _p: ENV_PROBLEMS["max_dph"] = _p
MIN_RUNWAY_HOURS, _p = _env_num("VASTAI_MCP_MIN_RUNWAY_HOURS", 1.0, float)
if _p: ENV_PROBLEMS["min_runway_hours"] = _p
DEFAULT_MAX_LIFETIME_MIN, _p = _env_num("VASTAI_MCP_MAX_LIFETIME_MIN", BUILTIN_MAX_LIFETIME_MIN, int)
if _p: ENV_PROBLEMS["max_lifetime_min"] = _p


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    # v1.13.1 (money F5): math.isfinite raises OverflowError on an int >= 2**1024 (JSON can carry it).
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def _valid_lifetime(v):
    """A lifetime is valid only as a real int in 1..1440 (bool excluded). 0 / negative /
    non-numeric must NEVER disable the self-stop timer (which is measured ineffective, see
    _build_onstart; the range check stays)."""
    return _is_int(v) and 1 <= v <= 1440


# key -> (validator, human description of the accepted range)
LIMIT_SPECS = {
    "max_concurrent": (lambda v: _is_int(v) and 1 <= v <= 4, "an integer 1..4"),
    "max_dph": (lambda v: _is_num(v) and 0 < v <= 5, "a finite number >0 and <=5"),
    "min_runway_hours": (lambda v: _is_num(v) and 0 <= v <= 1000, "a finite number 0..1000"),
    "max_lifetime_min": (_valid_lifetime, "an integer 1..1440"),
}
# Images create_instance may launch (JungIn LNTQ-00020, "Allowed-image list"). Exact strings,
# known bash-capable images only: an image goes on the list only after a recorded run shows ssh
# and the onstart working on it. Kept in code on purpose: JungIn edits this list; no env var,
# config file or tool argument can extend it. The default image must be on it.
ALLOWED_IMAGES = (
    "vastai/base-image:@vastai-automatic-tag",  # the default; run in our test (AGENTS.md §4, tagged [E])
)
BUILTIN_DEFAULT_IMAGE = ALLOWED_IMAGES[0]
# An env override is allowed but still has to be on ALLOWED_IMAGES, or every create is refused.
DEFAULT_IMAGE = os.environ.get("VASTAI_MCP_IMAGE", BUILTIN_DEFAULT_IMAGE)
SSH_KEY = os.path.expanduser(os.environ.get("VASTAI_MCP_SSH_KEY", "~/.ssh/id_ecdsa"))
LEDGER = Path(os.environ.get(
    "VASTAI_MCP_LEDGER",
    str(Path(__file__).resolve().parent.parent / "state" / "ledger.jsonl"),
))
# Runtime-adjustable limits live here; read on every guarded call so caps can be
# changed (JungIn edits the file by hand) WITHOUT restarting the server.
CONFIG_PATH = Path(os.environ.get(
    "VASTAI_MCP_CONFIG",
    str(Path(__file__).resolve().parent.parent / "state" / "mcp-config.json"),
))

# Exclusive lock held from the concurrency check through the create call and ledger write,
# so parallel creates (in one server or across the Master's and LimeNet's processes) cannot
# all pass the concurrency check.
LOCK_PATH = Path(os.environ.get(
    "VASTAI_MCP_LOCK",
    str(Path(__file__).resolve().parent.parent / "state" / ".create.lock"),
))
LOCK_TIMEOUT_S = 10.0
# destroy_instance re-lists up to this many times to confirm the instance is gone.
DESTROY_CONFIRM_TRIES = 3
DESTROY_CONFIRM_SLEEP_S = 2.0
# One wall-clock deadline for the WHOLE destroy_instance call (first list, destroy CLI, re-lists),
# so it stays under the MCP client's ~60 s tool limit under any API behaviour.
DESTROY_DEADLINE_S = 50.0
DESTROY_CALL_TIMEOUT_S = 10.0
_now = time.monotonic      # tests replace _now/_sleep with a fake clock
_sleep = time.sleep

mcp = FastMCP("vastai")

# offer_id -> full offer dict, populated by search_offers so create_instance can
# verify price (Vast's `search offers id=X` does NOT work, so we cache instead).
_OFFER_CACHE: dict = {}
# v1.13.1 (money F4): when each cached offer was stored (_now()); create_instance uses a cached price only
# while it is younger than OFFER_CACHE_MAX_AGE_S, else it looks the offer up again.
_OFFER_CACHE_AT: dict = {}
OFFER_CACHE_MAX_AGE_S = 300.0
# v1.13.1 (money F7): the WHOLE create_instance call (lookup, lock, guards, create, settle re-lists) stays
# under the MCP client's ~60 s tool limit. Before the create CLI call at least CREATE_RESERVE_S must remain
# (create timeout + settle window); otherwise the call is refused and nothing is created.
CREATE_DEADLINE_S = 55.0
CREATE_TIMEOUT_S = 20
LOOKUP_BUDGET_S = 10.0
# v1.13.1 (money F1): after a failed create, re-list this many times, SETTLE_GAP_S apart, before concluding
# that no instance with our label exists. The vastai CLI itself retries the create PUT on 429/502/503/504 and
# timeouts (vastai 1.0.13 api/client.py:24, :102-137), so a final 4xx never proves an earlier attempt failed.
SETTLE_RELISTS = 4
SETTLE_GAP_S = 4.0
CREATE_RESERVE_S = CREATE_TIMEOUT_S + (SETTLE_RELISTS - 1) * SETTLE_GAP_S + 6.0  # 38 s; pre-create gets 17 s
# Only these final statuses can be a refusal (offer gone / request rejected / forbidden); 401, 408, 409, 425,
# 429 and 5xx stay "outcome unknown".
REFUSAL_STATUSES = frozenset({400, 403, 404, 410, 422})


def _cache_offer(o):
    """v1.13.1: store an offer row (id int-castable) with its time; never raises."""
    try:
        k = int(o["id"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return
    _OFFER_CACHE[k] = o
    _OFFER_CACHE_AT[k] = _now()


def _cached_offer(offer_id):
    """v1.13.1: the cached offer if younger than OFFER_CACHE_MAX_AGE_S, else None (and dropped)."""
    k = int(offer_id)
    o, at = _OFFER_CACHE.get(k), _OFFER_CACHE_AT.get(k)
    if o is None or at is None or _now() - at > OFFER_CACHE_MAX_AGE_S:
        _OFFER_CACHE.pop(k, None); _OFFER_CACHE_AT.pop(k, None)
        return None
    return o


# ---- helpers ----
def _run(args, timeout=20):
    # Never let a subprocess timeout / OS error propagate as an exception — an
    # uncaught exception in a tool handler closes the MCP stdio session (observed:
    # a 61s ssh TimeoutExpired -> "-32000 Connection closed"). Return a synthetic
    # non-zero result so callers handle it as an ordinary failure. Short timeout
    # keeps any single call well under the MCP client's ~60s tool-timeout.
    try:
        # stdin=DEVNULL: a child must NEVER inherit the MCP stdio stdin (it would read the
        # client's JSON-RPC frames; `vastai destroy` even prompts y/N on it).
        return subprocess.run(["vastai", *args], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", f"`vastai {args[0] if args else ''}` timed out after {timeout}s")
    except OSError as e:
        return subprocess.CompletedProcess(args, 125, "", f"could not run vastai: {e}")


def CliError(text, rc=None, stderr_summary=None, api_status=None, api_msg=None):
    """v1.13: a RuntimeError (the type name stays in the watchdog log) carrying what a caller needs to
    log a failed vastai call: rc, masked stderr summary, and the Vast API's own (status_code, msg)."""
    e = RuntimeError(text)
    e.rc, e.stderr_summary, e.api_status, e.api_msg = rc, stderr_summary, api_status, api_msg
    return e


def _api_error(stderr):
    """v1.13: vastai 1.0.13 cli/main.py catches requests.HTTPError and, under --raw, prints
    {"error": true, "status_code": N, "msg": ...} to STDERR and exits 0 with EMPTY stdout (measured: a
    400 from `search offers --new` gave rc=0, 0 bytes stdout). Returns (status_code, msg) or None."""
    for line in reversed([l.strip() for l in str(stderr or "").splitlines() if l.strip()]):
        if line.startswith("{") and '"error"' in line:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, dict) and o.get("error") is True and _is_int(o.get("status_code")):
                return int(o["status_code"]), _mask_msg(str(o.get("msg") or "")[:300])
    return None


def _vastai_json(*args, timeout=20, retries=2, deadline=None):
    # `retries` = total attempts. Read-only calls keep 2; NON-idempotent calls (create
    # instance) MUST pass retries=1: a timeout can follow a server-side success and a
    # retry would rent a second instance.
    # Retry transient CLI/network failures: 2 attempts, 1.5s apart. _run never raises
    # (timeouts become a non-zero result), so worst case stays under the MCP client's
    # ~60s tool-timeout. Raises RuntimeError on persistent failure — tool callers are
    # wrapped, so it surfaces as a tool error, never an MCP disconnect.
    # deadline (a _now() value): every attempt gets min(timeout, remaining) and none starts
    # once it has passed.
    proc = None
    for attempt in range(retries):
        t = timeout
        if deadline is not None:
            remaining = deadline - _now()
            if remaining <= 0:
                raise RuntimeError(f"deadline passed [`vastai {_cmd_text(args)}` not run]")
            t = min(timeout, remaining)
        proc = _run([*args, "--raw"], timeout=t)
        if proc.returncode == 0:
            break
        if attempt < retries - 1:
            _sleep(1.5 if deadline is None else max(0.0, min(1.5, deadline - _now())))
            continue
        # v1.12.1 (r1 m2): the cause first, the (token-free, capped) command last, so a length cap
        # on the message never cuts the exception.
        raise CliError(f"{_err_summary(proc.stderr or proc.stdout)} "
                       f"[`vastai {_cmd_text(args)}` failed, rc={proc.returncode}]",
                       rc=proc.returncode, stderr_summary=_err_summary(proc.stderr))
    txt = proc.stdout.strip()
    starts = [p for p in (txt.find("["), txt.find("{")) if p != -1]
    # strict=False: some `show instance --raw` payloads contain raw control chars
    try:
        return json.loads(txt[min(starts):] if starts else txt, strict=False)
    except ValueError as e:  # v1.12.1 (r1 m1): exit 0 but not JSON, e.g. "failed: 401 unauthorized"
        api = _api_error(proc.stderr)
        if api:  # v1.13: the CLI's HTTP-error path (exit 0, empty stdout, JSON error on stderr)
            raise CliError(f"Vast API error {api[0]}: {api[1]} [`vastai {_cmd_text(args)}` exit 0]",
                           rc=0, stderr_summary=_err_summary(proc.stderr), api_status=api[0],
                           api_msg=api[1]) from None
        raise CliError(f"stdout is not JSON: {_err_summary(proc.stdout)} ({type(e).__name__}); "
                       f"stderr: {_err_summary(proc.stderr)} [`vastai {_cmd_text(args)}` exit 0]",
                       rc=0, stderr_summary=_err_summary(proc.stderr)) from None


def _cmd_text(args):
    """v1.12.1: command text for error messages: a --next-token value is replaced, capped at 80."""
    a = list(args)
    for k in range(len(a) - 1):
        if a[k] == "--next-token":
            a[k + 1] = "<token>"
    return " ".join(str(x) for x in a)[:80]


INSTANCES_PAGE_CAP = 40  # v1.12: 40 pages x 25 = 1000 instances; more is an error, never a short list


def _err_summary(text):
    """v1.12: first and LAST non-empty line of a CLI failure (a Python traceback's last line is the
    exception), each masked; a DEPRECATED notice on line 1 no longer hides the cause."""
    lines = [l.strip() for l in str(text or "").splitlines() if l.strip()]
    if not lines:
        return "(no output)"
    first = _mask_msg(lines[0][:200])
    if len(lines) == 1:
        return first
    return f"{first} ... last: {_mask_msg(lines[-1][:300])}"


INSTANCE_KEYS = ("id", "label", "actual_status", "dph_total")  # v1.12.1 (r1 M2): keys the consumers read
LIST_DEADLINE_S = 45.0  # v1.12.1 (r1 m5): whole listing, all pages, for the MCP tools (client limit ~60 s)


def _instances_page(raw):
    """v1.12: one `show instances-v1 --raw` page -> (instances, next_token, total_instances). Anything
    other than a dict with success == true and a list under `instances` is an error (v1.11.3 rule: never
    an empty account). v1.12.1: total_instances must be an int, instances_found (when present) must equal
    the page length, every element must be a dict carrying INSTANCE_KEYS (values may be null); a
    next_token of "" means end of list (the caller's total check guards it)."""
    if not isinstance(raw, dict):
        raise RuntimeError(f"instance list body is not a list ({type(raw).__name__}: {_mask_msg(str(raw)[:80])})")
    if raw.get("success") is not True:
        raise RuntimeError(f"instance list success={raw.get('success')!r} "
                           f"({_mask_msg(str(raw.get('error') or raw.get('msg') or '')[:120])})")
    insts = raw.get("instances")
    if not isinstance(insts, list):
        raise RuntimeError(f"instance list body is not a list (instances: {type(insts).__name__})")
    tok = raw.get("next_token")
    if tok is not None and not isinstance(tok, str):
        raise RuntimeError(f"instance list next_token is not a string ({type(tok).__name__})")
    total = raw.get("total_instances")
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise RuntimeError(f"instance list total_instances is not a count ({type(total).__name__})")
    found = raw.get("instances_found")
    if found is not None and found != len(insts):
        raise RuntimeError(f"instance list instances_found={found!r} but the page has {len(insts)}")
    for n, el in enumerate(insts):
        if not isinstance(el, dict):
            raise RuntimeError(f"instance list element {n} is not an object ({type(el).__name__})")
        missing = [k for k in INSTANCE_KEYS if k not in el]
        if missing:
            raise RuntimeError(f"instance list element {n} lacks {','.join(missing)} (schema changed?)")
    return insts, (tok or None), total


def _instances_list_once(deadline, timeout):
    out, tok, seen, ids = [], None, set(), set()
    for _ in range(INSTANCES_PAGE_CAP):
        cmd = ("show", "instances-v1") + (("--next-token", tok) if tok else ())
        raw = _vastai_json(*cmd, timeout=timeout, deadline=deadline)
        insts, tok, total = _instances_page(raw)
        for el in insts:
            k = str(el.get("id"))
            if k in ids:
                return None, f"instance id {_mask_msg(k[:40])} listed twice"
            ids.add(k)
        out.extend(insts)
        if tok is None:
            if len(out) != total:
                return None, f"listed {len(out)} instances but total_instances={total}"
            return out, None
        if tok in seen:
            raise RuntimeError("instance list next_token repeated")
        seen.add(tok)
    raise RuntimeError(f"instance list has more than {INSTANCES_PAGE_CAP} pages")


def _instances_list(deadline=None, timeout=None):
    """v1.12: every instance of the account via `vastai show instances-v1 --raw`, following next_token
    (`--next-token`) up to INSTANCES_PAGE_CAP pages. A list, or an exception; a stderr notice on exit 0
    is ignored. v1.12.1: the listing must be complete and consistent (count == total_instances of the
    last page, no id twice); otherwise it is re-run once (rows can move during paging), then an error.
    Without a deadline the whole call is bounded by LIST_DEADLINE_S. The per-instance field set of the
    v1 list is NOT yet confirmed on a real non-empty account; INSTANCE_KEYS makes a change fail loudly."""
    if deadline is None:
        deadline = _now() + LIST_DEADLINE_S
        timeout = 20 if timeout is None else timeout
    elif timeout is None:
        timeout = DESTROY_CALL_TIMEOUT_S
    why = None
    for _attempt in range(2):
        out, why = _instances_list_once(deadline, timeout)
        if out is not None:
            return out
    raise RuntimeError(f"instance list inconsistent twice: {why}")


def _ledger(event, **kw):
    try:
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        # v1.13.1 (money F6): the ledger holds full argv; owner-only (0600), also when it already existed.
        fd = os.open(LEDGER, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps({"ts": int(time.time()), "event": event, **kw}) + "\n")
    except Exception:
        pass


def _pct(x):
    try:
        return round(float(x or 0) * 100, 2)
    except Exception:
        return None


def _limits():
    """Effective guard limits: config-file values > env values > defaults. Re-read on
    every guarded call so JungIn can change caps by editing the config file, without
    restarting the server. FAIL-CLOSED: every limit must be a real number in range; an
    unparseable config file or an invalid value (config or env) is reported under
    "problems" and that key is None. Nothing falls back to a different number."""
    lim = {"max_concurrent": MAX_CONCURRENT, "max_dph": MAX_DPH,
           "min_runway_hours": MIN_RUNWAY_HOURS, "max_lifetime_min": DEFAULT_MAX_LIFETIME_MIN}
    problems = dict(ENV_PROBLEMS)
    try:
        with open(CONFIG_PATH) as fh:
            ov = json.load(fh)
        if not isinstance(ov, dict):
            problems["config"] = f"{CONFIG_PATH} is not a JSON object"
        else:
            for k in lim:
                if k in ov:
                    lim[k] = ov[k]
    except FileNotFoundError:
        pass
    except Exception as e:
        problems["config"] = f"{CONFIG_PATH} cannot be read/parsed: {type(e).__name__}"
    for k, (ok, desc) in LIMIT_SPECS.items():
        if not ok(lim[k]):
            problems.setdefault(k, f"{k}={lim[k]!r} is invalid (need {desc})")
            lim[k] = None
    lim["problems"] = problems
    return lim


def _limit_problems(lim):
    """Problems of a limits dict, re-validated here so nothing unvalidated reaches a guard."""
    problems = dict(lim.get("problems") or {})
    for k, (ok, desc) in LIMIT_SPECS.items():
        if not ok(lim.get(k)):
            problems.setdefault(k, f"{k}={lim.get(k)!r} is invalid (need {desc})")
    return problems


@contextlib.contextmanager
def _create_lock():
    """Exclusive flock on LOCK_PATH; yields True if taken within LOCK_TIMEOUT_S, else False."""
    fd = None
    try:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(LOCK_PATH), os.O_RDWR | os.O_CREAT, 0o600)  # v1.14 (range r1 S3)
        os.fchmod(fd, 0o600)
        deadline = time.time() + LOCK_TIMEOUT_S
        got = False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if time.time() >= deadline:
                    break
                time.sleep(0.05)
    except OSError:
        got = False
    try:
        yield got
    finally:
        if fd is not None:
            try:
                if got:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def _limits_note():
    return f"limits are set by JungIn in {CONFIG_PATH}; ask the lead"


def _is_managed(label):
    """True only for a label that carries the tool's prefix (an instance this tool rented).
    An empty prefix manages nothing (fail closed). JungIn LNTQ-00019 / LNTQ-00021."""
    return bool(LABEL_PREFIX) and isinstance(label, str) and label.startswith(LABEL_PREFIX)


def _consumer():
    """(name, None) for a valid VASTAI_MCP_CONSUMER, else (None, reason). Never raises."""
    raw = os.environ.get("VASTAI_MCP_CONSUMER")
    if raw in CONSUMERS:
        return raw, None
    what = "not set" if raw is None else f"{raw!r} is not a known consumer"
    return None, (f"VASTAI_MCP_CONSUMER is {what} (allowed: {', '.join(CONSUMERS)}); this server has no "
                  "slot, so it refuses every tool that creates or acts on an instance. Ask the lead to fix the "
                  "MCP registration (JungIn D4 / AEMQ-00031).")


def _consumer_refusal(reason):
    return {"refused": True, "error": "no consumer identity", "reason": reason}


def _own_prefix(consumer):
    return f"{LABEL_PREFIX}{consumer}-" if LABEL_PREFIX and consumer in CONSUMERS else None


def _owner(label):
    """The consumer whose prefix the label carries, or None (unprefixed, foreign or legacy mcp-<x>)."""
    if not _is_managed(label):
        return None
    m = _OWNER_RE.fullmatch(label)
    return m.group(1) if m else None


def _is_own(label):
    """True only for this server's valid consumer and a label it strictly owns."""
    me, why = _consumer()
    return why is None and _owner(label) == me


MAX_LABEL_SUFFIX = 48  # v1.11.2: the full label mcp-<consumer>-<suffix> stays short
MAX_STATUS_MSG = 512  # v1.11.3: status_msg is cut BEFORE any regex runs
# v1.11.3: every pattern starts at a literal or a fixed-length alternative and has no nested or
# overlapping quantifiers, so each runs in linear time on the (already bounded) text.
# v1.14 (range r1 S1): the value after `authorization:` includes its scheme word (Basic/Bearer/Token/Digest/
# Negotiate), so `Authorization: Basic <creds>` masks the credentials, not just "Basic".
_AUTH_SCHEME = r"(?:(?:bearer|basic|token|digest|negotiate)[ \t]{1,8})?"
_SECRET_KV_RE = re.compile(r"(?i)(token|api[-_]?key|key|secret|passw(?:or)?d|authorization|bearer)"
                           r"([\"']?[ \t]{0,8}[=:][ \t]{0,8}[\"']?)" + _AUTH_SCHEME + r"[^\s\"'&,;}]{0,512}")
_BEARER_RE = re.compile(r"(?i)(bearer[ \t]{1,8})[^\s\"'&,;}]{1,512}")
# v1.14 (range r1 S1): `docker login -p X` / `--password X` / `--password=X`, and bare token shapes with no
# keyword (GitHub ghp_/gho_/ghu_/ghs_/ghr_ and github_pat_, Hugging Face hf_, sk-, JWT). Linear: literal start.
_PASSFLAG_RE = re.compile(r"((?:^|[ \t])(?:-p|--password)(?:[ \t]{1,8}|=))[^\s\"']{1,512}")
_TOKEN_SHAPE_RE = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,512}|github_pat_[A-Za-z0-9_]{20,512}"
                             r"|hf_[A-Za-z0-9]{20,512}|sk-[A-Za-z0-9_-]{20,512}"
                             r"|(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,512}\.[A-Za-z0-9_-]{5,512}\.[A-Za-z0-9_-]{5,512})")


def _mask_msg(msg):
    """v1.11.3: status_msg for any instance, cut to MAX_STATUS_MSG first; URL userinfo and query strings
    and the value after token/api-key/key/secret/password/authorization/bearer (= or :) masked."""
    if msg is None:
        return None
    t = msg if isinstance(msg, str) else str(msg)
    cut = len(t) > MAX_STATUS_MSG
    t = t[:MAX_STATUS_MSG]
    t = _mask_urls(t)
    t = _SECRET_KV_RE.sub(lambda m: m.group(1) + m.group(2) + "[MASKED]", t)
    t = _BEARER_RE.sub(lambda m: m.group(1) + "[MASKED]", t)
    t = _PASSFLAG_RE.sub(_passflag_sub, t)
    t = _TOKEN_SHAPE_RE.sub("[MASKED]", t)
    return t + (" [truncated]" if cut else "")


# v1.13.1 (money F6 / evidence F5): unbounded copies for _mask_full, so a value longer than 512 chars (e.g. in
# an --onstart-cmd body) is masked whole, not up to char 512 with its tail left in the ledger. Each pattern is
# still linear (a literal start, no nested quantifiers).
_SECRET_KV_FULL_RE = re.compile(r"(?i)(token|api[-_]?key|key|secret|passw(?:or)?d|authorization|bearer)"
                                r"([\"']?[ \t]{0,8}[=:][ \t]{0,8}[\"']?)" + _AUTH_SCHEME + r"[^\s\"'&,;}]*")
_BEARER_FULL_RE = re.compile(r"(?i)(bearer[ \t]{1,8})[^\s\"'&,;}]+")
_PASSFLAG_FULL_RE = re.compile(r"((?:^|[ \t])(?:-p|--password)(?:[ \t]{1,8}|=))[^\s\"']+")
_TOKEN_SHAPE_FULL_RE = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                                  r"|hf_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}"
                                  r"|(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,})")


def _mask_full(t):
    """v1.13: the _mask_msg patterns with NO length cap (ledger copy of a full argv). v1.13.1: the value
    parts have no upper bound either."""
    t = str(t)
    t = _mask_urls(t)
    t = _SECRET_KV_FULL_RE.sub(lambda m: m.group(1) + m.group(2) + "[MASKED]", t)
    t = _BEARER_FULL_RE.sub(lambda m: m.group(1) + "[MASKED]", t)
    t = _PASSFLAG_FULL_RE.sub(_passflag_sub, t)
    return _TOKEN_SHAPE_FULL_RE.sub("[MASKED]", t)


# v1.14.1 (range r1 S4): the URL regexes rescanned the rest of the text from every "://" (quadratic: 80 000
# chars of "://x" took 28 s). This scanner visits each char a bounded number of times: after a "://" fails or
# matches, the next search starts at the stop char it found (any "://" before it would stop there too).
_URL_UI_STOP = re.compile(r"[\s/@?#]")
_URL_Q_STOP = re.compile(r"[\s?#]")
_URL_Q_END = re.compile(r"[\s#]")
# v1.14.1 (range r1 minor): a query param keeps its value only when its name is not secret-like AND the value
# is a short number or boolean (`?page=2`, `?b=1`); every other value, and a part with no "=", stays masked.
# Identity names (u, user, uid, login, email, account) count as secret-like too (v1.14 R3 check: `&u=1` masked).
_SECRET_PARAM_RE = re.compile(r"(?i)token|key|secret|pass|pwd|auth|sig|cred|session|code|jwt|bearer"
                              r"|user|login|email|account|acct|^u$|^uid$")
_SAFE_PARAM_VAL_RE = re.compile(r"(?i)[0-9]{1,12}|true|false|yes|no|on|off")
# `-p 8080:80`, `-p 127.0.0.1:8080:80/tcp`, `-p 5`: a port spec after -p is kept; --password is always masked.
_PORT_SPEC_RE = re.compile(r"(?:[0-9]{1,3}(?:\.[0-9]{1,3}){3}:)?[0-9]{1,5}(?:-[0-9]{1,5})?"
                           r"(?::[0-9]{1,5}(?:-[0-9]{1,5})?){0,2}(?:/(?:tcp|udp|sctp))?")


def _passflag_sub(m):
    flag, val = m.group(1), m.group(0)[len(m.group(1)):]
    if flag.strip().startswith("-p") and not flag.strip().startswith("--") and _PORT_SPEC_RE.fullmatch(val):
        return m.group(0)
    return flag + "[MASKED]"


def _mask_query(q):
    parts = []
    for part in q.split("&"):
        name, eq, val = part.partition("=")
        if not part or (eq and not _SECRET_PARAM_RE.search(name) and _SAFE_PARAM_VAL_RE.fullmatch(val)):
            parts.append(part)
        elif eq:
            parts.append(name + "=[MASKED]")
        else:
            parts.append("[MASKED]")
    return "&".join(parts)


def _mask_urls(t):
    """URL userinfo (`://user:pw@`) and query values, in linear time."""
    out, i, p, n = [], 0, t.find("://"), len(t)
    while p != -1:  # userinfo
        m = _URL_UI_STOP.search(t, p + 3)
        e = m.start() if m else n
        if m and t[e] == "@" and e > p + 3:
            out.append(t[i:p + 3]); out.append("[MASKED]"); i = e
        p = t.find("://", max(e, p + 3))
    out.append(t[i:]); t = "".join(out)
    out, i, p, n = [], 0, t.find("://"), len(t)
    while p != -1:  # query
        m = _URL_Q_STOP.search(t, p + 3)
        e = m.start() if m else n
        if m and t[e] == "?":
            m2 = _URL_Q_END.search(t, e + 1)
            qe = m2.start() if m2 else n
            out.append(t[i:e + 1]); out.append(_mask_query(t[e + 1:qe])); i = e = qe
        p = t.find("://", max(e, p + 3))
    out.append(t[i:])
    return "".join(out)


MASK_WINDOW_SLACK = 4096  # chars masked before the kept tail, so a secret cut at the edge is masked whole


def _mask_tail(text, keep):
    """v1.14.1 (range r1 S4): cut FIRST (the last keep+slack chars), then mask, then keep the last `keep`.
    Masking time is bounded by the window, never by the remote output's size. Returns (text, total_chars, cut)."""
    t = text if isinstance(text, str) else str(text or "")
    total = len(t)
    w = t[-(keep + MASK_WINDOW_SLACK):] if total > keep + MASK_WINDOW_SLACK else t
    m = _mask_full(w)
    return m[-keep:], total, total > keep


def _price(v):
    """v1.11.3: a listed price for display: None -> 0 (unchanged), a finite number -> rounded, else None."""
    if v is None:
        return 0.0
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return round(float(v), 4)


def _burn_of(entry, cap):
    """v1.11.2: $/h of one listed entry for the account-wide burn sum. Fail closed: anything that is not
    a finite number >= 0 (missing, null, bool, string, NaN, inf, negative, non-dict entry) counts at cap."""
    v = entry.get("dph_total") if isinstance(entry, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
        return float(cap)
    return float(v)


def _redacted_note():
    return ("connection details removed: this instance is not this consumer's own "
            "(or VASTAI_MCP_CONSUMER is not set)")


def _not_own_refusal(instance_id, label, tool, me):
    owner = _owner(label)
    who = (f"belongs to consumer '{owner}'" if owner else
           "is a legacy mcp- instance with no known consumer (it counts toward no slot; only the watchdog acts on it)")
    return {"refused": True, "error": "instance belongs to another slot", "owner": owner,
            "reason": f"{tool} acts only on this consumer's own instances (prefix '{_own_prefix(me)}'); "
                      f"instance {instance_id} with label {label!r} {who}. Destroy it from its owner's session "
                      "or on the Vast.ai website."}


def _unmanaged_refusal(instance_id, label, tool):
    return {"refused": True, "error": "instance not rented by this tool",
            "reason": f"{tool} acts only on instances whose label starts with '{LABEL_PREFIX}' "
                      f"(rented by this tool); instance {instance_id} has label {label!r}. "
                      "No override exists (JungIn LNTQ-00019..21)."}


def _managed_instance(instance_id, tool, timeout=8):
    """ONE `show instance`, then the label gate. Returns (instance dict, None) or
    (None, error/refusal dict). A lookup that fails or is not a dict refuses cleanly.
    No consumer identity: refused before any API call."""
    me, why = _consumer()
    if why:
        return None, _consumer_refusal(why)
    try:
        d = _vastai_json("show", "instance", str(instance_id), timeout=timeout)
    except Exception:
        return None, {"error": "instance not found"}
    if not isinstance(d, dict):
        return None, {"error": "instance not found", "detail": "unexpected `show instance` result"}
    if not _is_managed(d.get("label")):
        return None, _unmanaged_refusal(instance_id, d.get("label"), tool)
    if _owner(d.get("label")) != me:
        return None, _not_own_refusal(instance_id, d.get("label"), tool, me)
    return d, None


_ID_STR_RE = re.compile(r"[0-9]{1,18}")


def _norm_id(v):
    """v1.14 (range r1 E4/E5): an instance id as a positive int, or None. Accepts an int (not bool) or a string
    of 1-18 ASCII digits; a float, bool, signed/blank/odd string or anything else is no id."""
    if _is_int(v):
        return v if v > 0 else None
    if isinstance(v, str) and _ID_STR_RE.fullmatch(v):
        n = int(v)
        return n if n > 0 else None
    return None


def _same_id(entry, instance_id):
    """True if a list entry carries this id. v1.14 (range r1 E4): both ids must be ints or digit strings
    (_norm_id); a float (1.9) or bool (True) id no longer matches 1."""
    if not isinstance(entry, dict):
        return False
    a, b = _norm_id(entry.get("id")), _norm_id(instance_id)
    return a is not None and a == b


def _ssh_endpoint(inst):
    host, port = inst.get("public_ipaddr"), inst.get("direct_port_start")
    if host and port and port != -1:
        return host, int(port), "direct"
    if inst.get("ssh_host") and inst.get("ssh_port"):
        return inst["ssh_host"], int(inst["ssh_port"]), "proxy"
    return None, None, None


# Hard ceiling for one SSH tool call (the MCP client drops calls at ~60 s).
SSH_CALL_BUDGET_S = 45


def _ssh(inst, command, timeout=30, retries=6, delay=4, max_total=SSH_CALL_BUDGET_S):
    # Hard-bounded wall-clock (max_total) + short per-attempt timeout so a single call
    # stays under the MCP client's ~60s tool-timeout. NEVER raises — an uncaught
    # exception closes the MCP stdio session; all failures return a structured dict.
    # Also AUTO-HEALS Vast's auto-tmux wrapper (which breaks non-interactive commands)
    # by disabling it via a PTY, once, then retrying. (Long commands: use nohup + poll.)
    host, port, mode = _ssh_endpoint(inst)
    if not host:
        return {"mode": None, "exit_code": -1, "stdout": "",
                "stderr": "no SSH endpoint available yet (is the instance running?)"}
    # v1.14 (range r1 S2): the host is a third party's; ignore ~/.ssh/config (-F /dev/null), offer only the
    # tool's own key, never forward the agent, ports or X11, and never run a LocalCommand.
    opts = ["-F", "/dev/null", "-i", SSH_KEY, "-o", "IdentitiesOnly=yes", "-o", "ForwardAgent=no",
            "-o", "ClearAllForwardings=yes", "-o", "PermitLocalCommand=no", "-o", "ForwardX11=no",
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2", "-p", str(port)]
    target = f"root@{host}"

    start = time.time()

    def _run_ssh(cmd_str, tty=False, t=timeout):
        # ROOT CAUSE of the 2026-10-30 server death: ssh inherited the MCP server's
        # stdin (the JSON-RPC pipe) and forwarded the client's next frames to the
        # remote shell, so the server lost them and the session closed. stdin is now
        # /dev/null (+ -n for the non-tty path), and each attempt is clipped to the
        # remaining wall-clock budget.
        flags = ["-tt"] if tty else ["-n"]
        t = max(1.0, min(t, max_total - (time.time() - start)))
        try:
            return subprocess.run(["ssh", *flags, *opts, target, cmd_str],
                                  capture_output=True, text=True, timeout=t,
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return "timeout"
        except OSError:
            return None

    last = None
    healed = False
    for attempt in range(retries):
        last = _run_ssh(command)
        if last == "timeout":
            return {"mode": mode, "exit_code": -1, "stdout": "",
                    "stderr": f"command did not finish within {timeout}s (call budget {max_total}s)",
                    "attempts": attempt + 1, "timed_out": True,
                    "hint": "for long commands start them detached (nohup cmd > /root/x.log 2>&1 &) "
                            "and poll the log with short run_remote calls"}
        if last is None:
            return {"mode": mode, "exit_code": -1, "stdout": "", "stderr": "could not run ssh",
                    "attempts": attempt + 1, "timed_out": False}
        if last.returncode == 0:
            break
        err = last.stderr or ""
        # Vast auto-tmux blocks non-interactive commands ("not a terminal" / "duplicate
        # session"). Disable it ONCE via a PTY (-tt) + clear any stale session, then retry.
        if (not healed and (time.time() - start) < max_total - 15
                and any(s in err for s in ("not a terminal", "open terminal failed",
                                           "duplicate session", "ssh_tmux"))):
            _run_ssh("touch ~/.no_auto_tmux; tmux kill-server >/dev/null 2>&1; true", tty=True, t=12)
            healed = True
            continue
        # SSH key injection lags 'running' by a few seconds (fast 'Permission denied');
        # back off and retry, but stop near the time budget to avoid the client timeout.
        racey = ("Permission denied" in err or "Connection refused" in err
                 or "Connection timed out" in err or last.returncode == 255)
        if attempt < retries - 1 and racey and (time.time() - start + delay) < max_total:
            time.sleep(delay)
            continue
        break
    out = {"mode": mode, "exit_code": last.returncode, "stdout": last.stdout,
           "stderr": last.stderr[-500:], "attempts": attempt + 1}
    if healed:
        out["tmux_auto_disabled"] = True
    return out


def _build_onstart(max_lifetime_minutes=None):
    """Build the instance onstart script (key fix + self-stop timer).

    (1) Reliable SSH: Vast injects the account key into /root/.ssh/authorized_keys
    but often owns the file as a non-root uid with no trailing newline -> sshd
    StrictModes ignores it ("Permission denied (publickey)"). We append our key
    (newline-safe) and chown root:root + chmod 600 so sshd accepts it.

    (2) Self-stop timer: a detached timer runs `kill -9 1` after max_lifetime_minutes.
    It is NOT a money safety: a Docker test on 2026-11-05 showed it does not stop the
    container (SIGKILL from inside a PID namespace is ignored by PID 1; Agentic-Engineering
    openspec/changes/open-items-gpu-window/evidence/stop-timer-docker-test.md). Destroy by
    hand. The timer is kept until JungIn decides (LNTQ-00016).

    (3) Disable Vast's auto-tmux (touch ~/.no_auto_tmux): Vast wraps SSH logins in a
    tmux session that needs a TTY, which makes non-interactive run_remote/gpu_telemetry
    commands fail ("open terminal failed: not a terminal"). The marker turns it off.
    """
    parts = ["touch /root/.no_auto_tmux"]  # (3) so non-interactive SSH commands run cleanly
    try:
        kp = open(SSH_KEY + ".pub").read().split()
        if len(kp) >= 2:
            key = kp[0] + " " + kp[1]  # algo + base64 only (drop comment for shell safety)
            parts.append("mkdir -p /root/.ssh; chmod 700 /root/.ssh; touch /root/.ssh/authorized_keys; "
                         "printf '\\n%s\\n' '" + key + "' >> /root/.ssh/authorized_keys; "
                         "chown -R root:root /root/.ssh; chmod 600 /root/.ssh/authorized_keys")
    except Exception:
        pass
    if max_lifetime_minutes and max_lifetime_minutes > 0:
        secs = int(max_lifetime_minutes * 60)
        parts.append("nohup bash -c 'sleep %d; echo VASTAI_MCP_TTL_HALT; kill -9 1' >/dev/null 2>&1 &" % secs)
    return "; ".join(parts) if parts else None


def _lookup_offer(offer_id, disk_gb, deadline=None):
    """Read-only lookup of one offer by id, priced for disk_gb. Returns (offer, why): the offer dict, or None
    with a reason. Never raises.

    v1.13 (measured 2026-11-12, vastai 1.0.13): `search offers` returns one BUNDLED row per machine and GPU
    count, and which of a machine's several asks represents it changes between identical calls (the same
    RTX 3090 query run twice ~1 min apart shared 34 of 65 ids; the v1.12 `-n rentable=true --limit 10000`
    scan, 2099 rows, held only 26 of those 65 ids). So a full scan misses rentable ids. `id=X` returns []
    (measured 2026-10-30), but `-n ask_contract_id=X` returns exactly that ask (the CLI warns "Unrecognized
    field" on stderr and still sends it). Use it first; the full scan stays as a fallback.
    v1.13.1: a row is rentable only if it says `rentable: true` AND `rented: false` (a missing flag is not
    rentable, money F4); an API error is returned as the reason (money F3); a non-numeric row id is skipped;
    both queries share one deadline (money F7)."""
    if deadline is None:
        deadline = _now() + LOOKUP_BUDGET_S
    want = int(offer_id)
    queries = (("-n", f"ask_contract_id={want}", "--limit", "5"),
               ("-n", "rentable=true", "--limit", "10000"))
    errors = []
    for q in queries:
        try:
            rows = _vastai_json("search", "offers", *q[:2], "--storage", str(disk_gb), *q[2:],
                                timeout=10, retries=1, deadline=deadline)
        except Exception as e:
            st = getattr(e, "api_status", None)
            errors.append(f"{q[1].split('=')[0]} query failed: "
                          + (f"Vast API error {st}: {getattr(e, 'api_msg', '')}" if st is not None
                             else _mask_msg(str(e)[:200])))
            continue
        for o in rows if isinstance(rows, list) else []:
            if not isinstance(o, dict):
                continue
            try:
                if int(o.get("id")) != want:
                    continue
            except (TypeError, ValueError, OverflowError):
                continue
            if o.get("rentable") is not True or o.get("rented") is not False:
                return None, (f"offer {want} is listed but not rentable "
                              f"(rentable={o.get('rentable')!r}, rented={o.get('rented')!r})")
            _cache_offer(o)
            return o, None
    if errors:
        return None, "lookup failed: " + "; ".join(errors)
    return None, f"offer {want} not found among rentable offers (looked up by id and by scan; it may be rented or gone)"


PENDING_CREATE_WINDOW_S = 600  # v1.14 (range r1 M3)


def _pending_creates(listed, now=None):
    """v1.14 (range r1 M3): this checkout's ledger `create` lines (and `create_failed` lines whose outcome was
    not a Vast refusal) from the last PENDING_CREATE_WINDOW_S seconds that the instance list does not show yet
    and that no later destroy line covers. Each is {"label", "dph_total"} for the guards (a missing or bad
    price counts at the cap in _burn_of). An unreadable ledger adds nothing (the list stays the primary check)."""
    now = time.time() if now is None else now
    ids = {_norm_id(i.get("id")) for i in listed if isinstance(i, dict)} - {None}
    labels = {i.get("label") for i in listed if isinstance(i, dict)}
    recent, gone = {}, set()
    try:
        with open(LEDGER) as f:
            lines = f.readlines()
    except Exception:
        return []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        ev = e.get("event")
        if ev in ("destroy", "watchdog_destroy"):
            gone.add(_norm_id(e.get("instance_id")))
            continue
        ts = e.get("ts")
        if not _is_num(ts) or not (now - PENDING_CREATE_WINDOW_S <= ts <= now + 60):
            continue
        if ev == "create" or (ev == "create_failed" and e.get("outcome") != "refused_by_vast"):
            lbl = e.get("label")
            if not isinstance(lbl, str):
                continue
            iid = _norm_id(e.get("instance_id"))
            recent[(iid, lbl) if iid is not None else (None, lbl, ts)] = {
                "label": lbl, "dph_total": e.get("dph_total"), "_id": iid}
    out = []
    for p in recent.values():
        iid = p.pop("_id")
        if iid is not None and (iid in ids or iid in gone):
            continue
        if iid is None and p["label"] in labels:
            continue
        out.append(p)
    return out


def _budget_refusal():
    return (f"not enough time left in this call to create and confirm within the MCP tool limit "
            f"(the create plus its settle re-lists need {CREATE_RESERVE_S:g} s of a {CREATE_DEADLINE_S:g} s budget); "
            "the create was NOT attempted")


def _create_fail_hint(status):
    """v1.13.1 (money F2 / evidence F3): a hint for a failed create by the API's final status. Every hint starts
    with the list_instances check: a failed create is never proof that nothing was rented."""
    first = "call list_instances before ANY retry or other create; "
    if status == 401:
        return first + "Vast rejected the API key (401): fix the vastai CLI key; do not try other offers"
    if status == 403:
        return first + "Vast answered 403 forbidden (account, permission or verification): ask the lead; do not try other offers"
    if status == 429:
        return first + ("Vast rate-limited the create (429) after the CLI's own retries, so earlier attempts were "
                        "sent; wait before anything else; do not try other offers")
    if status in (404, 410):
        return first + "the offer is likely gone; only when no new instance is listed, call search_offers again"
    if status in (400, 422):
        return first + (f"Vast rejected the request ({status}): the offer may be unavailable or an argument wrong; "
                        "read the message and the ledger argv (event create_failed)")
    if isinstance(status, int) and status >= 500:
        return first + f"Vast server error ({status}); an earlier attempt may have succeeded"
    return first + "the full command is in the local ledger (event create_failed)"


def _offer_price(offer, disk_gb):
    """v1.14 (range r1 X1): (dph, base, storage_hr) for the cap, or (None, 0, 0). The computed price is
    dph_base + storage_cost * disk_gb / 730 only when BOTH are finite numbers (base > 0, storage >= 0); a
    missing storage_cost no longer counts as free. The cap uses the HIGHER of the computed price and a valid
    dph_total (> 0); with neither valid the price is unknown and the create is refused."""
    b, sc, tot = offer.get("dph_base"), offer.get("storage_cost"), offer.get("dph_total")
    comp = base = storage_hr = None
    if _is_num(b) and b > 0 and _is_num(sc) and sc >= 0:
        base, storage_hr = float(b), float(sc) * disk_gb / 730.0
        comp = base + storage_hr
    cands = [x for x in (comp, float(tot) if _is_num(tot) and tot > 0 else None) if x is not None]
    if not cands:
        return None, 0.0, 0.0
    dph = round(max(cands), 4)
    if base is None:  # only dph_total is known: report it as the whole price
        base, storage_hr = dph, 0.0
    return dph, base, storage_hr


_SAFE_QUERY = re.compile(r"[A-Za-z0-9_.-]{1,40}")
MAX_INET_DOWN = 100000  # Mbit/s; v1.13.1 cap on min_inet_down


def _query_num(x):
    """v1.13.1 (money F5): a plain decimal for a CLI query value, never an exponent ("1e-05", "1.2e+08")."""
    from decimal import Decimal
    if isinstance(x, int) or float(x).is_integer():
        return str(int(x))
    return format(Decimal(repr(float(x))), "f")


# ---- tools: read-only ----
@mcp.tool
def budget_status() -> dict:
    """Current Vast.ai balance, hourly burn rate, and projected runway.

    burn_rate_usd_per_hr = sum of dph_total over RUNNING instances.
    runway_hours = credit / burn_rate (null when nothing is running).
    Call this before renting to see how long your credit will last.
    """
    try:
        user = _vastai_json("show", "user")
        credit = float(user.get("credit") or 0.0)
        insts = _instances_list()
        running = [i for i in insts if str(i.get("actual_status")).lower() == "running"]
        burn = round(sum(float(i.get("dph_total") or 0) for i in running), 4)
        others = len(insts) - len(running)
        # v1.14 (range r1 M9): a stopped/exited instance still bills its disk; never say "nothing is running"
        # (or "unlimited") while any instance exists.
        if burn > 0:
            note = f"~{round(credit / burn, 1)} h until credit exhausted at current burn"
        elif others:
            note = (f"no running burn counted, but {others} non-running instance(s) exist; stopped instances "
                    "still bill storage, so credit still drains (destroy them to stop billing)")
        else:
            note = "unlimited — no instance exists"
        if burn > 0 and others:
            note += f"; plus storage of {others} non-running instance(s), not counted"
        return {
            "credit_usd": round(credit, 4),
            "running_instances": len(running),
            "non_running_instances": others,
            "total_instances": len(insts),
            "burn_rate_usd_per_hr": burn,
            "runway_hours": (round(credit / burn, 2) if burn > 0 else None),
            "runway_note": note,
            "credit_only_account": bool(user.get("billing_creditonly")),
        }
    except Exception as e:
        return {"error": "could not fetch budget", "detail": str(e)[:200],
                "hint": "retry; check vastai CLI auth/network"}


@mcp.tool
def search_offers(gpu_name: str | None = None, max_price_per_hour: float | None = None,
                  num_gpus: int = 1, min_reliability: float = 0.95,
                  region: str | None = None, disk_gb: int = 10, limit: int = 10,
                  datacenter: bool = False, vms_enabled: bool | None = None,
                  verified: bool = True, min_inet_down: float | None = None) -> dict:
    """Search rentable GPU offers, cheapest first.

    gpu_name: e.g. "RTX_4090" (replace spaces with underscores); omit for any GPU.
    max_price_per_hour: cap on price_per_hour (GPU + storage $/hr).
    region: two-letter country code, e.g. "KR", "US".
    disk_gb: size you intend to rent — prices storage accurately for it (default 10).
    datacenter: True = only datacenter hosts (hosting_type=1; JungIn's 2026-10-30 rule).
    vms_enabled: True/False filters on VM-capable machines; None = no filter.
      NOTE: create_instance cannot launch a VM-type instance (vastai CLI 1.0.13 has no
      VM flag; VMs need a VM template via --template_hash) — the field is informational.
    verified: default True; datacenter hosts may be unverified, pass False to include them.
    min_inet_down: minimum measured download speed in Mbit/s (Vast's `inet_down`), applied in the
      CLI query (`inet_down>=N`); None = no filter. A low inet_down_cost (price) says nothing about speed.
    Returns {"offers": [...], "count": N, "priced_for_disk_gb": D}. Each offer has
    offer_id, gpu, num_gpus, gpu_ram_gb, price_per_hour (total = gpu_per_hour +
    storage_per_hour), gpu_per_hour, storage_per_hour, reliability, region,
    direct_port_count, cuda_version, inet_down / inet_up (Mbit/s, as measured by Vast) and
    inet_down_cost / inet_up_cost ($/GB).
    """
    gpu_name = gpu_name or None  # "" = no filter
    region = region or None
    for nm, val in (("gpu_name", gpu_name), ("region", region)):
        if val is not None and not (isinstance(val, str) and _SAFE_QUERY.fullmatch(val)):
            return {"refused": True, "reason": f"{nm}={val!r} is not allowed: only letters, digits, "
                    "'_', '.', '-' (1-40 chars; use underscores for spaces)"}
    if min_inet_down is not None and (not _is_num(min_inet_down) or not 0 <= min_inet_down <= MAX_INET_DOWN):
        # v1.13.1 (money F5): _is_num never raises (huge ints), and the value is capped
        return {"refused": True, "reason": f"min_inet_down={str(min_inet_down)[:40]} is not allowed: "
                f"a number 0..{MAX_INET_DOWN} (Mbit/s)"}
    q = [f"num_gpus={num_gpus}", "rentable=true", f"verified={'true' if verified else 'any'}",
         f"reliability>{min_reliability}", "direct_port_count>=1"]
    if datacenter:
        q.append("datacenter=true")
    if vms_enabled is not None:
        q.append(f"vms_enabled={'true' if vms_enabled else 'false'}")
    if gpu_name:
        q.append(f"gpu_name={gpu_name}")
    if max_price_per_hour:
        q.append(f"dph_total<{max_price_per_hour}")
    if region:
        q.append(f"geolocation={region}")
    if min_inet_down is not None:
        q.append(f"inet_down>={_query_num(min_inet_down)}")
    offers = _vastai_json("search", "offers", " ".join(q), "-o", "dph_total",
                          "--storage", str(disk_gb), "--limit", str(limit))
    out = []
    for o in (offers if isinstance(offers, list) else []):
        if not isinstance(o, dict):
            continue
        if o.get("id") is not None:
            _cache_offer(o)  # remember price so create_instance can verify it (aged, never raises)
        total = round(o.get("dph_total") or 0, 4)
        base = round(o.get("dph_base") or 0, 4)
        out.append({
            "offer_id": o.get("id"), "gpu": o.get("gpu_name"), "num_gpus": o.get("num_gpus"),
            "gpu_ram_gb": round((o.get("gpu_ram") or 0) / 1024, 1),
            "price_per_hour": total, "gpu_per_hour": base, "storage_per_hour": round(total - base, 4),
            "reliability": round(o.get("reliability") or 0, 3), "region": o.get("geolocation"),
            "direct_port_count": o.get("direct_port_count"), "cuda_version": o.get("cuda_max_good"),
            "datacenter": o.get("hosting_type") == 1, "vms_enabled": bool(o.get("vms_enabled")),
            "inet_down": o.get("inet_down"), "inet_up": o.get("inet_up"),
            "inet_down_cost": o.get("inet_down_cost"), "inet_up_cost": o.get("inet_up_cost"),
        })
    return {"offers": out, "count": len(out), "priced_for_disk_gb": disk_gb}


@mcp.tool
def list_instances() -> list[dict]:
    """List your instances with live utilization (no SSH needed — read from the API).

    Per instance: instance_id, status, gpu, price_per_hour, gpu_util_pct,
    cpu_util_pct, ram_used_pct, disk_used_pct, label, owner (the consumer whose slot it is,
    or None for unprefixed, foreign or legacy mcp-<x> instances), ssh (host:port).
    """
    try:
        listed = _instances_list()
    except Exception as e:  # v1.11.3: an error is reported, never an empty account
        return [{"error": "could not list instances", "detail": str(e)[:200], "hint": "retry"}]
    out = []
    for i in listed:
        if not isinstance(i, dict):  # v1.11.3: keep the row, marked unparsed
            out.append({"instance_id": None, "status": None, "gpu": None, "price_per_hour": None,
                        "gpu_util_pct": None, "cpu_util_pct": None, "ram_used_pct": None, "disk_used_pct": None,
                        "label": None, "owner": None, "ssh": None, "unparsed": True})
            continue
        try:
            host, port, _ = _ssh_endpoint(i)
        except Exception:
            host = port = None
        price = _price(i.get("dph_total"))
        row = {
            "instance_id": i.get("id"), "status": i.get("actual_status"), "gpu": i.get("gpu_name"),
            "price_per_hour": price,
            "gpu_util_pct": _pct(i.get("gpu_util")), "cpu_util_pct": _pct(i.get("cpu_util")),
            "ram_used_pct": _pct(i.get("mem_usage")), "disk_used_pct": _pct(i.get("disk_usage")),
            "label": i.get("label"), "owner": _owner(i.get("label")),
            "ssh": (f"{host}:{port}" if host and _is_own(i.get("label")) else None),
        }
        if price is None:
            row["unparsed"] = True
        out.append(row)
    return out


@mcp.tool
def instance_details(instance_id: int) -> dict:
    """Full details for one instance: status, gpu, pricing, quota, SSH endpoints, image."""
    try:
        d = _vastai_json("show", "instance", str(instance_id))
    except Exception:
        return {"instance_id": instance_id, "found": False,
                "error": "not found or not accessible"}
    if not isinstance(d, dict):
        return {"instance_id": instance_id, "found": False, "error": "not found or not accessible"}
    own = _is_own(d.get("label"))
    out = {
        "instance_id": d.get("id"), "found": True, "status": d.get("actual_status"), "gpu": d.get("gpu_name"),
        "num_gpus": d.get("num_gpus"), "price_per_hour": _price(d.get("dph_total")),
        "gpu_util_pct": _pct(d.get("gpu_util")), "cpu_cores_effective": d.get("cpu_cores_effective"),
        "gpu_frac": d.get("gpu_frac"), "host_ram_mb": d.get("cpu_ram"), "disk_gb": d.get("disk_space"),
        "ssh_direct": (f"{d.get('public_ipaddr')}:{d.get('direct_port_start')}"
                       if d.get("direct_port_start", -1) not in (-1, None) else None),
        "ssh_proxy": (f"{d.get('ssh_host')}:{d.get('ssh_port')}" if d.get("ssh_host") else None),
        "label": d.get("label"), "owner": _owner(d.get("label")), "image": d.get("image_uuid"),
    }
    if out["price_per_hour"] is None:
        out["unparsed"] = True  # v1.11.3
    if not own:  # v1.11.1: status stays visible; endpoints are this consumer's only
        out["ssh_direct"] = out["ssh_proxy"] = None
        out["redacted"] = _redacted_note()
    return out


@mcp.tool
def get_logs(instance_id: int, tail: int = 100) -> dict:
    """Container / onstart logs — only available once the instance is RUNNING. While
    it's still coming up, use creation_status() (vastai logs errors before the
    container starts). Only for instances this tool rented (label prefix "mcp-"); logs
    can hold secrets, so any other instance is refused."""
    d, err = _managed_instance(instance_id, "get_logs")
    if err:
        return err
    proc = _run(["logs", str(instance_id), "--tail", str(tail)])
    if proc.returncode != 0 or "Traceback (most recent call last)" in (proc.stderr or ""):
        return {"instance_id": instance_id, "logs": None,
                "note": "logs not available yet (instance not running). Use creation_status() for progress."}
    # v1.14.1 (range r1 S4): cut to the tail first, then masked (a Jupyter ?token=… URL, key=… lines).
    logs, total, cut = _mask_tail(proc.stdout or "", 4000)
    r = {"instance_id": instance_id, "logs": logs}
    if cut:
        r["logs_truncated"] = True
        r["logs_total_chars"] = total
    return r


@mcp.tool
def creation_status(instance_id: int) -> dict:
    """Live progress of an instance that's still coming up (provisioning / image pull).

    `progress` is the live status_msg — docker layer pulls ("...: Download complete"),
    build steps, then "success, running ...". `actual_status` goes null -> loading ->
    running. Poll this while waiting — it's the right tool during creation (get_logs
    only works once running). `phase` is a friendly interpretation.
    """
    try:
        d = _vastai_json("show", "instance", str(instance_id))
    except Exception:
        return {"instance_id": instance_id, "phase": "not_found", "ready": False,
                "error": "instance not found — may have been destroyed"}
    actual = d.get("actual_status")
    elapsed = None
    try:
        sd = d.get("start_date")
        if sd:
            elapsed = round(time.time() - float(sd), 1)
    except Exception:
        pass
    phase = ("running" if actual == "running"
             else "pulling image / building" if actual == "loading"
             else "scheduling" if actual in (None, "created")
             else str(actual))
    out = {"instance_id": instance_id, "actual_status": actual, "phase": phase,
           "progress": _mask_msg(d.get("status_msg")), "intended_status": d.get("intended_status"),
           "elapsed_seconds": elapsed, "ready": actual == "running"}
    if not _is_own(d.get("label")):  # status_msg can carry urls/ports
        out["progress"] = None
        out["redacted"] = _redacted_note()
    return out


# ---- tools: telemetry over SSH (vastai execute is broken) ----
@mcp.tool
def gpu_telemetry(instance_id: int) -> dict:
    """Live GPU telemetry from inside a RUNNING instance via SSH (nvidia-smi).

    Returns gpu, gpu_util_pct, vram_used_mib, vram_total_mib, temp_c, power_w.
    Uses SSH with your key because vastai's own `execute` is broken.
    Only for instances this tool rented (label prefix); any other instance is refused.
    """
    d, err = _managed_instance(instance_id, "gpu_telemetry")
    if err:
        return err
    status = str(d.get("actual_status"))
    if status != "running":
        if status == "loading":
            hint = "use wait_for_running()/creation_status() to track progress"
        elif status in ("exited", "stopped"):
            hint = "instance stopped — recreate it"
        else:
            hint = "check instance_details()"
        return {"error": f"instance not running (status={d.get('actual_status')})", "hint": hint}
    r = _ssh(d, "nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total,"
                "temperature.gpu,power.draw --format=csv,noheader,nounits", timeout=15, max_total=28)
    if r["exit_code"] != 0:
        stderr = r["stderr"] or ""
        if "Permission denied" in stderr:
            ssh_hint = "SSH key may not be injected yet; retry in ~30s"
        elif "not found" in stderr or "command not found" in stderr:
            ssh_hint = "nvidia-smi not available in this image"
        else:
            ssh_hint = "check the instance is reachable"
        return {"error": "ssh/nvidia-smi failed", "detail": stderr[:200], "hint": ssh_hint}
    p = [x.strip() for x in r["stdout"].strip().split(",")]
    try:
        used_mib, total_mib = float(p[2]), float(p[3])
        return {"gpu": p[0], "gpu_util_pct": float(p[1]),
                "vram_used_mib": used_mib, "vram_total_mib": total_mib,
                "vram_used_gb": round(used_mib / 1024, 2), "vram_total_gb": round(total_mib / 1024, 2),
                "temp_c": float(p[4]), "power_w": float(p[5])}
    except Exception:
        return {"raw": r["stdout"].strip()}


@mcp.tool
def run_remote(instance_id: int, command: str, timeout_seconds: int = 30) -> dict:
    """Run a shell command inside a RUNNING instance over SSH; returns stdout/stderr/exit_code.

    Use this for anything inside the box — vastai's `execute` is broken in 1.0.13.
    timeout_seconds (default 30, max 40): the command is cut off after this and a
    structured {"timed_out": true} is returned; the whole call stays under ~50 s.
    For anything longer, start it with nohup in the background and poll its log.
    Only for instances this tool rented (label starts with the prefix, "mcp-"); any other
    instance is refused, with no override (JungIn LNTQ-00019).
    """
    t0 = time.time()
    d, err = _managed_instance(instance_id, "run_remote")
    if err:
        return err
    actual_status = str(d.get("actual_status"))
    if actual_status != "running":
        return {"error": "instance not running", "status": d.get("actual_status"),
                "hint": "use wait_for_running()/creation_status() first"}
    budget = max(5, 48 - int(time.time() - t0))
    t = max(1, min(int(timeout_seconds or 30), 40, budget))
    r = _ssh(d, command, timeout=t, max_total=budget)
    # v1.14.1 (range r1 S4): stdout/stderr cut to the last RUN_REMOTE_STDOUT_MAX chars FIRST, then masked.
    for k in ("stdout", "stderr"):
        out, total, cut = _mask_tail(r.get(k) or "", RUN_REMOTE_STDOUT_MAX)
        if cut:
            r[k + "_truncated"] = True
            r[k + "_total_chars"] = total
        r[k] = out
    return r


RUN_REMOTE_STDOUT_MAX = 65536  # chars; v1.14 (range r1 S4)


# ---- tools: guarded lifecycle ----
@mcp.tool
def create_instance(offer_id: int, label: str = "job", disk_gb: int = 10,
                    image: str | None = None,
                    max_lifetime_minutes: int | None = None) -> dict:
    """Rent a GPU instance from an offer_id (obtained from search_offers).

    Price is computed for the ACTUAL disk_gb (GPU + storage), so the guard and the
    returned price_per_hour reflect what you'll really be billed.

    SAFETY GUARDS (no override exists; limits are set by JungIn in the limits file,
    ask the lead): labeled "<prefix><label>" (returned as `label`); created with
    --cancel-unavail (a failed schedule costs nothing) and --ssh --direct. Refused
    if it would exceed max concurrent instances, the max $/hr per instance, or drop
    projected runway below the minimum.

    SELF-STOP TIMER (NOT a money safety): a timer (`kill -9 1` after max_lifetime_minutes)
    is set in onstart, but a Docker test on 2026-11-05 showed it does not stop the container;
    destroy by hand with destroy_instance. Accepted range is 1..max_lifetime_min from the
    limits file (None = that configured value); anything else is refused. disk_gb must be an int 1..500.
    The price must come from the API (search cache or id lookup); the caller cannot state it.
    image: None = the default image; otherwise it must be one of the allowed images
    (ALLOWED_IMAGES in server.py, edited by JungIn only); any other image is refused.
    Only instances labelled with THIS consumer's prefix (mcp-<consumer>-) count toward
    max_concurrent (one slot per consumer, JungIn D4 / AEMQ-00031); no VASTAI_MCP_CONSUMER = refused. A create lock serialises
    the check-and-create so parallel calls cannot overshoot the cap. Invalid limits refuse.
    A failed create (v1.13.1) is re-listed 4 times over ~12 s; `refused_by_vast` only for a final 400/403/404/410/422
    with every re-list empty, otherwise "create outcome unknown". Neither proves nothing was rented: call
    list_instances before ANY retry. The whole call has a 55 s budget; the create is not attempted without 38 s left.
    After this, poll with wait_for_running().
    """
    me, why = _consumer()
    if why:
        return _consumer_refusal(why)
    if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", label):
        # v1.11.1: the full label must match the strict owner pattern, or the slot would not count it
        return {"refused": True, "reason": f"label {label!r} must be 1+ characters of A-Z a-z 0-9 . _ - only"}
    if len(label) > MAX_LABEL_SUFFIX:
        return {"refused": True, "reason": f"label suffix is {len(label)} characters; at most {MAX_LABEL_SUFFIX} "
                "are allowed so the full label mcp-<consumer>-<suffix> stays short"}
    lim = _limits()
    bad = _limit_problems(lim)
    if bad:
        return {"refused": True, "reason": "invalid limits, refusing: " + "; ".join(
            f"{k}: {v}" for k, v in sorted(bad.items())) + ". " + _limits_note()}
    if max_lifetime_minutes is None:
        max_lifetime_minutes = lim["max_lifetime_min"]
    if not _valid_lifetime(max_lifetime_minutes) or max_lifetime_minutes > lim["max_lifetime_min"]:
        return {"refused": True, "reason": f"max_lifetime_minutes={max_lifetime_minutes!r} is not allowed: "
                f"only 1..{lim['max_lifetime_min']} minutes (the timer cannot be disabled). "
                + _limits_note()}
    if not _is_int(disk_gb) or not 1 <= disk_gb <= 500:
        return {"refused": True, "reason": f"disk_gb={disk_gb!r} is not allowed: only an integer 1..500"}
    use_image = image or DEFAULT_IMAGE
    if not isinstance(use_image, str) or use_image not in ALLOWED_IMAGES:
        return {"refused": True, "reason": f"image {use_image!r} is not on the allowed-image list "
                f"{list(ALLOWED_IMAGES)}; the list is set by JungIn in server.py (ask the lead)"}
    if not _is_int(offer_id):
        return {"refused": True, "reason": f"offer_id={offer_id!r} is not an integer"}
    # --- price resolution (from the API only; the caller cannot state a price) ---
    call_deadline = _now() + CREATE_DEADLINE_S  # v1.13.1 (money F7): one budget for the whole call
    offer = _cached_offer(offer_id)  # v1.13.1 (money F4): only a cached price younger than 5 min
    if offer is None:
        # Offer found outside this session (CLI / another agent) or cached too long ago: look it up by id.
        offer, why_not = _lookup_offer(offer_id, disk_gb,
                                       deadline=min(_now() + LOOKUP_BUDGET_S, call_deadline - CREATE_RESERVE_S))
        if offer is None:
            return {"refused": True, "reason": f"{why_not}; so the price of offer {offer_id} cannot be "
                    "determined; nothing was created", "hint": "call search_offers again"}
    dph, base, storage_hr = _offer_price(offer, disk_gb)
    if dph is None or not math.isfinite(dph) or dph <= 0:
        return {"refused": True, "reason": f"price of offer {offer_id} could not be determined from the API "
                "(missing, not finite or not above 0)", "hint": "call search_offers again"}
    # --- max $/hr guard ---
    if dph > lim["max_dph"]:
        return {"refused": True, "reason": f"price ${dph}/hr (incl. {disk_gb}GB storage) exceeds the "
                f"${lim['max_dph']}/hr cap. " + _limits_note()}
    own = _own_prefix(me)
    full_label = f"{own}{label}"
    with _create_lock() as got:
        if not got:
            return {"refused": True, "reason": f"another create is in progress (create lock not taken "
                    f"within {LOCK_TIMEOUT_S:g}s); nothing was created", "hint": "retry later"}
        # --- concurrency guard: this consumer's own instances count, whatever their status ---
        guard_deadline = call_deadline - CREATE_RESERVE_S
        if _now() >= guard_deadline:
            return {"refused": True, "reason": _budget_refusal(), "hint": "retry later"}
        try:
            listed = _instances_list(deadline=guard_deadline)
            active = [i for i in listed if isinstance(i, dict) and _owner(i.get("label")) == me]
        except Exception:
            return {"refused": True, "reason": "could not verify running instances (API error)",
                    "hint": "retry later; the check cannot be skipped"}
        # v1.14 (range r1 M3): the list can lag a create; this tool's own recent creates (ledger) that the list
        # does not show yet count toward the slot, the ceiling and the burn.
        pending = _pending_creates(listed)
        mine_pending = [p for p in pending if _owner(p["label"]) == me]
        if len(active) + len(mine_pending) >= lim["max_concurrent"]:
            return {"refused": True, "reason": f"max_concurrent={lim['max_concurrent']} reached for consumer "
                    f"'{me}' ({len(active)} '{own}' instances listed, any status"
                    + (f", plus {len(mine_pending)} create(s) from the last {PENDING_CREATE_WINDOW_S // 60:g} min "
                       "in the local ledger not listed yet (the list can lag; an unknown-outcome create counts)"
                       if mine_pending else "") + "). " + _limits_note()}
        # --- account-wide ceiling (v1.11.1): ANY label counts, whatever its status ---
        everyone = list(listed) + pending  # v1.11.2: every entry counts, parseable or not; v1.14: + pending
        if len(everyone) >= ACCOUNT_MAX_INSTANCES:
            return {"refused": True, "reason": f"account-wide ceiling reached: {len(everyone)} instances on the "
                    f"account (any label, any status) >= {ACCOUNT_MAX_INSTANCES} (one per known consumer; "
                    "a constant in code). Unlabelled, website-rented and legacy mcp-<x> instances count too. "
                    + _limits_note()}
        # --- runway guard (v1.11.1): credit over the burn of EVERY active instance plus this one ---
        burn = dph + sum(_burn_of(i, lim["max_dph"]) for i in everyone)  # bad/missing price counts at max_dph
        try:
            credit = float(_vastai_json("show", "user", timeout=8, deadline=guard_deadline).get("credit") or 0)
        except Exception:
            return {"refused": True, "reason": "could not verify balance (API error)",
                    "hint": "retry later; the check cannot be skipped"}
        if not math.isfinite(credit) or not math.isfinite(burn) or burn <= 0 \
                or credit / burn < lim["min_runway_hours"]:
            rw = round(credit / burn, 2) if math.isfinite(credit) and math.isfinite(burn) and burn > 0 else credit
            return {"refused": True, "reason": f"projected runway {rw}h (credit ${credit} over ${round(burn, 4)}/h "
                    f"account-wide incl. this offer) is below the {lim['min_runway_hours']}h minimum. "
                    + _limits_note()}
        create_args = ["create", "instance", str(offer_id), "--image", use_image,
                       "--disk", str(disk_gb), "--ssh", "--direct", "--cancel-unavail", "--label", full_label]
        onstart = _build_onstart(max_lifetime_minutes)
        if onstart:
            create_args += ["--onstart-cmd", onstart]
        before_ids = {str(i.get("id")) for i in listed if isinstance(i, dict)}
        if call_deadline - _now() < CREATE_RESERVE_S:
            return {"refused": True, "reason": _budget_refusal(), "hint": "retry later"}
        try:
            # never retry a create (double-rent risk); the CLI's own retries are why the settle window exists
            resp = _vastai_json(*create_args, retries=1, timeout=CREATE_TIMEOUT_S)
            # v1.14 (range r1 M7/M2): a body that is not a dict with success true and an instance id is NOT a
            # result: the instance may exist, so it takes the same settle/re-list path as a failed call.
            if not isinstance(resp, dict) or resp.get("success") is not True \
                    or _norm_id(resp.get("new_contract") or resp.get("instance_id")) is None:
                shown = {k: v for k, v in resp.items() if k != "instance_api_key"} if isinstance(resp, dict) \
                    else resp
                raise CliError(f"create response not understood ({type(resp).__name__}: "
                               f"{_mask_msg(str(shown)[:200])})", rc=0)
        except Exception as e:
            # Outcome unknown (a timeout can follow a server-side success, and the CLI retries the PUT on
            # 429/5xx/timeouts, so a final 4xx can mask an earlier success). We still hold the create lock, so
            # any instance with our label that was not listed before is ours. v1.13.1 (money F1): re-list
            # SETTLE_RELISTS times, SETTLE_GAP_S apart, before concluding that none is listed.
            found, relists, relist_failed = [], 0, False
            for n in range(SETTLE_RELISTS):
                if n:
                    _sleep(max(0.0, min(SETTLE_GAP_S, call_deadline - _now())))
                if _now() >= call_deadline:
                    break
                try:
                    found = [i for i in _instances_list(deadline=call_deadline, timeout=8)
                             if str(i.get("label") or "") == full_label and str(i.get("id")) not in before_ids]
                    relists += 1
                except Exception:
                    relist_failed = True
                    continue
                if found:
                    break
            api_status = getattr(e, "api_status", None)
            settled = relists == SETTLE_RELISTS and not relist_failed
            refused = bool(not found and settled and api_status in REFUSAL_STATUSES)
            # v1.13: the FULL argv (masked, no length cap) + rc + stderr summary go to the ledger, so a
            # failed create can be reproduced and diagnosed; the returned message keeps the short form.
            _ledger("create_failed", offer_id=offer_id, label=full_label,
                    argv=_mask_full(" ".join(["vastai", *create_args, "--raw"])),
                    rc=getattr(e, "rc", None), stderr=getattr(e, "stderr_summary", None),
                    api_status=api_status, api_msg=getattr(e, "api_msg", None),
                    error=_mask_full(e), relist=(len(found) if relists else "failed"), relists=relists,
                    relist_failed=relist_failed,
                    outcome=("recovered_by_label" if found else "refused_by_vast" if refused else "unknown"),
                    note="vastai CLI retries the create PUT on 429/502/503/504/timeouts; the status is the last attempt's")
            if not found:
                if relists == 0:
                    relist = "every re-list FAILED, so whether an instance exists is not known"
                else:
                    relist = (f"no instance with label {full_label} was listed in {relists} re-list(s) over "
                              f"~{(relists - 1) * SETTLE_GAP_S:g} s" + (" (some re-lists failed)" if relist_failed else "")
                              + "; this is NOT proof that nothing was rented (the vastai CLI retries a create "
                              "on 429/5xx/timeouts, and the list can lag)")
                hint = _create_fail_hint(api_status)
                if refused:
                    # A final 400/403/404/410/422 and a settled empty re-list: most likely refused.
                    return {"created": False, "refused_by_vast": True, "outcome": "refused_by_vast",
                            "outcome_certain": False,
                            "status_code": api_status,
                            "reason": f"Vast most likely refused the create of offer {offer_id}: {api_status} "
                            f"{getattr(e, 'api_msg', '')}; {relist}; no retry was made", "hint": hint}
                # v1.14 (range r1 M2): unknown is null, never False ("nothing rented"); E7: the error text is
                # masked like the ledger copy and capped.
                return {"created": None, "outcome": "unknown", "outcome_certain": False, "status_code": api_status,
                        "error": f"create outcome unknown ({_mask_full(e)[:400]}); {relist}; "
                        "no retry was made (a create is never retried)", "hint": hint}
            resp = {"success": True, "new_contract": found[0].get("id"), "recovered_by_label": True}
        resp.pop("instance_api_key", None)  # SECURITY: strip secret
        iid = resp.get("new_contract") or resp.get("instance_id")
        iid = _norm_id(iid) or iid
        _ledger("create", instance_id=iid, offer_id=offer_id, gpu=offer.get("gpu_name"),
                dph_total=dph, label=full_label, max_lifetime_minutes=max_lifetime_minutes)
    return {"created": bool(resp.get("success")), "instance_id": iid, "offer_id": offer_id,
            "gpu": offer.get("gpu_name"), "price_per_hour": dph,
            "gpu_per_hour": round(base, 4), "storage_per_hour": round(storage_hr, 4),
            "label": full_label, "max_lifetime_minutes": max_lifetime_minutes,
            "auto_destruct": f"{TIMER_NOTE} (timer: {max_lifetime_minutes} min)",
            "next": "poll with wait_for_running(instance_id)"}


@mcp.tool
def wait_for_running(instance_id: int, timeout_seconds: int = 30) -> dict:
    """Poll an instance toward 'running' for a SHORT window, then return.

    Keep timeout_seconds small (default 30) and CALL THIS IN A LOOP (or poll the fast
    creation_status() tool) until ready — a single tool call that runs much past ~60s
    can hit the MCP client's tool-timeout and drop the connection. Surfaces live
    progress via status_msg; on timeout returns the last progress so you can call again.
    """
    start = time.time()
    last_status = last_msg = None
    saw_loading = False
    consecutive_failures = 0
    while time.time() - start < timeout_seconds:
        try:
            d = _vastai_json("show", "instance", str(instance_id))
        except Exception:
            consecutive_failures += 1
            if consecutive_failures >= 3:
                return {"instance_id": instance_id, "status": "unknown", "ready": False,
                        "error": "polling failed repeatedly",
                        "hint": "check vastai auth/network or instance_details()"}
            time.sleep(8)
            continue
        consecutive_failures = 0
        if not isinstance(d, dict):
            d = {}
        last_status = d.get("actual_status")
        last_msg = _mask_msg(d.get("status_msg")) if _is_own(d.get("label")) else None  # v1.11.1 redaction
        if last_status == "loading":
            saw_loading = True
        if last_status == "running":
            return {"instance_id": instance_id, "status": "running", "ready": True,
                    "waited_seconds": round(time.time() - start, 1), "last_progress": last_msg}
        if last_status in ("exited", "offline", "unknown", "stopped"):
            return {"instance_id": instance_id, "status": last_status, "ready": False,
                    "waited_seconds": round(time.time() - start, 1), "last_progress": last_msg,
                    "warning": "terminal/bad state during provisioning — destroy and try another offer"}
        time.sleep(8)
    wedged = (not saw_loading) and (last_status in (None, "created"))
    return {"instance_id": instance_id, "status": last_status, "ready": False,
            "waited_seconds": round(time.time() - start, 1), "last_progress": last_msg,
            "warning": ("never started loading (stuck scheduling) — host likely wedged; destroy and "
                        "try another offer" if wedged else
                        f"still provisioning at timeout (last: {last_msg!r}) — call again with a larger "
                        "timeout_seconds, or watch with creation_status()")}


@mcp.tool
def destroy_instance(instance_id: int) -> dict:
    """Permanently destroy an instance (irreversible; deletes its disk) and stop all billing.

    Only instances this tool rented (label starts with the server prefix) can be destroyed.
    There is no override (JungIn LNTQ-00021): any other instance is refused; destroy it on
    the Vast.ai website. The check is label-prefix only (not a ledger lookup): an instance
    named "mcp-..." by hand on the website also counts as tool-rented.
    destroyed=True only after a re-list shows the instance gone; a CLI exit 0 is not enough.
    v1.11: only this consumer's own instances (mcp-<consumer>-); another consumer's or a legacy
    mcp-<x> instance is refused naming the owner; no VASTAI_MCP_CONSUMER = refused.
    """
    me, why = _consumer()
    if why:
        r = _consumer_refusal(why); r["destroyed"] = False
        return r
    return _destroy(instance_id, me)


def watchdog_destroy(instance_id):
    """The watchdog's destroy: every mcp- instance of every consumer, legacy ones included."""
    return _destroy(instance_id, None)


def _destroy(instance_id, me):
    """me = a consumer (own slot only) or None (watchdog: any mcp- label)."""
    deadline = _now() + DESTROY_DEADLINE_S
    try:
        insts = _instances_list(deadline)
    except Exception as e:
        return {"destroyed": False, "error": f"could not list instances: {e}", "hint": "retry"}
    match = [i for i in (insts if isinstance(insts, list) else []) if _same_id(i, instance_id)]
    if not match:
        return {"destroyed": False, "reason": f"instance {instance_id} not found in your account"}
    lbl = match[0].get("label")
    if not _is_managed(lbl):
        return {"destroyed": False, "refused": True,
                "reason": f"refused: label {lbl!r} was not created by this tool (prefix '{LABEL_PREFIX}'); "
                          "destroy it on the Vast.ai website"}
    if me is not None and _owner(lbl) != me:
        r = _not_own_refusal(instance_id, lbl, "destroy_instance", me); r["destroyed"] = False
        return r
    remaining = deadline - _now()
    if remaining <= 0:
        return _destroy_failed(instance_id, lbl, f"could not confirm within {DESTROY_DEADLINE_S:g} s", "")
    proc = _run(["destroy", "instance", str(instance_id), "-y"],
                timeout=min(remaining, DESTROY_CALL_TIMEOUT_S))
    output = (proc.stdout or proc.stderr or "").strip()[:200]
    reason = None
    if proc.returncode != 0:
        reason = f"destroy CLI exit {proc.returncode}"
    else:
        # Confirm by re-listing: a CLI exit 0 can carry an error text (e.g. "failed: 401").
        for attempt in range(DESTROY_CONFIRM_TRIES):
            if deadline - _now() <= 0:
                reason = f"could not confirm within {DESTROY_DEADLINE_S:g} s"
                break
            try:
                still = [i for i in _instances_list(deadline) if _same_id(i, instance_id)]  # always a list
                reason = "still listed after destroy"
            except Exception as e:
                reason = f"could not re-list to confirm: {e}"
                still = None
            if still == []:
                reason = None
                break
            if attempt < DESTROY_CONFIRM_TRIES - 1:
                rem = deadline - _now()
                if rem <= 0:
                    reason = f"could not confirm within {DESTROY_DEADLINE_S:g} s"
                    break
                _sleep(min(DESTROY_CONFIRM_SLEEP_S, rem))
    if reason is None:
        _ledger("destroy", instance_id=instance_id, label=lbl)
        return {"destroyed": True, "instance_id": instance_id, "label": lbl, "output": output}
    return _destroy_failed(instance_id, lbl, reason, output)


def _destroy_failed(instance_id, lbl, reason, output):
    _ledger("destroy_failed", instance_id=instance_id, label=lbl, reason=reason, output=output)
    return {"destroyed": False, "instance_id": instance_id, "label": lbl, "reason": reason,
            "output": output, "hint": "check list_instances; retry destroy_instance or destroy on the Vast.ai website"}


@mcp.tool
def get_limits() -> dict:
    """Show the current effective guard limits (config-file overrides > env > defaults)
    and where they're stored. Read-only: the limits file is edited by JungIn by hand
    (ask the lead); no tool changes it."""
    lim = _limits()
    me, why = _consumer()
    lim["consumer"] = me
    lim["label_prefix"] = _own_prefix(me)
    if why:
        lim["consumer_problem"] = why
    lim["max_concurrent_scope"] = "per consumer (own mcp-<consumer>- instances only)"
    lim["account_max_instances"] = ACCOUNT_MAX_INSTANCES
    lim["account_max_instances_scope"] = ("whole account, any label (one per known consumer; constant in code, "
                                          "not configurable)")
    lim["min_runway_scope"] = "credit / (sum of every active instance's $/h + the new offer's $/h)"
    lim["config_file"] = str(CONFIG_PATH)
    return lim


if __name__ == "__main__":
    mcp.run()
