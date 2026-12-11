# FilmStudio — Master Director & Production Craft Playbook (DEV v3.5)

> **Single-source operational handbook** mapping professional directing, cinematography, editing, performance, continuity, and sound-spotting craft onto executable `muse_studio` flags, preflight rules, and QC gates.
> All new Phase 3 flags default **OFF** (`JSON true` opt-in in `story_bible.world_rules`) and stay strictly provider-neutral (`Muse` + `Google Flow v2`).

---

## 1. Visual Treatment & Dramatic Spine (`world_rules.director_treatment_v1`)

Module: `src/muse_studio/core/director_treatment.py`

**Source precedence:** `story_bible["director_treatment"]` → `<project>/treatment.json` → fenced JSON in `<project>/treatment.md`.

| Contract Element | Rule Enforced in Preflight | Code & Severity |
|---|---|---|
| **Value-Charge Alternation** | Per-scene `value_charge` in `{+, -, +-, -+}`. Flags `>=3` consecutive identical charges unless `flat_justified: true`. | `TREATMENT_FLAT_VALUE_CHARGE` (`WARN`), `TREATMENT_INVALID_VALUE_CHARGE` (`HARD`) |
| **Emotional Intensity Curve (`0..5`)** | Consecutive scene jump `|delta| > 2.0` requires an explicit visible `jump_cause_beat`. | `TREATMENT_UNMOTIVATED_INTENSITY_JUMP` (`HARD`), `TREATMENT_INTENSITY_OUT_OF_RANGE` (`HARD`) |
| **3-Stage Motif Ledger** | Tracks `plant_scene -> development_scenes -> payoff_scene`. Payoff must have an earlier plant; multi-scene arcs warn if development is omitted. | `TREATMENT_MOTIF_PAYOFF_WITHOUT_PLANT` (`HARD`), `TREATMENT_MOTIF_ORDER_INVALID` (`HARD`), `TREATMENT_MOTIF_MISSING_DEVELOP` (`WARN`), `TREATMENT_MOTIF_ORPHAN_PLANT` (`WARN`) |
| **Reserved-Device Hoarding** | Devices listed in `reserved_devices` (`first_closeup`, `first_dolly_push_in`, `first_silence`, `first_high_diagonal`, `first_short_sided`) may not be consumed before their target scene. | `TREATMENT_RESERVED_DEVICE_USED_EARLY` (`HARD`) |
| **Intensity -> Craft Defaults** | `apply_treatment_guidance()` fills *unset* beat fields (`dramatic_intensity`, `color_mood`, `lens_mm`, `framing`, silent `target_trim_duration_s`, `music_cue`, `silence_pocket_s`, `sound_bridge_prelap_s`) without overriding author-explicit fields. | Deterministic compiler hook (`screenplay_compiler.py`) |

---

## 2. 3D Mise-en-Scène, Spatial Blocking & Anti-Jump-Cut Grammar (`cinema_staging_v2`)

Modules: `cinema_staging_v2.py`, `sequence_continuity.py`, `spatial_continuity.py`, `production_design.py`

1. **Unified 2-Bank Floorplan (`Bank L` vs `Bank R`)**: Lock character sides, sole-armchair/barrier topology, and `horizontal_flip=False` (wearer-left badges/partings never mirrored).
2. **4-Beat Dramatic Arrival (`arrival_profile: "dramatic_4beat"`)**:
   - **Beat 1 (`arrival_tilt_feet_to_hand`, `<=3.4s`)**: 3/4 rear-side exterior doorway camera tilting monotonically `0.25m -> 1.05m` from stopped sneakers to hand on door handle/panel (`faces="forbidden"`, zero face reveal, cut right at handle contact/crack-ajar).
   - **Beat 2 (`character_entrance`, `2.4s`)**: Direct Match-on-Action interior doorway cut; door opens, newcomer steps in (face reveal).
   - **Beat 3 (`occupant_turn_reaction`, `2.5s`)**: Established room occupants turn heads sharply toward the doorway on their locked bank plate.
   - **Beat 4 (`character_cross`, `2.6–4.0s`)**: **End-Mark Continuity Lock** places destination ally center-left/center-right in the bank view so open floor remains on the target side; newcomer crosses cleanly to land strictly in the next dialogue shot's exact left-to-right bank order (**0 position jump**).
3. **30-Degree / Shot-Size Step Jump-Cut Guards**:
   - **Gate 9 (`CS2_AXIAL_JUMPCUT_SAME_SUBJECT`, `HARD`)**: Bans consecutive solo-on-same-plate cuts with focal ratio `< 1.75x`.
   - **Gate 9B (`CS2_SAME_BANK_VANISH_JUMPCUT`, `HARD`)**: Bans cutting on the same bank/plate dropping or popping a co-bank partner (`[A, B] -> [A]`) without stepping in `>= 1.75x` (e.g., `50mm -> 90mm Close-Up`) or keeping an `edge` anchor — prevents the *"vanishing partner"* jump cut.
   - **Gate 9C (`CS2_AXIAL_JUMPCUT_MULTI_SUBJECT`, `HARD`, under `directing_craft_audit_v1`)**: Bans identical-plate multi-person axial jump cuts (`2-shot -> 2-shot` or `OTS -> OTS` with identical shoulder anchor at `< 1.75x`).

---

## 3. Cinematography & Camera Craft Registry (`world_rules.cinema_camera_craft_v3`)

Modules: `cinema_grammar_v3.py`, `production_design.py`, `film_qc_engine.py` (Gate 3E)
**Restraint ceiling:** `<= 20%` specialty shots on final expanded timeline; `0` consecutive specialty shots; never split `character_entrance -> character_cross`; single-clip shoes→face reveals remain strictly `HARD`-banned.

| Phase | Technique | Motion & Lens | Max Keep | Key Safety / QC Contract |
|---|---|---|---|---|
| **1 (Static)** | `environment_static` | Static, `35–50mm` | `4.0s` | Zero people/silhouettes/reflections; zero cast refs; `static_face_free`. |
| **1 (Static)** | `high_diagonal_35_static` | Static, `28mm`, `-35°` pitch, `0°` roll | `4.0s` | Dedicated approved `elev_diag_35` plate; exact furniture & bank parity. |
| **1 (Static)** | `authority_low_static` | Static, `50mm`, `+10°` pitch, `0°` roll | `6.0s` (`8.0s` dlg) | Face visible in Frame 0; natural dignity without ceiling clutter. |
| **1 (Static)** | `footwear_detail_static` | Static, `50mm`, `0.20m` height | `2.5s` | Footwear kept (`hide_footwear=False`); zero face prose; cut to anchored face shot. |
| **2A (Motion)** | `environment_lateral_slider` | Pure horizontal slider, `35mm` | `4.0s` | Gate 3E `lateral_slider`: monotonic `tx`, vertical scale `sy` zoom check, 2-plane parallax residual, `0` faces. |
| **2A (Motion)** | `dolly_push_in_slow` | Slow forward dolly, `50mm` | `4.5s` | Gate 3E `dolly_push_in`: `+2%..+22%` monotonic scale, continuous face presence. |
| **2A (Motion)** | `rack_focus_static` | Locked tripod optical focus shift, `85mm` | `4.0s` (`6.0s` dlg) | Gate 3E `rack_focus`: locked camera drift/zoom + band sharpness shift check. |
| **2B (Arrival)** | `arrival_tilt_feet_to_hand` | Monotonic vertical tilt-up `0.25m->1.05m`, `50mm` | `3.4s` | Gate 3E `vertical_tilt_up_face_free`: frontal + profile Haar face ban, architectural line-orientation horizon roll (`<= 2.5°`), exterior threshold plate. |
| **3 (Static)** | `frame_within_frame_static` | Static, `50mm`, `0°` roll | `5.0s` (`6.0s` dlg) | Defocused doorway jamb / window mullion / pillar along `10–18%` edge; face 100% unobstructed. |
| **3 (Static)** | `short_sided_tension_static` | Static, `65mm`, `0°` roll | `5.5s` (`6.5s` dlg) | Sets `look_room_grammar="short_sided_tension"`; subject near looked-at edge with `55–65%` negative space behind. |
| **3 (Static)** | `depth_layer_two_shot_static` | Static, `50mm`, `0°` roll | `5.5s` (`7.0s` dlg) | Separates FG primary (`z_depth="fore"`) and BG witness (`z_depth="back"`) preserving exact 180° & bank order. |

---

## 4. Performance Direction & Editorial Rhythm (`world_rules.directing_craft_audit_v1`)

Module: `src/muse_studio/core/director_treatment.py`

- **Playable Micro-Behaviors (`CRAFT_UNFILMABLE_INTERNAL_PROSE`, `WARN`)**: Flags abstract internal states (`feels deeply betrayed`, `remembers`, `secretly wishes`, `seething internally`) lacking observable physical verbs and attaches a concrete `SUBTEXT_TO_BEHAVIOR` cue (jaw tension, slow swallow, gaze drop, grip shift, stillness).
- **Editorial Rhythm Contrast (`CRAFT_EDITORIAL_METRONOME`, `WARN`)**: Flags `>= 5` consecutive non-transition shots within `±0.4s` duration to avoid mechanical AI metronome pacing.
- **Post-Turn Reaction Landing (`CRAFT_MISSING_POST_TURN_REACTION`, `WARN`)**: Flags `is_scene_turn` or high-intensity (`>= 4`) spoken lines that cut straight into another spoken line without a silent listener reaction or `>= 0.8s` reaction hold.

---

## 5. Human–Machine Causality & Cross-Artifact Integrity (`L-PREVIEW-002`)

Modules: `machine_causality.py`, `film_qc_engine.py` (Gate 3E-Object), `flow_film_bridge.py`

1. **Unconditional Preflight & Effective-Request Causality**: Catches `MACHINE_UNMOTIVATED_OPERATION`, `MACHINE_PARKED_WHEEL_LOCK_MISSING`, `MACHINE_CONFLICTING_OPENING_VS_ACTION`, and `MACHINE_REACTION_BEFORE_OPERATOR` while permitting prior-scene `established_running`, `autonomous_machine` / background utilities, camera rigs, backdrop paths, and valid `"after/when"` subordination.
2. **Moving-Camera Stationary Object QC (Gate 3E-Object)**: Runs `analyze_moving_camera_object_motion()` on `allow_camera_motion=True` shots containing parked wheeled vehicles — masks only YuNet face+upper-torso boxes (leaving cab/hood/wheels under a seated driver monitored), applies 2nd rigid 3D depth-plane parallax tolerance, and explicitly returns `status="NOT_RUN"` (`LOCAL_MEDIA_MISSING`) when media is absent.
3. **Hash Sync & Anti-Boilerplate Receipts**: `verify_artifact_sync()` invalidates stale approvals/manifests on any post-approval beat (including cleared fields) or image edit; `validate_review_receipts()` rejects loop-generated boilerplate PASS receipts, missing `media_path`, missing causality criteria, and missing media marked PASS.

---

## 6. Spotted Score, Motivated Silence & Sound Bridges (`world_rules.sound_spotting_v1`)

Modules: `cinema_audio_engine.py`, `master_assembler.py`

- **`music_cue` State Machine** (`silent` | `enter` | `hold` | `swell` | `drop_to_silence`): When any shot specifies an explicit entry/silence cue, score stays silent until the first `enter`/`swell` rather than running wall-to-wall from `0.0s`.
- **True-Zero Silence Pockets (`silence_pocket_s`)**: Carves smooth cosine fade-out to strict `0.0` amplitude (`RMS < 1e-6`) across `[t_start, t_start + silence_pocket_s]` ahead of turning-point lines, applied upstream of `me_bus` creation so `dialogue + M&E == mix` null-sum and `-16.0 LUFS` loudness invariants remain intact.
- **Per-Boundary Sound Bridges (`sound_bridge_prelap_s`)**: Clamped `[0.0, 1.25s]` J-cut ambience pre-lap per location transition (`build_scene_ambience_track(..., pre_lap_per_cut=...)`), pairing cleanly with `jl_speech_v1` and `foley_on_action_v1`.

---

## 7. Model-First Open Contracts, Scratch-Audio Animatic & Dailies Recut (`world_rules.model_first_contracts_v1`)

Modules: `model_first_contracts.py`, `animatic_builder.py`, `dailies_recut.py`, `lane_plan.py`, `film_qc_engine.py`  
Full workflow guide: `docs/production/MODEL_FIRST_STUDIO_WORKFLOW.md`

- **Zero Silent Semantic Mutation (`compile-contracts`)**: Validates open `ScenePackage` (`scene_packages.json`: custom world geography, motivated lighting polarity, dedicated reverse plates, Planned vs Observed `plate_sha256` reconciliation) and `authored_shots.json` (`state_pre` -> `state_post` replay, context-aware micro-action risk vs macro door/prop actions, non-truncating prompt budget, 2-round `BLOCKED_NO_PROGRESS` retry cap), writing `shots_manifest.json` + `contract_adaptation_report.json` (`total_semantic_mutations: 0`).
- **Compositional Trajectory Primitives**: Open `camera_contract.motion_primitive` maps directly to calibrated Gate 3E verifiers; unsupported custom motions return `trajectory_verdict: "UNVERIFIED"` (`DEFECT_CAMERA_TRAJECTORY_UNVERIFIED`) rather than inheriting a preset's PASS.
- **Scratch-Audio Creative Animatic Gate (`animatic --scratch-audio`)**: Synthesizes local per-character voice-contrasted scratch dialogue + procedural sound cues + J/L-cuts + true-zero `silence_pocket_s`; emits `CREATIVE_ANIMATIC_ELIGIBLE` only when `placeholder_slates_count == 0` and `speech_clipping_shots == []` (`PLACEHOLDER_TIMING_ONLY` otherwise).
- **Dailies → Selects → Scene Recut (`dailies-recut packet` / `apply`)**: Evaluates adjacent-cut luma/chroma compatibility and speech spans so an independent reviewer (`gpt-6-astra`) trims for acting & rhythm inside `[qc_max_trim_in_s, qc_max_trim_out_s]` without clipping spoken ASR dialogue.

---

## 8. Production Discipline & Acceptance Separation

- Always verify **Stills before Video** (contact sheets `<= 1280px` audited by an independent reviewer).
- Always keep **`TECHNICAL PASS`**, **`PRODUCT PROOF`**, and **`OWNER ACCEPTANCE`** separate; never promote DEV changes to `stable` without Owner sign-off.
- Every repeated defect is fixed first in the stage that missed it (model field, preflight gate, QC metric, or skill rule), backed by a regression test, and then fixed in the film.
