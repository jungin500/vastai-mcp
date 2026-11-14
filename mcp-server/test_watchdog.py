"""Watchdog tests, mocks only (no Vast.ai, no network).
Run: mcp-server/.venv/bin/python -B mcp-server/test_watchdog.py"""
import fcntl, io, json, os, sys, tempfile, contextlib
from pathlib import Path

d = Path(tempfile.mkdtemp())
os.environ["VASTAI_MCP_LEDGER"] = str(d / "ledger.jsonl")
os.environ["VASTAI_MCP_CONFIG"] = str(d / "cfg.json")
os.environ["VASTAI_MCP_LOCK"] = str(d / ".create.lock")
os.environ["VASTAI_WATCHDOG_LOG"] = str(d / "watchdog.log")
os.environ["VASTAI_WATCHDOG_LOCK"] = str(d / ".watchdog.lock")
os.environ["VASTAI_WATCHDOG_STATE"] = str(d / "wstate")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server, watchdog  # noqa: E402
_REAL_LIST, _REAL_WD_DESTROY = server._instances_list, server.watchdog_destroy
_REAL_VJ = server._vastai_json

def _no_api(*a, **k): raise AssertionError("real API reached")
server._run = _no_api; server._vastai_json = _no_api
NOW = 2_000_000_000.0
watchdog._time = lambda: NOW
watchdog._which = lambda n: "/fake/bin/vastai"
fails = 0
def check(name, ok, info=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  [{info}]" if info and not ok else ""))
    fails += (not ok)

def setup(insts, ledger=(), cfg=None, list_fail=False, destroy_result=None):
    Path(os.environ["VASTAI_MCP_LEDGER"]).write_text("".join(json.dumps(x) + "\n" for x in ledger))
    Path(os.environ["VASTAI_WATCHDOG_LOG"]).write_text("")
    import shutil as _sh; _sh.rmtree(os.environ["VASTAI_WATCHDOG_STATE"], ignore_errors=True)
    p = Path(os.environ["VASTAI_MCP_CONFIG"])
    p.write_text(json.dumps(cfg)) if cfg is not None else (p.exists() and p.unlink())
    calls = []
    def lst(deadline=None):
        if list_fail: raise RuntimeError("API 500")
        return list(insts)
    def destroy(iid):
        calls.append(iid)
        return destroy_result or {"destroyed": True}
    server._instances_list = lst; server.watchdog_destroy = destroy
    return calls

def go(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = watchdog.run(list(argv))
    return rc, buf.getvalue()

def ledger_events():
    return [json.loads(l)["event"] for l in Path(os.environ["VASTAI_MCP_LEDGER"]).read_text().splitlines()]

def inst(i, label, age_min):
    return {"id": i, "label": label, "start_date": NOW - age_min * 60}
def cre(i, life, ts=None):
    e = {"event": "create", "instance_id": i, "max_lifetime_minutes": life}
    if ts is not None: e["ts"] = ts
    return e

# v1.11: every consumer's mcp- instance is covered (mcp-hearth-, mcp-limenet-, legacy mcp-x)
for lbl in ("mcp-hearth-job", "mcp-limenet-job", "mcp-master-job", "mcp-legacy"):
    calls = setup([inst(31, lbl, 61)], [cre(31, 60)])
    rc, _ = go()
    check(f"V11 {lbl} past its lifetime is destroyed", rc == 0 and calls == [31], (rc, calls))
calls = setup([inst(32, "mcp-hearth-job", 59)], [cre(32, 60)]); go()
check("V11 mcp-hearth- under its lifetime is kept", calls == [], calls)

# under / at / over the lifetime (ledger lifetime 60)
for age, want in ((59, []), (60, []), (61, [1])):
    c = setup([inst(1, "mcp-a", age)], [cre(1, 60)])
    rc, _ = go()
    check(f"age {age} vs lifetime 60 -> destroy {want}", rc == 0 and c == want, c)
check("watchdog_destroy ledger line written", "watchdog_destroy" in ledger_events())
check("one run line per run", sum(l.split(" ", 1)[1].startswith("run:") for l in Path(os.environ["VASTAI_WATCHDOG_LOG"]).read_text().splitlines()) == 1)

# non-mcp never touched
c = setup([inst(2, "manual-box", 10_000), inst(3, None, 10_000), inst(4, "xmcp-", 10_000)])
rc, _ = go()
check("non-mcp instances never touched", rc == 0 and c == [], c)

# missing ledger line falls back to config
c = setup([inst(5, "mcp-b", 31)], [], cfg={"max_lifetime_min": 30})
go(); check("no ledger line: config lifetime 30 used (age 31 destroyed)", c == [5], c)
c = setup([inst(5, "mcp-b", 29)], [], cfg={"max_lifetime_min": 30})
go(); check("no ledger line: config lifetime 30 used (age 29 kept)", c == [], c)

# missing start time falls back to ledger ts
c = setup([{"id": 6, "label": "mcp-c"}], [cre(6, 60, ts=NOW - 90 * 60)])
go(); check("no start_date: ledger ts gives age 90 > 60, destroyed", c == [6], c)
c = setup([{"id": 7, "label": "mcp-d"}], [])
go(); check("no start_date and no ledger: kept on first sight (first-seen age 0)", c == [], c)

# API failure
c = setup([inst(8, "mcp-e", 999)], list_fail=True)
rc, _ = go()
check("API failure -> exit 2, no destroy", rc == 2 and c == [], (rc, c))
check("API failure -> watchdog_failed ledger line", ledger_events() == ["watchdog_failed"])

# overlapping run refused by lock
c = setup([inst(9, "mcp-f", 999)], [cre(9, 60)])
fd = os.open(os.environ["VASTAI_WATCHDOG_LOCK"], os.O_RDWR | os.O_CREAT)
fcntl.flock(fd, fcntl.LOCK_EX)
rc, out = go()
fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)
check("overlapping run refused by the lock (exit 0, no destroy)", rc == 0 and c == [] and "lock" in out, (rc, c))

# dry-run
c = setup([inst(10, "mcp-g", 200), inst(11, "mcp-h", 5), inst(12, "other", 999)], [cre(10, 60), cre(11, 60)])
rc, out = go("--dry-run")
check("dry-run destroys nothing", rc == 0 and c == [] and "would destroy 10" in out, (c, out))
print("--- dry-run output ---\n" + out.rstrip() + "\n---")

# destroy failure logged
c = setup([inst(13, "mcp-i", 999)], [cre(13, 60)], destroy_result={"destroyed": False, "reason": "still listed after destroy"})
rc, out = go()
log = Path(os.environ["VASTAI_WATCHDOG_LOG"]).read_text()
check("destroy failure -> watchdog_failed ledger + log", rc == 0 and "watchdog_failed" in ledger_events() and "1 failed" in log, (rc, log))

# destroy raising never escapes
def boom(iid): raise RuntimeError("x")
setup([inst(14, "mcp-j", 999)], [cre(14, 60)]); server.watchdog_destroy = boom
rc, _ = go(); check("destroy raising: no exception, failure recorded", rc == 0 and "watchdog_failed" in ledger_events())

# ---- v1.10.1 (review round 1) ----
W = Path(os.environ["VASTAI_WATCHDOG_STATE"])
def alerts():
    p = W / "watchdog.alert"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []
def kinds(): return [a["kind"] for a in alerts()]
LOG = lambda: Path(os.environ["VASTAI_WATCHDOG_LOG"]).read_text()

# finding 3: bounds
for name, sd in (("start_date 0", 0), ("start_date 1", 1), ("start_date '0'", "0"),
                 ("start_date 2019", 1546300800), ("start 2 min in the future", NOW + 120)):
    c = setup([{"id": 20, "label": "mcp-k", "start_date": sd}], [cre(20, 60, ts=NOW - 5 * 60)])
    go(); check(f"F3 {name} rejected, fresh instance (ledger 5 min) kept", c == [] and "bad_start_date" in kinds(), (c, kinds()))
c = setup([{"id": 21, "label": "mcp-l", "start_date": NOW - 90 * 60}], [cre(21, 60, ts=NOW - 30 * 60)])
go(); check("F3 start 60 min before ledger create ts rejected (ledger age 30 < 60 kept)", c == [] and "rejected" in LOG(), (c, LOG()))
c = setup([{"id": 22, "label": "mcp-m", "start_date": NOW - 63 * 60}], [cre(22, 60, ts=NOW - 61 * 60)])
go(); check("F3 start 2 min before ledger ts accepted (age 63 > 60 destroyed)", c == [22], c)
for bad in (True, 1.0, None, -1, "-1", "1.0", " 1", "0"):  # v1.14 E5: "1" is now a valid id
    c = setup([{"id": bad, "label": "mcp-n", "start_date": NOW - 999 * 60}], [cre(1, 60, ts=NOW - 999 * 60)])
    go(); check(f"F3 id {bad!r} rejected, nothing destroyed", c == [] and "invalid_id" in kinds(), (c, kinds()))
# finding 5 via 3: stop/start reset -> older ledger age wins
c = setup([{"id": 23, "label": "mcp-o", "start_date": NOW - 5 * 60}], [cre(23, 60, ts=NOW - 600 * 60)])
go(); check("F3/F5 API age 5 vs ledger age 600: older wins, destroyed", c == [23], c)
check("F3/F5 disagreement alerted and logged", "age_disagreement" in kinds() and "using the older" in LOG(), (kinds(), LOG()))
c = setup([{"id": 24, "label": "mcp-p", "start_date": NOW - 30 * 60}], [cre(24, 60, ts=NOW - 25 * 60)])
go(); check("F3 5 min gap is no disagreement (api age, kept, no alert)", c == [] and alerts() == [], (c, alerts()))

# finding 4: formats
c = setup([{"id": 30, "label": "mcp-q", "start_date": (NOW - 61 * 60) * 1000}], [], cfg={"max_lifetime_min": 60})
go(); check("F4 start_date in ms parsed (age 61 > config 60, destroyed)", c == [30], c)
c = setup([{"id": 30, "label": "mcp-q", "start_date": (NOW - 59 * 60) * 1000}], [], cfg={"max_lifetime_min": 60})
go(); check("F4 start_date in ms parsed (age 59 kept)", c == [], c)
from datetime import datetime, timezone
iso = datetime.fromtimestamp(NOW - 61 * 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
c = setup([{"id": 31, "label": "mcp-r", "start_date": iso}], [], cfg={"max_lifetime_min": 60})
go(); check("F4 ISO 8601 start_date parsed, no ledger (age 61 destroyed)", c == [31], (c, iso))
iso2 = datetime.fromtimestamp(NOW - 61 * 60, timezone.utc).isoformat()
c = setup([{"id": 31, "label": "mcp-r", "start_date": iso2}], [], cfg={"max_lifetime_min": 60})
go(); check("F4 ISO 8601 with +00:00 parsed", c == [31], (c, iso2))
c = setup([{"id": 32, "label": "mcp-s", "start_date": str(NOW - 61 * 60)}], [], cfg={"max_lifetime_min": 60})
go(); check("F4 numeric string seconds parsed", c == [32], c)
# first-seen fallback
c = setup([{"id": 33, "label": "mcp-t"}], [], cfg={"max_lifetime_min": 60})
go()
seen = json.loads((W / "watchdog-seen.json").read_text())
check("F4 no age: first-seen recorded + no_age alert", seen == {"33": NOW} and "no_age" in kinds(), (seen, kinds()))
watchdog._time = lambda: NOW + 61 * 60
c.clear(); go()
check("F4 no age: destroyed 61 min after first seen", c == [33], c)
watchdog._time = lambda: NOW
c = setup([{"id": 34, "label": "mcp-u", "start_date": "garbage"}], [])
go(); check("F4 unparseable start_date: bad_start_date + no_age alerts", {"bad_start_date", "no_age"} <= set(kinds()), kinds())

# finding 2: alert file, heartbeat, kept named
c = setup([inst(40, "mcp-v", 5)], [])
go()
hb = json.loads((W / "watchdog.heartbeat").read_text())
check("F2 heartbeat written each run", hb.get("ts") == NOW and hb.get("result") == "ok", hb)
check("F2 kept instance named with reason in log", "kept 40: age 5.0 <= lifetime" in LOG(), LOG())
c = setup([inst(41, "mcp-w", 999)], [], list_fail=True)
go(); go()
check("F2 two failed runs: no alert yet", "consecutive_failures" not in kinds(), kinds())
go()
a = [x for x in alerts() if x["kind"] == "consecutive_failures"]
check("F2 third failed run: consecutive_failures alert with ts/kind/instance_id", len(a) == 1 and a[0]["count"] == 3 and set(a[0]) >= {"ts", "kind", "instance_id"}, a)
check("F2 heartbeat on failure says failed", json.loads((W / "watchdog.heartbeat").read_text())["result"] == "failed")
server._instances_list = lambda deadline=None: []
go(); check("F2 a good run resets the failure count", json.loads((W / "watchdog-fails.json").read_text())["consecutive_failures"] == 0)
c = setup([inst(42, "mcp-x", 999)], [], destroy_result={"destroyed": False, "reason": "still listed"})
go()
a = [x for x in alerts() if x["kind"] == "destroy_failed"]
check("F2 failed destroy alerted with instance id", len(a) == 1 and a[0]["instance_id"] == 42, alerts())
# finding 1 (watchdog side): vastai not on PATH
c = setup([inst(43, "mcp-y", 999)], [])
watchdog._which = lambda n: None
rc, out = go()
watchdog._which = lambda n: "/fake/bin/vastai"
check("F1 vastai not on PATH: exit 2, watchdog_failed, heartbeat failed", rc == 2 and "watchdog_failed" in ledger_events()
      and json.loads((W / "watchdog.heartbeat").read_text())["reason"] == "vastai not on PATH", (rc, out))
# finding 6/7: invalid config logged
c = setup([inst(44, "mcp-z", 5)], [], cfg={"max_lifetime_min": "x"})
go(); check("F7 invalid config logged with the 180 fallback", "config invalid" in LOG() and "using 180" in LOG(), LOG())

# v1.11.1 E: end to end through the REAL server.watchdog_destroy; only the CLI layer (_vastai_json/_run) is mocked
import subprocess
for lbl in ("mcp-limenet-job", "mcp-legacy"):
    setup([], [cre(51, 60)])
    server._instances_list, server.watchdog_destroy = _REAL_LIST, _REAL_WD_DESTROY
    state = {"present": True}; cli = []
    def fj(*a, **k):
        if a[:1] == ("show",) and a[1].startswith("instances"):
            L = [dict(inst(51, lbl, 61), actual_status="running", dph_total=0.3)] if state["present"] else []
            return {"success": True, "instances": L, "next_token": None, "total_instances": len(L), "instances_found": len(L)}
        raise AssertionError(a)
    def fr(args, timeout=20):
        cli.append(list(args))
        if args[:2] == ["destroy", "instance"]: state["present"] = False
        return subprocess.CompletedProcess(args, 0, "destroying instance 51.", "")
    server._vastai_json, server._run = fj, fr
    rc, _ = go()
    check(f"E real watchdog_destroy destroys {lbl} past its lifetime via the CLI, confirmed by re-list",
          rc == 0 and cli == [["destroy", "instance", "51", "-y"]] and "destroy" in ledger_events() and not state["present"],
          (rc, cli, ledger_events()))
server._vastai_json = server._run = _no_api

# v1.12: the watchdog logs the exception type and the LAST traceback line on one line, masked
setup([], [])
server._instances_list, server._vastai_json = _REAL_LIST, _REAL_VJ
tb = ("DEPRECATED: `vastai show instances` will be removed\nTraceback (most recent call last):\n  File \"y\", line 2\n"
      "requests.exceptions.ConnectionError: Max retries exceeded token=SEKRIT2")
server._run = lambda args, timeout=20: subprocess.CompletedProcess(args, 1, "", tb)
import time as _tm; _sl = server.time.sleep; server.time.sleep = lambda *_: None
rc, _ = go(); server.time.sleep = _sl
lines = [l for l in LOG().splitlines() if "could not list" in l]
check("G v1.12 list failure logs type + last traceback line on one line, masked",
      rc == 2 and len(lines) == 1 and "RuntimeError:" in lines[0] and "ConnectionError: Max retries exceeded" in lines[0]
      and "SEKRIT2" not in LOG(), LOG())
server._vastai_json = server._run = _no_api

# v1.12.1 (review r1 m6): page 1 lists an over-lifetime mcp- instance, page 2 fails -> exit 2, nothing destroyed
import json as _j
setup([], [cre(61, 60)])
server._instances_list, server._vastai_json = _REAL_LIST, _REAL_VJ
cli2 = []
def fr2(args, timeout=20):
    cli2.append(list(args))
    if args[:2] == ["destroy", "instance"]: return subprocess.CompletedProcess(args, 0, "destroying", "")
    if "--next-token" in args: return subprocess.CompletedProcess(args, 1, "", "Traceback\nOSError: page two down key=SEKRIT3")
    body = {"success": True, "instances": [dict(inst(61, "mcp-x", 90), actual_status="running", dph_total=0.3)],
            "next_token": "p2", "total_instances": 2, "instances_found": 1}
    return subprocess.CompletedProcess(args, 0, _j.dumps(body), "")
server._run = fr2
_sl = server.time.sleep; server.time.sleep = lambda *_: None
rc, _ = go(); server.time.sleep = _sl
check("H v1.12.1 page-2 failure: exit 2, no destroy, cause logged masked",
      rc == 2 and not any(c[:2] == ["destroy", "instance"] for c in cli2) and "page two down" in LOG() and "SEKRIT3" not in LOG(),
      (rc, cli2, LOG()[-300:]))
server._vastai_json = server._run = _no_api
# ---- v1.14 range review r1 ----
import stat as _st
c = setup([{"id": "5", "label": "mcp-a", "start_date": NOW - 9999 * 60}])
go(); check("R1-E5 an mcp- instance listed with id '5' (string) is destroyed as 5", c == [5], (c, kinds()))
c = setup([{"id": "6", "label": "mcp-b", "start_date": NOW - 10 * 60}], [cre(6, 60, ts=NOW - 61 * 60)])
go(); check("R1-E5 a string id '6' finds its ledger create line (int 6) -> ledger age 61 > 60 destroyed", c == [6], (c, LOG()[-300:]))
check("R2-E5 _ledger_creates keys a string ledger id '8' as int 8", 8 in (setup([], [cre("8", 60)]) or watchdog._ledger_creates()), watchdog._ledger_creates())
c = setup([{"id": 9, "label": "mcp-d", "start_date": NOW - 10 * 60}], [cre("9", 60, ts=NOW - 61 * 60)])
go(); check("R2-E5 an int id 9 finds its ledger create line written with string id '9' -> destroyed", c == [9], (c, LOG()[-300:]))
setup([{"id": 7, "label": "mcp-c", "start_date": "garbage"}])
for pth in (watchdog.LOG_PATH, watchdog.ALERT_PATH):
    pth.parent.mkdir(parents=True, exist_ok=True); pth.touch(); os.chmod(pth, 0o644)
go()
for nm, pth in (("log", watchdog.LOG_PATH), ("alert", watchdog.ALERT_PATH), ("heartbeat", watchdog.HEARTBEAT_PATH),
                ("fails", watchdog.FAILS_PATH), ("seen", watchdog.SEEN_PATH), ("lock", watchdog.LOCK_PATH)):
    mode = _st.S_IMODE(os.stat(pth).st_mode) if pth.exists() else None
    check(f"R1-S3 watchdog {nm} file is 0600", mode == 0o600, oct(mode) if mode is not None else "missing")

print(f"\n{'ALL PASS' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
