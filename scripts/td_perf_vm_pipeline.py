#!/usr/bin/env python3
"""Run td-perf-skill scripts against TouchDesigner in a Windows VM via the
QEMU guest agent and the native TouchDesigner MCP webserver (port 13316).

Self-contained (stdlib + virsh). Example:
    python td_perf_vm_pipeline.py --token-file td_token.txt --mode analyze
    python td_perf_vm_pipeline.py --token-file td_token.txt --mode optimize \
        --save-path 'D:/perf/candidate_01_external.toe' --min-bytes 1000000

The guest needs:
  * running TouchDesigner with the project loaded and MCP webserver on 127.0.0.1:13316
  * a bearer token in --token-file (host path; never printed)
It copies the in-TD scripts to C:\\temp\\td_perf in the guest, sends a single
`execute_code` MCP call and prints the JSON result.
"""

import argparse
import base64
import json
import subprocess
import sys
import time
import uuid

SCRIPTS = ("td_perf_analyze.py", "td_perf_optimize.py")
GUEST_DIR = r"C:\temp\td_perf"


class GA:
    def __init__(self, uri="qemu:///system", domain="windows11"):
        self.uri, self.domain = uri, domain

    def _raw(self, payload, timeout=60):
        cmd = ["virsh", "-c", self.uri, "qemu-agent-command", self.domain, json.dumps(payload)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError("guest agent error: " + (r.stderr or r.stdout)[:300])
        return json.loads(r.stdout)

    def write(self, path, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        h = self._raw({"execute": "guest-file-open", "arguments": {"path": path, "mode": "wb"}})
        try:
            for i in range(0, len(data), 24 * 1024):
                chunk = base64.b64encode(data[i:i + 24 * 1024]).decode()
                self._raw({"execute": "guest-file-write", "arguments": {"handle": h, "buf-b64": chunk}})
        finally:
            self._raw({"execute": "guest-file-close", "arguments": {"handle": h}})

    def read_if_exists(self, path):
        try:
            h = self._raw({"execute": "guest-file-open", "arguments": {"path": path, "mode": "rb"}})
        except Exception:
            return None
        out = b""
        try:
            while True:
                res = self._raw({"execute": "guest-file-read", "arguments": {"handle": h, "count": 131072}})
                b = res.get("buf-b64") or ""
                if b:
                    out += base64.b64decode(b)
                if res.get("eof"):
                    break
        finally:
            try:
                self._raw({"execute": "guest-file-close", "arguments": {"handle": h}})
            except Exception:
                pass
        return out

    def powershell(self, script, timeout=120):
        pid = self._raw({"execute": "guest-exec", "arguments": {"path": "powershell.exe",
                                                                 "arg": ["-NoProfile", "-NonInteractive", "-Command", script],
                                                                 "capture-output": True}})["return"]["pid"]
        deadline = time.time() + timeout
        while time.time() < deadline:
            res = self._raw({"execute": "guest-exec-status", "arguments": {"pid": pid}})
            if res.get("exited"):
                out = base64.b64decode(res.get("out-data", "") or "").decode("utf-8", "replace")
                return res.get("exitcode", 0), out
            time.sleep(0.5)
        return -1, "timeout"

    def curl_json(self, url, body, token, timeout=900):
        req_path = r"C:\temp\td_perf\req.json"
        cfg_path = r"C:\temp\td_perf\curl.cfg"
        self.write(req_path, json.dumps(body))
        cfg = (
            'url = "%s"\nrequest = "POST"\n'
            'header = "Content-Type: application/json"\n'
            'header = "Accept: application/json, text/event-stream"\n'
            'header = "Authorization: Bearer %s"\n'
            'data-binary = "@C:/temp/td_perf/req.json"\nsilent\nmax-time = %d\n'
        ) % (url, token, timeout)
        self.write(cfg_path, cfg)
        pid = self._raw({"execute": "guest-exec", "arguments": {
            "path": r"C:\Windows\System32\curl.exe", "arg": ["-K", cfg_path], "capture-output": True,
        }})["return"]["pid"]
        deadline = time.time() + timeout + 30
        while time.time() < deadline:
            res = self._raw({"execute": "guest-exec-status", "arguments": {"pid": pid}})
            if res.get("exited"):
                raw = base64.b64decode(res.get("out-data", "") or "").decode("utf-8", "replace")
                return raw
            time.sleep(0.5)
        raise RuntimeError("guest curl timeout")


def parse_rpc(raw):
    txt = raw.strip()
    if txt.startswith("event:") or "\ndata:" in txt or txt.startswith("data:"):
        ds = [l[5:].strip() for l in txt.splitlines() if l.startswith("data:")]
        if ds:
            txt = ds[-1]
    try:
        return json.loads(txt)
    except Exception:
        return {"parse_error": True, "raw": raw[:400]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vm-uri", default="qemu:///system")
    ap.add_argument("--vm-domain", default="windows11")
    ap.add_argument("--token-file", required=True)
    ap.add_argument("--mode", choices=["analyze", "optimize", "tools"], required=True)
    ap.add_argument("--min-bytes", type=int, default=1000000)
    ap.add_argument("--map-bytes", type=int, default=100000)
    ap.add_argument("--save-path", default="")
    ap.add_argument("--external-dir", default="code/embedded_text")
    ap.add_argument("--prune-regex", default="")
    ap.add_argument("--prune-backups", action="store_true",
                    help="prune reference-checked backup-like storage keys (default regex)")
    ap.add_argument("--no-storage", action="store_true", help="skip storage blob externalization")
    ap.add_argument("--no-shaders", action="store_true", help="skip embedded shader externalization")
    ap.add_argument("--storage-min-bytes", type=int, default=100000)
    ap.add_argument("--shader-min-bytes", type=int, default=50000)
    ap.add_argument("--external-assets-dir", default="code/embedded_assets")
    ap.add_argument("--shaders-dir", default="code/embedded_shaders")
    ap.add_argument("--dry-run", action="store_true", help="optimize: plan only, no changes/save")
    ap.add_argument("--local-scripts", default="")
    a = ap.parse_args()
    token = open(a.token_file).read().strip()
    import os
    base_scripts = a.local_scripts or os.path.join(os.path.dirname(os.path.abspath(__file__)))
    ga = GA(a.vm_uri, a.vm_domain)
    ga.powershell("New-Item -ItemType Directory -Force -Path C:\\temp\\td_perf | Out-Null")
    for s in SCRIPTS:
        ga.write(GUEST_DIR + "\\" + s, open(os.path.join(base_scripts, s), "r", encoding="utf-8").read())

    if a.mode == "tools":
        raw = ga.curl_json("http://127.0.0.1:13316/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, token, 120)
        print(raw)
        return

    if a.mode == "analyze":
        code = (
            "exec(open(r'C:/temp/td_perf/td_perf_analyze.py', encoding='utf-8').read(), globals())\n"
            "import json\nprint(json.dumps(analyze_project(min_bytes=%d, map_bytes=%d)))\n" % (a.min_bytes, a.map_bytes)
        )
    else:
        if not a.save_path:
            print(json.dumps({"error": "--save-path required for optimize"}))
            return
        extra = ""
        if a.prune_regex:
            extra += ", prune_storage_regex=%r" % a.prune_regex
        if a.prune_backups:
            extra += ", prune_backup_regex=%r" % r"^(before_|watch_before_|preDifficulty$|.*_backup$)"
        extra += ", externalize_storage=%r, storage_min_bytes=%d, external_assets_dir=%r" % (
            not a.no_storage, a.storage_min_bytes, a.external_assets_dir)
        extra += ", externalize_shaders=%r, shader_min_bytes=%d, shaders_dir=%r" % (
            not a.no_shaders, a.shader_min_bytes, a.shaders_dir)
        if a.dry_run:
            extra += ", dry_run=True"
        code = (
            "exec(open(r'C:/temp/td_perf/td_perf_optimize.py', encoding='utf-8').read(), globals())\n"
            "import json\nprint(json.dumps(optimize_project(save_path=%r, min_text_bytes=%d, map_bytes=%d, external_dir=%r%s)))\n"
            % (a.save_path, a.min_bytes, a.map_bytes, a.external_dir, extra)
        )
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "execute_code", "arguments": {"code": code}}}
    raw = ga.curl_json("http://127.0.0.1:13316/mcp", body, token)
    print(json.dumps(parse_rpc(raw)))


if __name__ == "__main__":
    main()
