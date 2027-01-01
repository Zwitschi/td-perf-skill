# TouchDesigner MCP setup

This skill talks to a running TouchDesigner project through the MCP tool surface
(`execute_code`, `project_info`, `get_errors`, ...). There are two ways to get that surface:

1. **TouchDesigner-MCP** (community project, works on any recent TouchDesigner):
   <https://github.com/8beeeaaat/touchdesigner-mcp> — a `.tox` component inside the `.toe`
   plus a Node/Docker MCP server.
2. **A project component that serves `/mcp` directly** (OAuth-protected HTTP MCP on a
   project-defined port, e.g. `13316`). The client in `scripts/td_perf_client.py` and the
   OAuth flow in `TDMCP_OAUTH.md` cover that setup.

If your project already has an MCP server answering on a port, skip to
[TDMCP_OAUTH.md](TDMCP_OAUTH.md). Otherwise install TouchDesigner-MCP first.

## Install TouchDesigner-MCP

### 1. Download the TouchDesigner components

From the latest release of <https://github.com/8beeeaaat/touchdesigner-mcp>:

- `touchdesigner-mcp-td.zip` (direct download):
  <https://github.com/8beeeaaat/touchdesigner-mcp/releases/latest/download/touchdesigner-mcp-td.zip>

Extract it to a permanent folder, for example `C:\Tools\touchdesigner-mcp-td\`, keeping the
layout:

```text
touchdesigner-mcp-td/
├── import_modules.py      # module loader
├── mcp_webserver_base.tox # TouchDesigner component
└── modules/               # Python modules (relative paths from the .tox)
```

Do not rename or move files inside this folder: `mcp_webserver_base.tox` references
`modules/` by relative path.

### 2. Import the `.tox` into the `.toe`

1. Start TouchDesigner and open your project `.toe`.
2. Import `mcp_webserver_base.tox` into the project network: drag the `.tox` file into the
   network editor (or right-click → *Add Operator* → load component from file) and place it
   at `/project1/mcp_webserver_base` (or another project path).
3. The import runs `import_modules.py` and loads the server modules. Open the Textport
   (`Alt+T`, or *Dialogs → Textport*) and check the boot logs for errors.
4. Check the Web Server DAT inside the component: its port defaults to `9981` (set it to
   whatever your MCP server points at; see the project's README for current defaults).
5. Save the `.toe` (`Ctrl+S` / *File → Save*) so the component is stored in the project.

### 3. Start the MCP server/bridge

Pick the method that matches your agent client (all require the `.tox` from step 2):

- **npx (stdio)** for stdio-only clients:
  ```json
  {
    "mcpServers": {
      "touchdesigner": {
        "command": "npx",
        "args": ["-y", "touchdesigner-mcp-server@latest", "--stdio"]
      }
    }
  }
  ```
- **npx (HTTP MCP)** for HTTP clients / remote sessions:
  ```bash
  npx -y touchdesigner-mcp-server@latest \
    --mcp-http-port=6280 --mcp-http-host=0.0.0.0 \
    --host=http://127.0.0.1 --port=9981
  ```
  `--host/--port` point at the TouchDesigner Web Server DAT; `--mcp-http-port` is the
  MCP endpoint your agent connects to.
- **Docker**:
  ```bash
  git clone https://github.com/8beeeaaat/touchdesigner-mcp.git
  cd touchdesigner-mcp
  cp dotenv .env
  make build
  docker-compose up -d
  ```
  (On Windows use drive-letter paths for compose files.)
- **Claude Desktop**: install the MCP bundle from the same release page.

### 4. Verify

- The Textport shows the component and modules loaded without errors.
- The server logs show a connection to the TouchDesigner web server port.
- Call a simple tool such as `project_info` from the agent and confirm it returns the loaded
  project name and TouchDesigner version.

## Notes

- Ports are project-defined. If the component uses another port, update `--port` (server
  side) and any probe URLs/scripts accordingly.
- If you upgrade the `.tox`, replace the whole extracted folder and re-import the component;
  component and server versions are separate axes and mismatches show compatibility
  warnings.
- For the OAuth-protected direct `/mcp` endpoint, see [TDMCP_OAUTH.md](TDMCP_OAUTH.md).
- Keep MCP endpoints loopback-only and authenticated; never commit tokens.
