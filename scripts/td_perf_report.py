#!/usr/bin/env python3
"""Build a Markdown performance-optimization report from analyze/optimize JSON.

Usage:
    python td_perf_report.py --title "..." --analyze analyze.json --optimize optimize.json
                              [--extra notes.md] > report.md

Only sanitized hashes, sizes, paths and counts are emitted; no DAT text.
"""

import argparse
import json


def load(p):
    if not p:
        return None
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="TouchDesigner performance optimization report")
    ap.add_argument("--analyze")
    ap.add_argument("--optimize")
    ap.add_argument("--extra", help="Markdown file appended under Verification/Caveats")
    ap.add_argument("--date", default="")
    args = ap.parse_args()
    an = load(args.analyze)
    op = load(args.optimize)

    out = []
    out.append("# " + args.title + "\n")
    if args.date:
        out.append("**Date:** %s\n" % args.date)
    if op and op.get("source_toe"):
        out.append("\n## Baseline\n")
        out.append("| Item | Value |\n| --- | --- |")
        out.append("| Source `.toe` | `%s` |" % op["source_toe"])
        if op.get("source_bytes"):
            out.append("| Source bytes | %s |" % op["source_bytes"])
    if an:
        proj = an.get("project", {})
        out.append("\n## Project identity\n")
        out.append("| Item | Value |\n| --- | --- |")
        out.append("| Project name | `%s` |" % proj.get("name", ""))
        out.append("| TD version | `%s` |" % an.get("td", {}).get("version", ""))
        out.append("| Operators / DATs | %s / %s |" % (an.get("counts", {}).get("ops", "?"), an.get("counts", {}).get("dats", "?")))
        out.append("| Threshold (bytes) | %s |" % an.get("threshold_bytes"))
        c = an.get("dat_candidates", [])
        out.append("\n### Largest embedded text candidates (%d)\n" % len(c))
        out.append("| DAT path | Inline bytes | GUI file | syncfile | loadonstart | sha16 |\n| --- | ---: | --- | --- | --- | --- |")
        for r in c[:20]:
            out.append("| `%s` | %s | `%s` | %s | %s | `%s` |" % (
                r.get("path"), r.get("bytes"), r.get("file", ""), r.get("syncfile"),
                r.get("loadonstart"), r.get("sha16")))
    dm = (an or {}).get("dat_map") or (op or {}).get("dat_map") or []
    if dm:
        mb = (an or {}).get("map_bytes", (op or {}).get("map_bytes", "?"))
        out.append("\n### DAT map: all DATs >= %s bytes (%d)\n" % (mb, len(dm)))
        out.append("| DAT path | bytes | language | file | syncfile | loadonstart | sha16 | role |")
        out.append("| --- | ---: | --- | --- | --- | --- | --- | --- |")
        for r in dm:
            if r.get("candidate"):
                role = "candidate"
            elif r.get("excluded"):
                role = "excluded"
            elif r.get("file"):
                role = "bound"
            else:
                role = "mapped"
            out.append("| `%s` | %s | %s | `%s` | %s | %s | `%s` | %s |" % (
                r.get("path"), r.get("bytes"), r.get("language", ""), r.get("file", ""),
                r.get("syncfile"), r.get("loadonstart"), r.get("sha16", ""), role))
    sm = (an or {}).get("storage_map") or []
    if sm:
        out.append("\n### Storage map: storage entries >= %s bytes (%d)\n" % (
            (an or {}).get("storage_map_bytes", "?"), len(sm)))
        out.append("| COMP | key | approx bytes | type |\n| --- | --- | ---: | --- |")
        for r in sm:
            out.append("| `%s` | `%s` | %s | %s |" % (
                r.get("path"), r.get("key"), r.get("approx_bytes"), r.get("value_type", "")))
    if op:
        out.append("\n## Optimization steps\n")
        out.append("1. Selected %d embedded text DAT(s) >= %s bytes (excluded: %s)." % (
            len(op.get("candidates", [])), op.get("min_text_bytes"),
            ", ".join(op.get("exclude_prefixes", ["/project1/tdmcp"]))))
        out.append("2. Wrote each DAT text to `%s/<name>.txt` (project-relative) and verified the file round-trip." % op.get("external_dir"))
        out.append("3. Set `file=<relative>`, `syncfile=off`, `loadonstart=on`, cleared inline text, saved to the new candidate path.")
        out.append("4. Pulsed `loadonstartpulse` and compared live text hashes with the originals.")
        out.append("\n| DAT path | bytes | sha16 | External file | restored |\n| --- | ---: | --- | --- | --- |")
        for r in op.get("externalized", []):
            out.append("| `%s` | %s | `%s` | `%s` | %s |" % (
                r.get("path"), r.get("bytes"), r.get("sha16"), r.get("file", ""), r.get("restored")))
        sh = op.get("shaders_externalized") or []
        if sh:
            out.append("\n### Externalized shader DATs (file + syncfile off + loadonstart on)\n")
            out.append("| DAT path | bytes | sha16 | file | mode | restored | error |\n| --- | ---: | --- | --- | --- | --- | --- |")
            for r in sh:
                out.append("| `%s` | %s | `%s` | `%s` | %s | %s | %s |" % (
                    r.get("path"), r.get("bytes"), r.get("sha16"), r.get("file", ""),
                    r.get("mode", ""), r.get("restored"), r.get("error", "")))
        stx = op.get("storage_externalized") or []
        if stx:
            out.append("\n### Externalized storage blobs\n")
            out.append("| COMP | key | kind | items | bytes | removed | files |\n| --- | --- | --- | ---: | ---: | --- | --- |")
            for r in stx:
                out.append("| `%s` | `%s` | %s | %s | %s | %s | %s |" % (
                    r.get("comp"), r.get("key"), r.get("kind"), r.get("items"), r.get("bytes"),
                    r.get("removed"), ", ".join("`%s`" % f for f in r.get("files", []))))
        cp = op.get("code_patches") or []
        if cp:
            out.append("\n### Code patches (fallback helper + fetch rewrite)\n")
            out.append("| DAT path | patched | fetch calls | bytes before | bytes after | note |\n| --- | --- | ---: | ---: | ---: | --- |")
            for r in cp:
                out.append("| `%s` | %s | %s | %s | %s | %s |" % (
                    r.get("path"), r.get("patched"), r.get("fetch_calls", ""), r.get("bytes_before", ""),
                    r.get("bytes_after", ""), r.get("skipped", r.get("error", ""))))
        pb = op.get("pruned_backup_keys") or []
        if pb:
            out.append("\n### Backup-key pruning (reference-checked)\n")
            out.append("| COMP | key | bytes | removed | note |\n| --- | --- | ---: | --- | --- |")
            for r in pb:
                out.append("| `%s` | `%s` | %s | %s | %s |" % (
                    r.get("comp"), r.get("key"), r.get("bytes", ""), r.get("removed", ""),
                    r.get("skipped", r.get("error", ""))))
        saved = op.get("saved") or {}
        out.append("\n## Result\n")
        out.append("| Metric | Value |\n| --- | --- |")
        out.append("| Saved `.toe` | `%s` |" % saved.get("path", "error"))
        out.append("| Saved bytes | %s |" % saved.get("bytes"))
        out.append("| Saved SHA-256 | `%s` |" % saved.get("sha256", ""))
        out.append("| Delta vs source | %s bytes |" % saved.get("delta_bytes"))
        if op.get("pruned_storage"):
            out.append("\n### Pruned storage keys\n")
            out.append("| COMP | key | bytes |\n| --- | --- | ---: |")
            for r in op["pruned_storage"]:
                out.append("| `%s` | `%s` | %s |" % (r.get("path"), r.get("key"), r.get("bytes", "")))
    if args.extra:
        out.append("\n" + open(args.extra, "r", encoding="utf-8").read())
    print("\n".join(out) + "\n")


if __name__ == "__main__":
    main()
