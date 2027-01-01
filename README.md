# td-perf-skill

Agentic skill for programmatic TouchDesigner project performance work, in two separate tracks:

| Track | Method | Start here |
| --- | --- | --- |
| **Size / structure** | Scripted: analyze → externalize text DATs, GLSL shader source, COMP storage blobs with fallback patches, prune reference-checked backup keys → save → verify/restore → report | [guides/RUNBOOK.md](guides/RUNBOOK.md) |
| **Startup / cold-load** | Manual procedure: baseline refresh, guest-agent observation, stub-shader cold-load probe, operator attribution, compile-cost reduction | [guides/STARTUP_COLD_LOAD.md](guides/STARTUP_COLD_LOAD.md) |
| **Shader storage / loading** | How to store GLSL source separately and load it into the project; what it does and does not fix for compile time | [guides/SHADER_STORAGE.md](guides/SHADER_STORAGE.md) |

Size and startup are different problems: never claim startup gains from size reduction without a
cold-load measurement.

The skill drives TouchDesigner through its MCP tool surface (`execute_code`, `project_info`,
`get_errors`, ...). To enable that surface you need the TouchDesigner-MCP component inside the
`.toe` — see **Enable TouchDesigner MCP** below and [guides/TDMCP_SETUP.md](guides/TDMCP_SETUP.md).

## Requirements

- Python 3.9+ for the host-side helpers (standard library only; no `pip install` needed).
- Git.
- TouchDesigner on Windows for real optimization runs (the in-TouchDesigner scripts use TD's
  built-in Python).
- For MCP access: the TouchDesigner-MCP `.tox` component in the project plus its Node/Docker
  server (or a project component that already serves `/mcp`).
- Optional: QEMU guest agent (`virsh qemu-agent-command`) for the VM pipeline helper.

## Install the skill

### OpenClaw

Install directly from this GitHub repository into the current agent's workspace `skills/`
directory:

```bash
openclaw skills install git:Zwitschi/td-perf-skill
```

- Installs as `td-perf-skill` (the `name` in `SKILL.md`) under `<workspace>/skills/td-perf-skill/`.
- Shared install for every agent on the Gateway: add `--global`.
- Target a specific agent workspace: add `--agent <agent-id>`.
- Overwrite an existing copy: add `--force`.

Or clone locally and install the directory:

```bash
git clone https://github.com/Zwitschi/td-perf-skill.git
openclaw skills install ./td-perf-skill
```

Verify the skill is visible and ready:

```bash
openclaw skills list | grep td-perf-skill
openclaw skills info td-perf-skill
openclaw skills check
```

Update a Git-installed copy (not handled by `openclaw skills update`):

```bash
git -C <skill-dir> pull
# or reinstall:
openclaw skills install git:Zwitschi/td-perf-skill --force
```

### Claude Code

Personal skills:

```bash
mkdir -p ~/.claude/skills
git clone https://github.com/Zwitschi/td-perf-skill.git ~/.claude/skills/td-perf-skill
```

Project-scoped:

```bash
git clone https://github.com/Zwitschi/td-perf-skill.git .claude/skills/td-perf-skill
```

### Codex

Codex (CLI, IDE extension, and app) discovers skills from `.agents/skills/` directories — walking
up from the current working directory to the repository root — and from the user scope
`~/.agents/skills/` (and `/etc/codex/skills` system-wide). Folder-based skills keep `SKILL.md` at
the root; symlinked skill folders are followed.

User-level install:

```bash
mkdir -p ~/.agents/skills
git clone https://github.com/Zwitschi/td-perf-skill.git ~/.agents/skills/td-perf-skill
```

Repository-level install (available to everyone working in that repository):

```bash
mkdir -p .agents/skills
git clone https://github.com/Zwitschi/td-perf-skill.git .agents/skills/td-perf-skill
```

Or add it as a repository submodule:

```bash
git submodule add https://github.com/Zwitschi/td-perf-skill.git .agents/skills/td-perf-skill
```

If your Codex setup also reads `~/.codex/skills`, symlink it there as well:

```bash
mkdir -p ~/.codex/skills
ln -s ../../.agents/skills/td-perf-skill ~/.codex/skills/td-perf-skill
```

Verify and invoke:

- Codex detects new skills automatically; restart it if the skill does not appear.
- In Codex CLI/IDE run `/skills` or type `$td-perf-skill`, or just describe the task (for
  example, "Use td-perf-skill to analyze this TouchDesigner project").
- To disable without deleting, add to `~/.codex/config.toml`:

```toml
[[skills.config]]
path = "/home/<you>/.agents/skills/td-perf-skill/SKILL.md"
enabled = false
```

Update: `git -C ~/.agents/skills/td-perf-skill pull` (or `git pull` in the repository skill
folder).

### Other agent runtimes

Clone the repository into the runtime's skills directory or symlink it there; `SKILL.md` must
stay at the skill root.

## Enable TouchDesigner MCP

The scripts need an MCP endpoint backed by the running TouchDesigner project. Full steps are in
[guides/TDMCP_SETUP.md](guides/TDMCP_SETUP.md); summary:

1. **Download the TouchDesigner-MCP components** from the
   [8beeeaaat/touchdesigner-mcp](https://github.com/8beeeaaat/touchdesigner-mcp) releases:
   `touchdesigner-mcp-td.zip` (contains `mcp_webserver_base.tox`, `import_modules.py`,
   `modules/`). Extract it to a permanent folder without changing its layout.
2. **Import the `.tox` into your `.toe`**: open the project in TouchDesigner, drag
   `mcp_webserver_base.tox` into the network editor (or right-click → Add Operator), and place it
   at `/project1/mcp_webserver_base`. Check the Textport (Alt+T) for module-load logs, then save
   the `.toe`.
3. **Run the MCP server** from the same project (`npx -y touchdesigner-mcp-server@latest --stdio`,
   or the HTTP/Docker variants in the guide) and point your agent at it.
4. **Verify** with `project_info` (project name + TouchDesigner version).

If your project instead exposes an OAuth-protected `/mcp` endpoint directly (a project-defined
port such as `13316`), follow [guides/TDMCP_OAUTH.md](guides/TDMCP_OAUTH.md) for the token
exchange; `scripts/td_perf_client.py` implements that flow.

## Quick start

Inside the running TouchDesigner project (Textport/DAT, or via MCP `execute_code`):

```python
exec(open(r"C:/temp/td_perf/td_perf_analyze.py", encoding="utf-8").read(), globals())
print(json.dumps(analyze_project(min_bytes=1000000)))
```

`analyze_project` returns `dat_map`: every DAT at or above `map_bytes` (default **100,000** bytes)
with size, sha16, language, binding params and candidate flag — not just the externalization
candidates (`min_bytes`, default 1,000,000). Pass `map_bytes=...` to change the map threshold.

```python
exec(open(r"C:/temp/td_perf/td_perf_optimize.py", encoding="utf-8").read(), globals())
print(json.dumps(optimize_project(save_path=r"D:/perf/candidate_01_external.toe",
                                  prune_backup_regex=r"^(before_|watch_before_|preDifficulty$|.*_backup$)")))
```

`optimize_project` now automates the full set: large text DATs, embedded GLSL shaders
(`code/embedded_shaders/`, file + syncfile off + loadonstart on; externalization only, not
deferred compilation), COMP storage blobs (`code/embedded_assets/` + a `manifest.json`) with a
generated `_tdperf_fetch` fallback helper injected into `parent().fetch(...)` callers, and
reference-checked backup-key pruning. `save_path` must be in the loaded project folder directory (same folder as `project.folder`);
use `dry_run=True` (or pipeline `--dry-run`) for a non-mutating plan first.

Host-side helpers (with a TDMCP token file):

```bash
python scripts/td_perf_vm_pipeline.py --token-file token.txt --mode analyze --min-bytes 250000
python scripts/td_perf_vm_pipeline.py --token-file token.txt --mode optimize \
  --save-path 'D:/perf/candidate_01_external.toe' --min-bytes 1000000
python scripts/toe_inventory.py /path/to/expanded.toe.dir
python scripts/td_perf_report.py --analyze analyze.json --optimize optimize.json
```

## Repository contents

- **[SKILL.md](SKILL.md)** — skill definition: when to use, workflow, safety gates.
- `scripts/td_perf_analyze.py` — in-TouchDesigner read-only analysis (embedded DATs, storage).
- `scripts/td_perf_optimize.py` — in-TouchDesigner externalization + save + hash checks.
- `scripts/toe_inventory.py` — offline `toeexpand` export inventory.
- `scripts/td_perf_client.py` — TDMCP OAuth + JSON-RPC client (stdlib).
- `scripts/td_perf_vm_pipeline.py` — run the in-TD scripts on a Windows VM via QEMU guest agent + MCP.
- `scripts/td_perf_report.py` — Markdown report builder from the JSON results.
- `tests/test_optimize_offline.py` — offline test of the optimization pipeline (fake TD ops).
- [guides/RUNBOOK.md](guides/RUNBOOK.md) — size/structure workflow on a Windows VM.
- [guides/SHADER_STORAGE.md](guides/SHADER_STORAGE.md) — shader source storage/loading, verified vs suggested compile-time options.
- [guides/STARTUP_COLD_LOAD.md](guides/STARTUP_COLD_LOAD.md) — startup/cold-load workflow.
- [guides/TDMCP_SETUP.md](guides/TDMCP_SETUP.md) — TouchDesigner-MCP download and `.tox` install.
- [guides/TDMCP_OAUTH.md](guides/TDMCP_OAUTH.md) — OAuth flow for an OAuth-protected MCP endpoint.

## Quick checks

```bash
python3 -m py_compile scripts/*.py
python3 tests/test_optimize_offline.py
python3 scripts/toe_inventory.py --help
```

## Safety notes

Never overwrite the live/source `.toe`; save candidates under new names, work on a perf branch,
never decode `.toe` bytes, preserve user state and runtime databases, keep MCP endpoints
loopback-only and never commit tokens. See `SKILL.md` for the full gate list.
