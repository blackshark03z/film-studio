# FilmStudio DEV checkpoint | 2026-12-13

Read [Owner policy](../production/OWNER_POLICY.md), [the ship stop line](../production/SHIP_STOP_LINE.md) and [the shared workflow](../production/DEV_WORKFLOW.md). Only the coordinator updates this checkpoint.

## Current decision

- Branch `audit_agent_text_context`, P1 on origin at `edd828e1`, visual reviewer adapter at `3ad25072`. Match the active DEV checkout and exact HEAD against the local task receipt and remote branch. Never assume this document identifies the current live runtime.
- Work only in the assigned DEV checkout. Stable ref `1fc46946`, Stable runtime, originals and Flow production are excluded. No promotion. Owner authorized public push of this round's source and docs to this branch only. Keep media, project receipts, machine state and accounts local.
- Active film **The Last Train**. Use the existing local `native120/PROGRESS.md`, `checkpoint_hashes.json` and `muse/the_last_train_dev` in the DEV Muse workspace. On this workstation the ignored pointer in `.pytest_cache/filmstudio-dev-resume.json` locates that record. Preserve the legacy film **The Last Reading** as regression evidence only. Its 267.521 s partial timing check had 31/47 real boards, 16 placeholders, all 28 leases closed and no video sends.
- GPT Image supplied the new pilot's two actors, two locations and eleven opening frames. Two preproduction rounds, three final lenses, 0 open HARD and 2 WARN. Check the B013 turn on motion and distinguish the speaker cue MARTIN from intended spoken words. Preflight passed. Planned edit 120.0 s, 24 shots, 14 dialogue lines. Face intake 24/24 after replacing two wides.
- The restaged GPT Image board passed all 24 source and normalized frame checks and 7/7 independent continuity checks. The 120.188 s scratch preview decoded with sound. Check the repeated gaze changes in 004–009 and Martin's offscreen move in 012–015 on the moving takes. Always ask before a Muse IMAGE fallback.
- Native Muse video started on the verified DEV runtime. The first three clips arrived with sound. Camera drift and an unexpected foreground actor required another take. Two subsequent batches reached the result card but timed out while downloading. Resolve each submitted batch from its own runtime, job and intake receipts before sending anything else. Local progress and broker state determine which jobs are still held. Never replay the failed plan to retrieve its files.
- Waiting 600 s for the browser download event still failed on both three-clip jobs. A separate gateway media read timed out at 60 s on the first batch. Keep the 180 s browser default. Compare the producer's download_start and download_rpc rows with the batch's download.media timing and final intake. A result card alone proves neither delivery nor creative acceptance.
- For this pilot, schedule one video per ZIP across free Muse accounts after outstanding receipts settle. Three single-clip ZIPs arrived successfully. This is a local mitigation while the multi-clip download issue remains open. It does not change the provider slot limits or prove a fixed size cutoff.

## Integration and release

- Shared role settings in `.codex/` are DEV defaults. Other hosts resume from the same contracts, checkpoint and receipts. Cross-host execution is unverified. Workflow entry points and the local visual review protocol are in the shared workflow.
- The offline [Flow benchmark](../production/FLOW_OFFLINE_BENCH.md) covers 640 simulated requests and no duplicate submits. Live throughput and production tuning remain outside this round.
- Keep STALE_LIVE_CLOSE_ENABLED, shot_design_merge_v1, wave_min_fill=1, qc_parallel_v1 and spec_takes_v1 OFF. The broader run stopped during AFP with failures and no completion receipt. Preserve that log separately. The six protected tests are unchanged.
- The focused integration run passed 396 tests with two skips and two expected failures. M3 remains open with two failing boundary tests. The six cross-package imports in the Flow bridge and five older tests also occur at P1. The visual adapter now lives in the neutral package. Never extend the allow-list to hide these failures.
- Resume with the local test and git receipts. Build a dedicated tagged DEV runtime from the verified commit and check its manifest before any authorized live batch. Reconcile effects before retries. A native master still needs technical QC, independent playback and Owner acceptance.

- Current DEV 29-module replay ran the original receipt code with output redirected to the pilot workspace. It passed 599 tests with 0 failures, 0 errors, 2 skips and 2 expected failures. All 48 source hashes matched before and after. Combined SHA-256 `54a7fc283660d8169c3068971a38c77c4b13846551b1dd5a52ad3dcedc965392`.

## Earlier P1 evidence

- R10 H01–H04 and M01 covered. P1 focused 19/19, 18 RAM mutation checks killed, one final read-only check. No open-ended review.
- P1 receipt command at edd828e1: D:\FilmStudio\.venv\Scripts\python.exe D:\film-work\_eval_dev\run_pytest_25_receipt.py from this DEV checkout with PYTHONPATH=src and PYTHONIOENCODING=utf-8. Reuse evidence unless inputs change.
- Receipt D:\film-work\_eval_dev\pytest_run_receipt.json SHA-256 dde3fa211b696ab0181f3778c78b48c42467b9e7ebe2bcebe70d5216871f4541.
- At edd828e1, 29 modules, {'tests': 603, 'passed': 599, 'failures': 0, 'errors': 0, 'skipped': 2, 'xfailed': 2}, 48/48 pre/post matches. Combined 64402568bae16ce27710a3869d42739cc983595247062642f620906234a93585. JUnit 64cf5fcd67464b8a9a31be4dd5ac9fb8147033fec1c1881bc6a1f3aed429bfac.
- DEV v1 on copies: 47/47 compiled prompts matched, 13/13 story facts, review PASS, placeholder 266.521 s. CLI: 27 authored, 28 directed, 28 shots, 9/9 mock assembly paths, review blocked, placeholder 105.021 s.
- At 3ad25072, 11-module focused regression includes all six byte-unchanged boundary files. 423 passed, 0 failed/errors, 3 skipped, 2 xfailed. JUnit .pytest_cache/r10/vision-regression.xml SHA-256 bdab219e0874660ded70ca592ca70c07a5baf3c9e49788c926c8811a2247ed58. Secret scan 0 and hygiene 0. The 29-module receipt above describes the earlier P1 revision.
