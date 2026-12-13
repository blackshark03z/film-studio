# FilmStudio DEV checkpoint | 2026-12-14

Read [Owner policy](../production/OWNER_POLICY.md), [the ship stop line](../production/SHIP_STOP_LINE.md) and [the shared workflow](../production/DEV_WORKFLOW.md). Only the coordinator updates this checkpoint.

## Current decision

- Current DEV task ends before video. The Owner flagged static cinematography on the existing two-minute master. Preserve that master and all historical receipts. The offline replacement plan uses three lateral moves, two pushes and one fixed-camera focus change over the same 120 seconds. No replacement take has been shot.
- Three independently written five-minute studies were compiled for Muse and Flow, with one blind reader per film. All three Flow variants scored zero for staging or eyeline clarity before repairs. After correction, all 150 text contracts compile and the 55 dialogue lines survive both adapters. Missing approved first frames still block all 150 shots. No image from the nine-panel concept board is a production approval. Use the local DEV resume pointer for the blind packets and run receipts.

- Branch `audit_agent_text_context`, P1 on origin at `edd828e1`, visual reviewer adapter at `3ad25072`. Match the active DEV checkout and exact HEAD against the local task receipt and remote branch. Never assume this document identifies the current live runtime.
- Work only in the assigned DEV checkout. Stable ref `1fc46946`, Stable runtime, originals and Flow production are excluded. No promotion. Owner authorized public push of this round's source and docs to this branch only. Keep media, project receipts, machine state and accounts local.
- Active film **The Last Train**. Use the existing local `native120/PROGRESS.md`, `checkpoint_hashes.json` and `muse/the_last_train_dev` in the DEV Muse workspace. On this workstation the ignored pointer in `.pytest_cache/filmstudio-dev-resume.json` locates that record. Preserve the legacy film **The Last Reading** as regression evidence only. Its 267.521 s partial timing check had 31/47 real boards, 16 placeholders, all 28 leases closed and no video sends.
- GPT Image supplied the new pilot's two actors, two locations and eleven opening frames. Two preproduction rounds, three final lenses, 0 open HARD and 2 WARN. Check the B013 turn on motion and distinguish the speaker cue MARTIN from intended spoken words. Preflight passed. Planned edit 120.0 s, 24 shots, 14 dialogue lines. Face intake 24/24 after replacing two wides.
- The restaged GPT Image board passed all 24 source and normalized frame checks and 7/7 independent continuity checks. The 120.188 s scratch preview decoded with sound. Check the repeated gaze changes in 004–009 and Martin's offscreen move in 012–015 on the moving takes. Always ask before a Muse IMAGE fallback.
- **Video complete.** Recovered all six clips from the two timed-out downloads and settled their leases. The edit uses 24 of 30 native takes. All shots passed applied QC, including four documented reviewer exceptions. No pending sends. Never replay the historical plans. Keep the single-clip ZIP mitigation for the download issue.
- The locked master and native listening copy decode at 120 seconds, 1080p and 24 fps. All 2,880 picture packets and timestamps match across both copies. Independent visual continuity passed seven checks on the locked version. The native listening copy avoids automatic footsteps under the last reaction. Independent sound review, continuous lip sync and Owner acceptance remain open. Keep review copies separate from the locked master.
- The prior two-worker run stopped at ten of eighteen waves after intermittent cooldowns accumulated. The remaining eight were completed separately. The runner now resets the wait counter on each granted lease and serializes checkpoint writes across account workers. The offline replay completed all eighteen waves with two, four and ten simulated workers. Live ten-worker throughput remains unverified.
- The isolated `--native-post` rebuild kept all 2,880 picture packets and timestamps, passed strict EDL and stem checks and matched all 14 lines by offline transcription. The added footsteps are gone. Use the separately reviewed, speaker-free English subtitles for playback. The locked original remains intact. See the local `dev_pool_post_1214` receipts and [parallel video and post procedure](../production/DEV_WORKFLOW.md#parallel-muse-video-and-native-post).

## Integration and release

- Scheduler, pacing and guard tests passed 377 with two expected failures. The focused post run passed 17 tests including the default command and byte regression. Five additional simulated 24-shot runs with ten workers each completed with no duplicate jobs or failed checkpoints. Test suites overlap.

- Shared role settings in `.codex/` are DEV defaults. Other hosts resume from the same contracts, checkpoint and receipts. Cross-host execution is unverified. Workflow entry points and the local visual review protocol are in the shared workflow.
- The offline [Flow benchmark](../production/FLOW_OFFLINE_BENCH.md) covers 640 simulated requests and no duplicate submits. Live throughput and production tuning remain outside this round.
- Keep STALE_LIVE_CLOSE_ENABLED, shot_design_merge_v1, wave_min_fill=1, qc_parallel_v1 and spec_takes_v1 OFF. Keep the initial full-suite log and later focused receipts separate. All six protected tests remain unchanged.
- The two earlier M3 import failures were reproduced and the seven boundary checks passed after moving Flow provider dependencies to the studio integration layer and providing the real cross-package test dependency from the repository harness. No import exemptions were added.
- Resume with the local test and git receipts. Before any future authorized live batch, build a dedicated tagged DEV runtime from the verified commit and check its manifest. The previous pilot runtime predates the scheduler and native post changes. No promotion or publishing.

- The first 29-module replay for this change found four legacy CLI call mismatches. The assembler now receives new options only when the caller supplies them. All 88 tests in the two affected modules passed together. For the actual pilot, all 17 arguments still match the rendered version.
- The final DEV 29-module replay ran the original receipt code with output redirected to the pilot workspace. It passed 600 tests with 0 failures, 0 errors, 2 skips and 2 expected failures. All 48 source hashes matched before and after. Combined SHA-256 `5bb368301faf1b7a362c7e1c6ebff6b9302cadb9e59f7b894296aa20a00774ea`.

## Earlier P1 evidence

- R10 H01–H04 and M01 covered. P1 focused 19/19, 18 RAM mutation checks killed, one final read-only check. No open-ended review.
- P1 receipt command at edd828e1: D:\FilmStudio\.venv\Scripts\python.exe D:\film-work\_eval_dev\run_pytest_25_receipt.py from this DEV checkout with PYTHONPATH=src and PYTHONIOENCODING=utf-8. Reuse evidence unless inputs change.
- Receipt D:\film-work\_eval_dev\pytest_run_receipt.json SHA-256 dde3fa211b696ab0181f3778c78b48c42467b9e7ebe2bcebe70d5216871f4541.
- At edd828e1, 29 modules, {'tests': 603, 'passed': 599, 'failures': 0, 'errors': 0, 'skipped': 2, 'xfailed': 2}, 48/48 pre/post matches. Combined 64402568bae16ce27710a3869d42739cc983595247062642f620906234a93585. JUnit 64cf5fcd67464b8a9a31be4dd5ac9fb8147033fec1c1881bc6a1f3aed429bfac.
- DEV v1 on copies: 47/47 compiled prompts matched, 13/13 story facts, review PASS, placeholder 266.521 s. CLI: 27 authored, 28 directed, 28 shots, 9/9 mock assembly paths, review blocked, placeholder 105.021 s.
- At 3ad25072, 11-module focused regression includes all six byte-unchanged boundary files. 423 passed, 0 failed/errors, 3 skipped, 2 xfailed. JUnit .pytest_cache/r10/vision-regression.xml SHA-256 bdab219e0874660ded70ca592ca70c07a5baf3c9e49788c926c8811a2247ed58. Secret scan 0 and hygiene 0. The 29-module receipt above describes the earlier P1 revision.
