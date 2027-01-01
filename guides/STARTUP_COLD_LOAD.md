# Startup and cold-load workflow

Manual procedure for the TouchDesigner startup problem. Use this when the goal is shorter cold
load or faster MCP/TDMCP readiness. For saved file size and structure, use
`guides/RUNBOOK.md` and the scripts instead.

**Authority:** follow the current workstream guide for the target project (see the
[README](../README.md) pointers). Refresh the baseline there before any experiment. The scripts
in this skill do not perform cold loads or stub shaders; this workflow is manual.

**Separate from size.** A large size cut (about 50 MB → 2.5 MB) once changed cold load by only a
few seconds (1,814 s → 1,811 s). Never report a startup gain from size work without a cold-load
measurement. Size and startup are separate tracks; one experiment at a time.

## 0. Baseline refresh (required first)

1. Read the workstream guide and the upstream baseline for the project (upstream `docs/`
   performance guide and `upstream/BASELINE.json`). Check for a newer build.
2. If a newer build exists, stop and refresh before any experiment:
   - baseline table: upstream commit, `.toe` filename, bytes, SHA-256;
   - size gate: at least 10% below the current build's saved `.toe`;
   - root-build inventory;
   - TouchDesigner / MCP versions, VM CPU/RAM/display adapter.
3. Record commit, bytes and SHA-256 in the report. Do not carry an older build's hashes,
   sizes or timings forward as current facts.

**Evidence pattern to re-check on the current build:** on earlier builds, copies with the large
shader family stubbed reached HTTP 200 / readiness in about 1–3 minutes, while untouched copies
took roughly 61–66 minutes to reach the same endpoint.

Measured on 2027-01-01 (TD 2025.33550, Windows VM, 4 vCPU / 16 GiB):

| Build / variant | Shaders | Port bound | First HTTP 200 | Stable readiness |
| --- | --- | ---: | ---: | ---: |
| 1078 baseline | original | — | — | 65 min 55 s (stub 2 min 55 s / 3 min 08 s) |
| 1086 baseline | original | +29 min 06 s | +61 min 14 s | — (stub +1 min 03 s) |
| 1093 source (69,023,244 B) | original | +1 min 00 s | +59 min 29 s | +60 min 14 s |
| 1093 optimized candidate (15,024,826 B, −78.2%) | original (source externalized) | before +36 s | +62 min 24 s | +64 min 44 s |

Takeaways:

- **Patience with ~1 h cold loads.** A cold load can take about an hour after the port binds;
  port bind at ~+1 min and single HTTP 200s mid-compile are not readiness. Use one probe at a time
  with at least 300 s timeout.
- **Size work does not cut startup.** Externalizing text, shader source and storage (−78.2% on
  build 1093) left the cold load on the same ~1 h shader-compile track.
- **Candidate cold-load sanity.** Before starting a long candidate evaluation, verify identity and
  the full companion tree: candidate bytes/SHA-256, guest HEAD, and SHA-256 of every external file
  (build-1093 candidate: 17 companion files — 5 text, 2 shader, 10 PNG assets + `manifest.json`).
  The candidate must stay at project-relative paths in the repo tree; a missing file yields an
  empty DAT or the caller default.
- **Error reconciliation.** Run one fixed `get_errors` call and compare categories against the
  baseline. Build-1093 optimized candidate first cold load: 57 items (48 error text, 8 warnings;
  37 missing-file, 8 module-compilation from `/project1/container_new_year_2027`
  `No module named 'event'` via `code/NewYear2027/scene.py` line 5, 1 TypeError, 1 tdError,
  1 other); target Stillpoint subtree 0 items. Record new non-target findings as observations;
  do not claim parity from a single run.
(Earlier builds 1078/1086 similarly hit ready in 1–3 min with the bound `video_car_lights*.glsl`
files wrapped in `#if 0` plus a stub `main()`: build 1078 2 min 55 s / 3 min 08 s vs 65 min 55 s;
build 1086 1 min 03 s vs 61 min 14 s.)

## Readiness definition

- MCP/TDMCP **ready** = repeated HTTP 200s at least 60 s apart, or `project_info` answering
  twice at least 60 s apart. A bound port or one 200 is **not** ready.
- Record four times separately: **launch**, **nodes complete**, **first HTTP 200**, **stable
  readiness**.
- While the project runs after load, TouchDesigner keeps cooking (software GL ~12 FPS) and CPU
  accumulates linearly. CPU-settle is not a load-complete signal; use the HTTP probe.
- Run **two cold loads per variant** on the same VM settings. A single run cannot prove a small
  gain (two runs on the same setup differed by ~14 minutes).

## 1. Watch the running session (no MCP)

Question: is TouchDesigner working on one thread, or is it stuck?

- Use the guest agent (e.g. `virsh qemu-agent-command`). Sample every 60 s: total CPU time,
  per-thread CPU time, working set, free memory, display adapter and driver version.
- Send **one** HTTP probe at a time and give it at least 300 s. Stacked short probes may queue
  behind the blocked main thread.
- Reading: one thread near 100% suggests serial work; several busy threads suggest parallel
  compilation; no CPU growth across several samples suggests a hang.
- Probe endpoint example (inside the guest):
  `curl.exe -s -o NUL -w "%{http_code}" http://127.0.0.1:13316/.well-known/oauth-authorization-server`
  (port is project-defined; 13316 is an example used by some setups).

## 2. Cold load with a stub shader (experiment 2)

Question: do the project's large shaders cause the long load?

This works without editing the `.toe` when the shader DATs are bound with `syncfile on`, because
TouchDesigner reads the files from disk at load.

1. Get owner approval to stop the current session.
2. Copy the project to a disposable folder outside the guest checkout. Confirm the `.toe`
   SHA-256 is unchanged.
3. In the copy only, wrap the large shader files (the `.glsl` files bound to the shader DATs;
   typically a family of variants) like this:

   ```glsl
   #if 0
   // ...existing shader text, unchanged...
   #endif
   out vec4 fragColor;
   void main() { fragColor = TDOutputSwizzle(vec4(0.0, 0.0, 0.0, 1.0)); }
   ```

4. Open the copied `.toe` and record the four startup times. Repeat once.
5. Repeat with the untouched shaders in the same folder on the same VM settings.
6. When MCP answers, confirm the bound shader DAT file and hash (use `toeexpand` on a temporary
   copy or read-only MCP). If the bound file is not one of the stubbed files, the test is
   invalid.

Interpretation:

| Result | Meaning | Next |
| --- | --- | --- |
| Stub load drops to a few minutes | The shader path causes most of the delay | Experiment 3 |
| Stub load still tens of minutes | The shader is not the main cause on this build | Profile by phase; workstreams (b)/(f) |
| Between the two | More than one cause | Experiment 3, then profile the rest |

**Probe only.** The wrapped form passed an offline SPIR-V compile, not a TouchDesigner compile.
Expect black/missing shader output and related preview errors (some preview code builds shaders
from slices of this text). **Never use the stub copy for parity captures or as a candidate.**
If it loads quickly, the stub copy can support operator inventory and binding checks.

## 3. Find which operator pays the cost

Several operators can reuse the same shader text (the main render, preview and broadcast users).
Restore the full shader for one operator at a time and record its cook time. Earlier measurements
showed one operator cook taking about 285–356 s, only part of the roughly 28-minute difference;
the rest is unexplained. This step needs MCP (or a developer session) and a restart.

## 4. Stop hidden renderers cooking at startup

- Find what requests each cook while its page is closed, then remove that request or gate it on
  the page being open.
- Also check preview/streaming code: it can force-cook renderers (a 3–4 minute stall was once
  observed there).
- This **moves** the compile to the first time the page opens. The owner must accept that delay
  or it must be hidden behind an agreed loading state.
- Check recording, preview, phone and camera pages, which read these renderers from other pages.

## 5. Make the shader cheaper to compile

- Split the single shader by location so each scene compiles only what it needs. If some
  locations already use a separate renderer, that is the pattern to follow.
- Move one location at a time and compare fixed-camera frames with the original; any visible
  difference is a regression.
- Offline, the front end took about 0.3–0.5 s and the optimizer about 50–55 s. Shortening or
  minifying the source is therefore unlikely to help. Reduce the generated code instead: large
  inlined functions, repeated scene evaluation and unreachable branches.

## 6. Repair missing startup files

Missing files are a correctness problem and a small startup suspect (the 71–102 s loads had
40–41 missing-file errors). Add only owner-cleared files at exact paths with provenance and
rights review; never run media generators or add missing media without approval, and never hide
errors by editing runtime state.

## Report and branches

- Write a sanitized dated report with baseline identity, each run's launch / nodes complete /
  first HTTP 200 / stable readiness times, CPU/memory observations, binding confirmation and
  open caveats.
- Evidence reports live in your evidence repository's `reports/` folder; work on a perf branch
  only.
- No PR, merge to `main` or force-push without owner approval. Do not rotate or delete root
  builds; preserve user state and untracked files.

## Safety and approval gates

- Never overwrite the live `.toe`; save candidates as
  `perf<build>_candidate_NN_<change>.toe`.
- Only the developer Windows/TouchDesigner session edits or saves a `.toe`; Linux agents are
  read-only.
- Restarts — stopping TouchDesigner, reopening a `.toe`, changing VM CPU or memory — need owner
  approval.
- Never decode the `.toe`; keep evidence sanitized; no secrets, local paths or private data.
- Keep MCP endpoints loopback-only and authenticated: no LAN scope, no auto-accepted deletions.

## Related guides

- [TouchDesigner MCP setup](TDMCP_SETUP.md)
- [TDMCP OAuth flow](TDMCP_OAUTH.md)
- [Windows VM runbook](RUNBOOK.md)
