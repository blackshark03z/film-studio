# T2 — Framing gate (lead framings the face gate cannot verify, settled before any still)

Status: implemented on branch `claude/happy-heisenberg-7bcb95` (not merged). Module
`src/muse_studio/core/framing_gate.py`, version `2026-11-25.3` (review fixes H1–H3, M1–M3, L1 of 2026-11-25; Codex re-review T2b H1–H2). Tests: `src/muse_studio/tests/test_framing_gate.py`.

## Why

On farmer25 CH05–06 (2026-11-24/25) the take face gate rejected most lead takes. Each reject cost a restage,
1–3 still rounds (27–35 min each) and a video resend. The keyframe face check (`kf_face_check`, L69b) only runs
after the still exists. The framing gate reads the beat/shot **text** (framing, camera_angle, opening_state,
action_summary, speaker/dialogue) and settles each lead framing **before** STAGE_2_5 keyframes. It uses fixed rules
and calls no model.

Owner direction 2026-11-25 (binding):

- The gate must not fix face-gate risk by pushing shots to MCU/CU.
- Only shots whose intent needs the lead's face (emotion, dialogue single) are restaged: camera only, the shot size
  is never changed. A wide is never tightened.
- Wides, establishing shots, two-shots, back/OTS shots and inserts keep their framing and get
  `lead_face_required: false`. Costume and continuity carry identity in those shots.
- The scene's shot-size mix does not change. The output is per-shot flags plus restages, which T5 (director pass)
  can read.

## Evidence: classification of the farmer25 CH05–06 takes

Source (read-only): beats as they were before the ch05/06 restage (`projects/farmer25/_bak_restage/beats_ch0{5,6}.json`)
joined with `projects/farmer25_sample/_investigation/redo_takes.csv`. The lead is `CHAR_ANDRE`.

- 88 gated takes: 20 PASS, 60 REJECT, 5 INCONCLUSIVE_SMALL_FACE, 3 NOT_RUN.
- 42 shots: 13 NOT_LEAD, 21 NOT_REQUIRED, 7 OK, 1 RESTAGE.

| Verdict | Shots | Takes (all) | REJECT + INCONCLUSIVE takes |
|---|---:|---:|---:|
| NOT_REQUIRED (off-face by design or face not needed) | 21 | 49 | **39** |
| OK (face framed for the gate) | 7 | 30 | 26 |
| RESTAGE (face needed, unverifiable framing) | 1 (S614) | 1 | 0 |
| NOT_LEAD | 13 | 8 | 0 |

One shot can carry several classes:

| Class | Shots | REJECT + INCONCLUSIVE takes | Example shots |
|---|---:|---:|---|
| `WIDE_OR_SMALL_FACE` (wide / full / medium-wide) | 3 | 16 | S504, S609, S613 |
| `HEAD_DOWN` (head/eyes down) | 4 | 10 | S502, S504, S613, S614 |
| `WIDE_ESTABLISHING` (establishing / travel / entrance wide) | 4 | 10 | S519, S520, S601, S606 |
| `SILHOUETTE` | 1 | 10 | S520 |
| `INSERT_OR_BODY_PART` (prop, hands, top-down) | 4 | 5 | S510, S603, S604, S605 |
| `PROFILE_SIDE_ON` | 4 | 3 | S505, S509, S514, S607 |
| `LEAD_SECONDARY` (OTS on the lead, lead soft/behind) | 5 | 3 | S506, S513, S528, S610, S612 |
| `BACK_TO_CAMERA` | 0 | 0 | — |
| no framing class | 20 | 26 | S518 (9), S602 (7), S611 (9), S523 (1) |

Film-level finding: the lead's bible `look_verbatim` contains "head kept low", so every still prompt draws the head
down. This is reported as a WARN (`FRAMING_GATE_LEAD_LOOK_HEAD_DOWN`). It is never rewritten: a character change is
the author's call.

## Rules (deterministic, in order)

`assess(item, lead, chars)` takes a beat or a compiled shot (same field names). It returns
`{verdict, classes, reasons, patch, face_needed}`.

| # | Condition | Verdict | Effect |
|---|---|---|---|
| 1 | the lead is not in `characters_present` | `NOT_LEAD` | untouched |
| 1b | a shot the staging planner / compiler made: `staging` block, non-empty `staging_plan`, `cutaway_type`, or a `__st_` beat id (state insert, source action reframed to a prop insert, reaction cutaway) | `NOT_REQUIRED` for an insert, else `OK` (`COMPILER_STAGING`) | never a finding, never written: the framing is the planner's, there is no authored beat to write |
| 2 | `lead_face_required: false` declared by the author | `NOT_REQUIRED` (`DECLARED_OFF_FACE`) | author's opt-out, always respected |
| 2b | `lead_face_required: false` written by this gate (`framing_gate.action == NOT_REQUIRED`) | assessed again from the text | a mark that no longer holds is `FRAMING_GATE_STALE_MARK` (WARN); `--apply` drops it, or restages and drops it |
| 3 | off-face by design: insert / hands / top-down; OTS or soft-focus lead who does not speak; silhouette; wide + establishing or travel action | `NOT_REQUIRED` (or `UNRESOLVED` if `lead_face_required: true` is declared) | framing kept; `lead_face_required: false` |
| 3b | any other wide (`WIDE_OR_SMALL_FACE`), whatever the beat needs | `NOT_REQUIRED` (or `UNRESOLVED` if `lead_face_required: true` is declared) | size kept; `lead_face_required: false`; a face-needed wide also gets `face_needed` and `advice: WIDE_KEPT_FACE_NEEDED` in its `framing_gate` block for T5 |
| 4 | no risk class: not wide, not back, not head-down, not side-on | `OK` | the face gates judge the lead |
| 5 | non-wide risk class and the face is **not** needed | `NOT_REQUIRED` | framing kept; `lead_face_required: false` |
| 6 | non-wide risk class and the face **is** needed | `RESTAGE` | camera-only patch (see below) |

"Face needed" (`face_needed`) applies only when the lead is the only human in frame and one of these holds:

- the lead speaks a dialogue line;
- the framing is already MCU or close;
- `is_climax_closeup` is set, or `shot_role` is reaction/emotion;
- the action or opening text names an emotion (tears, smiles, winces, realises, eyes well, jaw tightens, stunned, grief,
  relief…).

Two-shots and group shots never need it. Their coverage belongs to T5.

A **wide** (`WIDE_OR_SMALL_FACE`) is never restaged, not even a dialogue single (Codex re-review T2b H2; Owner
2026-11-25: keep the long shots and the shot-size mix). It is marked `NOT_REQUIRED` with its size kept; the take gate
still judges the lead advisory, so a large wrong face fails. When the beat reads the lead's face, the block carries
`advice: WIDE_KEPT_FACE_NEEDED`: added coverage (a closer angle, a cut) is the T5 director pass's call. A declared
`lead_face_required: true` on a wide is `UNRESOLVED` (the author restages by hand or drops the flag).

Restage patches (never touch `framing`, `opening_state`, `action_summary` or dialogue):

| Risk class | Patch |
|---|---|
| `BACK_TO_CAMERA` / `PROFILE_SIDE_ON` | `camera_angle` → front three-quarter at eye level, "…so the face is readable" |
| `HEAD_DOWN` | `camera_angle` → low front three-quarter below the lead's eye line, "…so the lowered face is readable" |

The phrase "face is readable" marks a restaged beat, so re-runs are idempotent.

## Where it runs

| Place | What happens |
|---|---|
| `autoprod_orchestrator` stage `STAGE_1_5_FRAMING_GATE` (after ingest, before compile and keyframes) | Before the first still: `apply_project` restages and marks `beats.json`. Once any still exists (`has_keyframes`), report only (`write=False`): the framing/angle are part of the keyframe key and the take fingerprint. Records `state["framing_gate"]` (`report_only`, `written`, `frozen`, `strict_face`). UNRESOLVED under strict → `BLOCKED_FRAMING`, stop before compile. |
| `muse_studio framing-gate <project> [--apply]` | Read-only check (exit 1 if anything is unsettled), or apply (exit 1 if anything is unresolved). |
| `preflight` | `check_project_shots` on the manifest (beat flags merged by `beat_id`): HARD under strict, WARN otherwise (`[FRAMING_GATE_WARN]`). Only a finding `--apply` can settle is HARD: a shot whose beat is frozen or not in `beats.json` is a WARN (`not_settleable`). Report keys `framing_gate`, `framing_gate_warnings`, `strict_face`. |
| `lane_plan.plan` (scene stills) | Unsettled items → `KF_STAGING_BLOCKED` before any still is drawn (override: `allow_staging`). |
| `kf_face_check` (keyframe face) | Shots marked not-required are listed in `summary["not_required"]` and checked advisory: a missing still is not "unmeasured"; a small / missing / turned lead face is row status `ADVISORY`; only a lead face ≥ `SMALL_FACE_HR` that is off identity is a `KF_LEAD_FACE_WEAK` finding. |
| `kf_staging` L69a lead-face WARN | Skipped for not-required shots. The fix text now points to `framing-gate --apply`, not to "medium or closer". |
| take face gate (`face_identity.build_context` / `run_gate` / `rejudge`, QC audit `_with_face_gate`) | The gate still runs, advisory for the lead (`ctx["advisory"]`, anchors kept). The lead's track REJECTs on a judgeable wrong face: any sustained run (≥ `DRIFT_RUN_S`, ≥ `MIN_FACE_FRAMES` consecutive samples, no gap) of off-identity faces ≥ `SMALL_FACE_HR` inside the used window, judged on its own so small faces elsewhere do not dilute it (`large_face_run_s`, `large_face_run_hr`); or drifting faces whose median is ≥ `SMALL_FACE_HR` or of unknown size. Either way `advisory_reject: LARGE_FACE_OFF_IDENTITY` (a non-REJECT track escalated keeps `judged_status`). Any other miss becomes `ADVISORY` (`advisory_status` kept). Nothing else judged → `NOT_APPLICABLE` (`LEAD_FACE_NOT_REQUIRED`). Every record of such a shot carries `lead_face_required: false`, `lead_gate: NOT_REQUIRED`. `GATE_VERSION` bumped to `2026-11-25.3`, so stored results re-audit. |

The compiler (`screenplay_compiler`, owned by T1) does not copy `lead_face_required` into the manifest. Every
consumer therefore reads the flag back from `beats.json` by `beat_id` (`with_beat_flags`,
`shot_with_beat_flag`, `load_beats`).

### Writes (`apply_project`)

- Beats with a bound still are **frozen** (`frozen_beats`): a still in `assets/keyframes/keyframes_index.json`
  under one of the beat's shot ids or its current `keyframe_key`. Stills on disk but no manifest → every beat is
  frozen. Frozen beats are listed in `report["frozen"]`, never rewritten, whatever their verdict: a frozen
  `UNRESOLVED` (e.g. a declared `lead_face_required: true` wide) is a WARN, not in `report["unresolved"]`, so a
  resume never turns `BLOCKED_FRAMING` on a beat whose still is already bound (Codex re-review T2c).
- Writes happen under `film_ledger_lock`, each file atomically (temp file + `os.replace`). When
  `preprod/manifest.json` `written[name]` equals the old file's sha256, it is updated to the new sha, so preprod still
  owns a file it wrote; a mismatching sha is left alone.

## Strict face and migration of legacy films

`strict_face(bible, cli_value)` decides the mode for lead video shots:

1. An explicit CLI flag wins (`--strict-face` / `--no-strict-face` on `preflight` and `lane-design`).
2. Otherwise the film's `story_bible.json` `face_gate` block: `strict` true/false; a block without a boolean
   `strict` means strict.
3. No `face_gate` block = a **legacy film**: not strict (WARN). Films mid-production never hard-block on a default
   they did not opt into.

Migration: the first `framing-gate <project> --apply` (or the orchestrator's stage 1.5) on a film **without any
still** writes `face_gate: {"strict": true, "since": "2026-11-25.3", "why": "T2 framing gate applied before any
still"}`. New films therefore run strict from their first still. A film that already has stills stays legacy; to
make it strict, settle what `framing-gate <project>` lists, then set `face_gate.strict: true` in its bible by hand
(or pass `--strict-face`).

Under strict, an unverified keyframe check is HARD (models missing, or a lead keyframe not measured). Before stills
exist, `preflight` without an explicit `--strict-face` ignores the expected `:NO_KEYFRAME` entries, so it can run
ahead of stills.

## Expected yield gain (honest)

- **39 of the 65 REJECT/INCONCLUSIVE takes (60 %)** were on shots this gate marks `lead_face_required: false`. Those
  takes would not be gated on the lead's face, so they would not be rejected for it. That frees about 39 resends
  plus their still rounds on a film this size.
- **26 of the 65 (40 %) are not a framing problem.** S518 (support character Jaylen judged), S602 and S611 (motion
  / identity drift on a medium frontal shot) and S523 are OK by framing. They need the identity/motion work (T3/T4),
  not this gate.
- Restages are rare: one shot in 42 (S614, close-up head-down → low front three-quarter). The gate does not move the
  film to close-ups.
- That 39 is an upper bound: the take gate still runs advisory on those shots, and a take whose drifting lead face
  is ≥ 12 % of the frame height (or of unknown size), or holds a sustained ≥ 12 % off-identity window, still REJECTs. The review fixes (no restage of wide emotion
  shots, frozen beats, compiler shots skipped) do not change the restage count on farmer25: S614 stays the only one.
- Risk: a not-required shot can now pass with a small wrong-looking lead. Identity there rests on costume and
  continuity. Creative review (and T5) should spot-check marked shots. Each beat's `framing_gate` block lists the classes, so
  the audit trail is in the beat.

## Limits / backlog

- Rules are English text patterns tuned on farmer25. A new film's wording may need new patterns. Unknown wording
  falls to OK, so the existing face gates still judge it (fail-safe).
- **T1 backlog:** have `screenplay_compiler` carry `lead_face_required` (and the `framing_gate` block) into the
  manifest, so the `beats.json` look-up can go.
- **T5:** read each beat's `framing_gate` block (`action`, `classes`, `face_needed`, `from`/`to`) for coverage
  decisions. This gate never rebalances shot sizes.
- **T1 note (not changed here):** `autoprod_orchestrator.py` ~717 computes the shot minimum duration itself; once
  T1 merges it should call `FilmQCEngine.min_duration_for_shot(...)`.
