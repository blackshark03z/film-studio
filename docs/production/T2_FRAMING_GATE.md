# T2 — Framing gate (lead framings the face gate cannot verify, settled before any still)

Status: implemented on branch `claude/happy-heisenberg-7bcb95` (not merged). Module
`src/muse_studio/core/framing_gate.py`, version `2026-11-25.1`. Tests: `src/muse_studio/tests/test_framing_gate.py`.

## Why

On farmer25 CH05–06 (2026-11-24/25) the take face gate rejected most lead takes. Each reject cost a restage,
1–3 still rounds (27–35 min each) and a video resend. The keyframe face check (`kf_face_check`, L69b) only runs
after the still exists. The framing gate reads the beat/shot **text** (framing, camera_angle, opening_state,
action_summary, speaker/dialogue) and settles each lead framing **before** STAGE_2_5 keyframes. It uses fixed rules
and calls no model.

Owner direction 2026-11-25 (binding):

- The gate must not fix face-gate risk by pushing shots to MCU/CU.
- Only shots whose intent needs the lead's face (emotion, dialogue single) are restaged: camera only, never tighter
  than a Medium Shot.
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
| 2 | `lead_face_required: false` declared | `NOT_REQUIRED` (`DECLARED_OFF_FACE`) | author's opt-out, always respected |
| 3 | off-face by design: insert / hands / top-down; OTS or soft-focus lead who does not speak; silhouette; wide + establishing or travel action | `NOT_REQUIRED` (or `UNRESOLVED` if `lead_face_required: true` is declared) | framing kept; `lead_face_required: false` |
| 4 | no risk class: not wide, not back, not head-down, not side-on | `OK` | the face gates judge the lead |
| 5 | risk class and the face is **not** needed | `NOT_REQUIRED` | framing kept; `lead_face_required: false` |
| 6 | risk class and the face **is** needed | `RESTAGE` | camera-only patch (see below) |

"Face needed" (`face_needed`) applies only when the lead is the only human in frame and one of these holds:

- the lead speaks a dialogue line;
- the framing is already MCU or close;
- `is_climax_closeup` is set, or `shot_role` is reaction/emotion;
- the action or opening text names an emotion (tears, smiles, winces, realises, eyes well, jaw tightens, stunned, grief,
  relief…).

Two-shots and group shots never need it. Their coverage belongs to T5.

Restage patches (never touch `opening_state`, `action_summary` or dialogue; never tighter than Medium Shot):

| Risk class | Patch |
|---|---|
| `WIDE_OR_SMALL_FACE` | `framing` → `Medium Shot` (`Medium Two-shot` if more than one human) |
| `BACK_TO_CAMERA` / `PROFILE_SIDE_ON` | `camera_angle` → front three-quarter at eye level, "…so the face is readable" |
| `HEAD_DOWN` | `camera_angle` → low front three-quarter below the lead's eye line, "…so the lowered face is readable" |

The phrase "face is readable" marks a restaged beat, so re-runs are idempotent.

## Where it runs

| Place | What happens |
|---|---|
| `autoprod_orchestrator` stage `STAGE_1_5_FRAMING_GATE` (after ingest, before compile and keyframes) | `apply_project`: restages and marks `beats.json`, records `state["framing_gate"]`. UNRESOLVED under strict → `BLOCKED_FRAMING`, stop before compile. |
| `muse_studio framing-gate <project> [--apply]` | Read-only check (exit 1 if anything is unsettled), or apply (exit 1 if anything is unresolved). |
| `preflight` | `framing_gate.check` on the manifest (beat flags merged by `beat_id`): HARD under strict, WARN with `--no-strict-face` (`[FRAMING_GATE_WARN]`). Report keys `framing_gate`, `framing_gate_warnings`, `strict_face`. |
| `lane_plan.plan` (scene stills) | Unsettled items → `KF_STAGING_BLOCKED` before any still is drawn (override: `allow_staging`). |
| `kf_face_check` (keyframe face) | Shots marked not-required are skipped and listed in `summary["not_required"]`. |
| `kf_staging` L69a lead-face WARN | Skipped for not-required shots. The fix text now points to `framing-gate --apply`, not to "medium or closer". |
| take face gate (`face_identity.build_context` / `run_gate`, QC audit `_with_face_gate`) | Lead-only not-required shot: no anchors, so `NOT_APPLICABLE`. With other characters: the lead's anchor stays, so others are not matched to the lead, but the lead's own track is not judged (`not_judged`). |

The compiler (`screenplay_compiler`, owned by T1) does not copy `lead_face_required` into the manifest. Every
consumer therefore reads the flag back from `beats.json` by `beat_id` (`with_beat_flags`,
`shot_with_beat_flag`, `load_beats`).

## Strict face default

`strict_face(bible, cli_value)` decides the mode for lead video shots:

1. An explicit CLI flag wins (`--strict-face` / `--no-strict-face` on `preflight` and `lane-design`).
2. Otherwise the film's `story_bible.json` `{"face_gate": {"strict": false, "why": "..."}}` (per-film opt-out).
3. Otherwise True.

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
- Risk: a not-required shot can now pass with a wrong-looking lead. Identity there rests on costume and continuity.
  Creative review (and T5) should spot-check marked shots. Each beat's `framing_gate` block lists the classes, so
  the audit trail is in the beat.

## Limits / backlog

- Rules are English text patterns tuned on farmer25. A new film's wording may need new patterns. Unknown wording
  falls to OK, so the existing face gates still judge it (fail-safe).
- **T1 backlog:** have `screenplay_compiler` carry `lead_face_required` (and the `framing_gate` block) into the
  manifest, so the `beats.json` look-up can go.
- **T5:** read each beat's `framing_gate` block (`action`, `classes`, `face_needed`, `from`/`to`) for coverage
  decisions. This gate never rebalances shot sizes.
- `GATE_VERSION` of the take face gate was not bumped. Shots marked not-required change their QC cache key through
  the context block (`lead_face_required`, `not_judged`, or no gate at all), so they re-audit.
