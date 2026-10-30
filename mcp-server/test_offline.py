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

print("FAILED" if fails else "ALL PASS", fails)
sys.exit(1 if fails else 0)
