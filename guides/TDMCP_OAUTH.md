# TouchDesigner MCP (TDMCP) OAuth flow

Some TouchDesigner project setups expose an OAuth-protected MCP HTTP endpoint (e.g. `/mcp` on a
project-defined port; `127.0.0.1:13316` is used as the example throughout this guide). If your
project only has the TouchDesigner-MCP `.tox` component and its Node server (no OAuth), follow
[TDMCP_SETUP.md](TDMCP_SETUP.md) first — that server handles the connection for you.

Where the endpoint is OAuth-protected, it requires OAuth 2.1 authorization-code + PKCE with an
interactive **Allow** dialog inside TouchDesigner.

## 1. Discover

```bash
curl -s http://127.0.0.1:13316/.well-known/oauth-authorization-server
```

## 2. Register a client

```bash
python scripts/td_perf_client.py register --redirect http://127.0.0.1:13316/callback
# POST /register {client_name, redirect_uris, grant_types:["authorization_code"],
#                 response_types:["code"], token_endpoint_auth_method:"none"}
```

Store `client_id`.

## 3. Authorize request

```bash
python scripts/td_perf_client.py authorize --client-id <client_id>
```

It generates a PKCE `verifier`/`challenge` (unless both `--verifier` and `--challenge` are
given), calls `GET /authorize?response_type=code&client_id=...&redirect_uri=...&code_challenge=...&code_challenge_method=S256&state=...&scope=mcp`,
and prints JSON with `authId`, `verifier` and a short `html_head`. Keep the printed
`verifier` for the token exchange. TouchDesigner shows an **Authorization** dialog
inside the running project.

## 4. Click Allow inside TouchDesigner

On a Windows VM with an interactive session runner (e.g. scheduled task running in
session 1):

1. Take a screenshot to locate the dialog (the Allow button is typically around screen coordinate
   `1125,729` on a 1920×1080 display — confirm from the screenshot).
2. Click left once on Allow (`mousemove`/`click` steps) — do not click elsewhere.
3. Poll `GET /authorize/status?id=<authId>` until it returns `code=...`.

See `scripts/td_perf_vm_pipeline.py` for the guest-agent side of this flow.

## 5. Exchange code for token

```bash
python scripts/td_perf_client.py token --client-id <client_id> --auth-id <authId> \
    --verifier <verifier> --token-file token.txt
```

The token is memory/session-scoped: keep it in a private temp file, never commit it
or print it. `POST /mcp` with `Authorization: Bearer <token>`.

## 6. MCP essentials

- `tools/list` -> list tools (e.g. `project_info`, `get_errors`, `execute_code`).
- `tools/call` `{"name":"execute_code","arguments":{"code":"..."}}` runs Python in
  the loaded TouchDesigner project. Responses may be SSE; take the last `data:` line.

Keep TDMCP loopback-only and authenticated; do not enable LAN scope.
