# Windows VM runbook

Step-by-step procedure for the **size/structure** workflow against a TouchDesigner project on a
Windows VM. The **startup/cold-load** workflow is manual and lives in
[STARTUP_COLD_LOAD.md](STARTUP_COLD_LOAD.md); size and startup are separate tracks, and startup
gains require a cold-load measurement.

Record the target project's identity before starting: upstream commit, `.toe` filename, bytes and
SHA-256.

## 0. Baseline refresh

1. Check the target project's workstream guide and upstream baseline (`upstream/BASELINE.json`).
   If a newer build exists, stop and refresh the baseline, the size
   gate (at least 10% below the current build) and the root-build inventory before any experiment.
2. Resolve the latest upstream/mirror commit and `.toe` bytes/SHA-256; record them with the
   TouchDesigner/TDMCP versions and VM CPU/RAM/display adapter.
3. Verify the guest checkout is at the same commit and the `.toe` hash matches.
4. Load the project in TouchDesigner (leave the source `.toe` untouched).
   - Expect a long cold load if a large GLSL shader compiles (~60 min on this VM; measured
     builds 1078/1086/1093: first HTTP 200 at +59–66 min, after the port binds at ~+1 min);
     port 13316 may bind early and a single HTTP 200 can occur mid-compile.
   - **Readiness = repeated HTTP 200s at least 60 s apart** (four consecutive 15 s samples).
   - While the project runs, CPU keeps climbing (~12 FPS software GL). CPU-settle is not a load signal.
5. Get a TDMCP token (enable MCP per `TDMCP_SETUP.md`, then see `TDMCP_OAUTH.md`).

## 1. Analyze (read-only)

Host-side (uses the VM guest agent; no host network needed in the guest):

```bash
python scripts/td_perf_vm_pipeline.py --token-file token.txt --mode analyze --min-bytes 250000
```

Or inside TouchDesigner (Textport / DAT):

```python
exec(open(r"C:/temp/td_perf/td_perf_analyze.py", encoding="utf-8").read(), globals())
print(json.dumps(analyze_project(min_bytes=250000), indent=1))
```

Save the JSON as evidence. It lists embedded DAT sizes, externalization candidates and
component storage entries (sanitized, no raw text).

## 2. Offline inventory (optional, no TD)

Copy the `.toe` to a temp folder, run
`"C:\Program Files\Derivative\TouchDesigner\bin\toeexpand.exe" "<copy>.toe"`, then:

```bash
python scripts/toe_inventory.py /path/to/<copy>.toe.dir --min-bytes 1000000
```

Checks the `.parm` files for `file` / `syncfile` / `loadonstart` and lists the biggest
`.text` and `.n` payloads.

## 3. Optimize into a new candidate

Name candidates branch-locally as `perf<build>_candidate_NN_<change>.toe` (the example below is a
placeholder path). Never overwrite the live `.toe`.

```bash
python scripts/td_perf_vm_pipeline.py --token-file token.txt --mode optimize \
  --save-path 'D:/perf/candidate_01_external.toe' \
  --min-bytes 1000000
```

The in-TD script:

1. counts plain/text DATs with inline UTF-8 text >= `min_text_bytes` and GLSL-language DATs
   >= `shader_min_bytes` (file-bound and excluded paths skipped);
2. externalizes large COMP storage blobs (bytes or lists of bytes) >= `storage_min_bytes` to
   `code/embedded_assets/` with one `manifest.json` keyed by `<comp path>|<key>`, removes each
   verified storage key, and prepends a generated `_tdperf_fetch` fallback helper to DATs under
   the affected components (or naming an externalized key), rewriting their `parent().fetch(...)`
   calls (compile-checked);
3. writes each text DAT's exact text to `<project folder>/code/embedded_text/<name>.txt` and sets
   `file`, `syncfile=off`, `loadonstart=on`, clears inline text;
4. does the same for GLSL shader DATs into `code/embedded_shaders/` (externalization only — it
   does not defer shader compilation, which still happens when the op cooks);
5. with `--prune-backups`, removes storage keys matching the default backup regex only when the
   key name does not appear in any DAT text; legacy `--prune-regex` is now reference-checked too;
6. saves to the new path (must be in the loaded project folder directory; refuses to overwrite the
   source `.toe`; verifies `project.save` returned true and the file changed);
7. pulses `loadonstartpulse` and verifies live text/shader hashes match the originals.

Use `--dry-run` (pipeline) or `dry_run=True` to preview storage/patch/prune plans with no
writes, no removals and no save. The loaded session is mutated in place; run on a disposable
project copy if a clean restore matters.

The ladder order (text → GLSL shader source → storage blobs + fallback patches → reference-checked
backup keys) is described in [SKILL.md](../SKILL.md#externalization-ladder-sizestructure). Shader
source externalization is **size-only**; see [SHADER_STORAGE.md](SHADER_STORAGE.md) for the
verified technique and the compile-time options that remain unverified.

Run `python3 tests/test_optimize_offline.py` for the offline pipeline test.

Review the returned JSON: `saved.bytes`, `saved.sha256`, `saved.delta_bytes`,
`externalized[].restored`, and any `error` fields.

Optional conservative storage pruning is off by default. Only remove keys proven
unreferenced (check the export, `code/` and TDMCP references first; zero connections does
not mean unused), then pass a narrow key regex:

```bash
python scripts/td_perf_vm_pipeline.py --token-file token.txt --mode optimize \
  --save-path 'D:/perf/candidate_02_prune.toe' \
  --prune-regex '^backup_'
```

Never prune `/project1/tdmcp` infrastructure or user/runtime state.

## 4. Verify

- Size gate: candidate <= 90% of baseline bytes (at least 10% smaller).
- Hash/restore: every `externalized[].restored` true with matching sha16 after
  `loadonstartpulse` (build-1093 reference: text 5/5, shaders 2/2); every storage
  `removed` true and a live `_tdperf_fetch` call returns the exact original bytes/list
  (build-1093: `fetch('playa_blobflix_v1')` → None, fallback → exact 4,416,184 B).
- Companion files: the candidate `.toe` **must stay with the repository tree** and its
  project-relative files (`code/embedded_text/`, `code/embedded_shaders/`,
  `code/embedded_assets/` + `manifest.json`). If a file or the manifest is missing, the DAT
  loads empty or the fetch falls back to the caller default. Verify file hashes after every copy
  to a fresh folder/VM.
- `toeexpand` the candidate (on a copy) and confirm externalized `.text` files are stubs
  (references) and the external files exist at the relative paths.
- Cold-load the candidate at least twice on the same VM; record launch, nodes complete,
  first HTTP 200 and stable readiness separately; compare errors/warnings with the baseline.
  Readiness = repeated TDMCP HTTP 200s at least 60 s apart (or `project_info` twice at least
  60 s apart); a bound port or one 200 is not ready. Follow
  [STARTUP_COLD_LOAD.md](STARTUP_COLD_LOAD.md) for the cold-load procedure.
- Run the project smoke matrix; revert on any regression.

### Error reconciliation on candidate cold load

- Use one fixed `get_errors` method and compare **categories**: missing-file, module
  compilation, expression/type errors, warnings. Counts from earlier sessions are not
  like-for-like (blob_dobbs baseline/diagnostic passes reported 51, 53, 59 and 57 items across
  methods/builds).
- Reference candidate cold load (build-1093 optimized, first run): 57 items = 48 with error text
  + 8 warnings; 37 missing-file, 8 module-compilation, 1 TypeError, 1 tdError, 1 other;
  0 items in the target Stillpoint subtree. The 8 `/project1/container_new_year_2027`
  `No module named 'event'` errors from `code/NewYear2027/scene.py` were a new
  candidate-cold-load finding and were recorded, not hidden.
- Do not hide errors by editing runtime state or deleting references without owner approval.

## 5. Branch + report

Create a branch from the mirror baseline (e.g. `perf/<version>-optimized`) and include:

- the optimized `.toe` (e.g. `<project>-optimized.toe`);
- the project-relative external files the `.toe` now references (e.g. `code/embedded_text/*.txt`);
- a `docs/` report: baseline identity, each optimization step, what changed, before/after
  bytes/hashes, verification gates run/not run, open risks.

Push the branch to the mirror only; no PR, no `main` merge and no force-push without owner
approval. Keep evidence sanitized (hashes, sizes, counts, timings, operator paths, error
categories only; no secrets, local paths, raw DAT text or private data).

## 6. Startup/cold-load workflow

When the goal is cold-load time instead of size, stop here and use
[STARTUP_COLD_LOAD.md](STARTUP_COLD_LOAD.md): watch the running session through the guest agent,
cold-load a disposable copy with the project's large shader files stubbed,
attribute the compile cost per operator, then stop hidden renderer cooks or make the shader
cheaper to compile. The stub copy is a probe only — never a candidate or capture source.

## Safety gates

- Only the developer Windows/TouchDesigner session edits or saves a `.toe`; Linux agents stay
  read-only.
- One experiment at a time; checkpoint commit, change one thing, measure, keep or revert.
- Restarts (stop TouchDesigner, reopen a `.toe`, change VM CPU/RAM) need owner approval.
- Never decode the `.toe`; preserve user state, save slots, runtime DBs, transcripts, untracked
  files, `toe-archive/` and all root builds.
- Keep TDMCP local and authenticated; no LAN scope, no auto-accepted deletions.

## Troubleshooting

- **TDMCP HTTP times out after port bind**: still compiling. Wait for repeated 200s.
- **`execute_code` times out**: a full traversal that reads all DAT text can stall the
  main thread for minutes; narrow the scan (`min_bytes`) and retry with a larger curl timeout.
- **Saved `.toe` did not shrink**: inline text was not empty at save time. Clear
  `dat.text = ""` immediately before `project.save(...)` and reload after.
- **Text mismatch after reload**: check `syncfile`/`loadonstart` parameters and the
  relative file path resolves from the project folder.
- **Optimized candidate loads with empty text/shader DAT or default blobs**: companion files are
  missing/renamed relative to the `.toe`; restore the full project tree (positions relative to
  `project.folder`) and re-check hashes.
- **Shader externalization did not change startup**: expected — it only removes source bytes from
  the `.toe`; TouchDesigner still compiles the shader when the op cooks. Use the startup guide.
- **`syncfile on` overwrote or can overwrite the external file**: the optimizer sets
  `syncfile=off` deliberately; do not leave a session writing DAT text back to the canonical
  file. Re-verify hashes after any live edit.
- **Storage fallback returns caller default**: check manifest key `<comp path>|<key>`, the
  removed key is absent, and the caller was patched **before** key removal; the helper checks
  storage first, then the manifest/files, preserving args/default/search semantics.
