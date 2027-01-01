---
name: td-perf-skill
description: Use when optimizing a TouchDesigner (TD) .toe project on Windows or a Windows VM for saved file size/structure (analyze, externalize, prune, save, verify, report) or for startup/cold-load time (baseline refresh, guest-agent observation, stub-shader cold-load probe, operator attribution, shader compile cost, startup probes).
---

# td-perf-skill

Instructions and scripts for TouchDesigner (TD) performance work, split into two
separate tracks:

- **Size/structure workflow** (scripts): `analyze → externalize → prune → save → verify → report`.
- **Startup/cold-load workflow** (manual procedure per the canonical guide, see
  `guides/STARTUP_COLD_LOAD.md`): observe the running session, cold-load disposable copies with
  stubbed project shaders, attribute the compile cost, then reduce it.

## Choose the workflow

- **Size/structure goal** — saved `.toe` at least 10% smaller, large embedded DAT text moved to
  project-relative files, safe storage/duplicate cleanup. Use the scripts in `scripts/`.
- **Startup goal** — shorter cold load / time to usable TDMCP readiness. Use the startup workflow.
  The first suspect is the compile of the project's large GLSL shader, not file size.
- **Both** — treat them as independent tracks with separate measurements and one experiment at a
  time. Never claim startup gains from size reduction without a cold-load measurement: a large
  size cut once changed cold load by only a few seconds.
  A startup-only candidate may miss the size gate while being tested, but the final candidate must
  pass both gates.

## Prerequisites

- TouchDesigner 2025.x on Windows with the project loaded; record the exact baseline hash first.
- Python 3 inside TouchDesigner (built-in) for the in-TD scripts; scripts use stdlib only.
- For guest/VM runs: QEMU guest agent (`virsh qemu-agent-command`) and the native TDMCP webserver
  on guest loopback port 13316 (OAuth consent on first call, see `guides/TDMCP_OAUTH.md`).
- For `toeexpand` inventories: `%TD_BIN%\toeexpand.exe` and a temporary copy of the `.toe`.

## Baseline refresh rule (first step for both workflows)

1. Check the target project's workstream guide and upstream baseline for a newer build before any
   experiment (upstream performance guide and `upstream/BASELINE.json`).
2. If a newer build exists, stop and refresh the baseline, the size gate (at least 10% below the
   current build's saved `.toe`) and the root-build inventory first.
3. Record upstream commit, `.toe` filename, bytes and SHA-256, TouchDesigner and TDMCP versions,
   VM CPU/RAM/display adapter, and the root-build list. Never reuse an older build's hashes, sizes
   or timings as current facts.

## Externalization ladder (size/structure)

Apply the ladder in order; each rung is independent, measured on its own candidate, and must be
verified by hash/restore before keeping. Exact script defaults are in
`scripts/td_perf_optimize.py` and the runbook.

1. **Large embedded text DATs** (`min_text_bytes`, default 1,000,000; skip `/project1/tdmcp` and
   already file-bound DATs): exact text → `code/embedded_text/<name>.txt`, set
   `file`, `syncfile=off`, `loadonstart=on`, clear inline text. Inline text must be empty at
   save time or the `.toe` does not shrink.
2. **Embedded GLSL shader DATs** (`shader_min_bytes`, default 50,000; language `glsl*` only):
   exact source → `code/embedded_shaders/<name>.glsl`, same `file` + `syncfile=off` +
   `loadonstart=on`, inline cleared. This is **source externalization only**: it removes bytes
   from the `.toe` and does **not** defer or shorten TouchDesigner shader compilation. See
   `guides/SHADER_STORAGE.md`.
3. **COMP storage blobs** (`storage_min_bytes`, default 100,000; bytes or lists of bytes):
   write unique files to `code/embedded_assets/` plus one `manifest.json` keyed by
   `<comp path>|<key>`; remove each storage key and verify it is absent; then inject the generated
   `_tdperf_fetch` fallback helper into DATs under the affected components (or naming an
   externalized key) and rewrite their `parent().fetch(...)` calls (compile-checked, preserve
   defaults/list semantics/ancestor search). Order matters: patch callers **before** removing the
   keys; skip file-bound DATs unless they reference an externalized key; guard against manifest
   conflicts.
4. **Reference-checked backup-key pruning** (`prune_backup_regex` / `--prune-backups`, default
   `^(before_|watch_before_|preDifficulty$|.*_backup$)`): remove a storage key only when its
   name appears in no DAT text corpus. Legacy `--prune-regex` is reference-checked too. Never
   prune `/project1/tdmcp` infrastructure or user/runtime state.

Verified reference run (blob_dobbs 12.15.1093, skill @ 2c93403): 5 text DATs (31,008,963 B) +
2 GLSL DATs (452,080 B) + 6 storage blobs (28,127,551 B) + 11 backup keys (558,308 B) turned
69,023,244 B into 15,024,826 B (−78.2%, gate ≤62,120,919 B); text restored 5/5, shaders 2/2,
live fetch returned the exact 4,416,184 B blob for `playa_blobflix_v1`.

## Size/structure workflow (scripts)

1. **Record the baseline.** Verify the `.toe` bytes/SHA-256, the upstream commit and the project
   name in TouchDesigner (`project_info`). Never optimize the live project in place.
2. **Analyze.** Run `scripts/td_perf_analyze.py::analyze_project()` in the loaded project
   (Textport: `exec(open(r"C:/temp/td_perf/td_perf_analyze.py").read(), globals())` then
   `print(json.dumps(analyze_project()))`). If MCP is available, call it through
   `execute_code`. The result includes `dat_map`: every DAT at or above `map_bytes` (default
   100,000 bytes) with bytes, sha16, language, binding params and candidate flag.
3. **Choose candidates.** Defaults: text DATs ≥1,000,000 bytes of inline text; embedded GLSL
   shader DATs ≥50,000 bytes (`shader_min_bytes`); COMP storage blobs (bytes or lists of bytes)
   ≥100,000 bytes (`storage_min_bytes`). Skip `/project1/tdmcp` infrastructure and bound files.
   Keep the candidate lists in the report. Optional reference-checked backup-key pruning via
   `prune_backup_regex` / pipeline `--prune-backups` (removes keys only when the key name appears
   in no DAT text).
4. **Optimize into a new file.** Run `scripts/td_perf_optimize.py::optimize_project(save_path=...)`
   with an absolute `save_path` different from the source `.toe` (candidate naming:
   `perf<build>_candidate_NN_<change>.toe`). The script:
   - externalizes large text DATs to `code/embedded_text/` (file + loadonstart on, inline cleared);
   - externalizes embedded GLSL shader DATs to `code/embedded_shaders/` (file + syncfile off +
     loadonstart on, inline cleared — same mechanism as text DATs; this removes source from the
     `.toe` but does NOT defer shader compilation, which still happens when the op cooks);
   - externalizes storage blobs to `code/embedded_assets/` with one `manifest.json` keyed by
     `<comp path>|<key>`, removes the storage key (verified), then prepends a generated
     `_tdperf_fetch` fallback helper to DATs under the affected components (or that name an
     externalized key) and rewrites their `parent().fetch(...)` calls to it (compile-checked);
   - optionally prunes reference-checked backup keys;
   - saves, pulses `loadonstartpulse` on externalized text/shader DATs and verifies live hashes.
   `save_path` must be inside the loaded project's folder (relative files resolve there); the
   loaded session is mutated in place, so use a disposable project copy when a clean restore
   matters, and call with `dry_run=True` first to preview storage/patch/prune plans.
   Run `python3 tests/test_optimize_offline.py` for the offline pipeline test.
5. **Verify.** Check the saved size (gate: at least 10% below the recorded baseline), run
   `toeexpand` on a copy to confirm small `.text` stubs and the external files, inspect
   `storage_externalized`, `code_patches` and `pruned_backup_keys`, then cold-load the candidate
   on the same VM (two runs where practical) and run the project's smoke matrix. Cold load must
   follow the readiness rule in the startup workflow.
   - **Hash/restore:** after `optimize_project`, confirm every `externalized[].restored` is true
     with matching sha16 (the script pulses `loadonstartpulse`), every storage `removed` is true,
     and a live `_tdperf_fetch` call returns the exact original bytes/list.
   - **Companion files:** the candidate `.toe` requires its external files at project-relative
     paths (`code/embedded_text/`, `code/embedded_shaders/`, `code/embedded_assets/` including
     `manifest.json`). Missing a file yields an empty DAT or the caller default; never split the
     candidate from its tree. Keep files beside the candidate on the branch and verify their
     hashes after copying.
   - **Candidate cold-load sanity:** check `project_info`/bound DAT hashes and `get_errors` on
     the candidate cold load; compare error categories with the baseline using one fixed method.
     Categorize missing-file vs module-compilation vs other; record new non-regression findings
     separately (e.g. build-1093 candidate: 57 items = 48 errors + 8 warnings; 0 on the target
     Stillpoint subtree; 8 `container_new_year_2027` module-compilation errors from
     `code/NewYear2027/scene.py` `No module named 'event'` recorded as a candidate cold-load
     finding, not hidden).
6. **Report.** Write a sanitized report to the target repository `docs/` folder: each optimization
   step, what changed, before/after sizes, hashes, checks and open caveats. On a mirror branch,
   include the optimized `.toe` and external files so the branch is self-contained.

## Startup/cold-load workflow (manual, per guide)

Detailed commands and tables are in `guides/STARTUP_COLD_LOAD.md`. Work in this order; each result
decides the next step. Readiness always means repeated TDMCP HTTP 200s at least 60 s apart (or
`project_info` twice at least 60 s apart); record launch, nodes complete, first HTTP 200 and stable
readiness separately. Run two cold loads per variant on the same VM settings.

1. **Watch the running session** via the guest agent only (no TDMCP): sample every 60 s total CPU
   time, per-thread CPU, working set, free memory and display adapter/driver. Send one HTTP probe at
   a time with at least 300 s timeout. One thread near 100% suggests serial work; several busy
   threads suggest parallel compilation; no CPU growth suggests a hang.
2. **Cold-load a disposable copy with the project's large shader files stubbed**
   (wrap the existing text in `#if 0 … #endif` and add a stub `main()`). Copy outside the guest
   checkout, confirm the `.toe` SHA-256, and open the copy. Then repeat with the untouched shaders
   in the same folder on the same VM settings. When MCP answers, confirm the bound shader DAT
   file and hash; if the bound file is not one of the stubbed files, the test is invalid. The stub copy is a
   **probe only**: expect black/missing shader output and related preview errors; never use it for captures or as a
   candidate.
   **Measured evidence:** builds 1078/1086 stub copies reached ready in ~1–3 min versus ~61–66 min
   untouched; build 1093 baseline first HTTP 200 at +59 min 29 s and stable readiness +60 min 14 s
   (port bound at +1 min 00 s, HTTP 000 while compiling). The optimized build-1093 candidate
   (source and storage externalized, −78.2%) still took +62 min 24 s to first 200 and +64 min 44 s
   to stable readiness on its first cold load: **expect ~1 h cold loads and do not mistake port
   bind or one 200 for readiness.** Shader source externalization did not defer compilation.
3. **Find which operator pays the compile cost.** Several operators can reuse the same shader
   text (main render, preview, broadcast). Restore the full shader for one operator at a time and
   record its cook time.
4. **Stop hidden renderers cooking at startup.** Find what requests each cook while the page
   is closed, then remove the request or gate it on the page being open. Also check preview/streaming
   code (forced renderer cooks). This moves the compile to the first page open: the owner must
   accept that delay or it must be hidden behind an agreed loading state. Check recording,
   preview, phone and camera pages, which read these renderers from other pages.
5. **Make the shader cheaper to compile.** Split the single shader by location so each scene
   compiles only what it needs (an existing separate location renderer is the pattern). Move one location at a time and
   compare fixed-camera frames; any visible difference is a regression. Shortening or minifying
   the source is unlikely to help (offline front end ~0.3–0.5 s, optimizer ~50–55 s); reduce
   generated code instead (large inlined functions, repeated scene evaluation, unreachable
   branches).
6. **Repair missing startup files.** Missing files are a correctness problem and a small startup
   suspect. Add only owner-cleared files at exact paths with provenance; re-check the missing-file
   list against the current build.

## Safety and approval gates

- Never overwrite the live/source `.toe`; save candidates under branch-local names such as
  `perf<build>_candidate_NN_<change>.toe`.
- One experiment at a time: checkpoint commit, change one thing, measure, keep or revert.
- Only the developer Windows/TouchDesigner session may edit or save a `.toe` (Linux agents stay
  read-only: analysis, read-only measurement, drafting).
- Restarts need owner approval: stopping TouchDesigner, reopening a `.toe`, changing VM CPU or
  memory.
- Work only on a perf branch. No PR, no merge to `main` and no force-push without owner approval.
- Never decode the `.toe` bytes; use TouchDesigner, `toeexpand` on a temporary copy, DAT exports
  or read-only TDMCP.
- Preserve user state and root builds: save slots, runtime DBs, transcripts, untracked files,
  `toe-archive/`; never rotate or delete root builds.
- Keep evidence sanitized: hashes, sizes, counts, timings, operator paths and error categories
  only. No secrets, local paths, private data, raw DAT text or transcripts. In the upstream project
  branch, externalized files are required beside the candidate `.toe` so it loads; keep raw DAT
  text out of web/evidence repositories.
- Do not run media generators or add missing media without rights/provenance review.
- Keep TDMCP local and authenticated: no LAN scope, no auto-accepted deletions; no state-changing
  TDMCP from Linux sessions. Skip `/project1/tdmcp` and other infrastructure operators unless
  explicitly approved.

## Pointers

- Workstream guide: the target project's performance guide (start there and refresh the baseline
  before every experiment), plus its `upstream/BASELINE.json`.
- Setup and auth: `guides/TDMCP_SETUP.md` (TouchDesigner-MCP `.tox` + server) and
  `guides/TDMCP_OAUTH.md` (OAuth-protected `/mcp` endpoint).
- Procedures: `guides/RUNBOOK.md` (size/structure), `guides/SHADER_STORAGE.md` (separate shader
  storage/loading, verified vs suggested compile-time options) and `guides/STARTUP_COLD_LOAD.md`
  (startup/cold-load).
- The scripts cover the size/structure mechanics; the startup probes are manual per the guide
  (guest-agent sampling, disposable copies, MCP HTTP probes). No script performs a cold load or
  stubs shaders.

## Scripts

| File | Runs in | Purpose |
| --- | --- | --- |
| `scripts/td_perf_analyze.py` | TouchDesigner Python | Read-only inventory of embedded DATs, candidates, COMP storage |
| `scripts/td_perf_optimize.py` | TouchDesigner Python | Externalize text DATs, GLSL shader DATs and COMP storage blobs, patch fetch callers, prune reference-checked backup keys + save candidate + hash checks |
| `scripts/toe_inventory.py` | host Python | Offline `toeexpand` directory inventory |
| `scripts/td_perf_client.py` | host Python | TDMCP OAuth + JSON-RPC client (`tools/list`, `tools/call`, `execute_code`) |
| `scripts/td_perf_vm_pipeline.py` | host Python + QEMU guest agent | Copy scripts into a Windows VM and run them through TDMCP |
| `scripts/td_perf_report.py` | host Python | Turn analyze/optimize JSON into the Markdown report |

See `guides/RUNBOOK.md` for the step-by-step Windows VM procedure,
`guides/STARTUP_COLD_LOAD.md` for the startup/cold-load procedure and `guides/TDMCP_OAUTH.md` for
the OAuth consent flow.
