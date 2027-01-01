#!/usr/bin/env python3
"""Offline inventory of a `toeexpand.exe` export directory (no TouchDesigner needed).

Usage:
    python toe_inventory.py <expanded .toe.dir> [--min-bytes 1000000] [--json]

Reads the expanded files produced by TouchDesigner's toeexpand.exe on a
temporary copy of a .toe and reports size distribution, the largest embedded
DAT text files, the largest COMP storage (.n) files, and externalization
candidates (DATs with no file param and >= min-bytes of inline text, excluding
tdmcp infrastructure).
"""

import argparse
import json
import os
import re
import sys
from collections import defaultdict


def parse_parm(path):
    """Parse a TD .parm text file into {param: (index, value)} for key params."""
    out = {}
    if not os.path.exists(path):
        return out
    try:
        with open(path, "r", errors="replace") as f:
            for line in f:
                parts = line.strip().split(" ", 2)
                if len(parts) == 3 and parts[0] in (
                    "file", "syncfile", "loadonstart", "language"
                ):
                    out[parts[0]] = parts[2]
    except Exception:
        pass
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root", help="expanded .toe.dir directory")
    ap.add_argument("--min-bytes", type=int, default=1000000)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    ext_bytes = defaultdict(int)
    ext_count = defaultdict(int)
    texts = []
    ns = []
    files = 0
    total = 0
    for base, _dirs, names in os.walk(args.root):
        for n in names:
            p = os.path.join(base, n)
            try:
                sz = os.path.getsize(p)
            except OSError:
                continue
            files += 1
            total += sz
            ext = os.path.splitext(n)[1]
            ext_bytes[ext] += sz
            ext_count[ext] += 1
            rel = os.path.relpath(p, args.root)
            if ext == ".text":
                texts.append((sz, rel))
            elif ext == ".n":
                ns.append((sz, rel))

    texts.sort(reverse=True)
    ns.sort(reverse=True)
    candidates = []
    for sz, rel in texts:
        if sz < args.min_bytes:
            continue
        dat_rel = rel[:-5]
        if "tdmcp" in dat_rel.replace("\\", "/").split("/"):
            continue
        if dat_rel.replace("\\", "/").startswith("project1/tdmcp"):
            continue
        parm = parse_parm(os.path.join(args.root, dat_rel + ".parm"))
        if parm.get("file"):
            continue
        candidates.append({
            "path": dat_rel.replace("\\", "/"), "bytes": sz,
            "syncfile": parm.get("syncfile"), "loadonstart": parm.get("loadonstart"),
        })

    summary = {
        "root": args.root,
        "files": files,
        "total_bytes": total,
        "by_extension": [
            {"ext": e, "count": ext_count[e], "bytes": ext_bytes[e]}
            for e in sorted(ext_bytes, key=ext_bytes.get, reverse=True)[:10]
        ],
        "top_text": [{"path": rel.replace("\\", "/"), "bytes": sz} for sz, rel in texts[: args.top]],
        "top_n": [{"path": rel.replace("\\", "/"), "bytes": sz} for sz, rel in ns[: args.top]],
        "externalization_candidates": candidates,
    }
    if args.json:
        print(json.dumps(summary, indent=1))
    else:
        print(f"files={files} total={total}")
        for row in summary["by_extension"]:
            print(f"  {row['ext'] or '(none)'}: n={row['count']} bytes={row['bytes']}")
        print("top .text:")
        for t in summary["top_text"]:
            print(f"  {t['bytes']:>10}  {t['path']}")
        print("top .n:")
        for t in summary["top_n"]:
            print(f"  {t['bytes']:>10}  {t['path']}")
        print("externalization candidates:")
        for c in candidates:
            print(f"  {c['bytes']:>10}  {c['path']}")


if __name__ == "__main__":
    sys.exit(main())
