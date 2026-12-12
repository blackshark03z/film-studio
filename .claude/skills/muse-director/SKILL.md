---
name: muse-director
description: Direct a film through muse_studio stages 1-8 (SRT -> bible -> compile -> keyframes -> preflight -> animatic -> videos -> qc-audit -> assemble -> deliver).
---

# Muse director (domain essentials)

## Order & Traps
- **Model-First Open Contract Lane (`world_rules.model_first_contracts_v1: true`, `docs/production/MODEL_FIRST_STUDIO_WORKFLOW.md`)**:
  - Author `story_bible.json` + `treatment.json` + `scene_packages.json` (with `physical_world` enclosure/weather boundary) + `authored_shots.json` (framing-scoped wardrobe, explicit `scene_transition` & `entrance_mode`) -> `compile-contracts <P>` (`0` silent mutations, enforces physical weather/enclosure, lower-body token stripping, visible-zone occupancy, cross-scene & entrance causality) -> render & inspect anchors/plates via `lane-design` & record pixel truth (`compile-contracts <P> --record-observed-plate ...`) -> render keyframes -> **`continuity-audit <P> build|record|check --stage keyframes`** (shadow-lifted `gamma=1.45` anatomy crops + neutral `A | B` cut-pairs + Cold-Audience blind verdict, NEVER dark `420px` thumbnail-only review!) -> `animatic <P> --scratch-audio` (require `CREATIVE_ANIMATIC_ELIGIBLE`, `0` slates) -> runtime video waves -> `qc-audit <P>` -> `dailies-recut <P> packet` -> independent selects -> `dailies-recut <P> apply --selects <json>` -> `assemble <P>` -> **`continuity-audit <P> build|record|check --stage master`**.
- **Legacy Compiler Lane (`model_first_contracts_v1` OFF)**: Stage 3 runs twice: `compile --beats <abs beats.json> [--cinematic-cutaways]` -> `keyframes` -> `compile` (same flags) -> `preflight <P> --no-srt-gate` (for excerpts).
- Pass `--beats` / `--srt` / `--output` as **absolute paths** with `PYTHONIOENCODING=utf-8`.
- Never hand-edit `compiled_prompt` or `shots_manifest.json`; fix `beats.json` / `story_bible.json` and recompile.
- Strict compile requires `id`, `look_verbatim`, `anchor_image` (ASCII filename) per character, and `look_verbatim` per location.
- **3-Contract Continuity & Jump-Cut Guards (`SceneWorld` + `ShotState` + `ShotView`, `docs/production/DIRECTOR_CRAFT_PLAYBOOK.md`)**:
  - Physical zones (`staff_well` vs `visitor_corridor`, bedside vs armchair) belong to `SceneWorld` and character marks, never to OTS screen-projection edges; OTS sightlines lock `Camera Zone -> Z0 Shoulder -> Z1 Dividing Barrier -> Z2 Target -> Z3 Sightline Backdrop` with `horizontal_flip=False`.
  - Every shot requires an explicit `RoleActionChain` task/state (`arrival -> cross -> dialogue -> listening -> solo_aftermath`) and `PropCustodyLedger` continuity. On `character_cross` End-Mark Lock, place the destination ally center-left/center-right to leave open landing floor on the target side matching the next dialogue bank order.
  - **Gate 9 / 9B / 9C**: never cut on the same plate/bank dropping or adding a co-bank partner at `<1.75x` lens step (`CS2_SAME_BANK_VANISH_JUMPCUT`), nor repeat identical-plate solo or multi-person framing at `<1.75x`. Step in to a `>=85mm` Close-Up (`>=1.75x`), hold the two-shot, or cut to the opposite bank.
  - Pin articulated background fixtures (`doors, cabinets, windows`) closed/motionless unless targeted; static shots pass Gate 3A (drift/zoom) & Gate 3B (`analyze_unattended_background_motion`).
- **Human–Machine Causality & Receipt Integrity (`L-PREVIEW-002`, `python -m muse_studio.core.machine_causality`)**:
  - Audit manifests and effective requests unconditionally for `MACHINE_UNMOTIVATED_OPERATION`, `MACHINE_PARKED_WHEEL_LOCK_MISSING`, `MACHINE_CONFLICTING_OPENING_VS_ACTION`, and `MACHINE_REACTION_BEFORE_OPERATOR`.
  - Moving-camera shots with parked wheeled vehicles run Gate 3E-Object (`analyze_moving_camera_object_motion` with 2nd-plane 3D parallax tolerance & face/torso-only masking); missing media returns `NOT_RUN` / `LOCAL_MEDIA_MISSING` (never silent PASS).
  - Enforce cross-artifact SHA-256 sync (`verify_artifact_sync`) and per-shot, per-criterion hash-bound review receipts (`validate_review_receipts`; reject boilerplate loops).
- **Director's Treatment, Performance & Editorial Audits (`director_treatment_v1`, `directing_craft_audit_v1`, `sound_spotting_v1`, opt-in default OFF)**:
  - Load structured treatment (`story_bible["director_treatment"]` > `treatment.json` > `treatment.md`) to audit value-charge polarity, `0..5` intensity jumps (`<=2` without `jump_cause_beat`), 3-stage motifs (`plant -> develop -> payoff`), and `reserved_devices` hoarding.
  - Lint unfilmable mind-reading prose into observable `SUBTEXT_TO_BEHAVIOR` cues, flag metronome duration runs (`>=5` within `±0.4s`), check post-turn listener reactions, and spot `music_cue` (`silent`/`enter`/`hold`/`swell`/`drop_to_silence`), true-`0.0` `silence_pocket_s`, and per-cut `sound_bridge_prelap_s` upstream of M&E bus mixing (`stem_ok=true`).
- **Cinematography Craft v3.5 (`world_rules.cinema_camera_craft_v3: true`, default OFF; requires `cinema_staging_v2: true`)**:
  - Static profiles: `environment_static`, `high_diagonal_35_static`, `authority_low_static`, `footwear_detail_static`, `frame_within_frame_static`, `short_sided_tension_static`, `depth_layer_two_shot_static`.
  - Motion profiles (Gate 3E trajectory + profile-face + line-orientation roll verified): `environment_lateral_slider`, `dolly_push_in_slow`, `rack_focus_static`, `arrival_tilt_feet_to_hand` (paired in 4-Beat Dramatic Arrival: `arrival_tilt_feet_to_hand` -> `character_entrance` -> `occupant_turn_reaction` -> `character_cross`).
  - Keep `<= 20%` specialty ratio, `0` adjacent specialty shots, approved dedicated plates, and ordinary static fallback if 2 takes fail.
- **Timed Speech Capacity & Dual-Gateway Parity**: budget `required_s = pre_action + words/2.4 + pause + reaction + handles` within active route ceilings (`Muse` ~10s / `<= 20` words; `Flow Veo 3.1 - Lite` `4..8s` / `<= 14` words; `Flow Omni 1.2 Flash` `3..15s`); restage `RED` actions before stills; review media as downscaled contact sheets (`<= 1280px`) AND verify timecoded cut boundaries + sound.
