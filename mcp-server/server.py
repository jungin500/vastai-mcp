#!/usr/bin/env python3
"""vastai-mcp — a local MCP server wrapping the Vast.ai `vastai` CLI.

Agent-friendly tools for renting and managing GPU instances: search offers,
budget/burn-rate, live telemetry, and a *guarded* create/destroy lifecycle.

Why this exists (the CLI's gaps): it adds (a) budget burn-rate / runway math and
(b) normalized live telemetry over SSH — because `vastai execute` is broken in
1.0.13 and in-container counters report host totals, not your quota.

Safety: `create_instance` enforces a label prefix, a max-concurrent cap, a
max-$/hr cap, and a min-runway check; `destroy_instance` only touches instances
this server created. Tune via env vars (see below).
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from fastmcp import FastMCP

# ---- config (override via environment) ----
LABEL_PREFIX = os.environ.get("VASTAI_MCP_LABEL_PREFIX", "mcp-")
MAX_CONCURRENT = int(os.environ.get("VASTAI_MCP_MAX_CONCURRENT", "1"))
MAX_DPH = float(os.environ.get("VASTAI_MCP_MAX_DPH", "0.50"))
MIN_RUNWAY_HOURS = float(os.environ.get("VASTAI_MCP_MIN_RUNWAY_HOURS", "1.0"))
DEFAULT_MAX_LIFETIME_MIN = int(os.environ.get("VASTAI_MCP_MAX_LIFETIME_MIN", "180"))
DEFAULT_IMAGE = os.environ.get("VASTAI_MCP_IMAGE", "vastai/base-image:@vastai-automatic-tag")
SSH_KEY = os.path.expanduser(os.environ.get("VASTAI_MCP_SSH_KEY", "~/.ssh/id_ecdsa"))
LEDGER = Path(os.environ.get(
    "VASTAI_MCP_LEDGER",
    str(Path(__file__).resolve().parent.parent / "state" / "ledger.jsonl"),
))
# Runtime-adjustable limits live here; read on every guarded call so caps can be
# changed (set_limits / editing the file) WITHOUT restarting the server.
CONFIG_PATH = Path(os.environ.get(
    "VASTAI_MCP_CONFIG",
    str(Path(__file__).resolve().parent.parent / "state" / "mcp-config.json"),
))

mcp = FastMCP("vastai")

# offer_id -> full offer dict, populated by search_offers so create_instance can
# verify price (Vast's `search offers id=X` does NOT work, so we cache instead).
_OFFER_CACHE: dict = {}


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


def _vastai_json(*args, timeout=20):
    # Retry transient CLI/network failures: 2 attempts, 1.5s apart. _run never raises
    # (timeouts become a non-zero result), so worst case stays under the MCP client's
    # ~60s tool-timeout. Raises RuntimeError on persistent failure — tool callers are
    # wrapped, so it surfaces as a tool error, never an MCP disconnect.
    proc = None
    for attempt in range(2):
        proc = _run([*args, "--raw"], timeout=timeout)
        if proc.returncode == 0:
            break
        if attempt < 1:
            time.sleep(1.5)
            continue
        raise RuntimeError(f"`vastai {' '.join(args)}` failed: {(proc.stderr or proc.stdout).strip()[:400]}")
    txt = proc.stdout.strip()
    starts = [p for p in (txt.find("["), txt.find("{")) if p != -1]
    # strict=False: some `show instance --raw` payloads contain raw control chars
    return json.loads(txt[min(starts):] if starts else txt, strict=False)


def _instances_list():
    last_exc = None
    succeeded = False
    for cmd in (("show", "instances-v1"), ("show", "instances")):
        try:
            raw = _vastai_json(*cmd)
        except Exception as e:
            last_exc = e
            continue
        succeeded = True
        if isinstance(raw, list):
            return raw
        if isinstance(raw, dict):
            for k in ("instances", "results", "data"):
                if isinstance(raw.get(k), list):
                    return raw[k]
            return []
    if not succeeded and last_exc is not None:
        # Both CLI calls failed: distinguish API failure from a genuinely-empty
        # account by re-raising rather than masquerading as "no instances".
        raise last_exc
    return []


def _ledger(event, **kw):
    try:
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with open(LEDGER, "a") as f:
            f.write(json.dumps({"ts": int(time.time()), "event": event, **kw}) + "\n")
    except Exception:
        pass


def _pct(x):
    try:
        return round(float(x or 0) * 100, 2)
    except Exception:
        return None


def _limits():
    """Effective guard limits: config-file overrides > env defaults. Re-read on
    every guarded call so an operator can change caps at runtime (set_limits, or
    editing the config file) without restarting the server."""
    lim = {"max_concurrent": MAX_CONCURRENT, "max_dph": MAX_DPH,
           "min_runway_hours": MIN_RUNWAY_HOURS, "max_lifetime_min": DEFAULT_MAX_LIFETIME_MIN}
    try:
        ov = json.load(open(CONFIG_PATH))
        if isinstance(ov, dict):
            for k in lim:
                if ov.get(k) is not None:
                    lim[k] = ov[k]
    except Exception:
        pass
    return lim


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
    opts = ["-i", SSH_KEY, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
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
    """Build the instance onstart script (key fix + money-safety self-destruct).

    (1) Reliable SSH: Vast injects the account key into /root/.ssh/authorized_keys
    but often owns the file as a non-root uid with no trailing newline -> sshd
    StrictModes ignores it ("Permission denied (publickey)"). We append our key
    (newline-safe) and chown root:root + chmod 600 so sshd accepts it.

    (2) Money-safety self-destruct: a detached timer halts the container after
    max_lifetime_minutes so a disconnected/dead client OR server cannot leave GPU
    billing running. Killing PID 1 exits the container -> 'exited' -> GPU billing
    stops. [UNVERIFIED halt mechanism — pending a live test once a slot is free.]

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


def _lookup_offer(offer_id, disk_gb):
    """Read-only lookup of one offer by id. `search offers id=X` returns [] (measured
    2026-10-30), so fetch all rentable offers (-n, ~2k rows, ~3.5 s) priced for disk_gb
    and pick the id. Returns the offer dict or None. Never raises."""
    try:
        rows = _vastai_json("search", "offers", "-n", "rentable=true", "--storage", str(disk_gb),
                            "--limit", "10000", timeout=15)
    except Exception:
        return None
    for o in rows if isinstance(rows, list) else []:
        if o.get("id") is not None and int(o["id"]) == int(offer_id):
            _OFFER_CACHE[int(offer_id)] = o
            return o
    return None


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
        return {
            "credit_usd": round(credit, 4),
            "running_instances": len(running),
            "total_instances": len(insts),
            "burn_rate_usd_per_hr": burn,
            "runway_hours": (round(credit / burn, 2) if burn > 0 else None),
            "runway_note": ("unlimited — nothing is running" if burn == 0
                            else f"~{round(credit / burn, 1)} h until credit exhausted at current burn"),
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
                  verified: bool = True) -> dict:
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
    Returns {"offers": [...], "count": N, "priced_for_disk_gb": D}. Each offer has
    offer_id, gpu, num_gpus, gpu_ram_gb, price_per_hour (total = gpu_per_hour +
    storage_per_hour), gpu_per_hour, storage_per_hour, reliability, region,
    direct_port_count, cuda_version.
    """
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
    offers = _vastai_json("search", "offers", " ".join(q), "-o", "dph_total",
                          "--storage", str(disk_gb), "--limit", str(limit))
    out = []
    for o in (offers if isinstance(offers, list) else []):
        if o.get("id") is not None:
            _OFFER_CACHE[int(o["id"])] = o  # remember price so create_instance can verify it
        total = round(o.get("dph_total") or 0, 4)
        base = round(o.get("dph_base") or 0, 4)
        out.append({
            "offer_id": o.get("id"), "gpu": o.get("gpu_name"), "num_gpus": o.get("num_gpus"),
            "gpu_ram_gb": round((o.get("gpu_ram") or 0) / 1024, 1),
            "price_per_hour": total, "gpu_per_hour": base, "storage_per_hour": round(total - base, 4),
            "reliability": round(o.get("reliability") or 0, 3), "region": o.get("geolocation"),
            "direct_port_count": o.get("direct_port_count"), "cuda_version": o.get("cuda_max_good"),
            "datacenter": o.get("hosting_type") == 1, "vms_enabled": bool(o.get("vms_enabled")),
        })
    return {"offers": out, "count": len(out), "priced_for_disk_gb": disk_gb}


@mcp.tool
def list_instances() -> list[dict]:
    """List your instances with live utilization (no SSH needed — read from the API).

    Per instance: instance_id, status, gpu, price_per_hour, gpu_util_pct,
    cpu_util_pct, ram_used_pct, disk_used_pct, label, ssh (host:port).
    """
    out = []
    for i in _instances_list():
        host, port, _ = _ssh_endpoint(i)
        out.append({
            "instance_id": i.get("id"), "status": i.get("actual_status"), "gpu": i.get("gpu_name"),
            "price_per_hour": round(float(i.get("dph_total") or 0), 4),
            "gpu_util_pct": _pct(i.get("gpu_util")), "cpu_util_pct": _pct(i.get("cpu_util")),
            "ram_used_pct": _pct(i.get("mem_usage")), "disk_used_pct": _pct(i.get("disk_usage")),
            "label": i.get("label"), "ssh": (f"{host}:{port}" if host else None),
        })
    return out


@mcp.tool
def instance_details(instance_id: int) -> dict:
    """Full details for one instance: status, gpu, pricing, quota, SSH endpoints, image."""
    try:
        d = _vastai_json("show", "instance", str(instance_id))
    except Exception:
        return {"instance_id": instance_id, "found": False,
                "error": "not found or not accessible"}
    return {
        "instance_id": d.get("id"), "found": True, "status": d.get("actual_status"), "gpu": d.get("gpu_name"),
        "num_gpus": d.get("num_gpus"), "price_per_hour": round(float(d.get("dph_total") or 0), 4),
        "gpu_util_pct": _pct(d.get("gpu_util")), "cpu_cores_effective": d.get("cpu_cores_effective"),
        "gpu_frac": d.get("gpu_frac"), "host_ram_mb": d.get("cpu_ram"), "disk_gb": d.get("disk_space"),
        "ssh_direct": (f"{d.get('public_ipaddr')}:{d.get('direct_port_start')}"
                       if d.get("direct_port_start", -1) not in (-1, None) else None),
        "ssh_proxy": (f"{d.get('ssh_host')}:{d.get('ssh_port')}" if d.get("ssh_host") else None),
        "label": d.get("label"), "image": d.get("image_uuid"),
    }


@mcp.tool
def get_logs(instance_id: int, tail: int = 100) -> dict:
    """Container / onstart logs — only available once the instance is RUNNING. While
    it's still coming up, use creation_status() (vastai logs errors before the
    container starts)."""
    proc = _run(["logs", str(instance_id), "--tail", str(tail)])
    if proc.returncode != 0 or "Traceback (most recent call last)" in (proc.stderr or ""):
        return {"instance_id": instance_id, "logs": None,
                "note": "logs not available yet (instance not running). Use creation_status() for progress."}
    return {"instance_id": instance_id, "logs": (proc.stdout or "")[-4000:]}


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
    return {"instance_id": instance_id, "actual_status": actual, "phase": phase,
            "progress": d.get("status_msg"), "intended_status": d.get("intended_status"),
            "elapsed_seconds": elapsed, "ready": actual == "running"}


# ---- tools: telemetry over SSH (vastai execute is broken) ----
@mcp.tool
def gpu_telemetry(instance_id: int) -> dict:
    """Live GPU telemetry from inside a RUNNING instance via SSH (nvidia-smi).

    Returns gpu, gpu_util_pct, vram_used_mib, vram_total_mib, temp_c, power_w.
    Uses SSH with your key because vastai's own `execute` is broken.
    """
    try:
        d = _vastai_json("show", "instance", str(instance_id), timeout=8)
    except Exception:
        return {"error": "instance not found"}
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
    """
    t0 = time.time()
    try:
        d = _vastai_json("show", "instance", str(instance_id), timeout=8)
    except Exception:
        return {"error": "instance not found"}
    actual_status = str(d.get("actual_status"))
    if actual_status != "running":
        return {"error": "instance not running", "status": d.get("actual_status"),
                "hint": "use wait_for_running()/creation_status() first"}
    budget = max(5, 48 - int(time.time() - t0))
    t = max(1, min(int(timeout_seconds or 30), 40, budget))
    return _ssh(d, command, timeout=t, max_total=budget)


# ---- tools: guarded lifecycle ----
@mcp.tool
def create_instance(offer_id: int, label: str = "job", disk_gb: int = 10,
                    image: str | None = None,
                    price_per_hour: float | None = None, force: bool = False,
                    max_lifetime_minutes: int | None = None) -> dict:
    """Rent a GPU instance from an offer_id (obtained from search_offers).

    Price is computed for the ACTUAL disk_gb (GPU + storage), so the guard and the
    returned price_per_hour reflect what you'll really be billed.

    SAFETY GUARDS (tunable via set_limits/env, or pass force=True to override for
    this one call): labeled "<prefix><label>" (returned as `label`); created with
    --cancel-unavail (a failed schedule costs nothing) and --ssh --direct. Refused
    if it would exceed max concurrent instances, the max $/hr per instance, or drop
    projected runway below the minimum.

    MONEY SAFETY: a self-destruct timer is baked into onstart so the instance halts
    itself after max_lifetime_minutes even if this client/server disconnects (pass 0
    to disable). After this, poll with wait_for_running(). [UNVERIFIED: the kill-PID-1
    halt is not yet confirmed on a live instance — do not rely on it as the sole safety]
    """
    lim = _limits()
    warnings: list = []
    if max_lifetime_minutes is None:
        max_lifetime_minutes = lim["max_lifetime_min"]
    # --- concurrency guard ---
    try:
        active = [i for i in _instances_list()
                  if str(i.get("actual_status")).lower() in ("running", "loading", "created")]
    except Exception:
        if not force:
            return {"refused": True, "reason": "could not verify running instances (API error)",
                    "hint": "retry, or pass force=True to skip the check"}
        active = None
    if active is not None and len(active) >= lim["max_concurrent"] and not force:
        return {"refused": True, "reason": f"max_concurrent={lim['max_concurrent']} reached "
                f"({len(active)} active). Raise it: set_limits(max_concurrent={len(active)+1}), "
                f"or pass force=True for this one call."}
    # --- price resolution ---
    offer = _OFFER_CACHE.get(int(offer_id))
    if offer is None:
        # Offer found outside this session (CLI / another agent): look it up by id
        # rather than refusing (2026-10-30 "price not known" trap).
        offer = _lookup_offer(offer_id, disk_gb)
    base = float(offer.get("dph_base") or 0) if offer else 0.0
    storage_cost = float(offer.get("storage_cost") or 0) if offer else 0.0  # $/GB/month
    storage_hr = storage_cost * disk_gb / 730.0
    dph = round(base + storage_hr, 4) if base else (float(offer.get("dph_total") or 0) if offer else 0.0)
    if offer is None or dph <= 0:
        if price_per_hour is not None:
            dph = float(price_per_hour)
            base = dph
            storage_hr = 0.0
        else:
            return {"refused": True, "reason": f"offer {offer_id} not found among rentable offers "
                    "(looked up by id; it may be rented or gone)",
                    "hint": "call search_offers again, or pass price_per_hour=<$/hr> to proceed "
                            "(caps still apply unless force=True)"}
    # --- max $/hr guard ---
    if dph > lim["max_dph"]:
        if not force:
            return {"refused": True, "reason": f"price ${dph}/hr (incl. {disk_gb}GB storage) exceeds the "
                    f"${lim['max_dph']}/hr cap. Raise it: set_limits(max_dph={dph}), or pass force=True "
                    f"for this one call."}
        warnings.append(f"max_dph cap (${lim['max_dph']}/hr) bypassed with force=True: ${dph}/hr")
    # --- runway guard ---
    try:
        credit = float(_vastai_json("show", "user").get("credit") or 0)
    except Exception:
        if not force:
            return {"refused": True, "reason": "could not verify balance (API error)",
                    "hint": "retry, or pass force=True"}
        credit = None
    if credit is not None and credit / dph < lim["min_runway_hours"]:
        if not force:
            return {"refused": True, "reason": f"projected runway {round(credit / dph, 2)}h is below the "
                    f"{lim['min_runway_hours']}h minimum. Lower it: set_limits(min_runway_hours=N), "
                    f"or pass force=True for this one call."}
        warnings.append(f"min_runway_hours ({lim['min_runway_hours']}h) bypassed with force=True: "
                        f"projected {round(credit / dph, 2)}h")
    full_label = f"{LABEL_PREFIX}{label}"
    create_args = ["create", "instance", str(offer_id), "--image", image or DEFAULT_IMAGE,
                   "--disk", str(disk_gb), "--ssh", "--direct", "--cancel-unavail", "--label", full_label]
    onstart = _build_onstart(max_lifetime_minutes)
    if onstart:
        create_args += ["--onstart-cmd", onstart]
    try:
        resp = _vastai_json(*create_args)
    except Exception as e:
        return {"created": False, "error": f"create failed: {e}",
                "hint": "retry; check vastai auth / offer availability"}
    resp.pop("instance_api_key", None)  # SECURITY: strip secret
    iid = resp.get("new_contract") or resp.get("instance_id")
    _ledger("create", instance_id=iid, offer_id=offer_id, gpu=(offer.get("gpu_name") if offer else None),
            dph_total=dph, label=full_label, max_lifetime_minutes=max_lifetime_minutes, forced=bool(force))
    out = {"created": bool(resp.get("success")), "instance_id": iid, "offer_id": offer_id,
           "gpu": (offer.get("gpu_name") if offer else None), "price_per_hour": dph,
           "gpu_per_hour": round(base, 4), "storage_per_hour": round(storage_hr, 4),
           "label": full_label, "max_lifetime_minutes": max_lifetime_minutes,
           "auto_destruct": (f"self-halts after {max_lifetime_minutes} min (money safety)"
                             if max_lifetime_minutes else "disabled"),
           "forced": bool(force),
           "next": "poll with wait_for_running(instance_id)"}
    if warnings:
        out["warnings"] = warnings
    return out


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
        last_status, last_msg = d.get("actual_status"), d.get("status_msg")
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
def destroy_instance(instance_id: int, force: bool = False) -> dict:
    """Permanently destroy an instance (irreversible; deletes its disk) and stop all billing.

    Only instances created by THIS server (label starts with the server prefix) can be
    destroyed by default — a safety rail against nuking unrelated instances. The check
    is label-prefix only (not a ledger lookup); pass force=True to override and destroy
    an unmanaged instance anyway.
    """
    try:
        insts = _instances_list()
    except Exception as e:
        return {"destroyed": False, "error": f"could not list instances: {e}", "hint": "retry"}
    match = [i for i in insts if int(i.get("id", -1)) == int(instance_id)]
    if not match:
        return {"destroyed": False, "reason": f"instance {instance_id} not found in your account"}
    lbl = str(match[0].get("label") or "")
    unmanaged = not lbl.startswith(LABEL_PREFIX)
    if unmanaged and not force:
        return {"destroyed": False,
                "reason": f"refused: label '{lbl}' was not created by this server "
                          f"(prefix '{LABEL_PREFIX}')",
                "hint": f"pass force=True to destroy it anyway, or run: "
                        f"vastai destroy instance {instance_id} -y"}
    proc = _run(["destroy", "instance", str(instance_id), "-y"])
    _ledger("destroy", instance_id=instance_id, label=lbl, forced=bool(unmanaged and force))
    return {"destroyed": proc.returncode == 0, "instance_id": instance_id,
            "forced": bool(unmanaged and force), "label": lbl,
            "output": (proc.stdout or proc.stderr).strip()[:200]}


@mcp.tool
def get_limits() -> dict:
    """Show the current effective guard limits (config-file overrides > env > defaults)
    and where they're stored. Change them at runtime with set_limits()."""
    lim = _limits()
    lim["label_prefix"] = LABEL_PREFIX
    lim["config_file"] = str(CONFIG_PATH)
    return lim


@mcp.tool
def set_limits(max_concurrent: int | None = None, max_dph: float | None = None,
               min_runway_hours: float | None = None, max_lifetime_min: int | None = None) -> dict:
    """Adjust the spend guards at RUNTIME — persisted to the config file and applied on
    the next call, no server restart needed. Operator control: raising a cap is a
    deliberate spend authorization. Pass only the field(s) you want to change.
    """
    try:
        cur = json.load(open(CONFIG_PATH))
        if not isinstance(cur, dict):
            cur = {}
    except Exception:
        cur = {}
    for k, v in (("max_concurrent", max_concurrent), ("max_dph", max_dph),
                 ("min_runway_hours", min_runway_hours), ("max_lifetime_min", max_lifetime_min)):
        if v is not None:
            cur[k] = v
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        json.dump(cur, f, indent=2)
    return {"updated": True, "effective": _limits(), "config_file": str(CONFIG_PATH)}


if __name__ == "__main__":
    mcp.run()
