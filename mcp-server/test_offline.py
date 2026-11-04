"""Offline tests (no Vast.ai account, no instance, no spend).

Run: uv run --project mcp-server python mcp-server/test_offline.py
A fake `ssh` on PATH records whether it could read stdin and sleeps past the timeout.
"""
import os, stat, subprocess, sys, tempfile, time

d = tempfile.mkdtemp()
probe = os.path.join(d, "stdin_seen")
fake = os.path.join(d, "ssh")
open(fake, "w").write(f"""#!/bin/sh
# read whatever stdin gives within 1s, record it, then hang like `sleep 40`
dd bs=1 count=64 2>/dev/null > {probe} &
sleep 1; kill $! 2>/dev/null
sleep 60
""")
os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server  # noqa: E402
_real_limits = server._limits

fails = 0
def check(name, ok, info=""):
    global fails
    fails += 0 if ok else 1
    print(("PASS " if ok else "FAIL ") + name, info)

# 1. a hanging ssh returns a structured timeout within budget and never reads stdin.
r, w = os.pipe()
os.write(w, b'{"jsonrpc":"2.0","id":7,"method":"tools/call"}\n')  # simulated MCP frame on our stdin
saved = os.dup(0); os.dup2(r, 0)
inst = {"public_ipaddr": "127.0.0.1", "direct_port_start": 2222}
t0 = time.time()
res = server._ssh(inst, "sleep 40; tail x", timeout=5, max_total=8)
el = time.time() - t0
os.dup2(saved, 0)
check("ssh timeout is structured", res.get("timed_out") is True and res["exit_code"] == -1, res)
check("ssh call bounded (<10s)", el < 10, f"{el:.1f}s")
seen = open(probe).read() if os.path.exists(probe) else ""
check("ssh did not consume server stdin", seen == "", repr(seen))
check("our stdin frame still intact", os.read(r, 64).startswith(b'{"jsonrpc"'))

# 2. per-attempt timeout is clipped to the remaining budget
t0 = time.time(); server._ssh(inst, "x", timeout=30, max_total=3); el = time.time() - t0
check("attempt clipped to max_total", el < 5, f"{el:.1f}s")

# 3. _run passes stdin=DEVNULL
orig = subprocess.run; seen_kw = {}
def spy(*a, **k): seen_kw.update(k); return subprocess.CompletedProcess(a, 0, "[]", "")
subprocess.run = spy
server._run(["show", "user"])
subprocess.run = orig
check("_run uses stdin=DEVNULL", seen_kw.get("stdin") is subprocess.DEVNULL)

# 4. create_instance looks an uncached offer up by id instead of refusing; cap still applies
calls = []
def fake_json(*args, timeout=20):
    calls.append(args)
    if args[:2] == ("show", "instances-v1"): return []
    if args[:2] == ("search", "offers"): return [{"id": 123, "dph_base": 0.44, "storage_cost": 1.0, "gpu_name": "RTX 3090"}]
    if args[:2] == ("show", "user"): return {"credit": 100}
    raise AssertionError(args)
server._vastai_json = fake_json
server._limits = lambda: {"max_concurrent": 1, "max_dph": 0.45, "min_runway_hours": 1, "max_lifetime_min": 60}
out = server.create_instance.fn(offer_id=123, disk_gb=10) if hasattr(server.create_instance, "fn") else server.create_instance(offer_id=123, disk_gb=10)
check("uncached offer looked up, cap enforced", out.get("refused") and "exceeds" in out["reason"], out)
check("lookup used search offers -n", any(c[:3] == ("search", "offers", "-n") for c in calls))
server._OFFER_CACHE.clear()
server._vastai_json = lambda *a, timeout=20: [] if a[:2] in (("show", "instances-v1"), ("search", "offers")) else {}
out = server.create_instance.fn(offer_id=999, disk_gb=10) if hasattr(server.create_instance, "fn") else server.create_instance(offer_id=999)
check("unknown offer refused with lookup reason", out.get("refused") and "looked up by id" in out["reason"], out)

# 5. search_offers datacenter / vms_enabled filters reach the query and the output
q = {}
def fake_search(*args, timeout=20):
    q["q"] = args[2]; return [{"id": 1, "hosting_type": 1, "vms_enabled": True, "dph_total": 0.4, "dph_base": 0.39}]
server._vastai_json = fake_search
f = server.search_offers.fn if hasattr(server.search_offers, "fn") else server.search_offers
o = f(datacenter=True, vms_enabled=False)
check("datacenter/vms filters in query", "datacenter=true" in q["q"] and "vms_enabled=false" in q["q"], q["q"])
check("offer carries datacenter/vms_enabled", o["offers"][0]["datacenter"] is True and o["offers"][0]["vms_enabled"] is True)


# 6. spend-guard overrides are gone (JungIn LNTQ-00017): no force, no zero lifetime, no set_limits
import inspect, json, re, asyncio
create = server.create_instance.fn if hasattr(server.create_instance, "fn") else server.create_instance
check("(a) create_instance has no force parameter", "force" not in inspect.signature(create).parameters)

LIM = {"max_concurrent": 1, "max_dph": 0.45, "min_runway_hours": 1, "max_lifetime_min": 60}
server._limits = lambda: dict(LIM)
def world(instances=(), credit=100, offer_dph=0.20, fail=()):
    def fj(*args, timeout=20):
        if args[:2] in (("show", "instances-v1"), ("show", "instances")):
            if "instances" in fail: raise RuntimeError("api down")
            return list(instances)
        if args[:2] == ("show", "user"):
            if "user" in fail: raise RuntimeError("api down")
            return {"credit": credit}
        if args[:2] == ("search", "offers"): return [{"id": 7, "dph_base": offer_dph, "storage_cost": 0, "gpu_name": "X"}]
        if args[0] == "create": raise AssertionError("create must not be reached")
        raise AssertionError(args)
    server._vastai_json = fj
    server._OFFER_CACHE.clear()
NOTE = "limits are set by JungIn in"
r = (lambda **k: create(offer_id=7, disk_gb=10, **k))
world(instances=[{"actual_status": "running"}])
o = r(); check("(b) concurrency guard refuses", o.get("refused") and "max_concurrent" in o["reason"] and NOTE in o["reason"], o)
world(offer_dph=0.99)
o = r(); check("(b) max_dph guard refuses", o.get("refused") and "cap" in o["reason"] and NOTE in o["reason"], o)
world(credit=0.05)
o = r(); check("(b) runway guard refuses", o.get("refused") and "runway" in o["reason"] and NOTE in o["reason"], o)
world(fail=("instances",))
o = r(); check("(c) instances-list API error refuses", o.get("refused") and "API error" in o["reason"], o)
world(fail=("user",))
o = r(); check("(c) balance API error refuses", o.get("refused") and "API error" in o["reason"], o)
for bad in (0, -1, LIM["max_lifetime_min"] + 1):
    world()  # would reach create (AssertionError) if lifetime check let it through
    o = r(max_lifetime_minutes=bad)
    check(f"(d) max_lifetime_minutes={bad} refused", o.get("refused") and "not allowed" in o["reason"] and NOTE in o["reason"], o)

# _limits(): config/env lifetime of 0 / negative / junk never turns the timer off
server._limits = _real_limits
saved_cfg = server.CONFIG_PATH
for bad in (0, -5, "off", False, 1.5):
    f = os.path.join(d, "cfg.json"); json.dump({"max_lifetime_min": bad}, open(f, "w"))
    server.CONFIG_PATH = type(saved_cfg)(f)
    check(f"_limits() rejects config max_lifetime_min={bad!r}", server._limits()["max_lifetime_min"] == server.BUILTIN_MAX_LIFETIME_MIN, server._limits())
json.dump({"max_lifetime_min": 90}, open(f, "w"))
check("_limits() keeps a valid config lifetime", server._limits()["max_lifetime_min"] == 90)
server.CONFIG_PATH = saved_cfg
for envv in ("0", "-3", "abc"):
    out = subprocess.run([sys.executable, "-c", "import server; print(server.DEFAULT_MAX_LIFETIME_MIN)"],
                         capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__)),
                         env={**os.environ, "VASTAI_MCP_MAX_LIFETIME_MIN": envv}).stdout.strip()
    check(f"env VASTAI_MCP_MAX_LIFETIME_MIN={envv} falls back to default", out == str(server.BUILTIN_MAX_LIFETIME_MIN), out)

# (e) set_limits is gone as attribute and as registered tool; get_limits stays, read-only wording
check("(e) set_limits attribute gone", not hasattr(server, "set_limits"))
try:
    tools = asyncio.run(server.mcp.get_tools()); names = set(tools if isinstance(tools, dict) else [t.name for t in tools])
except Exception:
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
check("(e) set_limits not a registered tool, get_limits is", "set_limits" not in names and "get_limits" in names, sorted(names))
gl = server.get_limits.fn if hasattr(server.get_limits, "fn") else server.get_limits
check("get_limits doc does not mention set_limits", "set_limits" not in (gl.__doc__ or ""))

# (f) source scan: "force=True" only inside destroy_instance; "set_limits" nowhere
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")).read()
m = re.search(r"def destroy_instance.*?(?=\n@mcp\.tool|\nif __name__)", src, re.S)
rest = src.replace(m.group(0), "")
check("(f) no 'force=True' outside destroy_instance", "force=True" not in rest)
check("(f) no 'set_limits' anywhere in server.py", "set_limits" not in src)

print("FAILED" if fails else "ALL PASS", fails)
sys.exit(1 if fails else 0)
