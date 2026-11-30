# WP SO6 — assemble prewarm (`assemble_prewarm_v1`)

Spec: `STAGE_OPTIMIZATION_20261130.md` row 9 / SO6. Flag `story_bible.world_rules.assemble_prewarm_v1` (needs
`assemble_fast_v1`), **default OFF**. Branch `claude/wp-so6-prewarm-679b8d`, not merged. Tip sha: see the end of this file.
Implementer session ran on Sonnet 5.5 (the brief said Opus 5.5); the commit trailer says so.

## What it does

While takes are still arriving, the autopilot calls `muse assemble-prewarm` (CPU only, no sends, no master). It runs
the **same code as the final pass** (`MasterAssembler.assemble_project`, Phase A over the whole current cut), then
normalises only the colour scenes that have no shot still `PENDING`, fills the fast-normalise cache
(`_build_<name>/normalized_clips`) and returns. The final `muse assemble` finds those clips as cache hits and encodes
only the clips whose key changed (normally the last scene) plus loudness/mux. Nothing new is trusted: a prewarmed
clip is used only when the final pass computes the same cache key, so a stale clip cannot be served.

## G-PREWARM — measured on an s3 replay (0 sends, CPU only)

Project: `farmer25_s3` metadata copy, real clips from `projects/farmer25_s3/verified_clips`, 65 clips, 253.2 s film.
Arrival order = clip mtime. Harness is scratch (not committed): key harness (a, b) and a replay that calls the real
CLI at the scene-complete points, then the real final pass (c).

**(a) Which key the master pass uses.** `_fast_norm_cache_key` = sha256 of cache version, ffmpeg version, the ffmpeg
command (inputs replaced by their sha256), `base_vf`, floor, tolerance, gamma, `grade_args`, `vc_shot`, `scene_grade`,
`clip_dur`, raw clip sha, `trim_in`, `add_fade_in`. Deterministic: the same cut twice gives 65/65 equal keys.

**(b) Hit rate of a clip prewarmed earlier.**

| policy | hits at the final pass | why the rest miss |
|---|---|---|
| per take (normalise a clip as its own take passes) | **10 / 65** | the grade is the **scene median** (`grade_args`, `vf`), so any later take in the scene changes it; overlays (tag/card/insert) on 4 clips |
| per colour scene, after its last take, key harness (voice timbre stubbed) | **65 / 65** | n/a (oracle: knows the scene is complete) |
| per colour scene, real replay with the autopilot open-shot rule | **50 / 65 at the final pass** | the 15 clips of the Holden academy day scene were still open at the last checkpoint (take 64 of 65), so they are the "last scene cold" of the spec |

Real replay checkpoints (take number k = takes passed so far; `hits/clips` counts clips of the settled scenes):

| k | settled scenes | clips | cache hits | encoded | wall | phase A | normalise |
|---|---|---|---|---|---|---|---|
| 35 | 1 | 10 | 0 | 10 | 67.7 s | 12.6 s | 48.1 s |
| 46 | 2 | 14 | 4 | 10 | 67.4 s | 10.8 s | 48.5 s |
| 56 | 3 | 34 | 14 | 20 | 122.5 s | 12.0 s | 102.5 s |
| 63 | 4 | 39 | 34 | 5 | 56.2 s | 11.9 s | 36.8 s |
| 64 | 5 | 50 | 39 | 11 | 72.8 s | 10.0 s | 54.6 s |

Total prewarm encodes 56 + 15 cold at the final = 71 > 65 clips: **6 clips (the k=35→46 step) were encoded twice.**
Cause (by elimination, not re-measured with real audio): the key harness with timbre stubbed gives 10/10 hits for those
same clips between k=35 and k=46, so the changed input is the **voice timbre lock** — the profile of a voice character
comes from that character's *first shot in the current cut* (`_fast_phase_a_finish`), and an earlier-in-story shot that
arrives later (arrival order ≠ story order) changes the matched dialogue wav of every later shot of that voice. This is
a cross-scene dependency that cannot be removed without changing the timbre rule; it costs a re-encode, never a wrong
reuse. Phase A over the whole cut is paid once per kick (10–13 s on s3, plus colour stats 0.6 s).

**(c) Final-pass wall, cold vs prewarmed (same machine, same code, nothing else running):**

| | wall | normalise | loudness_mux | other | cache hits |
|---|---|---|---|---|---|
| cold (no prewarm, `assemble_fast_v1` only) | **403.9 s** | 286.7 s | 75.6 s | 41.6 s | 0 / 65 |
| after prewarm | **201.4 s** | 79.0 s (15 clips cold) | 75.9 s | 46.5 s | 50 / 65 |

Final master: duration 253.23 s, −16.7 LUFS, −2.2 dBFS in both runs. The remaining tail is the last scene cold plus
loudness/mux 76 s (now 38 % of the final pass, the next lever, out of scope here). The prewarm kicks themselves cost
≈ 390 s of CPU in this replay, spread over the arrival window; they run in the background while Muse generates.
Honest limit: the replay ran the checkpoints back to back, so the overlap with generation is modelled, not measured.

Not measured: sensitivity of the hit rate to re-picks that move a scene median (covered as a unit test: a changed
take misses and the untouched scene still hits).

## Decisions and why

1. **Prewarm per settled colour scene, not per take** — per take hits 10/65 (scene median in the key).
2. **Same code path, not a re-implementation of the key.** `assemble_project(prewarm_open_shots=[...])` runs Phase A
   exactly as the final does (including `qc_reports` trim windows and gate effects), then Phase B for settled scenes and
   returns before any prune/loudness/mux. A hand-built key could drift from the final's key.
3. **A scene is settled when none of its shots is `PENDING`** (open-shot set from the autopilot), because a pure
   manifest rule never completes the two scenes that have clip-less shots (39 clips).
4. **One writer per build dir:** an OS file lock (`assemble_prewarm.lock`). A prewarm never waits (it yields:
   `skipped: build_dir_locked`); the final pass waits up to 1800 s for a running prewarm and **raises** if the lock is
   still held (never proceeds without it). After a wait it also checks every clip of its cut still exists.
5. **Atomic clips:** with the flag ON every normalise encode writes `norm_X.<pid>.tmp.mp4` then `os.replace`; the
   sidecar is written last by the existing code. A reader sees the old clip or the whole new one, never half a file.
   After the encode the raw clip is re-hashed against the sha in the key; a mismatch (re-pick while ffmpeg ran) raises
   before `os.replace`, so the output is never published under the old key. A clip whose luma could not be measured
   (`y=None`) gets no sidecar in prewarm mode (the final would otherwise hit with `y=None` and drop `EXPOSURE_LOW`).
6. **Flag OFF = old path.** No lock file, no `.tmp.mp4` command, `prewarm_open_shots` returns `skipped: flag_off`.
7. **Hook** `Ctx._kick_assemble_prewarm` after each round's verdicts: background daemon thread, one at a time, only
   when (passed set, open set) changed, only with at least one PASS take, never when the lane is stopped, never raises
   (a failed `Thread.start()` is swallowed too). `seq_decode_v1` and `qc_key_content_v1` are not promoted.
8. **No outside calls from a prewarm.** A cut containing a `HYBRID_VO` shot with `voiceover_text` (edge-tts) or a
   character with `voice_converter_cmd` makes the whole prewarm return `skipped: external_audio_provider` before any
   audio work; the final pass handles those as before. A converter that exits 0 without writing can no longer hand back
   an earlier run's `dlg_matched_*.wav` (fast path unlinks it first).
9. **Direct CLI with the flag OFF** reads nothing and creates nothing (`skipped: flag_off`); no audit = `skipped: no_audit`.

## Files

- `src/muse_studio/core/master_assembler.py` — lock helper, atomic encode, `_prewarm_report`, `assemble_project`
  `prewarm_open_shots` mode, `_fast_normalise(atomic=...)`.
- `src/muse_studio/cli.py` — `assemble-prewarm` command (shares `_assemble` with `assemble`).
- `src/film_pipeline/agentic/lane_autopilot.py` — `_assemble_prewarm_on`, `_kick_assemble_prewarm`, call in `after_round`.
- `src/muse_studio/tests/test_assemble_prewarm.py` — 29 tests (below).

## Invariants and their tests (`test_assemble_prewarm.py`)

| invariant | test |
|---|---|
| master video, loudness, QC warnings, exposure identical ON vs OFF; normalised clip bytes equal | `test_prewarmed_final_equals_unprewarmed_final` |
| only settled scenes are prewarmed | `test_open_shot_keeps_its_scene_waiting` |
| trim change / re-pick / mood-grade change invalidate the clip, untouched scene hits | `test_trim_repick_and_grade_change_invalidate` |
| a late take landing in a prewarmed scene is never served a stale clip | `test_scene_median_change_invalidates_the_whole_scene` |
| lock exclusive; the final waits for a running prewarm | `test_build_lock_is_exclusive_and_final_waits_for_prewarm`, `test_prewarm_yields_to_a_held_build_dir` |
| a reader never sees a half-written clip; no temp left | `test_reader_never_sees_a_half_written_clip`, `test_atomic_encode_cmd_writes_a_tmp_mp4` |
| flag OFF: no lock, no tmp command, prewarm call skipped | `test_flag_off_has_no_lock_tmp_or_prewarm_path`, `test_prewarm_needs_assemble_fast` |
| autopilot: flagged, single flight, debounced, never raises, open-set re-kick, stop, no-PASS, thread start failure | 5 autopilot tests |
| final never proceeds without the lock; a clip vanishing during the wait fails loud | `test_final_refuses_to_go_on_after_the_lock_wait_times_out`, `test_final_fails_loud_when_a_clip_vanishes_while_it_waits` |
| a raw clip re-picked during the encode is never published | `test_a_raw_clip_swapped_during_the_encode_is_not_published` |
| `y=None` is not cached; stale matched wav not reused; no outside service in a prewarm; flag-OFF direct CLI | `test_unmeasured_luma_is_not_cached_by_a_prewarm`, `test_stale_matched_wav_is_not_handed_back_by_a_silent_converter`, `test_prewarm_never_calls_an_outside_audio_service`, `test_direct_prewarm_cli_with_the_flag_off_touches_nothing` |
| exact hook argv through the real CLI fills the cache a plain `assemble <project>` reads | `test_hook_argv_through_the_real_cli_fills_the_cache_the_plain_final_reads` |
| no Muse sends / no Gemini: CPU-only CLI path, R0 guards pass | `tests/test_rule_scope_guards.py`, `tests/test_provider_boundary_*` |
| disk bounded: clips live only under the film's `_build_<name>/normalized_clips`, pruned by the final pass as before | existing prune, unchanged |

## Test commands and results

```
PYTHONPATH=src python -m pytest src/muse_studio/tests/test_assemble_prewarm.py -q   -> 29 passed in 268 s (ffmpeg synthetic clips)
PYTHONPATH=src python -m pytest tests/test_rule_scope_guards.py tests/test_provider_boundary_*.py tests/test_s1_autopilot.py tests/test_ap1_autopilot_fixes.py -q
                                                                              -> 193 passed, 11 xfailed in 23 s
PYTHONPATH=src python -m pytest src/muse_studio/tests/test_assemble_fast.py src/muse_studio/tests/test_seq_decode_v1.py src/muse_studio/tests/test_qc_key_content_v1.py src/muse_studio/tests/test_gap_g9_assemble.py -q
                                                                              -> 57 passed in 135 s (includes seq_decode_v1, qc_key_content_v1 parity: pass)
```

Note: `test_flag_off_matches_golden_commands_and_bytes` starts a child interpreter that needs `PYTHONPATH=src` in a
worktree (it fails with `No module named muse_studio` without it; unrelated to this change, passes with it).
`seq_decode_v1` / `qc_key_content_v1` parity tests pass unchanged (a note only; promotion is out of scope).

## Open defects / follow-ups

- 6 of 65 clips are encoded twice on s3 because the voice-timbre profile follows the first shot per character in the
  current cut (arrival order ≠ story order). A later WP could key the timbre lock by manifest order or by the plan.
- A prewarm kick pays Phase A over the whole cut (≈ 11 s on s3). Debounced on the passed set; still one kick per round.
- The lock covers the final pass end to end (Phase A to mux) when the flag is ON, so two finals on one build dir
  serialise. Intended (one writer per cache entry).
- loudness/mux (76 s) is now the largest tail item.
- The hook cannot know the final's flags: it prewarms the default output (`MASTER_OUTPUT/final_master_1080p.mp4`, build
  dir `_build_final_master_1080p`, default bgm/room-tone/mood/grain/timbre/J-L). A final run with a custom `--output`,
  `--bgm`, `--room-tone`, `--color-mood` or a `--no-*` flag uses another build dir or other keys: 0 hits, harmless.
- Known, accepted: if the 600 s `muse_cmd` timeout kills a prewarm's python on Windows while its Phase A ffmpeg lives
  on, that ffmpeg could still write `audio/dlg_<sid>.wav` after the lock is free. Phase A takes ~10 s on s3, so this
  needs a hung ffmpeg; Phase B is protected (pid tmp names). A scene-review verdict that flips while the final waits for
  the lock is the same class as one flipping during the long final pass (gates run before `assemble_project`).
- Astra (Codex gpt-6.2-astra, read-only), 2 rounds (the cap). Round 1: 12 findings (7 High, 4 Medium, 1 Low), all fixed
  except #4 (documented above). Round 2 (HEAD b4f330e5): 4 High + 2 flag-OFF invariant breaks, all fixed afterwards
  **without a third Codex round** (cap reached; covered by the unit tests below instead):
  1. a clip replaced/rewritten while the final waits for the lock -> (size, mtime_ns) snapshot before the wait, compared
     after it: RuntimeError (`test_final_fails_loud_when_a_clip_is_replaced_while_it_waits`).
  2. A -> B -> A swap during an encode -> the post-encode check also compares (size, mtime_ns) taken before the key hash
     (`test_a_raw_clip_restored_after_a_swap_is_still_caught_by_mtime`). Residual: an A -> B -> A swap that preserves
     mtime inside one encode window is not detectable without encoding from a private copy; judged not worth the copy.
  3. colour stats sampled from a swapped clip were cached under the old sha -> re-hash after sampling, not cached when
     it moved (`test_colour_stats_of_a_clip_swapped_while_sampling_are_not_cached`).
  4. flag switched OFF while a prewarm still runs -> a final pass also takes the lock when `assemble_prewarm.lock`
     already exists in its build dir (never-prewarmed dirs: no lock, unchanged)
     (`test_final_with_the_flag_switched_off_still_honours_a_left_over_lock`).
  5. the `dlg_matched` unlink changed flag-OFF audio -> it now runs only with the prewarm flag ON (`fresh_matches`).
  6. flag-OFF entry points: the CLI reads only `story_bible.json` first and the API returns `flag_off` before any mkdir
     (`test_direct_prewarm_cli_without_a_manifest_and_flag_off_is_a_no_op`, `test_api_prewarm_call_with_the_flag_off_creates_nothing`).

## Tip
Code tip: `ba44ae02` (Astra r2 fixes), merged with origin/main at `f2808b8e` (docs-only merge, no code change, tests not re-run).
This docs line is committed on top; `git log -1 claude/wp-so6-prewarm-679b8d` gives the exact tip.
