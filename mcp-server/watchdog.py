#!/usr/bin/env python3
"""Mac-side watchdog (JungIn LNTQ-00016 round 2, "Mac-side watchdog (Recommended)").

Destroy-only. Run by launchd every 10 minutes. It lists instances through the server's own
code path and, for every instance whose label starts with "mcp-" and whose age exceeds its
lifetime, calls server.watchdog_destroy (the shared destroy path: re-checks the "mcp-" prefix, any consumer or legacy, and confirms by a re-list).
It never creates anything and never touches a non-"mcp-" instance.

  lifetime = the ledger create line's max_lifetime_minutes for that id, else config max_lifetime_min
  age      = from API start_date (seconds, ms or ISO 8601, sanity-bounded) and the ledger create ts;
             the OLDER one wins when they disagree by > 10 min; with neither, a first-seen time
             kept in state/watchdog-seen.json (and an alert)

Visibility: state/watchdog.heartbeat (one JSON object, rewritten every run) and
state/watchdog.alert (one JSON line appended per problem: ts, kind, instance_id).

Exit 0 normally (also when another run holds the lock), 2 on API failure. Never raises.
Usage: watchdog.py [--dry-run]
"""
from __future__ import annotations

import fcntl
import json
import shutil
from datetime import datetime
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: E402

STATE = Path(__file__).resolve().parent.parent / "state"
LOG_PATH = Path(os.environ.get("VASTAI_WATCHDOG_LOG", str(STATE / "watchdog.log")))
LOCK_PATH = Path(os.environ.get("VASTAI_WATCHDOG_LOCK", str(STATE / ".watchdog.lock")))
WSTATE = Path(os.environ.get("VASTAI_WATCHDOG_STATE", str(STATE)))
ALERT_PATH = WSTATE / "watchdog.alert"
HEARTBEAT_PATH = WSTATE / "watchdog.heartbeat"
SEEN_PATH = WSTATE / "watchdog-seen.json"
FAILS_PATH = WSTATE / "watchdog-fails.json"
FAIL_ALERT_AFTER = 3          # consecutive failed runs before an alert
WATCHDOG_LIST_DEADLINE_S = 120.0  # v1.12.1: whole listing (all pages); launchd has no 60 s client limit
MIN_START = 1577836800.0      # 2020-01-01T00:00:00Z: an earlier start_date is bogus
FUTURE_SLACK = 60.0           # a start more than 60 s in the future is bogus
LEDGER_SLACK = 300.0          # a start more than 5 min before the ledger create ts is bogus
DISAGREE_MIN = 10.0           # API vs ledger age disagreement threshold, minutes
_time = time.time  # tests replace this
_which = shutil.which  # tests replace this


def _ledger_creates():
    """id -> last create line from the ledger. A missing/unreadable ledger is an empty map."""
    out = {}
    try:
        with open(server.LEDGER) as f:
            for line in f:
                try:
                    e = json.loads(line)
                    if isinstance(e, dict) and e.get("event") == "create" and _valid_id(e.get("instance_id")):
                        out[server._norm_id(e["instance_id"])] = e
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
    if server._valid_lifetime(v):
        return v
    _log(f"config invalid (max_lifetime_min={v!r}), using {server.BUILTIN_MAX_LIFETIME_MIN}")
    return server.BUILTIN_MAX_LIFETIME_MIN


def _open_private(path, flags):
    """v1.14 (range r1 S3): open a state file owner-only (0600), also when it already existed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), flags, 0o600)
    os.fchmod(fd, 0o600)
    return fd


def _log(msg):
    try:
        with os.fdopen(_open_private(LOG_PATH, os.O_WRONLY | os.O_APPEND | os.O_CREAT), "a") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%S%z") + " " + msg + "\n")
    except Exception:
        pass


def _valid_id(v):
    """v1.14 (range r1 E5): a positive int or an int-like digit string (server._norm_id); was int only, so an
    mcp- instance listed with id "5" was never destroyed."""
    return server._norm_id(v) is not None


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _parse_start(sd):
    """start_date -> epoch seconds or None. Accepts seconds, milliseconds (by magnitude) and ISO 8601."""
    if sd is None or isinstance(sd, bool) or sd == "":
        return None
    if isinstance(sd, str):
        try:
            v = float(sd)
        except ValueError:
            try:
                dt = datetime.fromisoformat(sd.strip().replace("Z", "+00:00"))
            except ValueError:
                return None
            if dt.tzinfo is None:
                return None  # a naive time has no zone: unusable as an age
            return dt.timestamp()
    elif _num(sd):
        v = float(sd)
    else:
        return None
    if v != v:  # NaN
        return None
    return v / 1000.0 if v > 1e11 else v  # > 1e11 s is year 5138: it is milliseconds


def _write_json(path, obj):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with os.fdopen(_open_private(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "w") as f:
            f.write(json.dumps(obj))
        os.replace(tmp, path)
    except Exception:
        pass


def _read_json(path, default):
    try:
        v = json.loads(path.read_text())
        return v if isinstance(v, type(default)) else default
    except Exception:
        return default


def _alert(kind, instance_id=None, **kw):
    line = {"ts": _time(), "kind": kind, "instance_id": instance_id, **kw}
    try:
        with os.fdopen(_open_private(ALERT_PATH, os.O_WRONLY | os.O_APPEND | os.O_CREAT), "a") as f:
            f.write(json.dumps(line) + "\n")
    except Exception:
        pass
    _log(f"ALERT {kind} instance={instance_id} {json.dumps(kw)}"[:300])


def _age(i, iid, c, now, seen, notes):
    """(age_min, src) for one instance. Appends (kind, iid, info) problems to notes."""
    led = c.get("ts") if c else None
    led = float(led) if _num(led) and MIN_START < float(led) <= now + FUTURE_SLACK else None
    raw = i.get("start_date")
    api = _parse_start(raw)
    if api is not None:
        bad = None
        if api <= MIN_START:
            bad = "before 2020-01-01"
        elif api > now + FUTURE_SLACK:
            bad = "more than 60 s in the future"
        elif led is not None and api < led - LEDGER_SLACK:
            bad = "more than 5 min before the ledger create ts"
        if bad:
            _log(f"instance {iid}: start_date {raw!r} rejected ({bad})"[:300])
            api = None
    if raw not in (None, "") and api is None:
        notes.append(("bad_start_date", iid, {"start_date": str(raw)[:60]}))
    if api is not None and led is not None:
        a_api, a_led = (now - api) / 60.0, (now - led) / 60.0
        if abs(a_api - a_led) > DISAGREE_MIN:
            # The API start is bounded above to >= ledger ts - 5 min, so a > 10 min gap means the
            # ledger shows the OLDER birth. A stop/start may reset start_date on Vast (review
            # finding 5); taking the younger age would let a restarted old instance live forever.
            # The ledger create ts is our own record of the rent, so the older age wins.
            older = max(a_api, a_led)
            notes.append(("age_disagreement", iid, {"api_age_min": round(a_api, 1),
                                                    "ledger_age_min": round(a_led, 1)}))
            _log(f"instance {iid}: API age {a_api:.1f} min vs ledger age {a_led:.1f} min disagree; "
                 f"using the older {older:.1f} min")
            return older, "ledger(older)" if older == a_led else "api(older)"
        return a_api, "api"
    if api is not None:
        return (now - api) / 60.0, "api"
    if led is not None:
        return (now - led) / 60.0, "ledger"
    # No age at all: count from the first time this watchdog saw the instance.
    first = seen.get(str(iid))
    if not _num(first) or first > now:
        first = now
        seen[str(iid)] = first
    notes.append(("no_age", iid, {"first_seen": first}))
    return (now - first) / 60.0, "first_seen"


def _plan(insts, creates, cfg_life, now, seen=None, notes=None):
    """Return (due, kept): due = [(id, label, age_min, life_min, src)], kept = [(id, reason)],
    for mcp- instances only."""
    seen = {} if seen is None else seen
    notes = [] if notes is None else notes
    due, kept = [], []
    for i in insts:
        if not isinstance(i, dict) or not server._is_managed(i.get("label")):
            continue
        iid = server._norm_id(i.get("id"))
        if iid is None:
            _log(f"skipped mcp- instance with invalid id {i.get('id')!r}"[:300])
            notes.append(("invalid_id", None, {"id": repr(i.get("id"))[:60], "label": str(i.get("label"))[:60]}))
            continue
        c = creates.get(iid)
        life = c.get("max_lifetime_minutes") if c else None
        if not server._valid_lifetime(life):
            life = cfg_life
        age, src = _age(i, iid, c, now, seen, notes)
        if age > life:
            due.append((iid, i.get("label"), round(age, 1), life, src))
        else:
            kept.append((iid, f"age {age:.1f} <= lifetime {life} min (age from {src})"))
    return due, kept


def _heartbeat(result, **kw):
    _write_json(HEARTBEAT_PATH, {"ts": _time(), "result": result, **kw})


def _record_run(failed):
    """Track consecutive failed runs; alert at FAIL_ALERT_AFTER and every run after it."""
    n = _read_json(FAILS_PATH, {}).get("consecutive_failures", 0) if failed else 0
    n = (n + 1) if failed else 0
    _write_json(FAILS_PATH, {"consecutive_failures": n})
    if n >= FAIL_ALERT_AFTER:
        _alert("consecutive_failures", None, count=n)
    return n


def run(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    dry = "--dry-run" in argv
    fd = None
    try:
        try:
            fd = _open_private(LOCK_PATH, os.O_RDWR | os.O_CREAT)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            _log("skipped: another watchdog run holds the lock")
            print("skipped: another watchdog run holds the lock")
            return 0  # the holder writes the heartbeat
        if _which("vastai") is None:
            msg = "vastai not found on PATH " + os.environ.get("PATH", "")
            server._ledger("watchdog_failed", reason=msg[:200])
            _log(f"exit 2: {msg}"[:300])
            print(f"API failure: {msg}")
            n = _record_run(True)
            _heartbeat("failed", reason="vastai not on PATH", consecutive_failures=n)
            return 2
        try:
            insts = server._instances_list(server._now() + WATCHDOG_LIST_DEADLINE_S)
        except Exception as e:
            err = " ".join(f"{type(e).__name__}: {server._mask_msg(str(e))}".split())  # one log line, masked (r1 m4)
            server._ledger("watchdog_failed", reason=f"list failed: {err}"[:600])
            _log(f"exit 2: could not list instances: {err}"[:900])
            print(f"API failure: could not list instances: {err}")
            n = _record_run(True)
            _heartbeat("failed", reason="list failed", consecutive_failures=n)
            return 2
        seen = _read_json(SEEN_PATH, {})
        notes = []
        now = _time()
        due, kept = _plan(insts if isinstance(insts, list) else [], _ledger_creates(),
                          _config_lifetime(), now, seen, notes)
        listed = {str(i.get("id")) for i in insts if isinstance(i, dict)} if isinstance(insts, list) else set()
        if not dry:
            _write_json(SEEN_PATH, {k: v for k, v in seen.items() if k in listed})
        for iid, why in kept:
            _log(f"kept {iid}: {why}")
        if dry:
            for iid, lbl, age, life, src in due:
                print(f"would destroy {iid} {lbl} age={age}min lifetime={life}min (age from {src})")
            for kind, iid, info in notes:
                print(f"problem {kind} instance={iid} {json.dumps(info)}")
            _log(f"dry-run: {len(due)} due, {len(kept)} kept")
            print(f"dry-run: {len(due)} due, {len(kept)} kept")
            _heartbeat("dry-run", due=len(due), kept=len(kept))
            return 0
        for kind, iid, info in notes:
            _alert(kind, iid, **info)
        ok = failed = 0
        for iid, lbl, age, life, src in due:
            try:
                r = server.watchdog_destroy(iid)
            except Exception as e:
                r = {"destroyed": False, "reason": f"raised {type(e).__name__}: {e}"}
            if r.get("destroyed"):
                ok += 1
                server._ledger("watchdog_destroy", instance_id=iid, label=lbl,
                               age_min=age, lifetime_min=life, age_from=src)
            else:
                failed += 1
                reason = str(r.get("reason") or r.get("error"))[:200]
                server._ledger("watchdog_failed", instance_id=iid, label=lbl, reason=reason)
                _alert("destroy_failed", iid, reason=reason)
        n = _record_run(failed > 0)
        _log(f"run: {len(due)} due, {ok} destroyed, {failed} failed, {len(kept)} kept")
        print(f"run: {len(due)} due, {ok} destroyed, {failed} failed, {len(kept)} kept")
        _heartbeat("ok" if not failed else "failed", due=len(due), destroyed=ok, failed=failed,
                   kept=len(kept), consecutive_failures=n)
        return 0
    except Exception as e:  # never raise
        _log(f"exit 2: unexpected {type(e).__name__}: {e}"[:300])
        try:
            n = _record_run(True)
            _heartbeat("failed", reason=f"unexpected {type(e).__name__}", consecutive_failures=n)
        except Exception:
            pass
        return 2
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(run())
