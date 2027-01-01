#!/usr/bin/env python3
"""Tiny TouchDesigner native-MCP client (OAuth + JSON-RPC), stdlib only.

Default endpoint: http://127.0.0.1:13316 (TouchDesigner in-project MCP webserver).

Examples:
    python td_perf_client.py register --redirect http://127.0.0.1:13316/callback
    python td_perf_client.py authorize --client-id <id> --verifier <verifier>
    # ... approve the dialog inside TouchDesigner, then:
    python td_perf_client.py status --auth-id <authId>
    python td_perf_client.py token --client-id <id> --auth-id <authId> --verifier <verifier>
    python td_perf_client.py tools --token-file token.txt
    python td_perf_client.py call --token-file token.txt project_info '{}'
    python td_perf_client.py run-code --token-file token.txt my_in_td_script.py

OAuth against a grip: the TouchDesigner MCP webserver requires an interactive
consent (Allow dialog) per new client. This client prints the authId so the
caller/agent can click Allow and then fetch the token.
"""

import argparse
import hashlib
import json
import os
import sys
import urllib.parse
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:13316"
DEFAULT_REDIRECT = DEFAULT_BASE + "/callback"


def _post_json(url, body, headers=None, timeout=60):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8", "replace")


def _get(url, timeout=30):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", "replace")


def register_client(base=DEFAULT_BASE, redirect=DEFAULT_REDIRECT, name="td-perf-skill"):
    st, _ct, txt = _post_json(base + "/register", {
        "client_name": name,
        "redirect_uris": [redirect],
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    })
    j = json.loads(txt)
    return j["client_id"]


def make_pkce(seed="td-perf-skill"):
    verifier = "tdp_" + hashlib.sha256((seed + str(os.getpid())).encode()).hexdigest()
    challenge = hashlib.sha256(verifier.encode()).hexdigest()
    # OAuth PKCE S256 expects unpadded base64url of the SHA-256 digest
    import base64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def authorize(base=DEFAULT_BASE, client_id=None, redirect=DEFAULT_REDIRECT, challenge=None, scope="mcp"):
    q = urllib.parse.urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect,
        "code_challenge": challenge, "code_challenge_method": "S256",
        "state": "tdperfstate", "scope": scope,
    })
    st, txt = _get(base + "/authorize?" + q, timeout=60)
    return txt


def auth_status(base=DEFAULT_BASE, auth_id=None):
    st, txt = _get(base + "/authorize/status?id=" + urllib.parse.quote(auth_id), timeout=30)
    return txt


def exchange_token(base=DEFAULT_BASE, client_id=None, auth_id=None, verifier=None, redirect=DEFAULT_REDIRECT):
    import re
    s = auth_status(base, auth_id)
    m = re.search(r"code=([A-Za-z0-9_\-]+)", s)
    if not m:
        raise RuntimeError("no code in status: " + s[:200])
    code = m.group(1)
    form = urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
        "client_id": client_id, "code_verifier": verifier,
    }).encode()
    req = urllib.request.Request(base + "/token", data=form, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=30) as resp:
        j = json.loads(resp.read().decode("utf-8", "replace"))
    return j


def _parse_rpc(text):
    txt = text.strip()
    if txt.startswith("event:") or "\ndata:" in txt or txt.startswith("data:"):
        datas = [ln[5:].strip() for ln in txt.splitlines() if ln.startswith("data:")]
        if datas:
            txt = datas[-1]
    return json.loads(txt)


def mcp_rpc(base=DEFAULT_BASE, token=None, method="tools/list", params=None, timeout=600):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = "Bearer " + token
    st, _ct, txt = _post_json(base + "/mcp", body, headers, timeout=timeout)
    j = _parse_rpc(txt)
    return j


def call_tool(base, token, name, arguments, timeout=900):
    return mcp_rpc(base, token, "tools/call", {"name": name, "arguments": arguments}, timeout=timeout)


def result_text(res):
    """Extract text from MCP tools/call result if present."""
    if not isinstance(res, dict):
        return ""
    if "result" in res:
        res = res["result"]
    if isinstance(res, dict):
        c = res.get("content")
        if isinstance(c, list):
            return "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
        if "structuredContent" in res and res["structuredContent"] is not None:
            return json.dumps(res["structuredContent"])
    return json.dumps(res)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=DEFAULT_BASE)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("register"); p.add_argument("--redirect", default=DEFAULT_REDIRECT); p.add_argument("--name", default="td-perf-skill")
    p = sub.add_parser("authorize"); p.add_argument("--client-id", required=True); p.add_argument("--redirect", default=DEFAULT_REDIRECT); p.add_argument("--verifier"); p.add_argument("--challenge")
    p = sub.add_parser("status"); p.add_argument("--auth-id", required=True)
    p = sub.add_parser("token"); p.add_argument("--client-id", required=True); p.add_argument("--auth-id", required=True); p.add_argument("--verifier", required=True); p.add_argument("--redirect", default=DEFAULT_REDIRECT); p.add_argument("--token-file", default="td_token.txt")
    p = sub.add_parser("tools"); p.add_argument("--token-file", required=True)
    p = sub.add_parser("call"); p.add_argument("--token-file", required=True); p.add_argument("tool"); p.add_argument("args_json", nargs="?", default="{}"); p.add_argument("--arg-name", default="code")
    p = sub.add_parser("run-code"); p.add_argument("--token-file", required=True); p.add_argument("file"); p.add_argument("--arg-name", default="code")

    a = ap.parse_args()
    base = a.base
    if a.cmd == "register":
        cid = register_client(base, a.redirect, a.name); print(json.dumps({"client_id": cid})); return
    if a.cmd == "authorize":
        ver, ch = make_pkce() if not (a.verifier and a.challenge) else (a.verifier, a.challenge)
        html = authorize(base, a.client_id, a.redirect, a.challenge or ch)
        import re
        m = re.search(r'authId\s*=\s*"([^"]+)"', html)
        print(json.dumps({"authId": m.group(1) if m else None, "verifier": ver, "html_head": html[:300]})); return
    if a.cmd == "status":
        print(auth_status(base, a.auth_id)); return
    if a.cmd == "token":
        j = exchange_token(base, a.client_id, a.auth_id, a.verifier, a.redirect)
        tok = j.get("access_token", "")
        if tok:
            open(a.token_file, "w").write(tok)
            print(json.dumps({"token_len": len(tok), "expires_in": j.get("expires_in"), "token_file": a.token_file}))
        else:
            print(json.dumps({"error": j})); return
        return
    token = open(a.token_file).read().strip()
    if a.cmd == "tools":
        j = mcp_rpc(base, token, "tools/list", {})
        names = [t.get("name") for t in (j.get("result", {}).get("tools") or [])]
        print(json.dumps({"tools": names, "raw_error": j.get("error")})); return
    if a.cmd == "call":
        j = call_tool(base, token, a.tool, json.loads(a.args_json))
        print(result_text(j) or json.dumps(j)); return
    if a.cmd == "run-code":
        code = open(a.file, "r", encoding="utf-8").read()
        j = call_tool(base, token, "execute_code", {a.arg_name: code})
        print(result_text(j) or json.dumps(j)); return


if __name__ == "__main__":
    main()
