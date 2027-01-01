"""td-perf-skill: programmatically optimize a loaded TouchDesigner project.

Run inside TouchDesigner's Python (Textport / DAT) or through MCP execute_code:

    exec(open(r"C:/temp/td_perf/td_perf_optimize.py").read(), globals())
    print(json.dumps(optimize_project(
        save_path=r"D:/perf/candidate_01_external.toe",
        min_text_bytes=1000000,
    ), indent=1))

Everything is saved to a NEW .toe inside the loaded project's folder; the
source .toe is never overwritten. The loaded session is mutated (text cleared,
storage keys removed, DAT code patched); use a disposable project copy when a
clean session restore matters. Every change is recorded in the JSON summary
(sizes/hashes/paths only, no raw text).

Steps (all configurable, all recorded):
  1. Storage blobs: large COMP storage bytes / lists-of-bytes >= storage_min_bytes
     are written to <project>/<external_assets_dir>/ and listed in a single
     manifest.json keyed by "<comp path>|<key>". The key is then removed
     (op.unstore with verification). DATs that call parent().fetch(...) in the
     affected components (or that mention an externalized key) get a generated
     _tdperf_fetch helper prepended and their fetch calls rewritten, preserving
     positional/keyword args; the new text is compile-checked first.
  2. Text DATs: embedded text DAT text >= min_text_bytes (no file binding, not
     excluded) is written to <project>/<external_dir>/<name>.txt, then
     file=<relative>, syncfile=off, loadonstart=on and inline text cleared.
  3. Shader DATs: embedded GLSL DATs (language glsl*) >= shader_min_bytes use the
     same file + syncfile=off + loadonstart=on mechanism (inline cleared), so the
     .toe stops embedding the source. This is externalization, not deferred
     compilation: TouchDesigner still loads/compiles the shader when its op cooks.
  4. Backup keys (optional prune_backup_regex): storage keys matching the regex
     are removed only when the key name appears in no DAT text (reference check
     against the pre-edit corpus), with removal verification.
  5. Save the candidate (project.save return value checked), then pulse
     loadonstartpulse on all externalized text/shader DATs and verify live text
     hashes against the originals.
"""

import hashlib
import json
import os
import re
import time

_PARENT_FETCH_RE = re.compile(r"(?<![\w.])parent\(\)\.fetch\(")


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
    n = 0
    while stack:
        o = stack.pop()
        n += 1
        if n > 200000:
            break
        yield o
        for c in _children(o):
            stack.append(c)


def _sha16_bytes(data):
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    return hashlib.sha256(data).hexdigest()[:16]


def _text_bytes(text):
    try:
        return len(text.encode("utf-8", "replace")) if isinstance(text, str) else len(text or b"")
    except Exception:
        return 0


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _under(path, prefix):
    p = (path or "").rstrip("/")
    q = (prefix or "").rstrip("/")
    if not q:
        return False
    return p == q or p.startswith(q + "/")


def _excluded(path, prefixes):
    return any(_under(path, x) for x in prefixes)


def _current_toe_path():
    proj = project  # noqa: F821
    for attr in ("savePath", "file", "projectFile"):
        v = _safe(proj, attr, None)
        if isinstance(v, str) and v:
            return v
    folder = _safe(proj, "folder", "") or ""
    name = _safe(proj, "name", "") or ""
    if folder and name:
        return os.path.join(folder, name)
    return ""


def _safe_base(name):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", (name or "item")).strip("._") or "item"


def _safe_name(op_name, used, ext):
    base = _safe_base(op_name)
    name = base + ext
    i = 2
    while name in used:
        name = f"{base}_{i}{ext}"
        i += 1
    used.add(name)
    return name


def _asset_name(assets_root, base, ext, data, used):
    i = 1
    cand = base + ext
    while True:
        if cand in used:
            cand = f"{base}_{i}{ext}"
            i += 1
            continue
        p = os.path.join(assets_root, cand)
        if os.path.exists(p):
            try:
                with open(p, "rb") as f:
                    if f.read() == data:
                        used.add(cand)
                        return cand
            except Exception:
                pass
            cand = f"{base}_{i}{ext}"
            i += 1
            continue
        used.add(cand)
        return cand


def _bytes_ext(b):
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if b[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if b[:4] == b"RIFF" and b[8:12] == b"WAVE":
        return ".wav"
    return ".bin"


def _lang(o):
    return str(_pval(o, "language") or "").lower()


def _is_glsl_lang(lang):
    return lang in ("glsl", "glslv", "glslf", "glslcompute", "glslmat")


def _is_text_lang(lang, allowed):
    if _is_glsl_lang(lang):
        return False
    return lang in {"text", "plain", "input", ""} or lang in allowed


def _storage_helper_code(assets_dir_rel):
    # Same args as COMP.fetch. Probe the live storage with a private sentinel
    # default (never a caller default, and without storeDefault) so a missing
    # key falls back to the manifest files; then honour storeDefault by storing
    # the resolved value.
    return (
        "# td-perf-skill: generated storage fallback loader for externalized blobs\n"
        "def _tdperf_fetch(key, *args, **kw):\n"
        "    _sentinel = object()\n"
        "    _store_default = kw.pop('storeDefault', False)\n"
        "    _probe_args = list(args)\n"
        "    _probe_kw = dict(kw)\n"
        "    if _probe_args:\n"
        "        _probe_args[0] = _sentinel\n"
        "    else:\n"
        "        _probe_kw['default'] = _sentinel\n"
        "    try:\n"
        "        v = parent().fetch(key, *_probe_args, **_probe_kw)\n"
        "    except Exception:\n"
        "        v = None\n"
        "    if v is not _sentinel and v is not None:\n"
        "        return v\n"
        "    default = args[0] if args else kw.get('default', None)\n"
        "    search = args[1] if len(args) > 1 else kw.get('search', True)\n"
        "    _val = default\n"
        "    try:\n"
        "        import json as _json\n"
        "        from pathlib import Path as _Path\n"
        "        _mf = _Path(project.folder) / " + repr(assets_dir_rel) + " / 'manifest.json'\n"
        "        if _mf.exists():\n"
        "            _entries = _json.loads(_mf.read_text(encoding='utf-8')).get('entries', {})\n"
        "            _c = parent()\n"
        "            _tries = 0\n"
        "            while _c is not None and _tries < 32:\n"
        "                _e = _entries.get(str(_c.path) + '|' + str(key))\n"
        "                if _e:\n"
        "                    if _e.get('kind') == 'list':\n"
        "                        _val = [(_Path(project.folder) / f).read_bytes() for f in _e.get('files', [])]\n"
        "                        break\n"
        "                    if _e.get('kind') == 'bytes' and _e.get('files'):\n"
        "                        _val = (_Path(project.folder) / _e['files'][0]).read_bytes()\n"
        "                        break\n"
        "                if not search:\n"
        "                    break\n"
        "                try:\n"
        "                    _c = _c.parent()\n"
        "                except Exception:\n"
        "                    _c = None\n"
        "                _tries += 1\n"
        "    except Exception:\n"
        "        pass\n"
        "    if _store_default:\n"
        "        try:\n"
        "            parent().store(key, _val)\n"
        "        except Exception:\n"
        "            pass\n"
        "    return _val\n\n"
    )


def _storage_size(v):
    if isinstance(v, (bytes, bytearray, str)):
        return len(v)
    if isinstance(v, (list, tuple)):
        s = 0
        for x in v:
            if isinstance(x, (bytes, bytearray, str)):
                s += len(x)
            else:
                s += len(str(x))
        return s
    return len(str(v))


def _write_text_unique(folder, rel_dir, base, ext, text, used):
    i = 1
    cand = base + ext
    while True:
        if cand in used:
            cand = f"{base}_{i}{ext}"
            i += 1
            continue
        p = os.path.join(folder, rel_dir.replace("/", os.sep), cand)
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8", newline="") as f:
                    if f.read() == text:
                        used.add(cand)
                        return (rel_dir.rstrip("/") + "/" + cand).replace("\\", "/")
            except Exception:
                pass
            cand = f"{base}_{i}{ext}"
            i += 1
            continue
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        with open(p, "r", encoding="utf-8", newline="") as f:
            if f.read() != text:
                raise RuntimeError("file round-trip mismatch")
        used.add(cand)
        return (rel_dir.rstrip("/") + "/" + cand).replace("\\", "/")


def _remove_storage_key(o, k, rec):
    if any(ch in k for ch in "*?[]"):
        rec["error"] = "unsafe key characters; skipped"
        return False
    err = None
    if hasattr(o, "unstore"):
        try:
            o.unstore(k)
        except Exception as e:
            err = str(e)[:120]
    try:
        st = _safe(o, "storage", None)
        if st is not None and k in st:
            del st[k]
    except Exception as e:
        if not err:
            err = str(e)[:120]
    try:
        st2 = _safe(o, "storage", None)
        removed = st2 is not None and k not in st2
    except Exception:
        removed = False
    if err and not removed:
        rec["error"] = err
    return removed


def _storage_candidates(root, exclude_prefixes, storage_min_bytes):
    out = []
    for o in _iter_ops(root):
        if _safe(o, "family", "") != "COMP":
            continue
        cpath = _safe(o, "path", "")
        if _excluded(cpath, exclude_prefixes):
            continue
        st = _safe(o, "storage", None)
        if not st:
            continue
        try:
            keys = list(st.keys())
        except Exception:
            continue
        for k in keys:
            ks = str(k)
            try:
                v = st[k]
            except Exception:
                continue
            kind = None
            items = 0
            size = 0
            if isinstance(v, (bytes, bytearray)):
                if len(v) >= storage_min_bytes:
                    kind, items, size = "bytes", 1, len(v)
            elif isinstance(v, (list, tuple)) and len(v) and all(isinstance(x, (bytes, bytearray)) for x in v):
                s = sum(len(x) for x in v)
                if s >= storage_min_bytes:
                    kind, items, size = "list", len(v), s
            if kind:
                out.append({
                    "comp": cpath, "comp_name": _safe(o, "name", "") or cpath.rsplit("/", 1)[-1],
                    "key": ks, "kind": kind, "items": items, "bytes": size,
                    "unsafe_key": any(ch in ks for ch in "*?[]"),
                    "op": o,
                })
    return out


def _backup_candidates(root, exclude_prefixes, rx, corpus):
    out = []
    for o in _iter_ops(root):
        if _safe(o, "family", "") != "COMP":
            continue
        cpath = _safe(o, "path", "")
        if _excluded(cpath, exclude_prefixes):
            continue
        st = _safe(o, "storage", None)
        if not st:
            continue
        try:
            keys = list(st.keys())
        except Exception:
            continue
        for k in keys:
            ks = str(k)
            if not rx.search(ks):
                continue
            try:
                size = _storage_size(st[k])
            except Exception:
                size = 0
            out.append({
                "comp": cpath, "key": ks, "bytes": size,
                "referenced": ks in corpus,
                "unsafe_key": any(ch in ks for ch in "*?[]"),
                "op": o,
            })
    return out


def optimize_project(
    save_path,
    min_text_bytes=1000000,
    map_bytes=100000,
    external_dir="code/embedded_text",
    exclude_prefixes=("/project1/tdmcp",),
    languages=("text",),
    externalize_storage=True,
    storage_min_bytes=100000,
    external_assets_dir="code/embedded_assets",
    externalize_shaders=True,
    shader_min_bytes=50000,
    shaders_dir="code/embedded_shaders",
    prune_storage_regex=None,
    prune_backup_regex=None,
    dry_run=False,
    verify_reload=True,
    root_path="/project1",
):
    root = op(root_path)  # noqa: F821
    if root is None:
        return {"error": "project root not found"}
    proj = project  # noqa: F821
    folder = _safe(proj, "folder", "") or ""
    source_toe = _current_toe_path()
    save_abs = os.path.abspath(save_path)
    folder_abs = os.path.abspath(folder)
    if source_toe and os.path.abspath(source_toe) == save_abs:
        return {"error": "refusing to overwrite the source .toe", "source": source_toe}
    if os.path.normcase(os.path.realpath(os.path.dirname(save_abs))) != os.path.normcase(os.path.realpath(folder_abs)):
        return {
            "error": "save_path directory must be the loaded project folder",
            "folder": folder_abs, "save_path": save_abs,
        }

    result = {
        "source_toe": source_toe,
        "save_path": save_abs,
        "min_text_bytes": min_text_bytes,
        "external_dir": external_dir,
        "exclude_prefixes": list(exclude_prefixes),
        "languages": list(languages),
        "storage_min_bytes": storage_min_bytes,
        "external_assets_dir": external_assets_dir,
        "shader_min_bytes": shader_min_bytes,
        "shaders_dir": shaders_dir,
        "dry_run": bool(dry_run),
        "candidates": [],
        "externalized": [],
        "shader_candidates": [],
        "shaders_externalized": [],
        "storage_externalized": [],
        "code_patches": [],
        "pruned_storage": [],
        "pruned_backup_keys": [],
        "saved": None,
    }
    before_bytes = None
    if source_toe and os.path.exists(source_toe):
        before_bytes = os.path.getsize(source_toe)
    result["source_bytes"] = before_bytes
    dat_map = []
    all_text_parts = []
    allowed_text = {x.lower() for x in languages}

    # --- scan DATs (read-only) ----------------------------------------------
    cands = []
    shader_cands = []
    for o in _iter_ops(root):
        if _safe(o, "family", "") != "DAT":
            continue
        path = _safe(o, "path", "")
        try:
            text = _safe(o, "text", "")
            if text is None:
                text = ""
            nb = _text_bytes(text)
        except Exception:
            continue
        if text:
            all_text_parts.append(text)
        fv = _pval(o, "file")
        lang = _lang(o)
        excluded = _excluded(path, exclude_prefixes)
        file_empty = fv in (None, "")
        text_lang = _is_text_lang(lang, allowed_text)
        glsl_lang = _is_glsl_lang(lang)
        if nb >= map_bytes:
            dat_map.append({
                "path": path, "bytes": nb, "chars": len(text),
                "sha16": _sha16_bytes(text.encode("utf-8", "replace")) if nb >= min(map_bytes, min_text_bytes) else "",
                "file": fv if isinstance(fv, str) else ("" if fv is None else str(fv)),
                "syncfile": _pval(o, "syncfile"),
                "loadonstart": _pval(o, "loadonstart"),
                "language": lang,
                "excluded": excluded,
                "candidate": (nb >= min_text_bytes and file_empty and not excluded and text_lang),
            })
        if excluded or not file_empty:
            continue
        if nb >= shader_min_bytes and glsl_lang:
            shader_cands.append((nb, o, text))
        elif nb >= min_text_bytes and text_lang:
            cands.append((nb, o, text))

    dat_map.sort(key=lambda r: r["bytes"], reverse=True)
    result["map_bytes"] = map_bytes
    result["dat_map"] = dat_map
    result["dat_map_count"] = len(dat_map)
    cands.sort(key=lambda t: t[0], reverse=True)
    shader_cands.sort(key=lambda t: t[0], reverse=True)
    result["candidates"] = [
        {"path": _safe(o, "path", ""), "bytes": n, "sha16": _sha16_bytes(text.encode("utf-8", "replace"))}
        for n, o, text in cands
    ]
    result["shader_candidates"] = [
        {"path": _safe(o, "path", ""), "bytes": n, "sha16": _sha16_bytes(text.encode("utf-8", "replace"))}
        for n, o, text in shader_cands
    ]
    all_text_corpus = "\n".join(all_text_parts)

    # --- storage blob plan ---------------------------------------------------
    storage_plan = []
    if externalize_storage:
        storage_plan = _storage_candidates(root, exclude_prefixes, storage_min_bytes)
    backup_plan = []
    if prune_backup_regex:
        backup_plan = _backup_candidates(root, exclude_prefixes, re.compile(prune_backup_regex), all_text_corpus)
    legacy_plan = []
    if prune_storage_regex:
        rx2 = re.compile(prune_storage_regex)
        for o in _iter_ops(root):
            if _safe(o, "family", "") != "COMP":
                continue
            cpath = _safe(o, "path", "")
            if _excluded(cpath, exclude_prefixes):
                continue
            st = _safe(o, "storage", None)
            if not st:
                continue
            try:
                keys = list(st.keys())
            except Exception:
                continue
            for k in keys:
                ks = str(k)
                if rx2.search(ks):
                    legacy_plan.append({
                        "comp": cpath, "key": ks, "bytes": _storage_size(st.get(k)),
                        "referenced": ks in all_text_corpus,
                        "unsafe_key": any(ch in ks for ch in "*?[]"), "op": o,
                    })
    if dry_run:
        result["storage_candidates"] = [
            {k: v for k, v in r.items() if k != "op"} for r in storage_plan
        ]
        result["backup_prune_preview"] = [
            {k: v for k, v in r.items() if k != "op"} for r in backup_plan
        ]
        result["legacy_prune_preview"] = [
            {k: v for k, v in r.items() if k != "op"} for r in legacy_plan
        ]
        preview = []
        if storage_plan:
            keys_ext_pre = {r["key"] for r in storage_plan}
            comps_pre = {r["comp"] for r in storage_plan}
            for o in _iter_ops(root):
                if _safe(o, "family", "") != "DAT":
                    continue
                p = _safe(o, "path", "")
                if _excluded(p, exclude_prefixes):
                    continue
                t = _safe(o, "text", "")
                if not isinstance(t, str) or not _PARENT_FETCH_RE.search(t):
                    continue
                if not (any(_under(p, c) for c in comps_pre) or any(k in t for k in keys_ext_pre)):
                    continue
                preview.append({
                    "path": p, "fetch_calls": len(_PARENT_FETCH_RE.findall(t)),
                    "file_bound": bool(_pval(o, "file")),
                })
        result["code_patches_preview"] = preview
        return result

    # --- 1. storage blobs, fallback code patches, then key removal ----------
    if storage_plan:
        used_assets = set()
        assets_root = os.path.join(folder, external_assets_dir)
        os.makedirs(assets_root, exist_ok=True)
        manifest_path = os.path.join(assets_root, "manifest.json")
        manifest = {"entries": {}}
        if os.path.exists(manifest_path):
            try:
                with open(manifest_path, "r", encoding="utf-8") as mf:
                    manifest = json.load(mf)
                if not isinstance(manifest, dict) or not isinstance(manifest.get("entries", {}), dict):
                    raise ValueError("manifest structure invalid")
                manifest.setdefault("entries", {})
            except Exception as e:
                return {"error": "existing manifest unreadable; not modified: " + str(e)[:160], "manifest": manifest_path}

        pending = []
        plan_by_comp = {}
        for r in storage_plan:
            o, k = r["op"], r["key"]
            rec = {"comp": r["comp"], "key": k, "kind": r["kind"], "items": r["items"], "bytes": r["bytes"]}
            if r["unsafe_key"]:
                rec["error"] = "unsafe key characters; skipped"
                result["storage_externalized"].append(rec)
                continue
            try:
                st = _safe(o, "storage", None)
                if st is None or k not in st:
                    rec["error"] = "storage key missing"
                    result["storage_externalized"].append(rec)
                    continue
                v = st[k]
                blobs = [bytes(v)] if r["kind"] == "bytes" else [bytes(x) for x in v]
                if sum(len(b) for b in blobs) != r["bytes"]:
                    raise RuntimeError("storage changed during run")
                rels = []
                for i, b in enumerate(blobs):
                    base = _safe_base(r["comp_name"] + "__" + k) + ("_" + str(i) if r["kind"] == "list" else "")
                    fname = _asset_name(assets_root, base, _bytes_ext(b), b, used_assets)
                    with open(os.path.join(assets_root, fname), "wb") as f:
                        f.write(b)
                    with open(os.path.join(assets_root, fname), "rb") as f:
                        if f.read() != b:
                            raise RuntimeError("blob round-trip mismatch")
                    rels.append((external_assets_dir.rstrip("/") + "/" + fname).replace("\\", "/"))
                mkey = str(r["comp"]) + "|" + k
                existing = manifest["entries"].get(mkey)
                if existing is not None and (existing.get("kind") != r["kind"] or existing.get("bytes") != r["bytes"]):
                    rec["error"] = "manifest entry conflict (different blob); not overwritten, key kept"
                    result["storage_externalized"].append(rec)
                    continue
                manifest["entries"][mkey] = {"kind": r["kind"], "files": rels, "bytes": r["bytes"]}
                with open(manifest_path, "w", encoding="utf-8") as f:
                    json.dump(manifest, f)
                rec["files"] = rels
                rec["manifest"] = (external_assets_dir.rstrip("/") + "/manifest.json").replace("\\", "/")
                rec["removed"] = False
                pending.append((r, rec))
                plan_by_comp.setdefault(r["comp"], []).append((r, rec))
            except Exception as e:
                rec["error"] = str(e)[:200]
            result["storage_externalized"].append(rec)

        # patch callers BEFORE removing any storage key
        patch_failed_comps = set()
        if plan_by_comp:
            helper = _storage_helper_code(external_assets_dir)
            keys_ext = {r["key"] for r in storage_plan}
            comps_plan = set(plan_by_comp)
            for o in _iter_ops(root):
                if _safe(o, "family", "") != "DAT":
                    continue
                p = _safe(o, "path", "")
                if _excluded(p, exclude_prefixes):
                    continue
                t = _safe(o, "text", "")
                if not isinstance(t, str) or not _PARENT_FETCH_RE.search(t):
                    continue
                under = [c for c in comps_plan if _under(p, c)]
                if not under and not any(k in t for k in keys_ext):
                    continue
                if _pval(o, "file") not in (None, ""):
                    relevant = any(k in t for k in keys_ext)
                    result["code_patches"].append({
                        "path": p, "skipped": "file-bound", "relevant_key": relevant,
                    })
                    if relevant:
                        for c in under:
                            patch_failed_comps.add(c)
                    continue
                if "_tdperf_fetch" in t:
                    result["code_patches"].append({"path": p, "skipped": "already-patched"})
                    continue
                newt = _PARENT_FETCH_RE.sub("_tdperf_fetch(", t)
                lines = newt.split("\n")
                fut = [i for i, ln in enumerate(lines[:50]) if ln.startswith("from __future__")]
                if fut:
                    idx = max(fut) + 1
                    newt = "\n".join(lines[:idx]) + "\n" + helper + "\n".join(lines[idx:])
                else:
                    newt = helper + newt
                try:
                    compile(newt, "<td-perf-patch>", "exec")
                except SyntaxError as e:
                    result["code_patches"].append({"path": p, "error": "syntax: " + str(e)[:150]})
                    for c in under:
                        patch_failed_comps.add(c)
                    continue
                o.text = newt
                result["code_patches"].append({
                    "path": p, "patched": True, "fetch_calls": len(_PARENT_FETCH_RE.findall(t)),
                    "bytes_before": len(t), "bytes_after": len(newt),
                    "sha16_before": _sha16_bytes(t), "sha16_after": _sha16_bytes(newt),
                })

        # remove storage keys only for components with no patch failure
        for r, rec in pending:
            if r["comp"] in patch_failed_comps:
                rec["error"] = "not removed: fetch patch failed/skipped in component"
                continue
            rec["removed"] = _remove_storage_key(r["op"], r["key"], rec)

    # --- 2./3. externalize text and shader DATs -----------------------------
    used = set()
    records = []
    ext_root = os.path.join(folder, external_dir)
    os.makedirs(ext_root, exist_ok=True)

    for n, o, text in cands:
        rec = {"path": _safe(o, "path", ""), "bytes": n, "chars": len(text), "sha16": _sha16_bytes(text)}
        try:
            fname = _safe_name(_safe(o, "name", ""), used, ".txt")
            rel = (external_dir.rstrip("/") + "/" + fname).replace("\\", "/")
            abs_path = os.path.join(folder, rel.replace("/", os.sep))
            with open(abs_path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            with open(abs_path, "r", encoding="utf-8", newline="") as f:
                if f.read() != text:
                    raise RuntimeError("file round-trip mismatch")
            rec["file"] = rel
            rec["file_bytes"] = _text_bytes(text)
            o.par.file = rel
            o.par.syncfile = False
            o.par.loadonstart = True
            o.text = ""
            records.append((o, rec))
        except Exception as e:
            rec["error"] = str(e)[:200]
        result["externalized"].append(rec)

    used_sh = set()
    if externalize_shaders:
        sh_root = os.path.join(folder, shaders_dir)
        os.makedirs(sh_root, exist_ok=True)
        for n, o, text in shader_cands:
            rec = {"path": _safe(o, "path", ""), "bytes": n, "chars": len(text), "sha16": _sha16_bytes(text)}
            try:
                fname = _safe_name(_safe(o, "name", ""), used_sh, ".glsl")
                rel = (shaders_dir.rstrip("/") + "/" + fname).replace("\\", "/")
                abs_path = os.path.join(folder, rel.replace("/", os.sep))
                with open(abs_path, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
                with open(abs_path, "r", encoding="utf-8", newline="") as f:
                    if f.read() != text:
                        raise RuntimeError("shader file round-trip mismatch")
                rec["file"] = rel
                rec["file_bytes"] = _text_bytes(text)
                o.par.file = rel
                o.par.syncfile = False
                o.par.loadonstart = True
                o.text = ""
                rec["mode"] = "file+syncfile_off+loadonstart_on"
                records.append((o, rec))
            except Exception as e:
                rec["error"] = str(e)[:200]
            result["shaders_externalized"].append(rec)

    # --- 4. reference-checked backup pruning + legacy prune ------------------
    _remove_key = _remove_storage_key

    for r in backup_plan:
        rec = {"comp": r["comp"], "key": r["key"], "bytes": r["bytes"]}
        if r["referenced"]:
            rec["skipped"] = "referenced"
        else:
            rec["removed"] = _remove_key(r["op"], r["key"], rec)
        result["pruned_backup_keys"].append(rec)

    for r in legacy_plan:
        rec = {"comp": r["comp"], "key": r["key"], "bytes": r["bytes"]}
        if r["referenced"]:
            rec["skipped"] = "referenced"
            rec["note"] = "prune_storage_regex now reference-checked"
        else:
            rec["removed"] = _remove_key(r["op"], r["key"], rec)
        result["pruned_storage"].append(rec)

    # --- 5. save candidate ---------------------------------------------------
    pre_exists = os.path.exists(save_abs)
    pre_hash = _sha256_file(save_abs) if pre_exists else None
    try:
        save_dir = os.path.dirname(save_abs)
        if save_dir and not os.path.isdir(save_dir):
            os.makedirs(save_dir, exist_ok=True)
        save_ret = proj.save(save_abs)
        if os.path.exists(save_abs):
            new_hash = _sha256_file(save_abs)
            saved_ok = save_ret is not False and (not pre_exists or new_hash != pre_hash)
            result["saved"] = {
                "path": save_abs,
                "bytes": os.path.getsize(save_abs),
                "sha256": new_hash,
                "delta_bytes": (os.path.getsize(save_abs) - before_bytes) if before_bytes else None,
                "save_return": save_ret if isinstance(save_ret, (bool, type(None))) else str(save_ret)[:80],
                "verified_changed": saved_ok,
            }
        else:
            result["saved"] = {"path": save_abs, "error": "save did not create file", "save_return": str(save_ret)[:80]}
    except Exception as e:
        result["saved"] = {"path": save_abs, "error": str(e)[:300]}

    # --- 6. restore live text via loadonstartpulse and verify ---------------
    if verify_reload:
        for o, rec in records:
            restored = False
            try:
                pulse = _safe(o.par, "loadonstartpulse", None)
                if pulse is not None:
                    pulse.pulse()
                deadline = time.time() + 10.0
                while time.time() < deadline:
                    try:
                        t = _safe(o, "text", "")
                        if _sha16_bytes(t) == rec["sha16"] and _text_bytes(t) == rec["bytes"]:
                            restored = True
                            break
                    except Exception:
                        pass
                    time.sleep(0.2)
            except Exception:
                pass
            rec["restored"] = restored

    return result
