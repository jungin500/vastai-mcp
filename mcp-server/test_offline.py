"""Offline tests (no Vast.ai account, no instance, no spend).

Run: uv run --project mcp-server python mcp-server/test_offline.py
A fake `ssh` on PATH records whether it could read stdin and sleeps past the timeout.
"""
import contextlib, fcntl, os, stat, subprocess, sys, tempfile, time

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
os.environ["VASTAI_MCP_CONSUMER"] = "master"  # v1.11: tests run as the master slot unless a check changes it
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server  # noqa: E402
def V1(insts, tok=None, success=True, total=None, fill=True):
    """v1.12: the `show instances-v1 --raw` envelope around a list of instances. v1.12.1: a dict element
    missing one of server.INSTANCE_KEYS gets it as None (same as absent for .get readers) unless
    fill=False; total defaults to the page length."""
    insts = [({**{k: None for k in server.INSTANCE_KEYS}, **i} if fill and isinstance(i, dict) else i) for i in insts]
    return {"success": success, "instances": insts, "instances_found": len(insts), "label_counts": {},
            "next_token": tok, "total_instances": len(insts) if total is None else total}
_REAL_VASTAI_JSON = server._vastai_json
_orig_vastai_json = server._vastai_json
_real_limits = server._limits
# never touch the real state/ files
server.LEDGER = type(server.LEDGER)(os.path.join(d, "ledger.jsonl"))
server.LOCK_PATH = type(server.LOCK_PATH)(os.path.join(d, "state", ".create.lock"))
server.CONFIG_PATH = type(server.CONFIG_PATH)(os.path.join(d, "absent-config.json"))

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
def fake_json(*args, timeout=20, **_kw):
    calls.append(args)
    if args[:2] == ("show", "instances-v1"): return V1([])
    if args[:2] == ("search", "offers"): return [{"id": 123, "rentable": True, "rented": False, "dph_base": 0.44, "storage_cost": 1.0, "gpu_name": "RTX 3090"}]
    if args[:2] == ("show", "user"): return {"credit": 100}
    raise AssertionError(args)
server._vastai_json = fake_json
server._limits = lambda: {"max_concurrent": 1, "max_dph": 0.45, "min_runway_hours": 1, "max_lifetime_min": 60}
out = server.create_instance.fn(offer_id=123, disk_gb=10) if hasattr(server.create_instance, "fn") else server.create_instance(offer_id=123, disk_gb=10)
check("uncached offer looked up, cap enforced", out.get("refused") and "exceeds" in out["reason"], out)
check("lookup used search offers -n", any(c[:3] == ("search", "offers", "-n") for c in calls))
server._OFFER_CACHE.clear()
server._vastai_json = lambda *a, timeout=20, **_kw: (V1([]) if a[:2] == ("show", "instances-v1") else []) if a[:2] in (("show", "instances-v1"), ("search", "offers")) else {}
out = server.create_instance.fn(offer_id=999, disk_gb=10) if hasattr(server.create_instance, "fn") else server.create_instance(offer_id=999)
check("unknown offer refused with lookup reason", out.get("refused") and "looked up by id" in out["reason"], out)

# 5. search_offers datacenter / vms_enabled filters reach the query and the output
q = {}
def fake_search(*args, timeout=20, **_kw):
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
    def fj(*args, timeout=20, **_kw):
        if args[:2] in (("show", "instances-v1"), ("show", "instances")):
            if "instances" in fail: raise RuntimeError("api down")
            return V1(instances)
        if args[:2] == ("show", "user"):
            if "user" in fail: raise RuntimeError("api down")
            return {"credit": credit}
        if args[:2] == ("search", "offers"): return [{"id": 7, "rentable": True, "rented": False, "dph_base": offer_dph, "storage_cost": 0, "gpu_name": "X"}]
        if args[0] == "create": raise AssertionError("create must not be reached")
        raise AssertionError(args)
    server._vastai_json = fj
    server._OFFER_CACHE.clear()
NOTE = "limits are set by JungIn in"
r = (lambda **k: create(offer_id=7, disk_gb=10, **k))
world(instances=[{"actual_status": "running", "label": "mcp-master-a"}])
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

# _limits(): fail-closed validation. Invalid values are reported, never replaced by another number.
server._limits = _real_limits
saved_cfg = server.CONFIG_PATH
f = os.path.join(d, "cfg.json")
def cfg(content):
    open(f, "w").write(content if isinstance(content, str) else json.dumps(content))
    server.CONFIG_PATH = type(saved_cfg)(f)
bads = [("max_lifetime_min", v) for v in (0, -5, "off", False, True, 1.5, 1441)] + \
       [("max_concurrent", v) for v in (0, 5, True, "1", 1.0)] + \
       [("max_dph", v) for v in (0, -1, 5.01, True, "0.4", float("nan"), float("inf"))] + \
       [("min_runway_hours", v) for v in (-1, 1000.5, True, float("nan"), float("inf"), None)]
for k, v in bads:
    cfg({k: v})
    L = server._limits()
    check(f"_limits() flags config {k}={v!r}", k in L["problems"] and L[k] is None, L)
cfg({"max_lifetime_min": 90, "max_dph": 0.4, "max_concurrent": 2, "min_runway_hours": 0})
L = server._limits()
check("_limits() accepts valid config", not L["problems"] and L["max_lifetime_min"] == 90 and L["min_runway_hours"] == 0, L)
cfg("{not json")
L = server._limits()
check("_limits() flags unparseable config", "config" in L["problems"], L)
cfg([1, 2])
check("_limits() flags non-object config", "config" in server._limits()["problems"])
server.CONFIG_PATH = type(saved_cfg)(os.path.join(d, "absent.json"))
check("_limits() absent config file is fine", not server._limits()["problems"])
# create refuses on invalid limits, naming the key, before any API call
world()
cfg({"max_dph": float("nan")})
o = r(); check("create refuses on invalid config limit, names key", o.get("refused") and "max_dph" in o["reason"] and NOTE in o["reason"], o)
cfg("{broken")
o = r(); check("create refuses on unparseable config", o.get("refused") and "config" in o["reason"], o)
server.CONFIG_PATH = saved_cfg
gl = server.get_limits.fn if hasattr(server.get_limits, "fn") else server.get_limits
server.CONFIG_PATH = type(saved_cfg)(f)
check("get_limits shows problems", "config" in gl()["problems"])
server.CONFIG_PATH = saved_cfg
# env parsing never crashes the import; bad env leaves the key invalid
for name, key, envv in (("VASTAI_MCP_MAX_LIFETIME_MIN", "max_lifetime_min", "0"), ("VASTAI_MCP_MAX_LIFETIME_MIN", "max_lifetime_min", "abc"),
                        ("VASTAI_MCP_MAX_DPH", "max_dph", "abc"), ("VASTAI_MCP_MAX_DPH", "max_dph", "nan"),
                        ("VASTAI_MCP_MAX_CONCURRENT", "max_concurrent", "x"), ("VASTAI_MCP_MIN_RUNWAY_HOURS", "min_runway_hours", "inf")):
    out = subprocess.run([sys.executable, "-c", "import server, json; server.CONFIG_PATH=server.Path('/nonexistent/x.json'); print(json.dumps(server._limits()['problems']))"],
                         capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__)),
                         env={**os.environ, name: envv})
    check(f"env {name}={envv} imports and marks {key} invalid", out.returncode == 0 and key in out.stdout, out.stdout + out.stderr[-200:])

# (e) set_limits is gone as attribute and as registered tool; get_limits stays, read-only wording
check("(e) set_limits attribute gone", not hasattr(server, "set_limits"))
try:
    tools = asyncio.run(server.mcp.get_tools()); names = set(tools if isinstance(tools, dict) else [t.name for t in tools])
except Exception:
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
check("(e) set_limits not a registered tool, get_limits is", "set_limits" not in names and "get_limits" in names, sorted(names))
check("get_limits doc does not mention set_limits", "set_limits" not in (gl.__doc__ or ""))

# (f) source scan: "force=True" only inside destroy_instance; "set_limits" nowhere
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")).read()
m = re.search(r"def destroy_instance.*?(?=\n@mcp\.tool|\nif __name__)", src, re.S)
rest = src.replace(m.group(0), "")
check("(f) no 'force=True' outside destroy_instance", "force=True" not in rest)
check("(f) no 'set_limits' anywhere in server.py", "set_limits" not in src)


# ---- review round 1: counting, lock, disk, price, query, allowed create ----
import threading
server._limits = lambda: dict(LIM)
for st in (None, "scheduling", "exited", "stopped", "offline", "loading", "created", "running"):
    world(instances=[{"id": 1, "actual_status": st, "label": "mcp-master-a"}])
    o = r(); check(f"(1) listed instance with status {st!r} counts", o.get("refused") and "max_concurrent" in o["reason"], o)
# (2) race: 4 threads, max_concurrent=1, list reflects created instances
def race(use_lock):
    created = []
    open(server.LEDGER, "w").close()  # v1.14: recent ledger creates count (M3); each race starts clean
    def fj(*args, timeout=20, **_kw):
        if args[:2] in (("show", "instances-v1"), ("show", "instances")): return V1([{"id": c, "actual_status": None, "label": "mcp-master-job"} for c in list(created)])
        if args[:2] == ("show", "user"): return {"credit": 100}
        if args[0] == "create":
            time.sleep(0.3); created.append(len(created) + 1000); return {"success": True, "new_contract": created[-1]}
        raise AssertionError(args)
    server._vastai_json = fj; server._OFFER_CACHE.clear()
    server._cache_offer({"id": 7, "dph_base": 0.2, "storage_cost": 0, "gpu_name": "X"})
    res = []
    ths = [threading.Thread(target=lambda: res.append(create(offer_id=7, disk_gb=10))) for _ in range(4)]
    [t.start() for t in ths]; [t.join() for t in ths]
    return len(created), res
if True:
    n, res = race(True)
    check("(2) 4 parallel creates, max_concurrent=1 -> exactly 1 create", n == 1 and sum(1 for x in res if x.get("created")) == 1, (n, res))
    real_lock = server._create_lock
    server._create_lock = lambda: contextlib.nullcontext(True)
    n2, _ = race(False)
    server._create_lock = real_lock
    check("(2) proof: without the lock the race overshoots", n2 > 1, n2)
# lock cannot be taken -> refuse
server.LOCK_TIMEOUT_S = 0.3
server.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
fd = os.open(str(server.LOCK_PATH), os.O_RDWR | os.O_CREAT); fcntl.flock(fd, fcntl.LOCK_EX)
world(); server._cache_offer({"id": 7, "dph_base": 0.2, "storage_cost": 0, "gpu_name": "X"})
o = r(); check("(2) lock not takeable -> refused", o.get("refused") and "lock" in o["reason"], o)
os.close(fd); server.LOCK_TIMEOUT_S = 10.0
# (4) disk_gb
for bad in (0, -1, 501, True, 10.5, "10"):
    world(); o = create(offer_id=7, disk_gb=bad)
    check(f"(4) disk_gb={bad!r} refused before any API call", o.get("refused") and "disk_gb" in o["reason"], o)
# (5) price from API only
check("(5) price_per_hour parameter removed", "price_per_hour" not in inspect.signature(create).parameters)
world(); server._vastai_json = lambda *a, timeout=20, **_kw: (V1([]) if a[:2] == ("show", "instances-v1") else []) if a[:2] in (("show", "instances-v1"), ("search", "offers")) else {"credit": 100}
o = create(offer_id=555, disk_gb=10); check("(5) price unknown -> refused", o.get("refused") and "price" in o["reason"], o)
for badoffer in ({"id": 7, "dph_base": float("nan")}, {"id": 7, "dph_base": 0, "dph_total": 0}, {"id": 7, "dph_base": "x"}, {"id": 7, "dph_base": float("inf")}):
    world(); server._cache_offer(badoffer)
    o = r(); check(f"(5) bad computed price {badoffer} refused", o.get("refused") and "price" in o["reason"].lower(), o)
# (6) search_offers query injection
sf = server.search_offers.fn if hasattr(server.search_offers, "fn") else server.search_offers
def boom(*a, **k): raise AssertionError("API reached")
server._vastai_json = boom
for kw in ({"gpu_name": "RTX_4090 type=bid"}, {"gpu_name": "a=b"}, {"region": "KR dph>0"}, {"gpu_name": "RTX 3090 verified any"}, {"gpu_name": "x" * 41}, {"region": "KR;ls"}):
    o = sf(**kw); check(f"(6) search_offers {kw} refused", o.get("refused") is True, o)
seen = {}
server._vastai_json = lambda *a, timeout=20, **_kw: seen.update(q=a[2]) or []
sf(gpu_name="RTX_4090", region="KR"); check("(6) valid gpu_name/region pass", "gpu_name=RTX_4090" in seen["q"] and "geolocation=KR" in seen["q"], seen)
o = sf(gpu_name="", region=""); check("(6) empty gpu_name/region = no filter", not o.get("refused") and "gpu_name=" not in seen["q"] and "geolocation" not in seen["q"], (o, seen))
# (7) allowed create
cargs = []
def fj7(*args, timeout=20, **_kw):
    if args[:2] in (("show", "instances-v1"), ("show", "instances")): return V1([])
    if args[:2] == ("show", "user"): return {"credit": 100}
    if args[0] == "create": cargs.append(args); return {"success": True, "new_contract": 4242, "instance_api_key": "SECRET"}
    raise AssertionError(args)
server._vastai_json = fj7; server._OFFER_CACHE.clear()
server._cache_offer({"id": 7, "dph_base": 0.20, "storage_cost": 7.3, "gpu_name": "RTX 3090"})
open(server.LEDGER, "w").close()
o = create(offer_id=7, disk_gb=10, label="t1", max_lifetime_minutes=30)
a = list(cargs[0]) if cargs else []
check("(7) allowed create succeeds with result fields", o.get("created") is True and o["instance_id"] == 4242 and o["price_per_hour"] == 0.3 and o["label"] == "mcp-master-t1"
      and o["max_lifetime_minutes"] == 30 and o["gpu"] == "RTX 3090" and "instance_api_key" not in o, o)
oc = a[a.index("--onstart-cmd") + 1] if "--onstart-cmd" in a else ""
check("(7) create args: --cancel-unavail --ssh --direct, timer in onstart", all(x in a for x in ("--cancel-unavail", "--ssh", "--direct")) and "sleep 1800" in oc and "kill -9 1" in oc, a)
led = [json.loads(l) for l in open(server.LEDGER)]
check("(7) ledger line written", len(led) == 1 and led[0]["event"] == "create" and led[0]["instance_id"] == 4242 and led[0]["max_lifetime_minutes"] == 30, led)

# (8) create is never retried; label lookup recovers or refuses
import subprocess as _sp
real_run, real_sleep = server._run, server.time.sleep
server.time.sleep = lambda *_: None
def run_factory(listed):
    calls = []
    def fr(args, timeout=20):
        calls.append(list(args))
        if args[:2] == ["create", "instance"]: return _sp.CompletedProcess(args, 124, "", "timed out")
        if args[:2] in (["show", "instances-v1"], ["show", "instances"]): return _sp.CompletedProcess(args, 0, json.dumps(V1(listed)), "")
        if args[:2] == ["show", "user"]: return _sp.CompletedProcess(args, 0, json.dumps({"credit": 100}), "")
        raise AssertionError(args)
    return fr, calls
server._vastai_json = _orig_vastai_json
for listed, label in (([], "refuse"), ([{"id": 99, "label": "mcp-master-t8"}], "recover")):
    fr, calls = run_factory(listed); server._run = fr
    server._OFFER_CACHE.clear(); server._cache_offer({"id": 7, "dph_base": 0.20, "storage_cost": 7.3, "gpu_name": "RTX 3090"})
    open(server.LEDGER, "w").close()
    if label == "recover":
        # listing is empty before create, shows the instance after: switch on first create call
        state = {"n": 0}; inner = fr
        def fr2(args, timeout=20, inner=inner, state=state):
            if args[:2] == ["create", "instance"]: state["n"] += 1
            if args[:2] in (["show", "instances-v1"], ["show", "instances"]) and state["n"] == 0:
                calls.append(list(args)); return _sp.CompletedProcess(args, 0, json.dumps(V1([])), "")
            return inner(args, timeout)
        server._run = fr2
    o = create(offer_id=7, disk_gb=10, label="t8", max_lifetime_minutes=30)
    ncreate = sum(1 for c in calls if c[:2] == ["create", "instance"])
    check(f"(8) rc124 create makes exactly ONE create CLI call ({label})", ncreate == 1, calls)
    led = [json.loads(l) for l in open(server.LEDGER)]
    if label == "refuse":
        check("(8) not found -> refused as unknown outcome (v1.14 M2: created is None)", o.get("created") is None and o.get("outcome") == "unknown" and "call list_instances" in o.get("hint", "") and not [x for x in led if x["event"] == "create"], o)
    else:
        check("(8) found by label -> returned as created + ledger", o.get("created") is True and o["instance_id"] == 99 and [x["instance_id"] for x in led if x["event"] == "create"] == [99], (o, led))
server._run = real_run; server.time.sleep = real_sleep

# ---- v1.9: tool-rented instances only; image allowlist (JungIn LNTQ-00019..21) ----
def tool(name):
    t = getattr(server, name); return t.fn if hasattr(t, "fn") else t
rr, gt, dst = tool("run_remote"), tool("gpu_telemetry"), tool("destroy_instance")
real_ssh = server._ssh
def inst_world(label, status="running"):
    def fj(*args, timeout=20, **_kw):
        if args[:2] == ("show", "instance"):
            return {"id": 5, "label": label, "actual_status": status, "public_ipaddr": "127.0.0.1", "direct_port_start": 2222}
        raise AssertionError(args)
    server._vastai_json = fj
ssh_calls = []
server._ssh = lambda inst, cmd, **k: ssh_calls.append(cmd) or {"mode": "direct", "exit_code": 0, "stdout": "G,1,2,3,4,5", "stderr": ""}
for lbl in (None, "", "job", "my-mcp-x", "MCP-x", 42):
    for fn, nm in ((rr, "run_remote"), (gt, "gpu_telemetry")):
        inst_world(lbl); ssh_calls.clear()
        o = fn(5, "echo hi") if nm == "run_remote" else fn(5)
        check(f"(19) {nm} refuses label {lbl!r}, no ssh", o.get("refused") is True and nm in o["reason"] and not ssh_calls, o)
for fn, nm in ((rr, "run_remote"), (gt, "gpu_telemetry")):
    inst_world("mcp-master-job"); ssh_calls.clear()
    o = fn(5, "echo hi") if nm == "run_remote" else fn(5)
    check(f"(19) {nm} runs on an mcp- instance", not o.get("refused") and len(ssh_calls) == 1, o)
inst_world("mcp-master-job", status="stopped"); ssh_calls.clear()
o = rr(5, "echo hi"); check("(19) run_remote on a stopped mcp- instance still says not running", o.get("error") == "instance not running" and not ssh_calls, o)
saved_prefix = server.LABEL_PREFIX; server.LABEL_PREFIX = ""
inst_world("anything"); ssh_calls.clear()
o = rr(5, "echo hi"); check("(19) empty LABEL_PREFIX manages nothing (fail closed)", o.get("refused") is True and not ssh_calls, o)
server.LABEL_PREFIX = saved_prefix
server._ssh = real_ssh

# (21) destroy: no force parameter; unmanaged refused with the website pointer; managed destroyed
check("(21) destroy_instance has no force parameter", "force" not in inspect.signature(dst).parameters
      and list(inspect.signature(dst).parameters) == ["instance_id"])
check("(21) no 'force' word in destroy_instance source", "force" not in inspect.getsource(dst))
check("(21) no 'force=True' anywhere in server.py", "force=True" not in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")).read())
run_calls = []
real_run = server._run
server._run = lambda args, timeout=20: run_calls.append(list(args)) or _sp.CompletedProcess(args, 0, "destroying", "")
for lbl in (None, "", "job", "x-mcp-1"):
    world(instances=[{"id": 9, "label": lbl}]); run_calls.clear(); open(server.LEDGER, "w").close()
    o = dst(9)
    check(f"(21) destroy refuses label {lbl!r}, website pointer, no CLI destroy, no ledger",
          o.get("destroyed") is False and o.get("refused") is True and "destroy it on the Vast.ai website" in o["reason"]
          and not run_calls and not open(server.LEDGER).read(), o)
try:
    dst(9, force=True); check("(21) destroy_instance(force=True) is rejected", False)
except TypeError:
    check("(21) destroy_instance(force=True) is rejected", True)
# the list reflects the destroy (v1.9.1: destroyed=True needs a re-list showing it gone)
_gone = {"v": False}
def _fj_gone(*args, timeout=20, **_kw):
    if args[:2] in (("show", "instances-v1"), ("show", "instances")):
        return V1([] if _gone["v"] else [{"id": 9, "label": "mcp-master-job"}])
    raise AssertionError(args)
server._vastai_json = _fj_gone
server._run = lambda args, timeout=20: run_calls.append(list(args)) or _gone.update(v=True) or _sp.CompletedProcess(args, 0, "destroying", "")
run_calls.clear(); open(server.LEDGER, "w").close()
o = dst(9)
led = [json.loads(l) for l in open(server.LEDGER)]
check("(21) destroy of an mcp- instance runs the CLI destroy + ledger", o.get("destroyed") is True and run_calls == [["destroy", "instance", "9", "-y"]]
      and len(led) == 1 and "forced" not in led[0], (o, run_calls, led))
server._run = real_run

# (20) image allowlist
check("(20) built-in default image is on the allowlist", server.BUILTIN_DEFAULT_IMAGE in server.ALLOWED_IMAGES and server.DEFAULT_IMAGE in server.ALLOWED_IMAGES)
check("(20) allowlist is an immutable tuple in code", isinstance(server.ALLOWED_IMAGES, tuple) and len(server.ALLOWED_IMAGES) >= 1)
server._vastai_json = boom
for bad in ("ubuntu:22.04", "vastai/base-image", "vastai/base-image:@vastai-automatic-tag ", "nginx", "vastai/comfy:@vastai-automatic-tag", 5,
            "vastai/pytorch:@vastai-automatic-tag", "vastai/vllm:@vastai-automatic-tag"):
    o = create(offer_id=7, disk_gb=10, image=bad)
    check(f"(20) image {bad!r} refused before any API call", o.get("refused") and "allowed-image list" in o["reason"], o)
saved_def = server.DEFAULT_IMAGE; server.DEFAULT_IMAGE = "evil/image:latest"
o = create(offer_id=7, disk_gb=10)
check("(20) a non-listed env default image refuses too", o.get("refused") and "allowed-image list" in o["reason"], o)
server.DEFAULT_IMAGE = saved_def
for img, want in ((None, server.BUILTIN_DEFAULT_IMAGE), ("", server.BUILTIN_DEFAULT_IMAGE), (server.BUILTIN_DEFAULT_IMAGE, server.BUILTIN_DEFAULT_IMAGE)):
    cargs.clear(); server._vastai_json = fj7; server._OFFER_CACHE.clear(); open(server.LEDGER, "w").close()
    server._cache_offer({"id": 7, "dph_base": 0.20, "storage_cost": 7.3, "gpu_name": "RTX 3090"})
    o = create(offer_id=7, disk_gb=10, image=img)
    a = list(cargs[0]) if cargs else []
    check(f"(20) allowed image {img!r} creates with --image {want}", o.get("created") is True and a[a.index("--image") + 1] == want, (o, a))

# ---- v1.9.1 (review round 1) ----
gl_ = tool("get_logs")
SHOW = {"id": 5, "label": "mcp-master-job", "actual_status": "running", "public_ipaddr": "127.0.0.1", "direct_port_start": 2222}
def show_world(result):
    def fj(*args, timeout=20, **_kw):
        if args[:2] == ("show", "instance"): return result
        raise AssertionError(args)
    server._vastai_json = fj
# (R1) get_logs: same label gate as run_remote; one show instance, no `vastai logs` on refusal
log_calls = []
real_run = server._run
server._run = lambda args, timeout=20: log_calls.append(list(args)) or _sp.CompletedProcess(args, 0, "export AWS_SECRET=hunter2", "")
for lbl in (None, "", "prod-other", "MCP-x", "x-mcp-1", 42):
    show_world({**SHOW, "label": lbl}); log_calls.clear()
    o = gl_(5)
    check(f"(R1) get_logs refuses label {lbl!r}, no logs call", o.get("refused") is True and "get_logs" in o["reason"]
          and not log_calls and "hunter2" not in json.dumps(o), o)
show_calls = []
def fj_count(*args, timeout=20, **_kw):
    show_calls.append(args); return dict(SHOW)
server._vastai_json = fj_count; log_calls.clear()
o = gl_(5, tail=50)
check("(R1) get_logs on an mcp- instance: one show, then logs (v1.14 S4: masked)", "AWS_SECRET=[MASKED]" in (o.get("logs") or "")
      and "hunter2" not in json.dumps(o) and len(show_calls) == 1
      and log_calls == [["logs", "5", "--tail", "50"]], (o, show_calls, log_calls))
server._run = real_run
# (R3) a non-dict `show instance` result refuses cleanly in run_remote, gpu_telemetry, get_logs
ssh_calls = []
server._ssh = lambda inst, cmd, **k: ssh_calls.append((inst, cmd, k)) or {"mode": "direct", "exit_code": 0, "stdout": "G,1,2,3,4,5", "stderr": ""}
server._run = lambda args, timeout=20: log_calls.append(list(args)) or _sp.CompletedProcess(args, 0, "x", "")
for bad in ([], [dict(SHOW)], None, "str", 7):
    for fn, nm in ((rr, "run_remote"), (gt, "gpu_telemetry"), (gl_, "get_logs")):
        show_world(bad); ssh_calls.clear(); log_calls.clear()
        try:
            o = fn(5, "echo hi") if nm == "run_remote" else fn(5)
            ok = o.get("error") == "instance not found" and not ssh_calls and not log_calls
        except Exception as e:
            o, ok = repr(e), False
        check(f"(R3) {nm} with show result {bad!r:.30} refuses cleanly", ok, o)
server._run = real_run
# (R7) run_remote / gpu_telemetry pass the exact ssh arguments
show_world(dict(SHOW)); ssh_calls.clear()
rr(5, "echo hi")
check("(R7) run_remote ssh args pinned", ssh_calls == [(SHOW, "echo hi", {"timeout": 30, "max_total": 48})], ssh_calls)
show_world(dict(SHOW)); ssh_calls.clear()
rr(5, "uptime", timeout_seconds=99)
check("(R7) run_remote clips timeout_seconds to 40", ssh_calls == [(SHOW, "uptime", {"timeout": 40, "max_total": 48})], ssh_calls)
show_world(dict(SHOW)); ssh_calls.clear()
gt(5)
check("(R7) gpu_telemetry ssh args pinned", len(ssh_calls) == 1 and ssh_calls[0][0] == SHOW and ssh_calls[0][1].startswith("nvidia-smi --query-gpu=")
      and ssh_calls[0][2] == {"timeout": 15, "max_total": 28}, ssh_calls)
server._ssh = real_ssh
# (R2) destroy: destroyed=True only after a re-list shows it gone; ledger destroy vs destroy_failed
server.DESTROY_CONFIRM_SLEEP_S = 0
def destroy_world(rc, out, gone_after, base=({"id": 9, "label": "mcp-master-job"},), relist_fails=False):
    st = {"destroyed": False, "lists": 0}
    def fj(*args, timeout=20, **_kw):
        if args[:2] in (("show", "instances-v1"), ("show", "instances")):
            st["lists"] += 1
            if st["destroyed"] and relist_fails: raise RuntimeError("api down")
            if st["destroyed"] and gone_after: return V1([i for i in base if not _sr_same(i)])
            return V1(base)
        raise AssertionError(args)
    def fr(args, timeout=20):
        run_calls.append(list(args)); st["destroyed"] = True
        return _sp.CompletedProcess(args, rc, out, "" if rc == 0 else out)
    server._vastai_json = fj; server._run = fr; run_calls.clear(); open(server.LEDGER, "w").close()
    return st
def _sr_same(i):
    try: return int(i.get("id")) == 9
    except Exception: return False
def ledger(): return [json.loads(l) for l in open(server.LEDGER)]
destroy_world(0, "failed: 401 unauthorized", gone_after=False)
o = dst(9); L = ledger()
check("(R2) CLI rc 0 with error text, still listed -> destroyed False", o.get("destroyed") is False and "still listed" in o.get("reason", ""), o)
check("(R2) ... ledger has destroy_failed with the reason, no destroy", [x["event"] for x in L] == ["destroy_failed"] and "still listed" in L[0]["reason"], L)
destroy_world(0, "destroying instance 9", gone_after=True)
o = dst(9); L = ledger()
check("(R2) CLI rc 0 and gone on re-list -> destroyed True, ledger destroy", o.get("destroyed") is True and [x["event"] for x in L] == ["destroy"], (o, L))
for rc in (1, 124, 125):
    destroy_world(rc, "boom", gone_after=False)
    o = dst(9); L = ledger()
    check(f"(R2) CLI rc {rc} -> destroyed False, ledger destroy_failed", o.get("destroyed") is False and [x["event"] for x in L] == ["destroy_failed"]
          and f"exit {rc}" in L[0]["reason"], (o, L))
destroy_world(0, "ok", gone_after=True, relist_fails=True)
o = dst(9); L = ledger()
check("(R2) re-list fails -> unconfirmed, destroyed False, destroy_failed", o.get("destroyed") is False and "confirm" in o.get("reason", "")
      and [x["event"] for x in L] == ["destroy_failed"], (o, L))
# re-list fails once, then still listed -> the reason is the last one seen
st = {"destroyed": False, "n": 0}
def fj_flaky(*args, timeout=20, **_kw):
    if args[:2] in (("show", "instances-v1"), ("show", "instances")):
        if st["destroyed"]:
            st["n"] += 1
            if st["n"] <= 2: raise RuntimeError("api down")  # both CLI forms of the first re-list
        return V1([{"id": 9, "label": "mcp-master-job"}])
    raise AssertionError(args)
server._vastai_json = fj_flaky
server._run = lambda args, timeout=20: st.update(destroyed=True) or _sp.CompletedProcess(args, 0, "ok", "")
open(server.LEDGER, "w").close()
o = dst(9)
check("(R2) re-list fails then still listed -> reason 'still listed'", o.get("destroyed") is False and o.get("reason") == "still listed after destroy", o)
# (R5, v1.9.2) the WHOLE destroy call stays within 50 s under a slow or hanging API (fake clock)
clk = {"t": 0.0}
real_now, real_sleep2 = getattr(server, '_now', time.monotonic), getattr(server, '_sleep', time.sleep)
server._now = lambda: clk["t"]
server._sleep = lambda s: clk.__setitem__("t", clk["t"] + s)
server.DESTROY_CONFIRM_SLEEP_S = 2.0
def slow_cli(call_s, destroyed_visible=False):
    """fake `vastai`: every call takes call_s seconds (cut at its timeout -> rc 124)."""
    st = {"destroyed": False, "n": 0}
    def fr(args, timeout=20):
        st["n"] += 1
        spent = min(call_s, timeout); clk["t"] += spent
        if call_s > timeout:
            return _sp.CompletedProcess(args, 124, "", "timed out")
        if args[0] == "destroy":
            st["destroyed"] = True
            return _sp.CompletedProcess(args, 0, "ok", "")
        body = json.dumps(V1([] if (st["destroyed"] and destroyed_visible) else [{"id": 9, "label": "mcp-master-job"}]))
        return _sp.CompletedProcess(args, 0, body, "")
    return st, fr
# restore the real _vastai_json (earlier tests replaced it with fakes)
server._vastai_json = _REAL_VASTAI_JSON
for call_s, label in ((15, "15 s calls (cut at 10 s timeout)"), (100, "calls that time out")):
    clk["t"] = 0.0; st, server._run = slow_cli(call_s); open(server.LEDGER, "w").close()
    o = dst(9); L = ledger()
    check(f"(R5) {label}: total <= 50 s", clk["t"] <= 50.0 + 1e-9, clk["t"])
    check(f"(R5) {label}: first list fails -> destroyed False, no destroy attempted, no ledger line",
          o.get("destroyed") is False and "could not list" in o.get("error", "") and L == [] and st["n"] <= 4, (o, L, st))
# slow re-lists after a fine first list + destroy: deadline hit, 'could not confirm within 50 s'
clk["t"] = 0.0; st = {"destroyed": False}
def fr_slow_relist(args, timeout=20):
    if args[0] == "destroy":
        st["destroyed"] = True; clk["t"] += 1
        return _sp.CompletedProcess(args, 0, "ok", "")
    if not st["destroyed"]:
        clk["t"] += 1; return _sp.CompletedProcess(args, 0, json.dumps(V1([{"id": 9, "label": "mcp-master-job"}])), "")
    clk["t"] += min(15, timeout)
    return _sp.CompletedProcess(args, 124 if timeout < 15 else 0, "", "timed out") if timeout < 15 else \
        _sp.CompletedProcess(args, 0, json.dumps(V1([{"id": 9, "label": "mcp-master-job"}])), "")
server._run = fr_slow_relist; open(server.LEDGER, "w").close()
o = dst(9); L = ledger()
check("(R5) slow re-lists: total <= 50 s", clk["t"] <= 50.0 + 1e-9, clk["t"])
check("(R5) slow re-lists: destroyed False, reason names the 50 s, destroy_failed written",
      o.get("destroyed") is False and [x["event"] for x in L] == ["destroy_failed"], (o, L))
# deadline already used up before the re-list: the explicit message
clk["t"] = 0.0; st = {"destroyed": False}
def fr_burn(args, timeout=20):
    if args[0] == "destroy":
        st["destroyed"] = True; clk["t"] = 49.5
        return _sp.CompletedProcess(args, 0, "ok", "")
    clk["t"] += 0.1; return _sp.CompletedProcess(args, 0, json.dumps(V1([{"id": 9, "label": "mcp-master-job"}])), "")
server._run = fr_burn; open(server.LEDGER, "w").close()
o = dst(9)
check("(R5) deadline passes -> 'could not confirm within 50 s', total <= 50 s",
      o.get("destroyed") is False and "could not confirm within 50 s" in o.get("reason", "") and clk["t"] <= 50.0, (o, clk["t"]))
# healthy destroy still confirmed, fast
clk["t"] = 0.0; st, server._run = slow_cli(1, destroyed_visible=True); open(server.LEDGER, "w").close()
o = dst(9); L = ledger()
check("(R5) healthy destroy is confirmed (destroyed True, ledger destroy, < 50 s)",
      o.get("destroyed") is True and [x["event"] for x in L] == ["destroy"] and clk["t"] < 50.0, (o, L, clk["t"]))
server._now, server._sleep = real_now, real_sleep2
# (R4) malformed list entries are skipped, not fatal
bad_entries = ({"id": None}, {"id": "abc"}, {"id": "x2"}, {"id": [1]}, {"id": 9, "label": "mcp-master-job"})  # v1.12.1: non-dicts are a list error (see U5)
destroy_world(0, "ok", gone_after=True, base=bad_entries)
try:
    o = dst(9); ok = o.get("destroyed") is True and run_calls == [["destroy", "instance", "9", "-y"]]
except Exception as e:
    o, ok = repr(e), False
check("(R4) malformed list entries skipped, managed instance destroyed", ok, o)
destroy_world(0, "ok", gone_after=True, base=({"id": None}, {"id": "abc"}))
try:
    o = dst(9); ok = o.get("destroyed") is False and "not found" in o.get("reason", "") and not run_calls
except Exception as e:
    o, ok = repr(e), False
check("(R4) only malformed entries -> not found, no CLI destroy", ok, o)
server._run = real_run
# (R5) pytorch dropped (also in the (20) refusal list above)
check("(R5) ALLOWED_IMAGES is exactly the base image", server.ALLOWED_IMAGES == ("vastai/base-image:@vastai-automatic-tag",), server.ALLOWED_IMAGES)
# (R6) LABEL_PREFIX is fixed: an env value does not change it
out = subprocess.run([sys.executable, "-c", "import server; print(server.LABEL_PREFIX)"], capture_output=True, text=True,
                     cwd=os.path.dirname(os.path.abspath(__file__)), env={**os.environ, "VASTAI_MCP_LABEL_PREFIX": "j"})
check("(R6) VASTAI_MCP_LABEL_PREFIX env is ignored, prefix stays mcp-", out.returncode == 0 and out.stdout.strip() == "mcp-", out.stdout + out.stderr[-200:])
check("(R6) no env read for the prefix in server.py", "VASTAI_MCP_LABEL_PREFIX" not in src)
# (9) the timer is not called a money safety in the create result
check("(9) create result auto_destruct says the timer does not stop the container",
      "does not stop the container" in getattr(server, "TIMER_NOTE", "") and "money safety" not in inspect.getsource(create).split('"""')[-1])

# ---- v1.11: one slot per consumer (JungIn D4 "We use our own slot. with name it mustbe separated"; AEMQ-00031) ----
gl_fn, li_fn, logs_fn = tool("get_limits"), tool("list_instances"), tool("get_logs")
server._limits = lambda: dict(LIM)
def with_consumer(v):
    if v is None: os.environ.pop("VASTAI_MCP_CONSUMER", None)
    else: os.environ["VASTAI_MCP_CONSUMER"] = v
for bad in (None, "", "Master", "other", "mcp-"):
    with_consumer(bad); server._vastai_json = boom; server._run = boom
    tag = f"consumer={bad!r}"
    try:
        outs = {"create": create(offer_id=7, disk_gb=10), "run_remote": rr(5, "x"), "gpu_telemetry": gt(5),
                "get_logs": logs_fn(5), "destroy": dst(9)}
        ok = all(o.get("refused") is True and "VASTAI_MCP_CONSUMER" in o["reason"] for o in outs.values())
        ok = ok and outs["destroy"].get("destroyed") is False
    except AssertionError as e:
        outs, ok = repr(e), False
    check(f"(S1) {tag}: every acting tool refuses before any API call", ok, outs)
    g = gl_fn()
    check(f"(S1) {tag}: get_limits runs and reports the problem", g.get("consumer") is None and g.get("label_prefix") is None
          and "VASTAI_MCP_CONSUMER" in g.get("consumer_problem", ""), g)
server._run = real_run
for c in ("master", "limenet", "hearth"):
    with_consumer(c); g = gl_fn()
    check(f"(S2) {c}: get_limits prefix mcp-{c}-, no problem", g["consumer"] == c and g["label_prefix"] == f"mcp-{c}-" and "consumer_problem" not in g, g)
    world(); server._cache_offer({"id": 7, "dph_base": 0.2, "storage_cost": 0, "gpu_name": "X"})
    seen_args = []
    def fjc(*args, timeout=20, **_kw):
        if args[:2] in (("show", "instances-v1"), ("show", "instances")):
            # v1.11.1: two others (under the account-wide ceiling of 3): another consumer's and a legacy one
            return V1([{"id": 1, "label": f"mcp-{o}-x"} for o in ("master", "limenet", "hearth") if o != c][:1] + [{"id": 2, "label": "mcp-legacy"}])
        if args[:2] == ("show", "user"): return {"credit": 100}
        if args[0] == "create": seen_args.append(args); return {"success": True, "new_contract": 77}
        raise AssertionError(args)
    server._vastai_json = fjc; open(server.LEDGER, "w").close()
    o = create(offer_id=7, disk_gb=10, label="j", max_lifetime_minutes=30)
    check(f"(S3) {c}: other consumers', legacy and foreign instances do not fill its slot; label mcp-{c}-j",
          o.get("created") is True and o["label"] == f"mcp-{c}-j" and seen_args and seen_args[0][seen_args[0].index("--label") + 1] == f"mcp-{c}-j", o)
    def fjfull(*args, timeout=20, **_kw):
        if args[:2] in (("show", "instances-v1"), ("show", "instances")): return V1([{"id": 4, "label": f"mcp-{c}-old", "actual_status": "exited"}])
        if args[0] == "create": raise AssertionError("create must not be reached")
        return {"credit": 100}
    server._vastai_json = fjfull
    o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
    check(f"(S3) {c}: its own instance fills its slot (max_concurrent=1)", o.get("refused") and "max_concurrent" in o["reason"] and c in o["reason"], o)
# (S4) acting tools: own allowed, other consumer refused naming owner, legacy refused
with_consumer("hearth")
server._ssh = lambda inst, cmd, **k: ssh_calls.append(cmd) or {"mode": "direct", "exit_code": 0, "stdout": "G,1,2,3,4,5", "stderr": ""}
for lbl, owner in (("mcp-master-job", "master"), ("mcp-limenet-job", "limenet"), ("mcp-job", None), ("mcp-hearthx-job", None)):
    for fn, nm in ((rr, "run_remote"), (gt, "gpu_telemetry")):
        inst_world(lbl); ssh_calls.clear()
        o = fn(5, "echo hi") if nm == "run_remote" else fn(5)
        named = (f"consumer '{owner}'" in o.get("reason", "")) if owner else ("legacy" in o.get("reason", ""))
        check(f"(S4) hearth {nm} refuses {lbl!r} (owner {owner}), no ssh", o.get("refused") is True and o.get("owner") == owner and named and not ssh_calls, o)
    destroy_world(0, "ok", gone_after=True, base=({"id": 9, "label": lbl},))
    o = dst(9)
    check(f"(S4) hearth destroy refuses {lbl!r} (owner {owner}), no CLI, no ledger", o.get("refused") is True and o.get("destroyed") is False
          and o.get("owner") == owner and not run_calls and ledger() == [], o)
inst_world("mcp-hearth-job"); ssh_calls.clear()
o = rr(5, "echo hi"); check("(S4) hearth run_remote runs on its own mcp-hearth- instance", not o.get("refused") and len(ssh_calls) == 1, o)
destroy_world(0, "ok", gone_after=True, base=({"id": 9, "label": "mcp-hearth-job"},))
o = dst(9); check("(S4) hearth destroys its own instance", o.get("destroyed") is True and [x["event"] for x in ledger()] == ["destroy"], o)
# (S5) watchdog path: any mcp- label (other consumer, legacy) is destroyed; unprefixed still refused
for lbl in ("mcp-master-job", "mcp-job"):
    destroy_world(0, "ok", gone_after=True, base=({"id": 9, "label": lbl},))
    o = server.watchdog_destroy(9)
    check(f"(S5) watchdog_destroy acts on {lbl!r} whatever the consumer", o.get("destroyed") is True and run_calls == [["destroy", "instance", "9", "-y"]], o)
destroy_world(0, "ok", gone_after=True, base=({"id": 9, "label": "job"},))
o = server.watchdog_destroy(9); check("(S5) watchdog_destroy still refuses an unprefixed label", o.get("refused") is True and not run_calls, o)
with_consumer(None)
destroy_world(0, "ok", gone_after=True, base=({"id": 9, "label": "mcp-hearth-job"},))
o = server.watchdog_destroy(9); check("(S5) watchdog_destroy needs no VASTAI_MCP_CONSUMER (launchd)", o.get("destroyed") is True, o)
server._run = real_run; server._ssh = real_ssh
# (S6) list_instances marks the owner of each row
server._vastai_json = lambda *a, timeout=20, **_kw: V1([{"id": 1, "label": "mcp-master-a"}, {"id": 2, "label": "mcp-hearth-b"}, {"id": 3, "label": "mcp-x"}, {"id": 4, "label": "job"}, {"id": 5}])
for c in (None, "limenet"):
    with_consumer(c)
    rows = li_fn()
    check(f"(S6) list_instances (consumer {c}) lists all, owner per row", [x["owner"] for x in rows] == ["master", "hearth", None, None, None], rows)
with_consumer("master")

# ---- v1.11.1 (review round 1) ----
def acct(listed, credit=100, dph=0.2):
    made = []
    server._OFFER_CACHE.clear(); server._cache_offer({"id": 7, "dph_base": dph, "storage_cost": 0, "gpu_name": "X"})
    def fj(*args, timeout=20, **_kw):
        if args[:2] in (("show", "instances-v1"), ("show", "instances")): return V1([dict(x) for x in listed])
        if args[:2] == ("show", "user"): return {"credit": credit}
        if args[0] == "create": made.append(args); return {"success": True, "new_contract": 88}
        raise AssertionError(args)
    server._vastai_json = fj; open(server.LEDGER, "w").close()
    return made
with_consumer("hearth")
# (S7) A: account-wide ceiling, any label counts
made = acct([{"id": 1}, {"id": 2, "label": "job"}, {"id": 3, "label": "mcp-x", "actual_status": "exited"}])
o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
check("(S7) A: 3 unlabelled/website/legacy instances fill the account ceiling; create refused",
      o.get("refused") and "account-wide ceiling" in o["reason"] and not made, o)
g = gl_fn(); check("(S7) A: get_limits names account_max_instances = 3 (constant)",
                   g.get("account_max_instances") == 3 == server.ACCOUNT_MAX_INSTANCES, g)
# (S8) B: account-wide runway
made = acct([{"id": 1, "label": "mcp-master-a", "dph_total": 0.30}, {"id": 2, "label": "mcp-limenet-b", "dph_total": 0.30}],
            credit=0.50, dph=0.30)
o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
check("(S8) B: $0.50 credit, two others at $0.30/h, new $0.30/h -> refused on runway", o.get("refused") and "runway" in o["reason"] and not made, o)
made = acct([{"id": 1, "label": "mcp-master-a", "dph_total": 0.30}, {"id": 2, "label": "mcp-limenet-b", "dph_total": 0.30}],
            credit=1.00, dph=0.30)
o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
check("(S8) B: $1.00 credit over $0.90/h account-wide passes (>= 1 h)", o.get("created") is True and made, o)
# (S9) C: read-only tools redact other consumers' endpoints
det, cst, wfr = tool("instance_details"), tool("creation_status"), tool("wait_for_running")
SECRET = {"public_ipaddr": "1.2.3.4", "direct_port_start": 40022, "ssh_host": "ssh9.vast.ai", "ssh_port": 1234,
          "actual_status": "running", "status_msg": "success, running http://1.2.3.4:8080/?token=abc"}
def show(label):
    server._vastai_json = lambda *a, timeout=20, **_kw: (V1([dict(SECRET, id=5, label=label)]) if a[1].startswith("instances")
                                                          else dict(SECRET, id=5, label=label))
for c, lbl, own in (("hearth", "mcp-master-a", False), ("hearth", "mcp-x", False), ("hearth", "job", False),
                    (None, "mcp-hearth-a", False), ("hearth", "mcp-hearth-a", True)):
    with_consumer(c); show(lbl)
    outs = {"details": det(5), "creation": cst(5), "wait": wfr(5, 5), "list": li_fn()}
    blob = json.dumps(outs)
    leaked = any(x in blob for x in ("1.2.3.4", "ssh9.vast.ai", "40022", "token=abc"))
    status_ok = outs["details"]["status"] == "running" and outs["creation"]["ready"] and outs["wait"]["ready"] and len(outs["list"]) == 1
    check(f"(S9) C: consumer {c} on {lbl!r}: status visible, endpoints {'shown' if own else 'redacted'}",
          status_ok and leaked == own and (own or outs["details"].get("redacted")), outs)
with_consumer("hearth")
# (S10) D: strict owner match
for lbl in ("mcp-hearth-job\n", "mcp-hearth-a b", "mcp-hearth-", "mcp-hearthx-a", " mcp-hearth-a", "mcp-hearth-a\t"):
    check(f"(S10) D: {lbl!r} has no owner", server._owner(lbl) is None, server._owner(lbl))
check("(S10) D: mcp-hearth-a.b_c-1 owned by hearth", server._owner("mcp-hearth-a.b_c-1") == "hearth")
made = acct([])
for bad in ("a b", "x\n", ""):
    o = create(offer_id=7, disk_gb=10, label=bad, max_lifetime_minutes=30)
    check(f"(S10) D: create label {bad!r} refused (would escape the slot count)", o.get("refused") and "label" in o["reason"] and not made, o)
with_consumer("master")

# ---- v1.11.2 (review round 2) ----
with_consumer("hearth")
# (R1) B1/B2: a missing, null, bad or negative dph_total counts at max_dph (0.45) in the burn sum
for nm, bad in (("missing", {}), ("null", {"dph_total": None}), ("string", {"dph_total": "abc"}),
                ("nan", {"dph_total": float("nan")}), ("negative", {"dph_total": -5}), ("inf", {"dph_total": float("inf")})):
    made = acct([dict({"id": 1, "label": "mcp-master-a"}, **bad), dict({"id": 2, "label": "mcp-limenet-b"}, **bad)],
                credit=0.35, dph=0.30)
    o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
    check(f"(R1) B: two instances with {nm} dph_total, $0.35 credit, $0.30 offer -> refused on runway",
          o.get("refused") and "runway" in o["reason"] and not made, o)
# B2: a negative price must not cancel a real one (old sum: -0.20 + 0.10 + 0.30 = 0.20 -> 1.75 h, created)
made = acct([{"id": 1, "label": "mcp-master-a", "dph_total": -0.20}, {"id": 2, "label": "mcp-limenet-b", "dph_total": 0.10}],
            credit=0.35, dph=0.30)
o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
check("(R1) B2: -0.20 and 0.10 listed, $0.35 credit, $0.30 offer -> refused (negative counts at 0.45)",
      o.get("refused") and "runway" in o["reason"] and not made, o)
made = acct([{"id": 1, "label": "mcp-master-a", "dph_total": 0.10}], credit=1.00, dph=0.30)
o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
check("(R1) B: valid prices still pass", o.get("created") is True and made, o)
# (R2) A1: non-dict entries count toward the ceiling
made = acct([], credit=100, dph=0.2)
_fj_acct = server._vastai_json
server._vastai_json = lambda *a, timeout=20, **k: V1([None, "x", 7]) if a[:2] in (("show", "instances-v1"), ("show", "instances")) else _fj_acct(*a, timeout=timeout, **k)
o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
check("(R2) A: v1.12.1: non-dict entries -> list error -> create refused", o.get("refused") and "could not verify" in o["reason"] and not made, o)
# (R3) C1: status_msg masked for every instance
for lbl in ("mcp-hearth-a", "mcp-master-a", "job"):
    SECRET["status_msg"] = "pull https://h.example/x?token=abc&u=1 done; password=hunter2 api_key=zzz"
    with_consumer("hearth"); show(lbl)
    outs = {"creation": cst(5), "wait": wfr(5, 5)}
    blob = json.dumps(outs)
    check(f"(R3) C: label {lbl!r}: no query string / secret values in progress",
          not any(x in blob for x in ("token=abc", "u=1", "hunter2", "zzz")), outs)
    if lbl == "mcp-hearth-a":
        check("(R3) C: own progress still shows the non-secret text", "pull https://h.example/x" in outs["creation"]["progress"], outs)
SECRET["status_msg"] = "success, running http://1.2.3.4:8080/?token=abc"
# (R4) D1: label suffix at most 48
made = acct([])
o = create(offer_id=7, disk_gb=10, label="a" * 500, max_lifetime_minutes=30)
check("(R4) D: 500-character label refused with the reason", o.get("refused") and "48" in o["reason"] and not made, o)
o = create(offer_id=7, disk_gb=10, label="a" * 49, max_lifetime_minutes=30)
check("(R4) D: 49 characters refused", o.get("refused") and not made, o)
o = create(offer_id=7, disk_gb=10, label="a" * 48, max_lifetime_minutes=30)
check("(R4) D: 48 characters accepted", o.get("created") is True and made, o)
with_consumer("master")

# ---- v1.11.3 (review round 3) ----
import time as _t
with_consumer("hearth")
# (T1) NEW-1: a successful list call with a non-list body is an error, never an empty account
for nm, body in (("error dict", {"error": "boom"}), ("None", None), ("string", "oops"), ("empty dict", {})):
    made = acct([], credit=100, dph=0.2)
    _fj_t1 = server._vastai_json
    server._vastai_json = (lambda b, f: (lambda *a, timeout=20, **k: b if a[:2] in (("show", "instances-v1"), ("show", "instances"))
                                          else f(*a, timeout=timeout, **k)))(body, _fj_t1)
    o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
    check(f"(T1) NEW-1: list body {nm} -> create refused with the reason", o.get("refused") is True and "could not verify" in o.get("reason", "") and not made, o)
    rows = li_fn()
    check(f"(T1) NEW-1: list body {nm} -> list_instances reports the error", len(rows) == 1 and "error" in rows[0], rows)
    b = tool("budget_status")()
    check(f"(T1) NEW-1: list body {nm} -> budget_status reports the error", "error" in b, b)
made = acct([{"id": 1, "label": "job"}], credit=100, dph=0.2)
server._vastai_json = (lambda f: lambda *a, timeout=20, **k: V1([{"id": 1, "label": "job"}]) if a[:2] in (("show", "instances-v1"), ("show", "instances")) else f(*a, timeout=timeout, **k))(server._vastai_json)
o = create(offer_id=7, disk_gb=10, max_lifetime_minutes=30)
check("(T1) NEW-1: the v1 envelope {success: true, instances: [...]} works", o.get("created") is True and made, o)
# (T2) NEW-2: bounded, linear masking
t0 = _t.monotonic(); m = server._mask_msg("a" * 65536 + " token=SEKRIT"); dt = _t.monotonic() - t0
check(f"(T2) NEW-2: 64k letters + token masked in {dt:.4f}s < 0.2s", dt < 0.2, dt)
check("(T2) NEW-2: cut to 512 with a [truncated] marker", m.endswith("[truncated]") and len(m) <= 512 + len(" [truncated]"), len(m))
t0 = _t.monotonic(); server._mask_msg(("tokenkey" * 9000) + ("://" * 9000)); dt = _t.monotonic() - t0
check(f"(T2) NEW-2: keyword/scheme runs masked in {dt:.4f}s < 0.2s", dt < 0.2, dt)
check("(T2) NEW-2: a short message is not marked truncated", server._mask_msg("ok") == "ok")
# (T3) NEW-3: forms that must be masked
for raw, sec in (("Token: tk111", "tk111"), ("API-KEY: ak222", "ak222"), ("Authorization: Bearer br333", "br333"),
                 ("password: pw444", "pw444"), ("passwd=pw555", "pw555"), ("secret=sc666", "sc666"),
                 ('{"token":"tj777"}', "tj777"), ("ssh://user:pw888@host/x", "pw888"), ("ssh://user:pw888@host/x", "user"),
                 ("https://h/x?q=qs999", "qs999"), ("Bearer bb000", "bb000"), ("access_token=at111", "at111"),
                 ("PASSWORD = pp222", "pp222"), ("api_key: 'aq333'", "aq333")):
    m = server._mask_msg(raw)
    check(f"(T3) NEW-3: {raw!r} -> {sec!r} masked", sec not in m and "[MASKED]" in m, m)
# (T4) NEW-4: a string dph_total or a non-dict entry does not crash the read tools
server._vastai_json = lambda *a, timeout=20, **_kw: V1([{"id": 1, "label": "job", "dph_total": "0.3"}, "junk", None, {"id": 2, "dph_total": 0.25}])
try:
    rows = li_fn(); ok = (len(rows) == 1 and rows[0].get("error") == "could not list instances"
                          and "not an object" in rows[0].get("detail", ""))
except Exception as e:
    rows, ok = repr(e), False
check("(T4) v1.12.1: a non-dict entry makes list_instances an error row, never a partial list", ok, rows)
server._vastai_json = lambda *a, timeout=20, **_kw: V1([{"id": 1, "label": "job", "dph_total": "0.3"}, {"id": 2, "dph_total": 0.25}])
rows = li_fn()
check("(T4) NEW-4: a string dph_total does not crash list_instances (null, unparsed)",
      len(rows) == 2 and rows[0]["price_per_hour"] is None and rows[0].get("unparsed") and rows[1]["price_per_hour"] == 0.25, rows)
server._vastai_json = lambda *a, timeout=20, **_kw: {"id": 3, "label": "job", "dph_total": "abc", "actual_status": "running"}
try:
    d = det(3); ok = d.get("found") and d["price_per_hour"] is None and d.get("unparsed") and d["status"] == "running"
except Exception as e:
    d, ok = repr(e), False
check("(T4) NEW-4: instance_details with a string dph_total -> no crash, null, unparsed", ok, d)
with_consumer("master")

# ---- v1.12: show instances-v1, paginated, strict envelope, last stderr line ----
import subprocess as _sp12, json as _j12
server._vastai_json = _orig_vastai_json
server.time.sleep = lambda *_: None
def _pages(pages, rc=0, err=""):
    calls = []
    def fr(args, timeout=20):
        calls.append(list(args))
        if args[:2] != ["show", "instances-v1"]: raise AssertionError(args)
        tok = args[args.index("--next-token") + 1] if "--next-token" in args else None
        body = pages[tok]
        return _sp12.CompletedProcess(args, rc, body if isinstance(body, str) else _j12.dumps(body), err)
    server._run = fr
    return calls
# (U1) pagination: three pages joined in order, the token passed with --next-token
calls = _pages({None: V1([{"id": 1}], "t2", total=3), "t2": V1([{"id": 2}], "t3", total=3), "t3": V1(total=3, insts=[{"id": 3, "label": "mcp-master-a", "dph_total": 0.3, "actual_status": "running", "status_msg": "ok"}])})
L = server._instances_list()
check("(U1) v1.12: pages followed until next_token is null", [i["id"] for i in L] == [1, 2, 3] and len(calls) == 3, (L, calls))
check("(U1) v1.12: --next-token passes the token, --raw on every page", calls[1][2:4] == ["--next-token", "t2"] and all(c[-1] == "--raw" for c in calls), calls)
check("(U1) v1.12: instance fields pass through unchanged (label, dph_total, actual_status, status_msg)",
      L[2] == {"id": 3, "label": "mcp-master-a", "dph_total": 0.3, "actual_status": "running", "status_msg": "ok"}, L)
calls = _pages({None: V1([], "loop"), "loop": V1([], "loop")})
try: server._instances_list(); ok = False
except RuntimeError as e: ok = "repeated" in str(e)
check("(U1) v1.12: a repeated next_token is an error", ok)
_cap = server.INSTANCES_PAGE_CAP; server.INSTANCES_PAGE_CAP = 3
calls = _pages({None: V1([{"id": 1}], "a"), "a": V1([], "b"), "b": V1([], "c"), "c": V1([])})
try: server._instances_list(); ok = False
except RuntimeError as e: ok = "more than 3 pages" in str(e)
server.INSTANCES_PAGE_CAP = _cap
check("(U1) v1.12: the page cap is an error, never a short list", ok and len(calls) == 3, calls)
# (U2) strict envelope
for nm, body in (("success=false", V1([], success=False)), ("success missing", {"instances": []}), ("bare list", []),
                 ("instances not a list", {"success": True, "instances": {"a": 1}}), ("instances missing", {"success": True}),
                 ("next_token not a string", V1([], tok=5)), ("success='true' string", V1([], success="true"))):
    _pages({None: body})
    try: server._instances_list(); ok = False
    except RuntimeError: ok = True
    check(f"(U2) v1.12: {nm} -> error, never an empty account", ok)
_pages({None: "not json at all"})
try: server._instances_list(); ok = False
except Exception: ok = True
check("(U2) v1.12: unparseable stdout -> error", ok)
# (U3) DEPRECATED notice / any stderr on exit 0 is noise
_pages({None: V1([{"id": 5}])}, rc=0, err="DEPRECATED: `vastai show instances` will be removed in a future release.\nwarning 2")
check("(U3) v1.12: stderr on exit 0 is ignored when stdout parses", [i["id"] for i in server._instances_list()] == [5])
# (U4) failure message carries the LAST line of the traceback, masked
tb = ("DEPRECATED: `vastai show instances` will be removed\nTraceback (most recent call last):\n  File \"x.py\", line 1\n"
      "requests.exceptions.ConnectionError: HTTPSConnectionPool(host='console.vast.ai'): Max retries https://console.vast.ai/api?api_key=SEKRIT1")
_pages({None: ""}, rc=1, err=tb)
try: server._instances_list(); msg = ""
except RuntimeError as e: msg = str(e)
check("(U4) v1.12: error keeps the last traceback line", "ConnectionError: HTTPSConnectionPool" in msg and "last:" in msg, msg)
check("(U4) v1.12: error message is masked", "SEKRIT1" not in msg and "[MASKED]" in msg, msg)
check("(U4) v1.12: error message has no newline", "\n" not in msg, msg)
# (U5) v1.12.1 review r1: fail closed on short, inconsistent or schema-changed listings
def _raises(fn):
    try: fn(); return ""
    except RuntimeError as e: return str(e) or "raised"
R = lambda: server._instances_list()
_pages({None: V1([], total=3)})
check("(U5) M1: empty success page with total_instances=3 -> error", "total_instances=3" in _raises(R))
calls = _pages({None: V1([{"id": 1}], "t2", total=3), "t2": V1([{"id": 2}], None, total=3)})
m = _raises(R)
check("(U5) M1: short listing (2 of 3) -> re-run once, then error", "inconsistent twice" in m and len(calls) == 4, (m, calls))
_pages({None: {**V1([{"id": 1}]), "instances_found": 2}})
check("(U5) M1: instances_found != page length -> error", "instances_found" in _raises(R))
_pages({None: {k: v for k, v in V1([]).items() if k != "total_instances"}})
check("(U5) M1: total_instances missing -> error", "total_instances" in _raises(R))
seq = [V1([{"id": 1}], None, total=2), V1([{"id": 1}, {"id": 2}], None, total=2)]
def fr_change(args, timeout=20):
    return _sp12.CompletedProcess(args, 0, _j12.dumps(seq.pop(0)), "")
server._run = fr_change
L = server._instances_list()
check("(U5) M1: a mid-paging change is retried once and then accepted", [i["id"] for i in L] == [1, 2] and not seq, L)
_pages({None: V1([{"id": 1, "label": "x", "dph_total": 0.1}], fill=False)})
check("(U5) M2: element lacking actual_status -> error", "actual_status" in _raises(R))
_pages({None: V1([{"id": 1, "actual_status": "running", "dph_total": 0.1}], fill=False)})
check("(U5) M2: element lacking label -> error (never 'unmanaged')", "label" in _raises(R))
_pages({None: V1([{"id": 1}, "junk"])})
check("(U5) M2: non-dict element -> error", "not an object" in _raises(R))
_pages({None: V1([{"id": 1, "label": None, "actual_status": None, "dph_total": None}], fill=False)})
check("(U5) M2: keys present with null values are accepted", [i["id"] for i in R()] == [1])
_pages({None: V1([{"id": 7}], "t2", total=2), "t2": V1([{"id": 7}], None, total=2)})
check("(U5) m3: the same id on two pages -> error", "listed twice" in _raises(R))
calls = _pages({None: V1([{"id": 1}], "t2", total=2), "t2": V1([{"id": 2}], "", total=2)})
check("(U5) m7: next_token '' on the last page is the end when the count matches", [i["id"] for i in R()] == [1, 2] and len(calls) == 2, calls)
_pages({None: V1([{"id": 1}], "", total=5)})
check("(U5) m7: next_token '' with a short count -> error", "total_instances=5" in _raises(R))
def fr_p2(args, timeout=20):
    if "--next-token" in args: return _sp12.CompletedProcess(args, 1, "", "Traceback\nConnectionError: boom")
    return _sp12.CompletedProcess(args, 0, _j12.dumps(V1([{"id": 1}], "t2", total=2)), "")
server._run = fr_p2
m = _raises(R)
check("(U5) m6: page 1 ok, page 2 rc=1 -> error, never the page-1 list", "ConnectionError: boom" in m, m)
check("(U5) m2: the token is not in the message", "t2" not in m.replace("rc=", ""), m)
_pages({None: "failed: 401 unauthorized"})
m = _raises(R)
check("(U5) m1: exit 0 with non-JSON stdout names the text", "401 unauthorized" in m and "not JSON" in m, m)
long_tok = "A" * 400
def fr_long(args, timeout=20):
    if "--next-token" in args: return _sp12.CompletedProcess(args, 1, "", "DEPRECATED: x\nTraceback\nRealCause: the exception")
    return _sp12.CompletedProcess(args, 0, _j12.dumps(V1([{"id": 1}], long_tok, total=2)), "")
server._run = fr_long
m = _raises(R)
check("(U5) m2: with a 400-char token the cause sits inside the 600-char ledger cap", "RealCause" in f"list failed: RuntimeError: {m}"[:600] and long_tok not in m, m)
clk12 = {"t": 0.0}
real_now12, real_sleep12 = server._now, server._sleep
server._now = lambda: clk12["t"]; server._sleep = lambda x: clk12.__setitem__("t", clk12["t"] + x)
def fr_slow(args, timeout=20):
    clk12["t"] += timeout
    tok = args[args.index("--next-token") + 1] if "--next-token" in args else None
    return _sp12.CompletedProcess(args, 0, _j12.dumps(V1([{"id": len(tok or "")}], (tok or "") + "x", total=99)), "")
server._run = fr_slow
m = _raises(R)
check(f"(U5) m5: default listing is bounded by LIST_DEADLINE_S ({server.LIST_DEADLINE_S} s)",
      "deadline passed" in m and clk12["t"] <= server.LIST_DEADLINE_S + 0.01, (m, clk12["t"]))
server._now, server._sleep = real_now12, real_sleep12
# (U5) m6: destroy_instance when page 2 fails -> could not list, no CLI destroy
cli12 = []
def fr_d(args, timeout=20):
    cli12.append(list(args))
    if "--next-token" in args: return _sp12.CompletedProcess(args, 1, "", "ConnectionError: p2")
    if args[:2] == ["show", "instances-v1"]:
        return _sp12.CompletedProcess(args, 0, _j12.dumps(V1([{"id": 9, "label": "mcp-master-job"}], "t2", total=2)), "")
    return _sp12.CompletedProcess(args, 0, "destroying", "")
server._run = fr_d; server._vastai_json = _REAL_VASTAI_JSON
_sl12 = server._sleep; server._sleep = lambda x: None
o = dst(9); server._sleep = _sl12
check("(U5) m6: destroy with a page-2 failure -> could not list, no CLI destroy",
      o.get("destroyed") is False and "could not list" in o.get("error", "") and not any(c[0] == "destroy" for c in cli12), (o, cli12))
server._vastai_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError("reset by later test"))

# ---- (V) v1.13: create outcome logging + Vast API error on stderr; offer lookup by ask id; inet fields ----
import json as _j13, subprocess as _sp13
server._vastai_json = _REAL_VASTAI_JSON
_sl13 = server._sleep; server._sleep = lambda x: None
server.time.sleep = lambda *_: None
server._limits = lambda: {"max_concurrent": 1, "max_dph": 0.45, "min_runway_hours": 1, "max_lifetime_min": 60}
API404 = '{"error": true, "status_code": 404, "msg": "offer unavailable token=SEK13"}'
# V1: the CLI's HTTPError path: exit 0, empty stdout, JSON error on stderr
server._run = lambda args, timeout=20: _sp13.CompletedProcess(args, 0, "", "Warning: x\n" + API404 + "\n")
try:
    server._vastai_json("show", "user"); e13 = None
except RuntimeError as e:
    e13 = e
check("(V1) exit 0 + empty stdout + stderr API error -> RuntimeError with api_status 404, masked",
      e13 is not None and type(e13) is RuntimeError and e13.api_status == 404 and e13.rc == 0
      and "Vast API error 404" in str(e13) and "SEK13" not in str(e13) + str(e13.api_msg), repr(e13))
server._run = lambda args, timeout=20: _sp13.CompletedProcess(args, 0, "", "some noise")
try:
    server._vastai_json("show", "user"); e13 = None
except RuntimeError as e:
    e13 = e
check("(V1) exit 0 + empty stdout, no API error -> 'not JSON' with the stderr summary, no api_status",
      e13 is not None and "not JSON" in str(e13) and "some noise" in str(e13) and e13.api_status is None, repr(e13))

def run13(create_rc, create_out, create_err, listed_after):
    st = {"created": 0, "calls": []}
    def fr(args, timeout=20):
        st["calls"].append(list(args))
        if args[:2] == ["create", "instance"]:
            st["created"] += 1; return _sp13.CompletedProcess(args, create_rc, create_out, create_err)
        if args[:2] == ["show", "instances-v1"]:
            return _sp13.CompletedProcess(args, 0, _j13.dumps(V1(listed_after if st["created"] else [])), "")
        if args[:2] == ["show", "user"]: return _sp13.CompletedProcess(args, 0, _j13.dumps({"credit": 100}), "")
        raise AssertionError(args)
    server._run = fr
    server._OFFER_CACHE.clear(); server._cache_offer({"id": 7, "dph_base": 0.20, "storage_cost": 7.3, "gpu_name": "RTX 3090"})
    open(server.LEDGER, "w").close()
    o = create(offer_id=7, disk_gb=10, label="v13", max_lifetime_minutes=30)
    led = [_j13.loads(l) for l in open(server.LEDGER)]
    return o, led, st
# V2: 4xx + empty re-list -> refused_by_vast (not "unknown"), one create call, full argv in the ledger
o, led, st = run13(0, "", API404, [])
cf = [x for x in led if x["event"] == "create_failed"]
check("(V2) 404 on stderr + 4 settled empty re-lists -> refused_by_vast (most likely, not certain), says no retry",
      o.get("created") is False and o.get("refused_by_vast") is True and o.get("outcome_certain") is False
      and o.get("status_code") == 404 and "no retry was made" in o.get("reason", "")
      and "4 re-list(s)" in o["reason"] and "NOT proof that nothing was rented" in o["reason"]
      and o["hint"].startswith("call list_instances before ANY retry") and "gone" in o["hint"], o)
check("(V2) money F1: four instance re-lists after the failed create (settle window)",
      sum(1 for c in st["calls"][[c[:2] for c in st["calls"]].index(["create", "instance"]):]
          if c[:2] == ["show", "instances-v1"]) == server.SETTLE_RELISTS == 4, st["calls"])
check("(V2) exactly one create CLI call", st["created"] == 1, st["calls"])
check("(V2) ledger create_failed: full argv (uncapped, >80 chars, ends --raw), rc, stderr, api status; no SEK13",
      len(cf) == 1 and cf[0]["argv"].startswith("vastai create instance 7 ") and cf[0]["argv"].endswith("--raw")
      and len(cf[0]["argv"]) > 200 and "--label mcp-master-v13" in cf[0]["argv"] and "--disk 10 " in cf[0]["argv"]
      and cf[0]["rc"] == 0 and cf[0]["api_status"] == 404 and cf[0]["stderr"] and cf[0]["relist"] == 0
      and "SEK13" not in _j13.dumps(led) and not [x for x in led if x["event"] == "create"], led)
# V3: exit 0, empty stdout, empty stderr (the Hearth 2026-11-11 shape) -> unknown, explicit text
o, led, st = run13(0, "", "", [])
check("(V3) exit 0 + no output -> outcome unknown, nothing found by label, no retry, ledger has argv + rc",
      o.get("created") is None and "create outcome unknown" in o.get("error", "") and "NOT proof" in o["error"]
      and "no retry was made" in o["error"] and st["created"] == 1
      and [x["rc"] for x in led if x["event"] == "create_failed"] == [0], (o, led))
# V4: 5xx stays unknown (a server error can follow a server-side success)
o, led, st = run13(0, "", '{"error": true, "status_code": 502, "msg": "bad gateway"}', [])
check("(V4) 5xx -> still unknown, not refused_by_vast", "create outcome unknown" in o.get("error", "")
      and not o.get("refused_by_vast"), o)
# V5: 4xx but the re-list finds our label -> recovered as created (the re-list wins)
o, led, st = run13(0, "", API404, [{"id": 77, "label": "mcp-master-v13"}])
check("(V5) 4xx but instance found by label -> created True, instance 77",
      o.get("created") is True and o.get("instance_id") == 77, o)
# V6: _mask_full masks without a length cap
lng = "a" * 2000 + " token=SEK6 https://u:p@h/x?k=v"
mf = server._mask_full(lng)
check("(V6) _mask_full: no truncation, secrets masked", mf.startswith("a" * 2000) and "SEK6" not in mf
      and "u:p@" not in mf and "k=v" not in mf and "truncated" not in mf, mf[-60:])
# V7: _lookup_offer asks for the id first (ask_contract_id), falls back to the scan, refuses non-rentable
def lk(first, scan, oid=55729403):
    seen = []
    def fj(*args, timeout=20, **_k):
        seen.append(args)
        res = first if any(str(a).startswith("ask_contract_id=") for a in args) else scan
        if isinstance(res, Exception): raise res
        return res
    server._vastai_json = fj; server._OFFER_CACHE.clear()
    o, why = server._lookup_offer(oid, 60)
    return o, why, seen
OK = {"rentable": True, "rented": False}
r, why, seen = lk([{"id": 55729403, **OK, "dph_base": 0.2}], [])
check("(V7) lookup by ask_contract_id: one call, -n, --storage 60, found",
      r and r["id"] == 55729403 and why is None and len(seen) == 1
      and seen[0][:4] == ("search", "offers", "-n", "ask_contract_id=55729403")
      and "--storage" in seen[0] and seen[0][seen[0].index("--storage") + 1] == "60", seen)
r, why, seen = lk([], [{"id": 1}, {"id": 55729403, **OK, "dph_base": 0.2}])
check("(V7) id query empty -> full scan fallback finds it", r and r["id"] == 55729403 and len(seen) == 2
      and "rentable=true" in seen[1], seen)
check("(V7) evidence F4: the fallback scan sends --limit 10000 and --storage 60",
      seen[1][seen[1].index("--limit") + 1] == "10000" and seen[1][seen[1].index("--storage") + 1] == "60", seen)
r, why, seen = lk([{"id": 55729403, "rentable": False, "rented": False}], [{"id": 55729403}])
check("(V7) rentable False -> None, no scan", r is None and len(seen) == 1 and 55729403 not in server._OFFER_CACHE
      and "not rentable" in why, (seen, why))
r, why, seen = lk([{"id": 55729403, "rentable": True, "rented": True}], [])
check("(V7) rented True -> None", r is None and "not rentable" in why, seen)
r, why, seen = lk([{"id": 1, **OK}], [])
check("(V7) a different id from the id query is never used", r is None and "not found" in why, seen)
# V9 (money F4): a row missing rentable or rented is NOT rentable (id query and scan)
r, why, seen = lk([{"id": 55729403, "dph_base": 0.2}], [])
check("(V9) money F4: id-query row without rentable/rented -> not rentable", r is None and "not rentable" in why, why)
r, why, seen = lk([], [{"id": 55729403, "rentable": True, "dph_base": 0.2}])
check("(V9) money F4: scan row without rented -> not rentable", r is None and "not rentable" in why, why)
# V9 (money F4): a non-numeric id in a row never raises
r, why, seen = lk([{"id": "abc", **OK}, {"id": None}, {"id": [1]}, "x", {"id": 55729403, **OK, "dph_base": 0.2}], [])
check("(V9) money F4: non-numeric / odd row ids are skipped, the real row is found", r and r["id"] == 55729403, why)
try:
    server._cache_offer({"id": "zz"}); server._cache_offer({}); server._cache_offer(None); ok9 = True
except Exception as e:
    ok9 = repr(e)
check("(V9) money F4: _cache_offer never raises on a bad id", ok9 is True, ok9)
# V9 (money F4): cached offers age out after OFFER_CACHE_MAX_AGE_S
_now9 = server._now; clk9 = {"t": 1000.0}; server._now = lambda: clk9["t"]
server._OFFER_CACHE.clear(); server._cache_offer({"id": 7, "dph_base": 0.2})
fresh = server._cached_offer(7) is not None
clk9["t"] += server.OFFER_CACHE_MAX_AGE_S + 1
stale = server._cached_offer(7)
server._now = _now9
check("(V9) money F4: cached offer used while fresh, dropped after 5 min", fresh and stale is None
      and 7 not in server._OFFER_CACHE, (fresh, stale))
# V10 (money F3): an API error in the lookup is surfaced, not "not found"
API429 = server.CliError("Vast API error 429: slow down", rc=0, api_status=429, api_msg="slow down")
r, why, seen = lk(API429, [])
check("(V10) money F3: id query 429, scan empty -> reason names the 429 from the lookup",
      r is None and "lookup failed" in why and "Vast API error 429: slow down" in why, why)
r, why, seen = lk(RuntimeError("timed out"), RuntimeError("deadline passed"))
check("(V10) money F3: both queries fail -> both reasons, never 'not found'",
      r is None and "timed out" in why and "deadline passed" in why and "not found" not in why, why)
# V10 (money F3): create_instance returns the lookup reason
server._vastai_json = lambda *a, **k: (_ for _ in ()).throw(API429) if a[:2] == ("search", "offers") else V1([])
server._OFFER_CACHE.clear()
o = create(offer_id=31337, disk_gb=10, label="v10")
check("(V10) money F3: create_instance refusal carries 'lookup failed ... 429', nothing created",
      o.get("refused") and "lookup failed" in o["reason"] and "429" in o["reason"], o)
# V8: search_offers inet fields + min_inet_down filter
sq = []
def fj8(*args, timeout=20, **_k):
    sq.append(args)
    return [{"id": 5, "dph_total": 0.3, "dph_base": 0.25, "inet_down": 912.4, "inet_up": 800.1,
             "inet_down_cost": 0.0026, "inet_up_cost": 0.0039}]
server._vastai_json = fj8
o = sf(min_inet_down=500)
row = o["offers"][0]
check("(V8) min_inet_down=500 -> 'inet_down>=500' in the CLI query; inet fields returned",
      "inet_down>=500" in sq[-1][2] and row["inet_down"] == 912.4 and row["inet_up"] == 800.1
      and row["inet_down_cost"] == 0.0026 and row["inet_up_cost"] == 0.0039, (sq[-1], row))
o = sf()
check("(V8) no min_inet_down -> no inet_down filter", "inet_down" not in sq[-1][2], sq[-1])
for bad in (-1, float("nan"), float("inf"), "500", True):
    o = sf(min_inet_down=bad)
    check(f"(V8) min_inet_down={bad!r} refused", o.get("refused") is True, o)
# V11 (money F5): huge ints / out-of-range refused (no OverflowError); query values never use an exponent
for bad in (2 ** 1100, -(2 ** 1100), 100001, 10 ** 30):
    try:
        o = sf(min_inet_down=bad); ok = o.get("refused") is True
    except Exception as e:
        ok = repr(e)
    check(f"(V11) money F5: min_inet_down={str(bad)[:12]}.. refused, no exception", ok is True, ok)
check("(V11) money F5: _is_num(2**1100) is False, not OverflowError", server._is_num(2 ** 1100) is False)
for val, want in ((99999, "inet_down>=99999"), (0.00001, "inet_down>=0.00001"), (1e5, "inet_down>=100000"),
                  (512.5, "inet_down>=512.5"), (0, "inet_down>=0")):
    o = sf(min_inet_down=val)
    check(f"(V11) money F5: min_inet_down={val!r} -> {want!r}, no exponent", want in sq[-1][2].split()
          and "e+" not in sq[-1][2] and "e-" not in sq[-1][2], sq[-1][2])

server._vastai_json = _REAL_VASTAI_JSON
# V12 (money F1/F2, evidence F3): status-specific hints; refused only for 400/403/404/410/422 after a settled re-list
def api(st, msg="m"):
    return '{"error": true, "status_code": %d, "msg": "%s"}' % (st, msg)
cases = [(401, False, "API key"), (403, True, "forbidden"), (429, False, "rate-limited"), (404, True, "gone"),
         (410, True, "gone"), (400, True, "rejected the request"), (422, True, "rejected the request"),
         (409, False, "ledger"), (408, False, "ledger"), (500, False, "server error"), (503, False, "server error")]
for st12, refused, word in cases:
    o, led, st = run13(0, "", api(st12), [])
    check(f"(V12) {st12}: refused_by_vast={refused}, hint names '{word}', starts with list_instances, one create",
          o.get("created") is (False if refused else None) and bool(o.get("refused_by_vast")) is refused and o.get("status_code") == st12
          and word in o.get("hint", "") and o["hint"].startswith("call list_instances before ANY retry")
          and st["created"] == 1 and (refused or "create outcome unknown" in o.get("error", "")), o)
    txt = _j13.dumps(o).lower()
    check(f"(V12) {st12}: the result never says nothing was rented/created", "nothing was rented" not in txt.replace("not proof that nothing was rented", "")
          and "nothing was created" not in txt, o)
# timeout (rc 124, no api status): unknown, generic hint
o, led, st = run13(124, "", "`vastai create` timed out after 20s", [])
check("(V12) timeout -> outcome unknown, no refused_by_vast, list_instances hint, one create",
      "create outcome unknown" in o.get("error", "") and not o.get("refused_by_vast") and st["created"] == 1
      and o["hint"].startswith("call list_instances"), o)
# money F1: the instance shows up only on the 3rd re-list -> recovered as created, not refused
def run_late(appear_at):
    st = {"created": 0, "lists_after": 0}
    def fr(args, timeout=20):
        if args[:2] == ["create", "instance"]:
            st["created"] += 1; return _sp13.CompletedProcess(args, 0, "", API404)
        if args[:2] == ["show", "instances-v1"]:
            if st["created"]:
                st["lists_after"] += 1
            show = st["created"] and st["lists_after"] >= appear_at
            return _sp13.CompletedProcess(args, 0, _j13.dumps(V1([{"id": 88, "label": "mcp-master-v13"}] if show else [])), "")
        if args[:2] == ["show", "user"]: return _sp13.CompletedProcess(args, 0, _j13.dumps({"credit": 100}), "")
        raise AssertionError(args)
    server._run = fr; server._OFFER_CACHE.clear(); open(server.LEDGER, "w").close()
    server._cache_offer({"id": 7, "dph_base": 0.20, "storage_cost": 7.3, "gpu_name": "RTX 3090"})
    return create(offer_id=7, disk_gb=10, label="v13", max_lifetime_minutes=30), st
o, st = run_late(3)
check("(V12) money F1: 404, instance listed only on the 3rd re-list -> created True (settle window)",
      o.get("created") is True and o.get("instance_id") == 88 and st["created"] == 1 and st["lists_after"] == 3, (o, st))
# money F1: a re-list that fails during the settle window -> not refused (unknown)
def run_flaky():
    st = {"created": 0, "n": 0}
    def fr(args, timeout=20):
        if args[:2] == ["create", "instance"]:
            st["created"] += 1; return _sp13.CompletedProcess(args, 0, "", API404)
        if args[:2] == ["show", "instances-v1"]:
            if st["created"]:
                st["n"] += 1
                if st["n"] in (2, 3): return _sp13.CompletedProcess(args, 1, "", "api down")
            return _sp13.CompletedProcess(args, 0, _j13.dumps(V1([])), "")
        if args[:2] == ["show", "user"]: return _sp13.CompletedProcess(args, 0, _j13.dumps({"credit": 100}), "")
        raise AssertionError(args)
    server._run = fr; server._OFFER_CACHE.clear(); open(server.LEDGER, "w").close()
    server._cache_offer({"id": 7, "dph_base": 0.20, "storage_cost": 7.3, "gpu_name": "RTX 3090"})
    return create(offer_id=7, disk_gb=10, label="v13", max_lifetime_minutes=30), st
o, st = run_flaky()
check("(V12) money F1: 404 but one settle re-list failed -> unknown, not refused_by_vast",
      not o.get("refused_by_vast") and "create outcome unknown" in o.get("error", "") and "some re-lists failed" in o["error"], o)

# V13 (money F7): the whole create call has one budget; a create is not attempted without CREATE_RESERVE_S left
check("(V13) money F7: budget constants sum under the MCP limit",
      server.LOOKUP_BUDGET_S + server.CREATE_RESERVE_S <= server.CREATE_DEADLINE_S <= 58
      and server.CREATE_RESERVE_S >= server.CREATE_TIMEOUT_S + (server.SETTLE_RELISTS - 1) * server.SETTLE_GAP_S,
      (server.LOOKUP_BUDGET_S, server.CREATE_RESERVE_S, server.CREATE_DEADLINE_S))
_now13 = server._now; clk13 = {"t": 0.0}; server._now = lambda: clk13["t"]
st13 = {"created": 0}
def fj13(*args, timeout=20, deadline=None, **_k):
    if args[:2] == ("search", "offers"):
        clk13["t"] += 18.0  # a slow lookup eats the pre-create budget
        return [{"id": 7, "rentable": True, "rented": False, "dph_base": 0.2, "storage_cost": 0, "gpu_name": "X"}]
    if args[:2] == ("show", "instances-v1"): return V1([])
    if args[:2] == ("show", "user"): return {"credit": 100}
    if args[:2] == ("create", "instance"): st13["created"] += 1; return {"success": True, "new_contract": 5}
    raise AssertionError(args)
server._vastai_json = fj13; server._OFFER_CACHE.clear()
o = create(offer_id=7, disk_gb=10, label="v13b")
server._now = _now13
check("(V13) money F7: lookup used the pre-create budget -> refused, create NOT attempted",
      o.get("refused") and "not enough time left" in o["reason"] and "NOT attempted" in o["reason"] and st13["created"] == 0, o)
# deadlines reach the CLI calls: the lookup and the guard list run with a deadline, the create with timeout 20
seen13 = []
def fj13b(*args, timeout=20, deadline=None, retries=2, **_k):
    seen13.append((args[:2], timeout, deadline, retries))
    if args[:2] == ("search", "offers"):
        return [{"id": 7, "rentable": True, "rented": False, "dph_base": 0.2, "storage_cost": 0, "gpu_name": "X"}]
    if args[:2] == ("show", "instances-v1"): return V1([])
    if args[:2] == ("show", "user"): return {"credit": 100}
    if args[:2] == ("create", "instance"): return {"success": True, "new_contract": 5}
    raise AssertionError(args)
server._vastai_json = fj13b; server._OFFER_CACHE.clear(); open(server.LEDGER, "w").close()
o = create(offer_id=7, disk_gb=10, label="v13c")
cr = [x for x in seen13 if x[0] == ("create", "instance")]
check("(V13) money F7: lookup/list/user carry a deadline; create timeout 20, retries 1",
      o.get("created") is True and all(x[2] is not None for x in seen13 if x[0] != ("create", "instance"))
      and cr == [(("create", "instance"), 20, None, 1)], seen13)

# V16 (verify-r1 N1): the settle window spans real time (sleep SETTLE_GAP_S between re-lists) and only the
# exact REFUSAL_STATUSES set is "refused_by_vast"
_slp16 = []
_sl16_old = server._sleep; server._sleep = lambda x: _slp16.append(x)
server._vastai_json = _REAL_VASTAI_JSON
o, led, st = run13(0, "", API404, [])
server._sleep = _sl16_old
check("(V16) N1: 404 + empty re-lists -> _sleep(SETTLE_GAP_S) between each of the 4 re-lists ([4,4,4])",
      len(_slp16) == server.SETTLE_RELISTS - 1 and all(abs(x - server.SETTLE_GAP_S) < 0.5 for x in _slp16)
      and o.get("refused_by_vast") is True, (_slp16, o))
for st16 in (425, 409, 500, 401, 408, 429, 451, 502):
    o, led, st = run13(0, "", api(st16), [])
    check(f"(V16) N1: status {st16} (outside 400/403/404/410/422) is NOT refused_by_vast",
          not o.get("refused_by_vast") and "create outcome unknown" in o.get("error", ""), o)
check("(V16) N1: REFUSAL_STATUSES is exactly {400,403,404,410,422}",
      server.REFUSAL_STATUSES == frozenset({400, 403, 404, 410, 422}), server.REFUSAL_STATUSES)
# V16 N2: slow settle re-lists must carry deadline=call_deadline so the whole call stays <= CREATE_DEADLINE_S
_now16 = server._now; _sl16b = server._sleep; clk16 = {"t": 0.0}
server._now = lambda: clk16["t"]; server._sleep = lambda x: clk16.__setitem__("t", clk16["t"] + x)
st16b = {"created": 0, "relists": 0}
def fj16(*args, timeout=20, deadline=None, **_k):
    if args[:2] == ("show", "user"): return {"credit": 100}
    if args[:2] == ("create", "instance"):
        st16b["created"] += 1; clk16["t"] += 20.0
        err = RuntimeError("Vast API error 404: gone"); err.api_status = 404; err.rc = 0; raise err
    if args[:2] == ("show", "instances-v1"):
        if st16b["created"]:
            st16b["relists"] += 1
            # a hung API: a re-list takes 30 s whatever its timeout; only the deadline it is given cuts it
            # (without deadline=call_deadline _instances_list substitutes its own, much later deadline)
            clk16["t"] += min(30.0, max(0.0, deadline - clk16["t"])) if deadline is not None else 30.0
        return V1([])
    raise AssertionError(args)
server._vastai_json = fj16; server._OFFER_CACHE.clear(); open(server.LEDGER, "w").close()
server._cache_offer({"id": 7, "dph_base": 0.2, "storage_cost": 0, "gpu_name": "X"})
o = create(offer_id=7, disk_gb=10, label="v16")
t16 = clk16["t"]
server._now, server._sleep = _now16, _sl16b
check("(V16) N2: slow settle re-lists -> whole call <= CREATE_DEADLINE_S, one create, call stops",
      t16 <= server.CREATE_DEADLINE_S + 1e-9 and st16b["created"] == 1 and st16b["relists"] < 10
      and not o.get("created"), (t16, st16b, o))
server._vastai_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError("reset by later test"))

# V14 (money F6 / evidence F5): _mask_full has no 512-char tail; ledger file is 0600
lng = "--onstart-cmd export token=" + "S" * 900 + "TAIL; Authorization: Bearer " + "B" * 700 + "END https://u:" + "p" * 600 + "@h/x?" + "q" * 700
mf = server._mask_full(lng)
check("(V14) money F6: secret values > 512 chars masked whole (no tail)", "STAIL" not in mf and "SSS" not in mf
      and "BEND" not in mf and "BBB" not in mf and "ppp" not in mf and "qqq" not in mf, mf[:200])
os.chmod(server.LEDGER, 0o644)
server._ledger("probe", x=1)
check("(V14) money F6: ledger chmod 0600 after a write (also when it existed 0644)",
      stat.S_IMODE(os.stat(server.LEDGER).st_mode) == 0o600, oct(os.stat(server.LEDGER).st_mode))
_led_old = server.LEDGER; server.LEDGER = type(server.LEDGER)(os.path.join(tempfile.mkdtemp(), "newledger", "l.jsonl"))
server._ledger("probe", x=1)
check("(V14) money F6: a new ledger is created 0600", stat.S_IMODE(os.stat(server.LEDGER).st_mode) == 0o600)
server.LEDGER = _led_old
# V15 (evidence F5 a-c): ledger with a plain RuntimeError (no attrs); _api_error msg null; status 0 -> unknown
check("(V15) evidence F5b: _api_error with msg null -> (400, '')",
      server._api_error('{"error": true, "status_code": 400, "msg": null}') == (400, ""))
server._vastai_json = _REAL_VASTAI_JSON
o, led, st = run13(0, "", api(0), [])
check("(V15) evidence F5c: status_code 0 (CLI ValueError class) -> unknown, not refused",
      not o.get("refused_by_vast") and "create outcome unknown" in o.get("error", ""), o)
_vj = server._vastai_json
def fj15(*args, **k):
    if args[:2] == ("create", "instance"): raise RuntimeError("deadline passed [`vastai create` not run]")
    if args[:2] == ("show", "instances-v1"): return V1([])
    if args[:2] == ("show", "user"): return {"credit": 100}
    raise AssertionError(args)
server._vastai_json = fj15; server._OFFER_CACHE.clear(); open(server.LEDGER, "w").close()
server._cache_offer({"id": 7, "dph_base": 0.2, "storage_cost": 0, "gpu_name": "X"})
o = create(offer_id=7, disk_gb=10, label="v15")
led = [_j13.loads(l) for l in open(server.LEDGER)]
check("(V15) evidence F5a: plain RuntimeError on create -> ledger create_failed with rc/api null, unknown",
      [x["event"] for x in led] == ["create_failed"] and led[0]["rc"] is None and led[0]["api_status"] is None
      and "create outcome unknown" in o.get("error", ""), (o, led))
server._vastai_json = _vj
server._sleep = _sl13
server._vastai_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError("reset by later test"))

# ---- v1.14: range review r1 fixes (each check fails on 875fff2, passes after) ----
import json as _jr, subprocess as _spr, time as _tr
def _try(fn):
    try:
        return fn()
    except Exception as e:
        return {"_raised": repr(e)[:200]}
_lim_r = server._limits
server._limits = lambda: {"max_concurrent": 1, "max_dph": 0.50, "min_runway_hours": 1, "max_lifetime_min": 60, "problems": {}}
_sleep_r = server._sleep; server._sleep = lambda x: None
def r1_world(listed=(), create_resp=None, create_exc=None, after=None):
    st = {"creates": 0}
    def fj(*args, timeout=20, **_k):
        if args[:2] == ("show", "instances-v1"):
            return V1(list(after if (after is not None and st["creates"]) else listed))
        if args[:2] == ("show", "user"): return {"credit": 100}
        if args[:2] == ("create", "instance"):
            st["creates"] += 1
            if create_exc: raise create_exc
            return {"success": True, "new_contract": 4242} if create_resp is None else create_resp
        raise AssertionError(args)
    server._vastai_json = fj
    return st
def r1_offer(**o):
    server._OFFER_CACHE.clear(); server._cache_offer({"id": 9001, "gpu_name": "X", "rentable": True, "rented": False, **o})
def r1_create(label="r1"):
    return _try(lambda: create(offer_id=9001, disk_gb=10, label=label, max_lifetime_minutes=30))
def r1_led(lines):
    with open(server.LEDGER, "w") as f:
        for x in lines: f.write(_jr.dumps(x) + "\n")

# X1: the cap uses max(base + storage, dph_total); a missing storage_cost is not free
r1_led([]); st = r1_world(); r1_offer(dph_base=0.01, dph_total=0.9)
o = r1_create()
check("(R1-X1) dph_base 0.01, no storage_cost, dph_total 0.9 -> refused over the 0.50 cap, no create",
      o.get("refused") is True and "exceeds" in o.get("reason", "") and st["creates"] == 0, o)
r1_led([]); st = r1_world(); r1_offer(dph_base=0.2, storage_cost=7.3, dph_total=0.9)
o = r1_create()
check("(R1-X1) base+storage 0.3 but dph_total 0.9 -> refused (higher price wins)",
      o.get("refused") is True and "0.9" in o.get("reason", "") and st["creates"] == 0, o)
r1_led([]); st = r1_world(); r1_offer(dph_base=0.2)
o = r1_create()
check("(R1-X1) base only, no storage_cost, no dph_total -> price unknown, refused",
      o.get("refused") is True and "could not be determined" in o.get("reason", "") and st["creates"] == 0, o)
r1_led([]); st = r1_world(); r1_offer(dph_base=0.2, storage_cost=7.3, dph_total=0.25)
o = r1_create()
check("(R1-X1) base+storage 0.3 > dph_total 0.25 -> created at 0.3",
      o.get("created") is True and o.get("price_per_hour") == 0.3 and st["creates"] == 1, o)

# S1: masking (fake strings only)
_b = "dXNlcjpwYXNzd29yZA=="; _gh = "ghp_" + "a1" * 18; _gp = "github_pat_" + "B2" * 15; _hf = "hf_" + "c3" * 15
_sk = "sk-" + "d4" * 15; _jwt = "eyJhbGciOi.eyJzdWIiOjE.SflKxwRJSM"
for nm, fn in (("_mask_msg", server._mask_msg), ("_mask_full", server._mask_full)):
    for case, secret in ((f"Authorization: Basic {_b}", _b), (f"docker login -p hunt3rPW reg.example", "hunt3rPW"),
                         (f"docker login --password=hunt3rPW", "hunt3rPW"), (f"cloned with {_gh} ok", _gh),
                         (f"pat {_gp}", _gp), (f"hf {_hf}", _hf), (f"key {_sk}", _sk), (f"jwt {_jwt} end", _jwt)):
        out = _try(lambda: fn(case))
        check(f"(R1-S1) {nm} masks {case.split()[0]}.. ({secret[:6]}..)", isinstance(out, str) and secret not in out, out)

# S2: ssh options for an untrusted host
_cap = []
_spr_run = server.subprocess.run
server.subprocess.run = lambda argv, **k: _cap.append(argv) or _spr.CompletedProcess(argv, 0, "ok", "")
_try(lambda: server._ssh({"public_ipaddr": "203.0.113.9", "direct_port_start": 2222}, "true", timeout=3, max_total=5))
server.subprocess.run = _spr_run
_a = _cap[0] if _cap else []
_pairs = {(_a[k], _a[k + 1]) for k in range(len(_a) - 1)}
for want in (("-F", "/dev/null"), ("-o", "IdentitiesOnly=yes"), ("-o", "ForwardAgent=no"),
             ("-o", "ClearAllForwardings=yes"), ("-o", "PermitLocalCommand=no")):
    check(f"(R1-S2) ssh argv has {' '.join(want)}", want in _pairs, _a)

# M3: the tool's own recent ledger creates not yet listed count toward the slot / ceiling
now_r = int(_tr.time())
r1_led([{"ts": now_r - 5, "event": "create", "instance_id": 777, "label": "mcp-master-a", "dph_total": 0.3}])
st = r1_world(); r1_offer(dph_base=0.2, storage_cost=7.3)
o = r1_create()
check("(R1-M3) a 5 s old own create not yet listed fills the slot -> refused, no second create",
      o.get("refused") is True and "max_concurrent" in o.get("reason", "") and st["creates"] == 0, o)
r1_led([{"ts": now_r - 5, "event": "create_failed", "label": "mcp-master-a", "outcome": "unknown"}])
st = r1_world(); r1_offer(dph_base=0.2, storage_cost=7.3)
o = r1_create()
check("(R1-M3) a recent unknown-outcome create counts too -> refused", o.get("refused") is True and st["creates"] == 0, o)
r1_led([{"ts": now_r - 5, "event": "create", "instance_id": 778, "label": "mcp-limenet-a", "dph_total": 0.3}])
st = r1_world(listed=[{"id": 1, "label": None}, {"id": 2, "label": "website"}]); r1_offer(dph_base=0.2, storage_cost=7.3)
o = r1_create()
check("(R1-M3) another consumer's unlisted create counts toward the account ceiling -> refused",
      o.get("refused") is True and "ceiling" in o.get("reason", "") and st["creates"] == 0, o)
# negative controls (pass before and after): stale, destroyed, Vast-refused, listed
for nm, led in (("11 min old", [{"ts": now_r - 660, "event": "create", "instance_id": 777, "label": "mcp-master-a"}]),
                ("destroyed", [{"ts": now_r - 5, "event": "create", "instance_id": 777, "label": "mcp-master-a"},
                               {"ts": now_r - 2, "event": "destroy", "instance_id": 777, "label": "mcp-master-a"}]),
                ("refused_by_vast", [{"ts": now_r - 5, "event": "create_failed", "label": "mcp-master-a", "outcome": "refused_by_vast"}])):
    r1_led(led); st = r1_world(); r1_offer(dph_base=0.2, storage_cost=7.3)
    o = r1_create()
    check(f"(R1-M3) control: {nm} ledger line does not block", o.get("created") is True and st["creates"] == 1, o)

# M2 / M7: unknown is null; a non-dict or unsuccessful create body is outcome-unknown, never an exception
r1_led([]); st = r1_world(create_resp=[{"new_contract": 5}]); r1_offer(dph_base=0.2, storage_cost=7.3)
o = r1_create()
_l = [_jr.loads(x) for x in open(server.LEDGER)]
check("(R1-M7) create body is a list -> outcome unknown (created None), no exception, one create",
      "_raised" not in o and o.get("created") is None and o.get("outcome") == "unknown" and st["creates"] == 1, o)
check("(R1-M7) ... and a create_failed ledger line with outcome unknown",
      [x.get("outcome") for x in _l if x.get("event") == "create_failed"] == ["unknown"], _l)
r1_led([]); st = r1_world(create_resp="OK", after=[{"id": 31, "label": "mcp-master-r1"}]); r1_offer(dph_base=0.2, storage_cost=7.3)
o = r1_create()
check("(R1-M7) non-dict body but the label is listed after -> recovered: created True, id 31",
      o.get("created") is True and o.get("instance_id") == 31, o)
r1_led([]); st = r1_world(create_resp={"success": False, "msg": "no"}); r1_offer(dph_base=0.2, storage_cost=7.3)
o = r1_create()
check("(R1-M7) success:false body -> outcome unknown (not created False, no ledger create)",
      o.get("created") is None and o.get("outcome") == "unknown"
      and not [x for x in (_jr.loads(y) for y in open(server.LEDGER)) if x.get("event") == "create"], o)
r1_led([]); st = r1_world(create_exc=RuntimeError("timed out")); r1_offer(dph_base=0.2, storage_cost=7.3)
o = r1_create()
check("(R1-M2) failed create with nothing listed -> created is None, outcome unknown, outcome_certain False",
      o.get("created") is None and o.get("outcome") == "unknown" and o.get("outcome_certain") is False, o)

# E7: the create-failure error text is masked
r1_led([]); st = r1_world(create_exc=RuntimeError("boom --onstart-cmd x token=SEKRIT7 Authorization: Basic QUJDREVG")); r1_offer(dph_base=0.2, storage_cost=7.3)
o = r1_create()
check("(R1-E7) create-failure error masks token=/Authorization values", "SEKRIT7" not in _jr.dumps(o)
      and "QUJDREVG" not in _jr.dumps(o) and "create outcome unknown" in o.get("error", ""), o)

# S3: server create lock is 0600 (also when it existed 0644)
server.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True); open(server.LOCK_PATH, "a").close(); os.chmod(server.LOCK_PATH, 0o644)
with server._create_lock() as _g: pass
check("(R1-S3) create lock chmod 0600", stat.S_IMODE(os.stat(server.LOCK_PATH).st_mode) == 0o600, oct(os.stat(server.LOCK_PATH).st_mode))

# E4: _same_id needs an int or digit-string id
check("(R1-E4) _same_id: float 1.9 does not match 1", server._same_id({"id": 1.9}, 1) is False)
check("(R1-E4) _same_id: True does not match 1", server._same_id({"id": True}, 1) is False)
check("(R1-E4) _same_id: 1.0 does not match 1", server._same_id({"id": 1.0}, 1) is False)
check("(R1-E4) control: '7' matches 7 and 7 matches 7", server._same_id({"id": "7"}, 7) and server._same_id({"id": 7}, 7))

# S4: get_logs masked; run_remote stdout masked and capped
_run_r = server._run
server._run = lambda args, timeout=20: _spr.CompletedProcess(args, 0, "x" * 5000 + "\nhttp://h:8080/?token=JUPYTERSEK api_key=LOGSEK\n", "")
server._vastai_json = lambda *a, **k: {"id": 5, "label": "mcp-master-job", "actual_status": "running", "public_ipaddr": "127.0.0.1", "direct_port_start": 2222}
o = _try(lambda: tool("get_logs")(5))
check("(R1-S4) get_logs masks ?token= and api_key=", "JUPYTERSEK" not in _jr.dumps(o) and "LOGSEK" not in _jr.dumps(o) and o.get("logs"), str(o)[-200:])
server._run = _run_r
_ssh_r = server._ssh
server._ssh = lambda inst, cmd, **k: {"mode": "direct", "exit_code": 0, "stdout": "y" * 100000 + " secret=RRSEK", "stderr": "password: ERRSEK", "attempts": 1}
o = _try(lambda: tool("run_remote")(5, "cat big"))
server._ssh = _ssh_r
check("(R1-S4) run_remote stdout capped at 64 KiB with stdout_truncated", len(o.get("stdout") or "") <= 65536
      and o.get("stdout_truncated") is True, {k: (v if k != "stdout" else len(v)) for k, v in o.items()})
check("(R1-S4) run_remote stdout/stderr masked", "RRSEK" not in _jr.dumps(o) and "ERRSEK" not in _jr.dumps(o), o.get("stderr"))

# M9: budget_status with only a stopped instance must not say nothing is running / unlimited
def _fj9(*a, **k):
    if a[:2] == ("show", "user"): return {"credit": 10}
    if a[:2] == ("show", "instances-v1"): return V1([{"id": 3, "label": "mcp-master-z", "actual_status": "exited", "dph_total": 0.02}])
    raise AssertionError(a)
server._vastai_json = _fj9
o = _try(lambda: tool("budget_status")())
check("(R1-M9) budget_status: a stopped instance -> note says storage still bills, not 'nothing is running'/'unlimited'",
      "nothing is running" not in o.get("runway_note", "x nothing is running") and "unlimited" not in o.get("runway_note", "unlimited")
      and "storage" in o.get("runway_note", "") and o.get("non_running_instances") == 1, o)

# S7: e2e/mcp.json has no stale VASTAI_MCP_LABEL_PREFIX (the prefix is fixed in code)
_e2e = _jr.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "e2e", "mcp.json")))
check("(R1-S7) e2e/mcp.json env has no VASTAI_MCP_LABEL_PREFIX", "VASTAI_MCP_LABEL_PREFIX" not in _e2e["mcpServers"]["vastai"]["env"]
      and "VASTAI_MCP_LABEL_PREFIX" not in open(server.__file__).read(), _e2e)

server._limits = _lim_r; server._sleep = _sleep_r
server._vastai_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError("reset by later test"))

# v1.14.1 (range r1 re-verify): S4 masking is linear and runs on the capped tail; no over-masking of non-secrets
import time as _tm2
for _pat in ("://x", "a://", "://x?", "://a@", "eyJ-", "sk-", "-p ", "bearer ", "key=", "x://y?a=b#", "://x?&"):
    _adv = _pat * (80000 // len(_pat))
    _t0 = _tm2.time(); _try(lambda: server._mask_full(_adv)); _try(lambda: server._mask_msg(_adv)); _dt = _tm2.time() - _t0
    check(f"(R2-S4) 80 000 chars of {_pat!r} mask in < 1 s", _dt < 1.0, round(_dt, 3))
_big = "://x" * 250000 + "\nTAILMARK token=TAILSEK\n"
_mt = _try(lambda: server._mask_tail(_big, 65536))
check("(R2-S4) _mask_tail on 1 MB keeps the tail, masked, capped, flagged", isinstance(_mt, tuple) and len(_mt[0]) <= 65536
      and "TAILMARK" in _mt[0] and "TAILSEK" not in _mt[0] and _mt[1] == len(_big) and _mt[2] is True, str(_mt)[-120:])
server._vastai_json = lambda *a, **k: {"id": 5, "label": "mcp-master-job", "actual_status": "running", "public_ipaddr": "127.0.0.1", "direct_port_start": 2222}
_ssh_r2 = server._ssh
server._ssh = lambda inst, cmd, **k: {"mode": "direct", "exit_code": 0, "stdout": _big, "stderr": "://x" * 50000, "attempts": 1}
_t0 = _tm2.time(); o = _try(lambda: tool("run_remote")(5, "cat big")); _dt = _tm2.time() - _t0
server._ssh = _ssh_r2
check("(R2-S4) run_remote on 1 MB hostile stdout returns in < 2 s, tail kept, truncated", _dt < 2.0 and isinstance(o, dict)
      and o.get("stdout_truncated") is True and "TAILMARK" in o.get("stdout", "") and "TAILSEK" not in _jr.dumps(o), (round(_dt, 3), str(o)[-120:]))
_run_r2 = server._run
server._run = lambda args, timeout=20: _spr.CompletedProcess(args, 0, "://x" * 250000 + "\nLOGTAIL api_key=LOGSEK2\n", "")
_t0 = _tm2.time(); o = _try(lambda: tool("get_logs")(5)); _dt = _tm2.time() - _t0
server._run = _run_r2
check("(R2-S4) get_logs on 1 MB hostile output returns in < 2 s, tail kept, truncated", _dt < 2.0 and isinstance(o, dict)
      and o.get("logs_truncated") is True and "LOGTAIL" in (o.get("logs") or "") and "LOGSEK2" not in _jr.dumps(o), (round(_dt, 3), str(o)[-120:]))
server._vastai_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError("reset by later test"))
for nm, fn in (("_mask_msg", server._mask_msg), ("_mask_full", server._mask_full)):
    for keep in ("docker run -p 8080:80 img", "docker run -p 127.0.0.1:8080:80/tcp img", "python train.py -p 5",
                 "GET https://x/a?b=1", "GET https://x/list?page=2&b=1"):
        out = _try(lambda: fn(keep))
        check(f"(R2-OM) {nm} keeps non-secret {keep!r}", out == keep, out)
    for raw, sec in (("https://x/a?b=1&token=QT1", "QT1"), ("https://x/a?page=2&api_key=QK2", "QK2"),
                     ("https://x/a?password=QP3", "QP3"), ("https://x/a?client_secret=QS4", "QS4"),
                     ("https://x/a?auth=QA5", "QA5"), ("https://s3/x?X-Amz-Signature=QG6&X-Amz-Credential=QC7", "QG6"),
                     ("https://s3/x?X-Amz-Signature=QG6&X-Amz-Credential=QC7", "QC7"), ("https://x/a?sig=12345", "12345"),
                     ("https://x/a?key=999", "999"), ("https://x/a?b=QV8", "QV8"), ("docker login -p 12x45 r", "12x45"),
                     ("docker login --password 8080 r", "8080"), ("https://x/a?u=1", "u=1"), ("https://x/a?user=7", "user=7")):
        out = _try(lambda: fn(raw))
        check(f"(R2-OM) {nm} still masks {sec!r} in {raw!r}", isinstance(out, str) and sec not in out and "[MASKED]" in out, out)

print("FAILED" if fails else "ALL PASS", fails)
sys.exit(1 if fails else 0)
