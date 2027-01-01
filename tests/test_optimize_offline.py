#!/usr/bin/env python3
"""Offline unit test for td_perf_optimize.py using a fake TouchDesigner API.

Run: python3 tests/test_optimize_offline.py
Exercises text externalization, lazy shader externalization, storage blob
externalization + helper injection, backup-key pruning and fallback behavior.
"""
import json
import os
import shutil
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)


class Pulse:
    def __init__(self, dat):
        self.dat = dat
        self.count = 0

    def pulse(self):
        self.count += 1
        d = self.dat
        try:
            if d.par.file and getattr(d.par, "loadonstart", False):
                p = os.path.join(d.project.folder, str(d.par.file).replace("/", os.sep))
                with open(p, "r", encoding="utf-8", newline="") as f:
                    d.text = f.read()
        except Exception:
            pass


class FakeOp:
    def __init__(self, path, family, project, name=None, text="", language=None, storage=None):
        self.path = path
        self.family = family
        self.name = name or path.rsplit("/", 1)[-1]
        self.project = project
        self.children = []
        self.text = text
        self.storage = dict(storage or {})
        self.par = types.SimpleNamespace()
        if family == "DAT":
            self.par.file = ""
            self.par.syncfile = False
            self.par.loadonstart = False
            self.par.language = language or "text"
            self.par.loadonstartpulse = Pulse(self)
        else:
            self.par.file = None
            self.par.syncfile = None
            self.par.loadonstart = None
            self.par.language = None
            self.par.loadonstartpulse = None

    def findChildren(self, depth=1):
        return list(self.children)

    def fetch(self, key, default=None, search=False):
        return self.storage.get(key, default)

    def unstore(self, key):
        del self.storage[key]


class FakeProject:
    def __init__(self, folder):
        self.folder = folder
        self.name = "test.toe"
        self.savePath = os.path.join(folder, "test.toe")
        self.saved = None

    def save(self, path):
        self.saved = path
        with open(path, "wb") as f:
            f.write(b"FAKETOE" + b"0" * 1024)


def build_tree(tmp):
    proj = FakeProject(tmp)
    ops = {}

    def add(op):
        ops[op.path] = op
        return op

    root = add(FakeOp("/project1", "COMP", proj, name="project1"))
    root.par = types.SimpleNamespace(file=None, syncfile=None, loadonstart=None, language=None, loadonstartpulse=None)

    def attach(parent, op):
        parent.children.append(op)
        return op

    # large embedded text DAT
    c_apps = attach(root, FakeOp("/project1/container_apps", "COMP", proj))
    big = attach(c_apps, FakeOp("/project1/container_apps/big_text", "DAT", proj,
                                text="A" * 1200000, language="text"))
    add(big); add(c_apps)
    # a referenced backup key mention
    attach(c_apps, FakeOp("/project1/container_apps/mentions", "DAT", proj,
                          text="# references referenced_backup key", language="python"))

    # shader DAT
    c_sh = attach(root, FakeOp("/project1/shaders", "COMP", proj))
    shader_text = "#version 450\nout vec4 fragColor;\nvoid main() { fragColor = vec4(1.0); }\n" + ("// " + "x" * 80 + "\n") * 700
    sh = attach(c_sh, FakeOp("/project1/shaders/myshader", "DAT", proj, text=shader_text, language="glsl"))
    add(sh)

    png1 = b"\x89PNG\r\n\x1a\n" + b"1" * 120000
    png2 = b"\x89PNG\r\n\x1a\n" + b"2" * 120000
    png3 = b"\x89PNG\r\n\x1a\n" + b"3" * 70000

    # comp alpha with blob + backup keys
    vc = attach(root, FakeOp("/project1/comp_alpha", "COMP", proj, storage={
        "poster_blob": png1,
        "before_edit": "b" * 30000,
        "referenced_backup": "c" * 5000,
    }))
    add(vc); c_apps_obj = None
    cs = attach(vc, FakeOp("/project1/comp_alpha/loader_a", "DAT", proj, language="python",
                           text="def onCook():\n    return parent().fetch('poster_blob', b'', search=False)\ndef untouched(me):\n    return me.parent().fetch('other', None, search=False)\n"))
    add(cs); ops["/project1/comp_alpha"].children = [cs]

    # undernet comp with list + bytes
    un = attach(root, FakeOp("/project1/comp_beta", "COMP", proj, storage={
        "artwork_blob": png2,
        "gallery_photos": [png1, png3],
        "watch_before_save": "d" * 20000,
    }))
    add(un)
    loader_b = attach(un, FakeOp("/project1/comp_beta/loader_b", "DAT", proj, language="python",
                              text="from __future__ import annotations\ndef loader_b():\n    a=parent().fetch('artwork_blob',None,search=False)\n    b=parent().fetch('gallery_photos',None,search=False)[0]\n    return a,b\n"))
    add(loader_b)

    def op_fn(path):
        return ops.get(path)

    return proj, root, ops, op_fn, {"png1": png1, "png2": png2, "png3": png3}


def run():
    tmp = tempfile.mkdtemp(prefix="tdperf_test_")
    try:
        proj, root, ops, op_fn, data = build_tree(tmp)
        mod = {}
        src = open(os.path.join(SCRIPTS, "td_perf_optimize.py"), "r", encoding="utf-8").read()
        exec(compile(src, "td_perf_optimize.py", "exec"), mod)
        mod["op"] = op_fn
        mod["project"] = proj
        dry = mod["optimize_project"](
            save_path=os.path.join(tmp, "dry.toe"),
            min_text_bytes=1000000, map_bytes=100000, dry_run=True,
            prune_backup_regex=r"^(before_|watch_before_|preDifficulty$|.*_backup$)",
        )
        errors = []

        def check(cond, msg):
            if not cond:
                errors.append(msg)

        check(len(dry.get("storage_candidates", [])) == 3, "dry-run lists 3 storage blobs")
        check(len(dry.get("backup_prune_preview", [])) == 3, "dry-run lists 3 backup keys")
        check(dry.get("saved") is None, "dry-run does not save")

        res = mod["optimize_project"](
            save_path=os.path.join(tmp, "candidate.toe"),
            min_text_bytes=1000000,
            map_bytes=100000,
            prune_backup_regex=r"^(before_|watch_before_|preDifficulty$|.*_backup$)",
        )

        # text externalization
        check(len(res["externalized"]) == 1, "one text DAT externalized")
        e = res["externalized"][0]
        check(e.get("restored") is True, "text restored after pulse")
        bf = os.path.join(tmp, e["file"])
        check(os.path.exists(bf), "text file exists")
        check(ops["/project1/container_apps/big_text"].text.startswith("A" * 10), "text restored in DAT")

        # shaders
        check(len(res["shaders_externalized"]) == 1, "one shader externalized")
        s = res["shaders_externalized"][0]
        check(s.get("mode") == "file+syncfile_off+loadonstart_on", "shader mode recorded")
        sh = ops["/project1/shaders/myshader"]
        check(sh.par.syncfile is False and sh.par.loadonstart is True, "shader file params")
        check(s.get("restored") is True, "shader text restored after pulse")
        check(sh.text.startswith("#version"), "shader text back in DAT")
        check(os.path.exists(os.path.join(tmp, s["file"])), "shader file exists")
        check(open(os.path.join(tmp, s["file"]), encoding="utf-8").read()[:9] == "#version ", "shader content ok")

        # storage blobs
        st = {r["key"]: r for r in res["storage_externalized"]}
        check(st.get("poster_blob", {}).get("removed") is True, "video blob removed")
        check(st.get("artwork_blob", {}).get("removed") is True, "undernet blob removed")
        check(st.get("gallery_photos", {}).get("removed") is True, "list blob removed")
        check("poster_blob" not in ops["/project1/comp_alpha"].storage, "storage key gone")
        side = os.path.join(tmp, st["poster_blob"]["manifest"])
        meta = json.load(open(side))
        ent = meta["entries"]["/project1/comp_alpha|poster_blob"]
        check(ent.get("kind") == "bytes", "manifest bytes kind")
        check(os.path.getsize(os.path.join(tmp, ent["files"][0])) == len(data["png1"]), "blob size matches")

        # code patches
        cps = {r["path"]: r for r in res["code_patches"]}
        check(cps.get("/project1/comp_alpha/loader_a", {}).get("patched") is True, "loader_a patched")
        check(cps.get("/project1/comp_beta/loader_b", {}).get("patched") is True, "loader_b patched")
        txt = ops["/project1/comp_alpha/loader_a"].text
        check("_tdperf_fetch('poster_blob'" in txt, "fetch call rewritten")
        check("me.parent().fetch('other'" in txt, "me.parent().fetch untouched")
        check("def _tdperf_fetch" in txt, "helper injected")
        atlas_txt = ops["/project1/comp_beta/loader_b"].text
        check(atlas_txt.splitlines()[0].startswith("from __future__"), "future import kept first")
        check(atlas_txt.index("from __future__") < atlas_txt.index("def _tdperf_fetch"), "helper after future import")

        # fallback works for bytes and list
        ns = {"parent": lambda: ops["/project1/comp_alpha"], "project": proj}
        exec(compile(txt, "patched_loader_a", "exec"), ns)
        check(ns["_tdperf_fetch"]("poster_blob", b"") == data["png1"], "fallback beats non-None default")
        ns2 = {"parent": lambda: ops["/project1/comp_beta"], "project": proj}
        exec(compile(ops["/project1/comp_beta/loader_b"].text, "patched_loader_b", "exec"), ns2)
        fp = ns2["_tdperf_fetch"]("gallery_photos")
        check(isinstance(fp, list) and fp[0] == data["png1"] and fp[1] == data["png3"], "list fallback returns items")

        # backup pruning
        pb = {r["key"]: r for r in res["pruned_backup_keys"]}
        check(pb.get("before_edit", {}).get("removed") is True, "before_edit pruned")
        check(pb.get("watch_before_save", {}).get("removed") is True, "watch_before_save pruned")
        check(pb.get("referenced_backup", {}).get("skipped") == "referenced", "referenced backup skipped")
        check("referenced_backup" in ops["/project1/comp_alpha"].storage, "referenced key kept")

        check(res["saved"] and res["saved"].get("bytes"), "candidate saved")
        check(res["saved"].get("verified_changed") is True, "candidate changed on disk")
        outside = os.path.join(os.path.dirname(tmp), "outside_dir", "x.toe")
        bad = mod["optimize_project"](save_path=outside, min_text_bytes=1000000, map_bytes=100000)
        check("error" in bad and "loaded project folder" in bad["error"], "outside save path refused")
        sub = os.path.join(tmp, "sub"); os.makedirs(sub, exist_ok=True)
        bad2 = mod["optimize_project"](save_path=os.path.join(sub, "x.toe"), min_text_bytes=1000000, map_bytes=100000)
        check("error" in bad2 and "loaded project folder" in bad2["error"], "subdir save path refused")

        if errors:
            print("FAIL:", errors)
            print(json.dumps(res, indent=1)[:2000])
            return 1
        print("PASS: dry-run, text, shader externalization, storage blobs (bytes+list), code patches, fallback, backup prune, save-path guard")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(run())
