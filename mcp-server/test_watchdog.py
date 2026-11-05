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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server, watchdog  # noqa: E402

def _no_api(*a, **k): raise AssertionError("real API reached")
server._run = _no_api; server._vastai_json = _no_api
NOW = 2_000_000_000.0
watchdog._time = lambda: NOW
fails = 0
def check(name, ok, info=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  [{info}]" if info and not ok else ""))
    fails += (not ok)

def setup(insts, ledger=(), cfg=None, list_fail=False, destroy_result=None):
    Path(os.environ["VASTAI_MCP_LEDGER"]).write_text("".join(json.dumps(x) + "\n" for x in ledger))
    Path(os.environ["VASTAI_WATCHDOG_LOG"]).write_text("")
    p = Path(os.environ["VASTAI_MCP_CONFIG"])
    p.write_text(json.dumps(cfg)) if cfg is not None else (p.exists() and p.unlink())
    calls = []
    def lst(deadline=None):
        if list_fail: raise RuntimeError("API 500")
        return list(insts)
    def destroy(iid):
        calls.append(iid)
        return destroy_result or {"destroyed": True}
    server._instances_list = lst; server.destroy_instance = destroy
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
cre = lambda i, life, ts=NOW: {"ts": ts, "event": "create", "instance_id": i, "max_lifetime_minutes": life}

# under / at / over the lifetime (ledger lifetime 60)
for age, want in ((59, []), (60, []), (61, [1])):
    c = setup([inst(1, "mcp-a", age)], [cre(1, 60)])
    rc, _ = go()
    check(f"age {age} vs lifetime 60 -> destroy {want}", rc == 0 and c == want, c)
check("watchdog_destroy ledger line written", "watchdog_destroy" in ledger_events())
check("one log line per run", len(Path(os.environ["VASTAI_WATCHDOG_LOG"]).read_text().splitlines()) == 1)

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
go(); check("no start_date and no ledger: kept, never guessed", c == [], c)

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
setup([inst(14, "mcp-j", 999)], [cre(14, 60)]); server.destroy_instance = boom
rc, _ = go(); check("destroy raising: no exception, failure recorded", rc == 0 and "watchdog_failed" in ledger_events())

print(f"\n{'ALL PASS' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
