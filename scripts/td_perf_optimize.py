"""td-perf-skill: programmatically optimize a loaded TouchDesigner project.

Run inside TouchDesigner's Python (Textport / DAT) or through MCP execute_code:

    exec(open(r"C:/temp/td_perf/td_perf_optimize.py").read(), globals())
    print(json.dumps(optimize_project(
        save_path=r"D:/perf/candidate_01_external.toe",
        min_text_bytes=1000000,
    ), indent=1))

Everything is saved to a NEW file; the source .toe is never overwritten.

Steps (each one is recorded in the JSON summary, with hashes/sizes only):
  1. Text DATs: embedded DAT text >= min_text_bytes (no file binding, not
     excluded) is written to <project>/<external_dir>/<name>.txt, then
     file=<relative>, syncfile=off, loadonstart=on and inline text cleared.
  2. GLSL shaders: embedded shader DATs >= shader_min_bytes (language glsl or
     shader-like text) are written to <project>/<shaders_dir>/<name>.glsl and
     bound with file=<relative>, syncfile=on, loadonstart=off (lazy: the text
     is read from disk when the DAT is needed, not embedded in the .toe).
  3. Storage blobs: large COMP storage values (bytes, or lists of bytes) >=
     storage_min_bytes are written to <project>/<external_assets_dir>/ with a
     per-key sidecar JSON; the storage key is removed. DATs under those
     components that call parent().fetch(...) get a generated fallback helper
     `_tdperf_fetch` prepended and their calls rewritten, so they read the
     sidecar/files when the storage key is absent.
  4. Backup keys: storage keys matching prune_backup_regex are removed only if
     the key name does not appear in any DAT text (reference check).
  5. Save the candidate, pulse loadonstartpulse on externalized text DATs and
     verify live text hashes match the originals.

No raw text is returned in the summary.
"""

import hashlib
import json
import os
import re
import time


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
    while stack:
        o = stack.pop()
        yield o
        for c in _children(o):
            stack.append(c)


def _sha16_text(text):
    if isinstance(text, bytes):
        data = text
    else:
        data = str(text).encode("utf-8", "replace")
    return hashlib.sha256(data).hexdigest()[:16]


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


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


def _safe_name(op_name, used, ext):
    base = re.sub(r"[^A-Za-z0-9_.-]+", "_", (op_name or "item")).strip("._") or "item"
    name = base + ext
    i = 2
    while name in used:
        name = f"{base}_{i}{ext}"
        i += 1
    used.add(name)
    return name


def _bytes_ext(b):
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if b[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if b[:4] == b"RIFF" and b[8:12] == b"WAVE":
        return ".wav"
    return ".bin"


def _looks_like_shader(text, lang):
    if str(lang or "").lower() == "glsl":
        return True
    if not isinstance(text, str):
        return False
    head = text[:4000]
    return ("void main" in head and ("fragColor" in head or "gl_FragColor" in head or "gl_Position" in head))


def _storage_helper_code(assets_dir_rel):
    return (
        "# td-perf-skill: generated storage fallback loader for externalized blobs\n"
        "def _tdperf_fetch(key, default=None, search=False):\n"
        "    try:\n"
        "        v = parent().fetch(key, None, search=False)\n"
        "        if v is not None:\n"
        "            return v\n"
        "    except Exception:\n"
        "        pass\n"
        "    try:\n"
        "        import json as _json\n"
        "        from pathlib import Path as _Path\n"
        "        _base = _Path(project.folder) / " + repr(assets_dir_rel) + "\n"
        "        _mf = _base / (str(parent().name) + '__' + str(key) + '.json')\n"
        "        if _mf.exists():\n"
        "            _meta = _json.loads(_mf.read_text(encoding='utf-8'))\n"
        "            if _meta.get('kind') == 'list':\n"
        "                return [(_Path(project.folder) / f).read_bytes() for f in _meta.get('files', [])]\n"
        "            if _meta.get('kind') == 'bytes':\n"
        "                return (_Path(project.folder) / _meta['file']).read_bytes()\n"
        "    except Exception:\n"
        "        pass\n"
        "    return default\n\n"
    )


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
    if source_toe and os.path.abspath(source_toe) == save_abs:
        return {"error": "refusing to overwrite the source .toe", "source": source_toe}

    result = {
        "source_toe": source_toe,
        "save_path": save_abs,
        "min_text_bytes": min_text_bytes,
        "external_dir": external_dir,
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

    # --- collect candidates -------------------------------------------------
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
            n = len(text)
        except Exception:
            continue
        if n:
            all_text_parts.append(text)
        fv = _pval(o, "file")
        lang = _pval(o, "language")
        excluded = any(path.startswith(p) for p in exclude_prefixes)
        lang_ok = not (languages and lang is not None and str(lang).lower() not in [x.lower() for x in languages])
        file_empty = fv in (None, "")
        if n >= map_bytes:
            dat_map.append({
                "path": path, "bytes": n,
                "sha16": _sha16_text(text) if n >= min(map_bytes, min_text_bytes) else "",
                "file": fv if isinstance(fv, str) else ("" if fv is None else str(fv)),
                "syncfile": _pval(o, "syncfile"),
                "loadonstart": _pval(o, "loadonstart"),
                "language": lang,
                "excluded": excluded,
                "candidate": (n >= min_text_bytes and file_empty and not excluded and lang_ok),
            })
        if excluded:
            continue
        if file_empty and n >= shader_min_bytes and _looks_like_shader(text, lang):
            if not lang_ok or str(lang or "").lower() == "glsl":
                shader_cands.append((n, o, text))
                continue
        if not file_empty:
            continue
        if not lang_ok:
            continue
        if n >= min_text_bytes:
            cands.append((n, o, text))

    dat_map.sort(key=lambda r: r["bytes"], reverse=True)
    result["map_bytes"] = map_bytes
    result["dat_map"] = dat_map
    result["dat_map_count"] = len(dat_map)
    cands.sort(key=lambda t: t[0], reverse=True)
    shader_cands.sort(key=lambda t: t[0], reverse=True)
    result["candidates"] = [
        {"path": _safe(o, "path", ""), "bytes": n, "sha16": _sha16_text(text)}
        for n, o, text in cands
    ]
    result["shader_candidates"] = [
        {"path": _safe(o, "path", ""), "bytes": n, "sha16": _sha16_text(text)}
        for n, o, text in shader_cands
    ]
    all_text_corpus = "\n".join(all_text_parts)
    if dry_run:
        return result

    # --- 1. externalize large embedded text DATs ---------------------------
    used = set()
    records = []
    ext_root = os.path.join(folder, external_dir)
    try:
        os.makedirs(ext_root, exist_ok=True)
    except Exception:
        pass

    for n, o, text in cands:
        rec = {"path": _safe(o, "path", ""), "bytes": n, "sha16": _sha16_text(text)}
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
            rec["file_bytes"] = os.path.getsize(abs_path)
            rec["file_sha16"] = _sha16_text(text)
            o.par.file = rel
            o.par.syncfile = False
            o.par.loadonstart = True
            o.text = ""
            records.append((o, rec))
        except Exception as e:
            rec["error"] = str(e)[:200]
        result["externalized"].append(rec)

    # --- 2. externalize embedded GLSL shader DATs (lazy) --------------------
    used_sh = set()
    for n, o, text in shader_cands:
        rec = {"path": _safe(o, "path", ""), "bytes": n, "sha16": _sha16_text(text)}
        try:
            fname = _safe_name(_safe(o, "name", ""), used_sh, ".glsl")
            rel = (shaders_dir.rstrip("/") + "/" + fname).replace("\\", "/")
            abs_path = os.path.join(folder, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(abs_path), exist_ok=True)
            with open(abs_path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            with open(abs_path, "r", encoding="utf-8", newline="") as f:
                if f.read() != text:
                    raise RuntimeError("shader file round-trip mismatch")
            rec["file"] = rel
            rec["file_bytes"] = os.path.getsize(abs_path)
            o.par.file = rel
            o.par.syncfile = True
            o.par.loadonstart = False
            o.text = ""
            rec["lazy"] = True
        except Exception as e:
            rec["error"] = str(e)[:200]
        result["shaders_externalized"].append(rec)

    # --- 3. externalize large COMP storage blobs + patch fetch callers ------
    if externalize_storage:
        used_assets = set()
        assets_root = os.path.join(folder, external_assets_dir)
        try:
            os.makedirs(assets_root, exist_ok=True)
        except Exception:
            pass
        patched_comps = set()
        for o in _iter_ops(root):
            if _safe(o, "family", "") != "COMP":
                continue
            cpath = _safe(o, "path", "")
            if any(cpath.startswith(x) for x in exclude_prefixes):
                continue
            st = _safe(o, "storage", None)
            if not st:
                continue
            try:
                keys = list(st.keys())
            except Exception:
                continue
            comp_name = _safe(o, "name", "") or cpath.rsplit("/", 1)[-1] or "comp"
            for k in keys:
                try:
                    v = st[k]
                except Exception:
                    continue
                kind = None
                blobs = None
                if isinstance(v, (bytes, bytearray)):
                    if len(v) >= storage_min_bytes:
                        kind, blobs = "bytes", [bytes(v)]
                elif isinstance(v, (list, tuple)) and len(v) and all(isinstance(x, (bytes, bytearray)) for x in v):
                    if sum(len(x) for x in v) >= storage_min_bytes:
                        kind, blobs = "list", [bytes(x) for x in v]
                if not kind:
                    continue
                rec = {"comp": cpath, "key": str(k), "kind": kind,
                       "items": len(blobs), "bytes": sum(len(x) for x in blobs)}
                try:
                    rels = []
                    for i, b in enumerate(blobs):
                        ext = _bytes_ext(b)
                        base = re.sub(r"[^A-Za-z0-9_.-]+", "_", comp_name + "__" + str(k))
                        fname = _safe_name(base + ("_" + str(i) if kind == "list" else ""), used_assets, ext)
                        with open(os.path.join(assets_root, fname), "wb") as f:
                            f.write(b)
                        with open(os.path.join(assets_root, fname), "rb") as f:
                            if f.read() != b:
                                raise RuntimeError("blob round-trip mismatch")
                        rels.append((external_assets_dir.rstrip("/") + "/" + fname).replace("\\", "/"))
                    meta = {"kind": kind, "files": rels, "bytes": rec["bytes"]}
                    if kind == "bytes":
                        meta["file"] = rels[0]
                    sidecar_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", comp_name + "__" + str(k)) + ".json"
                    with open(os.path.join(assets_root, sidecar_name), "w", encoding="utf-8") as f:
                        json.dump(meta, f)
                    rec["files"] = rels
                    rec["sidecar"] = (external_assets_dir.rstrip("/") + "/" + sidecar_name).replace("\\", "/")
                    removed = False
                    err = None
                    if hasattr(o, "unstore"):
                        try:
                            o.unstore(str(k))
                            removed = True
                        except Exception as e:
                            err = str(e)[:120]
                    if not removed:
                        try:
                            del st[k]
                            removed = True
                        except Exception as e:
                            err = str(e)[:120]
                    rec["removed"] = removed
                    if err:
                        rec["error"] = err
                    if removed:
                        patched_comps.add(cpath)
                except Exception as e:
                    rec["error"] = str(e)[:200]
                result["storage_externalized"].append(rec)

        # patch DATs under the affected components: parent().fetch(...) -> _tdperf_fetch(...)
        if patched_comps:
            helper = _storage_helper_code(external_assets_dir)
            for o in _iter_ops(root):
                if _safe(o, "family", "") != "DAT":
                    continue
                p = _safe(o, "path", "")
                if not any(p.startswith(c) for c in patched_comps):
                    continue
                if any(p.startswith(x) for x in exclude_prefixes):
                    continue
                t = _safe(o, "text", "")
                if not isinstance(t, str) or "parent().fetch(" not in t:
                    continue
                if _pval(o, "file") not in (None, ""):
                    result["code_patches"].append({"path": p, "skipped": "file-bound"})
                    continue
                if "_tdperf_fetch" in t:
                    result["code_patches"].append({"path": p, "skipped": "already-patched"})
                    continue
                newt = helper + t.replace("parent().fetch(", "_tdperf_fetch(")
                try:
                    compile(newt, "<td-perf-patch>", "exec")
                except SyntaxError as e:
                    result["code_patches"].append({"path": p, "error": "syntax: " + str(e)[:150]})
                    continue
                o.text = newt
                result["code_patches"].append({
                    "path": p, "patched": True, "fetch_calls": t.count("parent().fetch("),
                    "bytes_before": len(t), "bytes_after": len(newt),
                    "sha16_before": _sha16_text(t), "sha16_after": _sha16_text(newt),
                })

    # --- 4. reference-checked backup-key pruning ----------------------------
    if prune_backup_regex:
        rx = re.compile(prune_backup_regex)
        for o in _iter_ops(root):
            if _safe(o, "family", "") != "COMP":
                continue
            cpath = _safe(o, "path", "")
            if any(cpath.startswith(x) for x in exclude_prefixes):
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
                rec = {"comp": cpath, "key": ks}
                if ks in all_text_corpus:
                    rec["skipped"] = "referenced"
                    result["pruned_backup_keys"].append(rec)
                    continue
                try:
                    v = st[k]
                    rec["bytes"] = len(v) if isinstance(v, (str, bytes)) else len(str(v))
                    removed = False
                    if hasattr(o, "unstore"):
                        try:
                            o.unstore(ks)
                            removed = True
                        except Exception as e:
                            rec["error"] = str(e)[:120]
                    if not removed:
                        try:
                            del st[k]
                            removed = True
                        except Exception as e:
                            rec["error"] = str(e)[:120]
                    rec["removed"] = removed
                except Exception as e:
                    rec["error"] = str(e)[:150]
                result["pruned_backup_keys"].append(rec)

    # --- optional generic storage pruning (legacy explicit regex) -----------
    if prune_storage_regex:
        rx2 = re.compile(prune_storage_regex)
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
                if not rx2.search(str(k)):
                    continue
                try:
                    v = st[k]
                    size = len(v) if isinstance(v, (str, bytes)) else len(str(v))
                    removed = False
                    if hasattr(o, "unstore"):
                        try:
                            o.unstore(str(k))
                            removed = True
                        except Exception:
                            pass
                    if not removed:
                        del st[k]
                    result["pruned_storage"].append({
                        "path": _safe(o, "path", ""), "key": str(k), "bytes": size,
                    })
                except Exception as e:
                    result["pruned_storage"].append({
                        "path": _safe(o, "path", ""), "key": str(k), "error": str(e)[:120],
                    })

    # --- 5. save candidate ---------------------------------------------------
    try:
        save_dir = os.path.dirname(save_abs)
        if save_dir and not os.path.isdir(save_dir):
            os.makedirs(save_dir, exist_ok=True)
        proj.save(save_abs)
        if os.path.exists(save_abs):
            result["saved"] = {
                "path": save_abs,
                "bytes": os.path.getsize(save_abs),
                "sha256": _sha256_file(save_abs),
                "delta_bytes": (os.path.getsize(save_abs) - before_bytes) if before_bytes else None,
            }
        else:
            result["saved"] = {"path": save_abs, "error": "save did not create file"}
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
                        if len(t) == rec["bytes"] and _sha16_text(t) == rec["sha16"]:
                            restored = True
                            break
                    except Exception:
                        pass
                    time.sleep(0.2)
            except Exception:
                pass
            rec["restored"] = restored

    return result
