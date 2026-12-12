#!/usr/bin/env python3
"""Render the watchdog launchd plist from the template (v1.10.1, review round 1 finding 7).

Usage: render_plist.py <template> <repo> <vastai_dir> <out>
plistlib does the XML escaping, so a repo path with & < # or quotes stays exact (sed mangled them).
EnvironmentVariables PATH = <vastai_dir>:/usr/bin:/bin:/usr/sbin:/sbin, because launchd starts the
job with only /usr/bin:/bin:/usr/sbin:/sbin and vastai lives in ~/.local/bin (finding 1).
"""
import plistlib
import sys


def sub(v, repo):
    if isinstance(v, str):
        return v.replace("__REPO__", repo)
    if isinstance(v, list):
        return [sub(x, repo) for x in v]
    if isinstance(v, dict):
        return {k: sub(x, repo) for k, x in v.items()}
    return v


def main(argv):
    if len(argv) != 4:
        sys.exit("usage: render_plist.py <template> <repo> <vastai_dir> <out>")
    tpl, repo, vdir, out = argv
    with open(tpl, "rb") as f:
        p = sub(plistlib.load(f), repo)
    p["EnvironmentVariables"] = {"PATH": f"{vdir}:/usr/bin:/bin:/usr/sbin:/sbin"}
    with open(out, "wb") as f:
        plistlib.dump(p, f)


if __name__ == "__main__":
    main(sys.argv[1:])
