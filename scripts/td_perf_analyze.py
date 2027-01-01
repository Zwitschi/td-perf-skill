"""td-perf-skill: analyze a loaded TouchDesigner project (read-only).

Run inside TouchDesigner's Python (Textport or a DAT):
    exec(open(r"C:/temp/td_perf/td_perf_analyze.py").read(), globals())
    print(json.dumps(analyze_project(), indent=1))

Or send the same code through the TouchDesigner MCP `execute_code` tool.
No project, file or operator is modified.
"""

import hashlib
import json
import os


def _safe(obj, name, default=None):
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _pval(o, name):
    try:
        return getattr(o.par, name).val
    except Exception:
        try:
            return getattr(o.par, name)
        except Exception:
            return None


def _children(o):
    try:
        kids = o.children
        if callable(kids):
            kids = kids()
        if kids is not None:
            return list(kids)
    except Exception:
        pass
    try:
        return list(o.findChildren(depth=1))
    except Exception:
        return []


def _iter_ops(root):
    stack = [root]
    seen = 0
    while stack:
        o = stack.pop()
        seen += 1
        if seen > 200000:
            break
        yield o
        for c in _children(o):
            stack.append(c)


def _sha16(text):
    try:
        if isinstance(text, bytes):
            data = text
        else:
            data = str(text).encode("utf-8", "replace")
        return hashlib.sha256(data).hexdigest()[:16]
    except Exception:
        return ""


def analyze_project(min_bytes=1000000, map_bytes=100000, max_dat=25,
                    exclude_prefixes=("/project1/tdmcp",),
                    storage_top=15, storage_map_bytes=100000, root_path="/project1"):
    """Return a sanitized JSON-serializable summary of the loaded project."""
    try:
        root = op(root_path)  # noqa: F821  (TouchDesigner builtin)
    except Exception:
        root = op("/")  # noqa: F821
    if root is None:
        return {"error": "project root not found"}

    proj = project  # noqa: F821 (TouchDesigner builtin)
    folder = _safe(proj, "folder", "") or ""
    name = _safe(proj, "name", "") or ""
    toe_path = None
    for attr in ("savePath", "file", "projectFile"):
        v = _safe(proj, attr, None)
        if isinstance(v, str) and v:
            toe_path = v
            break
    if not toe_path and folder and name:
        candidate = os.path.join(folder, name)
        if os.path.exists(candidate):
            toe_path = candidate

    toe_bytes = None
    if toe_path and os.path.exists(toe_path):
        try:
            toe_bytes = os.path.getsize(toe_path)
        except Exception:
            pass

    dat_top = []
    dat_map = []
    candidates = []
    dat_count = 0
    op_count = 0

    for o in _iter_ops(root):
        op_count += 1
        if _safe(o, "family", "") != "DAT":
            continue
        dat_count += 1
        try:
            text = _safe(o, "text", "")
            if text is None:
                text = ""
            n = len(text)
            nb = len(text.encode("utf-8", "replace")) if isinstance(text, str) else len(text)
        except Exception:
            continue
        path = _safe(o, "path", "")
        file_val = _pval(o, "file")
        lang = _pval(o, "language")
        lang_s = str(lang or "").lower()
        glsl_lang = lang_s in ("glsl", "glslv", "glslf", "glslcompute", "glslmat")
        text_lang = (not glsl_lang) and lang_s in {"text", "plain", "input", ""}
        rec = {
            "path": path,
            "bytes": nb,
            "chars": n,
            "file": file_val if isinstance(file_val, str) else ("" if file_val is None else str(file_val)),
            "syncfile": _pval(o, "syncfile"),
            "loadonstart": _pval(o, "loadonstart"),
            "language": lang,
            "sha16": _sha16(text) if nb >= min(min_bytes, map_bytes) else "",
        }
        dat_top.append(rec)
        excluded = any(path.startswith(p) for p in exclude_prefixes)
        is_candidate = nb >= min_bytes and not rec["file"] and not excluded and text_lang
        if nb >= map_bytes:
            m = dict(rec)
            m["excluded"] = excluded
            m["candidate"] = is_candidate
            m["glsl"] = glsl_lang
            dat_map.append(m)
        if is_candidate:
            candidates.append(rec)

    dat_top.sort(key=lambda r: r["bytes"], reverse=True)
    dat_top = dat_top[:max_dat]
    dat_map.sort(key=lambda r: r["bytes"], reverse=True)
    candidates.sort(key=lambda r: r["bytes"], reverse=True)

    storage_items = []
    for o in _iter_ops(root):
        if _safe(o, "family", "") != "COMP":
            continue
        st = _safe(o, "storage", None)
        if not st:
            continue
        try:
            keys = list(st.keys())
        except Exception:
            continue
        for k in keys:
            try:
                v = st[k]
            except Exception:
                continue
            try:
                if isinstance(v, (str, bytes, bytearray)):
                    l = len(v)
                elif isinstance(v, (list, tuple)):
                    l = 0
                    for x in v:
                        l += len(x) if isinstance(x, (bytes, bytearray, str)) else len(str(x))
                else:
                    l = len(str(v))
            except Exception:
                l = 0
            cpath = _safe(o, "path", "")
            storage_items.append({
                "path": cpath,
                "key": str(k),
                "approx_bytes": l,
                "value_type": type(v).__name__,
                "excluded": any(cpath.startswith(p) for p in exclude_prefixes),
            })
    storage_items.sort(key=lambda r: r["approx_bytes"], reverse=True)
    storage_map = [r for r in storage_items if r["approx_bytes"] >= storage_map_bytes]

    return {
        "td": {"version": _safe(app, "version", ""), "build": _safe(app, "build", "")},
        "project": {
            "name": name, "folder": folder, "toe_path": toe_path, "toe_bytes": toe_bytes,
        },
        "counts": {"ops": op_count, "dats": dat_count},
        "threshold_bytes": min_bytes,
        "map_bytes": map_bytes,
        "dat_map": dat_map,
        "dat_map_count": len(dat_map),
        "exclude_prefixes": list(exclude_prefixes),
        "dat_top": dat_top,
        "dat_candidates": candidates,
        "comp_storage_top": storage_items[:storage_top],
        "storage_map_bytes": storage_map_bytes,
        "storage_map": storage_map,
        "storage_map_count": len(storage_map),
        "comp_storage_total_entries": len(storage_items),
    }

