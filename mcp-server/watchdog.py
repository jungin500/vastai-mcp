#!/usr/bin/env python3
"""Mac-side watchdog (JungIn LNTQ-00016 round 2, "Mac-side watchdog (Recommended)").

Destroy-only. Run by launchd every 10 minutes. It lists instances through the server's own
code path and, for every instance whose label starts with "mcp-" and whose age exceeds its
lifetime, calls server.destroy_instance (which re-checks the prefix and confirms by a re-list).
It never creates anything and never touches a non-"mcp-" instance.

  lifetime = the ledger create line's max_lifetime_minutes for that id, else config max_lifetime_min
  age      = now - API start_date, else now - the ledger create ts

Exit 0 normally (also when another run holds the lock), 2 on API failure. Never raises.
Usage: watchdog.py [--dry-run]
"""
from __future__ import annotations

import fcntl
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: E402

STATE = Path(__file__).resolve().parent.parent / "state"
LOG_PATH = Path(os.environ.get("VASTAI_WATCHDOG_LOG", str(STATE / "watchdog.log")))
LOCK_PATH = Path(os.environ.get("VASTAI_WATCHDOG_LOCK", str(STATE / ".watchdog.lock")))
_time = time.time  # tests replace this


def _ledger_creates():
    """id -> last create line from the ledger. A missing/unreadable ledger is an empty map."""
    out = {}
    try:
        with open(server.LEDGER) as f:
            for line in f:
                try:
                    e = json.loads(line)
                    if isinstance(e, dict) and e.get("event") == "create":
                        out[int(e["instance_id"])] = e
                except Exception:
                    continue
    except Exception:
        pass
    return out


def _config_lifetime():
    try:
        v = server._limits().get("max_lifetime_min")
    except Exception:
        v = None
    # An invalid config must not disable the watchdog: fall back to the built-in limit.
    return v if server._valid_lifetime(v) else server.BUILTIN_MAX_LIFETIME_MIN


def _log(msg):
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%S%z") + " " + msg + "\n")
    except Exception:
        pass


def _plan(insts, creates, cfg_life, now):
    """Return (due, kept): due = [(id, label, age_min, life_min, src)], for mcp- instances only."""
    due, kept = [], 0
    for i in insts:
        if not isinstance(i, dict) or not server._is_managed(i.get("label")):
            continue
        try:
            iid = int(i.get("id"))
        except Exception:
            continue
        c = creates.get(iid)
        life = c.get("max_lifetime_minutes") if c else None
        if not server._valid_lifetime(life):
            life = cfg_life
        start, src = None, "api"
        try:
            sd = i.get("start_date")
            start = float(sd) if sd else None
        except Exception:
            start = None
        if start is None and c and c.get("ts"):
            start, src = float(c["ts"]), "ledger"
        if start is None:
            kept += 1  # no age known: never guess
            continue
        age = (now - start) / 60.0
        if age > life:
            due.append((iid, i.get("label"), round(age, 1), life, src))
        else:
            kept += 1
    return due, kept


def run(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    dry = "--dry-run" in argv
    fd = None
    try:
        try:
            LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(LOCK_PATH), os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            _log("skipped: another watchdog run holds the lock")
            print("skipped: another watchdog run holds the lock")
            return 0
        try:
            insts = server._instances_list()
        except Exception as e:
            server._ledger("watchdog_failed", reason=f"list failed: {e}"[:200])
            _log(f"exit 2: could not list instances: {e}"[:300])
            print(f"API failure: could not list instances: {e}")
            return 2
        due, kept = _plan(insts if isinstance(insts, list) else [], _ledger_creates(),
                          _config_lifetime(), _time())
        if dry:
            for iid, lbl, age, life, src in due:
                print(f"would destroy {iid} {lbl} age={age}min lifetime={life}min (age from {src})")
            _log(f"dry-run: {len(due)} due, {kept} kept")
            print(f"dry-run: {len(due)} due, {kept} kept")
            return 0
        ok = failed = 0
        for iid, lbl, age, life, src in due:
            try:
                r = server.destroy_instance(iid)
            except Exception as e:
                r = {"destroyed": False, "reason": f"raised {type(e).__name__}: {e}"}
            if r.get("destroyed"):
                ok += 1
                server._ledger("watchdog_destroy", instance_id=iid, label=lbl,
                               age_min=age, lifetime_min=life, age_from=src)
            else:
                failed += 1
                server._ledger("watchdog_failed", instance_id=iid, label=lbl,
                               reason=str(r.get("reason") or r.get("error"))[:200])
        _log(f"run: {len(due)} due, {ok} destroyed, {failed} failed, {kept} kept")
        print(f"run: {len(due)} due, {ok} destroyed, {failed} failed, {kept} kept")
        return 0
    except Exception as e:  # never raise
        _log(f"exit 2: unexpected {type(e).__name__}: {e}"[:300])
        return 2
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(run())
