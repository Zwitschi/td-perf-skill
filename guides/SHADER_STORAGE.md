# Shader storage and loading in TouchDesigner

How can shaders be stored separately from the `.toe` and loaded into the project? This guide
separates what has been **verified in real TouchDesigner runs** from **suggested/unverified**
options, especially for compile time and startup.

**Verified on:** blob_dobbs 12.15.1093 (TD 2025.33550, Windows VM); see
[`blob_dobbs_web` docs/FINDINGS.md §9 and docs/PERFORMANCE_OPTIMIZATION_20270101_BUILD1093.md](https://git.allucanget.biz/blob-team/blob_dobbs_web).
Numbers below are from that work and the build-1078/1086 stub probes.

## Short answer

1. **Source externalization (verified, size only).** Store the GLSL source in a tracked,
   project-relative file (for example `code/embedded_shaders/<name>.glsl`), bind the GLSL DAT to
   it with `file=<relative path>`, `syncfile=off`, `loadonstart=on`, clear the inline DAT text,
   and save. TouchDesigner reads the file at project load; the **shader still compiles when the
   operator cooks**.
2. **Existing bound shader files (verified).** A GLSL DAT already bound with `syncfile on` (for
   example `code/PlayaLights/video_car_lights_*.glsl`) is read from disk at load too. That is why
   the stub-shader cold-load probe works on a disposable copy without editing the `.toe`.
3. **Compile time / startup (not fixed by storage).** Storing source separately does **not**
   defer, cache or shorten compilation. On builds 1078, 1086 and 1093 the compile of the large
   Video Car shader dominates cold load (about **60 minutes** untouched versus **1–3 minutes**
   with the shader stubbed). See `guides/STARTUP_COLD_LOAD.md` for the startup track.

## Verified facts from operations

| Fact | Evidence |
| --- | --- |
| GLSL DAT externalization is the same file mechanic as text DATs (`file` + `syncfile=off` + `loadonstart=on`, inline cleared). | build-1093 report: 2 GLSL DATs externalized (452,080 B: `playa_broadcast_pixel` 393,037 B, `glsl_autopilot_pixel` 59,043 B) to `code/embedded_shaders/`; both restored 2/2 with matching sha16 after `loadonstartpulse`. |
| It reduces saved `.toe` bytes (source no longer embedded). | build-1093 candidate 69,023,244 B → 15,024,826 B (−78.2%) including text/shader/storage/prune work. |
| It does **not** defer shader compilation. | build-1093 candidate cold load reached first TDMCP HTTP 200 at +62 min 24 s and stable readiness at +64 min 44 s, close to the +59 min 29 s / +60 min 14 s baseline of the same build (shader compile track). |
| Shader source length is not the bottleneck. | Offline GLSL front end ~0.3–0.5 s, optimizer ~50–55 s; TD cold load ~60 min. Stub probe (wrap source in `#if 0` + stub `main()`) cuts load to ~1–3 min on a disposable copy. |
| `syncfile on` can write the DAT text back to the file. | Treat open/bound DATs carefully: do not leave a session writing back over the canonical file; the skill's externalization sets `syncfile=off` and restores via `loadonstartpulse`. |

## Procedure: separate GLSL source storage (verified)

Use this when the goal is saved size, versioned shader source, and easier review — not startup.

1. Confirm the DAT's language is GLSL (`language` starts with `glsl`) and it is **not** already
   file-bound. File-bound DATs point to existing tracked source; do not overwrite them here.
2. Record baseline: DAT path, inline bytes, sha16, language, `file`/`syncfile`/`loadonstart`.
   `td_perf_analyze.py` lists them in `dat_map` (GLSL candidate threshold default 50,000 B).
3. In `td_perf_optimize.py::optimize_project()` (or manually in the running project), write the
   **exact** DAT text (UTF-8, no newline rewrite) to a unique project-relative file under
   `code/embedded_shaders/<name>.glsl`, set `file`, `syncfile=off`, `loadonstart=on`, clear
   `dat.text`, then save a candidate `.toe` under a new name in the same project folder.
4. Pulse `loadonstartpulse` and verify the DAT text sha16 equals the original (restored 2/2 in
   build-1093). If the DAT is empty after pulse, check the relative path resolves from
   `project.folder`.
5. Keep all external files beside the candidate `.toe` (project-relative tree). A candidate
   without its `code/embedded_shaders/` files loads empty shader DATs and breaks rendering.
6. Cold-load the candidate and compare `get_errors` with the baseline using one fixed method.
   Expect the shader compile time to be unchanged.
7. Do not commit raw DAT text into evidence/web repositories; in the upstream project branch the
   external files are required beside the candidate so it loads (and are kept out of the web
   evidence repo).

Pitfalls:
- **Inline text must be empty at save time.** Merely setting `file` does not shrink the saved
  `.toe`.
- **Language rule:** only GLSL-language DATs are shader candidates. Text DATs use
  `code/embedded_text/`; do not mix.
- **Unique filenames:** two DATs with the same name must not overwrite each other's file.
- **Do not leave `syncfile on` writing back** from an edited live DAT to the canonical file.
- **No startup claim:** externalizing source does not move compile out of startup. Measure cold
  load before claiming anything about startup.

## Compile time and startup: what works and what is unverified

| Option | Status | Notes |
| --- | --- | --- |
| Stub the bound shader files in a **disposable copy** (`#if 0` wrap + stub `main()`) to measure its share of cold load | **Verified probe** | Build 1078: 2 min 55 s / 3 min 08 s vs 65 min 55 s; build 1086: 1 min 03 s vs 61 min 14 s; build 1093 baseline ~59–60 min. Expect black shader output and preview errors. **Never** use the stub copy as a candidate or for captures; confirm the bound file was actually stubbed. |
| Stop hidden renderers cooking at startup (gate cooks on page open) | **Method verified as a direction; startup gain not yet measured end-to-end** | Moves the compile to the first page open; needs owner-accepted delay or loading state. Check preview/recording/phone/camera pages that read renderers. |
| Split the large shader by location so each scene compiles only needed code | **Suggested (pattern exists: Arzon Medical separate renderer)** | Move one location at a time; compare fixed-camera frames; any visible difference is a regression. |
| Reduce generated shader code (large inlined functions, repeated scene evaluation, unreachable branches) | **Suggested; offline evidence says source minification is unlikely to help** | Front end/optimizer times are seconds, TD compile is ~1 h; target compile complexity, not characters. |
| Precompiled/binary shader cache or engine-level shader serialization | **Unverified** | Depends on the TouchDesigner version and GLSL pipeline; check TD documentation and test on a disposable copy. Not implemented by this skill. |
| Lazy source loading (load the shader file only on first cook) | **Unverified / not the bottleneck** | `loadonstart=on` reads source at load; compile still runs at first cook. Any gain would be small; measure before keeping. |
| Multiple operators share the same shader text (main render, preview, broadcast) | **Verified attack surface** | Restore/measure one operator at a time to attribute the cook cost; build-1093/1078 showed one operator cook ~285–356 s, only part of the ~28 min difference. |

## Practical rules

- Keep shader source in tracked project-relative files so the repository tree is the source of
  truth; bind with the project's `syncfile` policy.
- For size work use the skill's pipeline; for startup work use `guides/STARTUP_COLD_LOAD.md` and
  cold-load measurements. Size and startup are separate gates.
- Keep evidence sanitized: hashes, sizes, counts, operator paths, error categories only.
- Never decode the `.toe`; use DAT exports, `toeexpand` on a temporary copy, or read-only TDMCP.
