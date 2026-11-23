# Daily Production Runbook (`afp-film`)

This document describes the stabilized daily-production CLI workflow over `afp-film` (or `python -m film_pipeline`). Existing regression documentation in `RUNBOOK.md` remains unchanged.

## 1. Environment Preflight (`doctor`)

Run a read-only check before starting daily production or after installing a new wheel:

```bash
afp-film doctor
afp-film doctor --film films/<film_id> --probe-flow
```

Confirms disk reserves, `ffmpeg`/`ffprobe`, required filters (`xfade`, `ebur128`, `loudnorm`), Pillow & fonts, packaged resources (`sfx_catalog.json`, `film_package.v1.schema.json`, `_flow_ui/flow_send.py`), optional post engine, and CDP Flow tab visibility.

## 2. Package Validation, Planning & Fast DAG Pre-Production

```bash
afp-film new <film_id> --profile drama                # 16:9 default (add --portrait-9x16 for 9:16 opt-in)
afp-film validate --film films/<film_id>
afp-film plan --film films/<film_id> --out films/<film_id>/media/plan
afp-film setup-anchors --film films/<film_id> --max-depth 4 --apply
afp-film stills --film films/<film_id> --bind-matching --by human:<Name>
afp-film agentic-plan --film films/<film_id> --lookahead 1
```

- `setup-anchors` marks safe mid-chain `independent_still: true` breakpoints so deep `previous_generation_id` chains split into wide Wave 0 frontiers while keeping `continuity.py` hand-off checks active.
- `stills --bind-matching --by <reviewer>` reuses already-`APPROVED` start/end stills across unapproved shots with identical `(kind, prompt_sha256)`.
- `agentic-plan` stays read-only and outputs DAG readiness waves (`dependency_and_index` / `verified_media`), `--lookahead N` `speculative_frontier`, `PreSendCritic` warnings/blocks, `CausalRepairRouter` actions, `SceneIncrementalConformer` statuses, and Owner checkpoints `CP1`–`CP3`.

## 3. Multi-Account Lease Management & Safe Parallel Dispatch

```bash
afp-film lease register --film films/<film_id> --account acct_a --credits 100
afp-film lease status --film films/<film_id>
```

- Run pre-send inspection and dry-run before spending credits:

```bash
afp-film generate --film films/<film_id> --gid <GID> --dry-run --critic
```

- Parallel workers pinned to separate CDP ports (`AFP_FLOW_CDP`) can execute `generate` concurrently on distinct accounts: short `film_lock(timeout_s=15.0)` serializes only Phase A receipt reservation and Phase C registration while browser submission runs under each CDP endpoint's `composer_lock`.
- If a Flow job loses tab context mid-send, run hash-bound reconciliation before retrying or quarantining:

```bash
afp-film reconcile --film films/<film_id> --take-id <TAKE_ID>
afp-film lease quarantine --film films/<film_id> --account acct_a --reason "session check"
```

Active leases remain `QUARANTINED_PENDING_RECONCILE` until reconciliation proves `NOT_SUBMITTED`.

## 4. Dailies Triage, Batch HTML Review & Retake Classification

```bash
afp-film triage --film films/<film_id> --take-id <TAKE_ID>
afp-film review-ui --film films/<film_id> --triage
afp-film review --film films/<film_id> --ingest batch_reviews.json
```

- `triage` scans evenly across the full clip duration (including the tail frame) and verifies `output_sha256`. It caches results at `<film>/media/triage/<take_id>.json` and flags optical and acoustic risks (`FROZEN_TAKE_RISK`, `LUMA_FLICKER_SPIKE`, `SPEECH_TRUNCATED_AT_TAIL`, `AUDIO_CLIPPING_RISK`).
- `review-ui --triage` builds a self-contained local `<film>/media/review_ui/index.html` viewer (playback `1x`/`1.5x`/`2x`, scene/triage filters, explicit `Mark All Clean Pending PASS`, required `REL_*` prompts) and exports a `batch_reviews.json` array accepted directly by `review --ingest` without bypassing human QC or `refuse_bot`. Review reframes automatically expand to matching EDL `event_id`s when `05_edit.json` exists.

## 4.1 Dialogue STT Verification & Subtitle Auto-Wrapping

```bash
afp-film dialoguecheck --film films/<film_id>                          # auto-selects engine (Vosk + Whisper second opinion)
afp-film dialoguecheck --film films/<film_id> --engine faster-whisper  # explicit offline faster-whisper-small.en
afp-film titles --film films/<film_id> --render --jobs 4               # parallel speech window computation + balanced wrap
```

- **Dual-Engine Speech Recognition:** `dialoguecheck` decodes audio in a single 16kHz mono pass, multithreads Kaldi recognizers with zero FFmpeg process churn, and automatically queries a cached offline `faster-whisper-small.en` model for second-opinion verification on low-confidence phrases without incurring API spend.
- **Balanced Subtitle Wrapping:** Subtitle text longer than 1120px is automatically split across two balanced lines with vertically adaptive translucent backdrops, preventing text from clipping against the 1280px frame edge. Lines `<= 1120px` remain pixel-identical to prior renders.

## 5. Scene Incremental Conform, Lock & Parallel Finishing (`16:9` Default)

```bash
afp-film scene-conform --film films/<film_id> --render --jobs 4
afp-film lock --film films/<film_id> --edl films/<film_id>/05_edit.json --reviewer <name>
afp-film finish --film films/<film_id> --dry-run
afp-film finish --film films/<film_id> --jobs 4           # ships 16:9 master only by default
afp-film finish --film films/<film_id> --hwaccel          # opt-in GPU h264_nvenc when available
afp-film finish --film films/<film_id> --portrait         # opt-in 9:16 portrait render + delivery
```

- By default (`"portrait_9x16": false` in `film.json`), `titles`, `versions`, and `deliver` skip `--clean-copy` double 16:9 renders, `portrait_focus`, and `*_9x16.mp4` encoding, shipping `master_16x9`, thumbnails, metadata, and `.srt` sidecars. Pass `--portrait` (or `"portrait_9x16": true`) to build and package `9:16`.
- `cut`, `grade --render`, `titles --render`, `versions`, `scene-conform --render`, and `finish` support `--jobs N` / `AFP_RENDER_JOBS` (default `4` CPU workers) and `--hwaccel` / `AFP_HWACCEL=1` (`h264_nvenc`), and fine cut automatically skips redundant second-pass re-encoding on unannotated chunks.
- `finish` synthesizes unsourced catalog Foley matches when requested, validates QC + disclosure pixels (`always` and `title_card`), and stages an immutable archive under `media/deliveries/` (`release_ready=false` until cleared + locked, `Gate 6=OWNER_PENDING` until `deliver --accept`).

## 6. Offline Archive Verification

```bash
afp-film status --package films/<film_id>/delivery
```

Verifies every manifest hash, package integrity, and release disclosure compliance.

## 7. Muse Project Through the Lane (P1 onboarding)

An existing Muse project (story bible + `shots_manifest.json`) is sent through the AFP runtime-tag lane without an AFP
`04_shots.json`: the lane only needs a film package with a `muse_requests` cap. A new film whose shots were never set
fails closed with `FILM_SHOTS_UNSET` (never a `KeyError`). Design stills (character anchors, location plates,
turnarounds) become stills-lane slots through `design_stills.json`, built from the keyframe planner's own prompts.

P1 after tag `studio-rt-20261123-7` is built and checked (`$RT` = the runtime root holding the tag, `$TREE=$RT/studio-rt-20261123-7`;
run every `afp-film` / `muse_studio` command from `$TREE` with `PYTHONPATH=$TREE/src` and the tag's venv python):

```bash
M=D:/FilmStudio/projects/p1_farmer_demo; F=D:/FilmStudio/films/p1_farmer_demo; TAG=studio-rt-20261123-7
# 1. film package (once; refresh is idempotent, --cap only when changing it)
afp-film lane onboard --muse-film $M --film-id p1_farmer_demo --root D:/FilmStudio/films --cap <muse_requests cap>
# 2. design stills from the planner (anchors + plates; add --group turnarounds in wave 2, after anchors land)
python -m muse_studio.cli lane-design $M plan --group anchors --group plates
# 3. one stills batch (<= 4 slots); stdout carries broker_children for step 5
python -m muse_studio.cli lane-design $M spec --kind stills \
  --ids CHAR_ANDRE,CHAR_BRYCE,LOC_FAIR_RING__master_plate,LOC_COLTEN_FARM__master_plate \
  --film-root $F --wave-id w01 --account-id <acct> --lease-key <lease> --epoch 1 --muse-tag $TAG --out w01_stills.json
# 4. prepare (frozen inputs, job row, batch_request.json in $M/jobs/<job_dir>)
afp-film lane prepare --spec w01_stills.json
# 5. lease: one --child per broker_children entry of step 3
afp-film broker acquire --film $F --job-kind stills --unit muse_requests --provider muse --account <acct> \
  --lease-key <lease> --holder <holder> --epoch 1 --child CHAR_ANDRE_v1_t1=1@CHAR_ANDRE:v1 ...
# 6. producer: launched by the supervisor via film_studio.runtime.build_lane_argv (STUDIO_LANE_MODE=1,
#    STUDIO_RUNTIME_MANIFEST=$RT/$TAG.runtime_manifest.json); the lease token goes on stdin as one JSON line, never argv
python -m muse_studio.pool_runner keyframes $M/jobs/<job_dir> --batch-request $M/jobs/<job_dir>/batch_request.json \
  --film-project $M --account <acct>
# 7. intake, review, then promote each accepted still into assets/anchors|setups (never overwrites)
afp-film lane intake --job <job_dir> --lane-exit-code <rc>
python -m muse_studio.cli lane-design $M promote --shot-id CHAR_ANDRE --take <reviewed take .png>
```

- Video: after the anchors are promoted, recompile the keyframes so every manifest shot has a real `first_frame_path`
  (today P1's point at anchor file names that do not exist yet; `spec --kind video` refuses with `FIRST_FRAME_MISSING`).
  Then repeat steps 3-6 with `--kind video --ids S01,...` (<= 6 slots), `--job-kind video` and `pool_runner videos`,
  then `lane intake` and the take review (no `promote`: it is for design stills only).
- A design still id equal to a manifest shot id is refused (`DESIGN_STILLS_INVALID`): one id never names two renders.
- Pass `--root` explicitly: run from `$TREE`, the default film root would be the runtime tree's own `films/`.
- P1 has no bible `film_id`, so `--film-id p1_farmer_demo` is required (else the dir name is used).
- Dry run of this sequence on a copy (isolated state, `--simulate`, scratch, not in the repo): `D:/tmp_fs/p1_onboard_dryrun.sh`, logs in `D:/tmp_fs/p1_onboard/logs/`.
