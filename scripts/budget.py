#!/usr/bin/env python3
"""Vast.ai budget / burn-rate / time-to-empty reporter.

Reads your Vast credit and instances via the `vastai` CLI and computes:
  - burn rate ($/hr)  = sum of dph_total over instances that are actual_status == running
  - runway            = credit / burn_rate   (hours and days; infinite if nothing running)

Usage:
  python3 scripts/budget.py            # human-readable summary
  python3 scripts/budget.py --json     # machine-readable JSON

Read-only: never creates, starts, stops, or destroys anything.
Verified against vastai 1.0.13 (fields: credit, actual_status, dph_total, gpu_name, label, id).
"""
import json
import shutil
import subprocess
import sys


def vastai(*args):
    """Run a read-only `vastai ... --raw` command and return parsed JSON."""
    res = subprocess.run(["vastai", *args, "--raw"], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"`vastai {' '.join(args)}` failed: {(res.stderr or res.stdout).strip()}")
    return json.loads(res.stdout)


def _as_list(raw):
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("instances", "results", "data"):
            if isinstance(raw.get(key), list):
                return raw[key]
    return []


def get_instances():
    """Prefer the canonical paginated command; fall back to the legacy flat list."""
    for cmd in (["show", "instances-v1"], ["show", "instances"]):
        try:
            return _as_list(vastai(*cmd))
        except Exception:
            continue
    return []


def build_report():
    user = vastai("show", "user")
    credit = float(user.get("credit") or 0.0)
    insts = get_instances()
    running = [i for i in insts if str(i.get("actual_status")).lower() == "running"]
    burn = sum(float(i.get("dph_total") or 0.0) for i in running)
    runway_h = (credit / burn) if burn > 0 else None
    return {
        "credit_usd": round(credit, 4),
        "running_count": len(running),
        "total_instances": len(insts),
        "burn_rate_usd_per_hr": round(burn, 4),
        "runway_hours": (None if runway_h is None else round(runway_h, 2)),
        "runway_days": (None if runway_h is None else round(runway_h / 24, 2)),
        "instances": [
            {
                "id": i.get("id"),
                "label": i.get("label"),
                "gpu": i.get("gpu_name"),
                "status": i.get("actual_status"),
                "dph_total": round(float(i.get("dph_total") or 0.0), 4),
            }
            for i in insts
        ],
    }


def main():
    if not shutil.which("vastai"):
        print("error: vastai CLI not found on PATH", file=sys.stderr)
        sys.exit(1)
    try:
        rep = build_report()
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)

    if "--json" in sys.argv:
        print(json.dumps(rep, indent=2))
        return

    print(f"Credit:     ${rep['credit_usd']:.4f}")
    print(f"Running:    {rep['running_count']} of {rep['total_instances']} instance(s)")
    print(f"Burn rate:  ${rep['burn_rate_usd_per_hr']:.4f}/hr")
    if rep["runway_hours"] is None:
        print("Runway:     infinite (nothing running)")
    else:
        print(f"Runway:     {rep['runway_hours']:.2f} h  (~{rep['runway_days']:.2f} days) until credit exhausted")
    for i in rep["instances"]:
        print(f"  - {i['id']}  {str(i['status']):<8} {str(i['gpu']):<16} ${i['dph_total']:.4f}/hr  {i['label'] or ''}")


if __name__ == "__main__":
    main()
