---
name: muse-director
description: Direct a film through muse_studio stages 1-8 (SRT -> bible -> compile -> keyframes -> preflight -> animatic -> videos -> qc-audit -> assemble -> deliver).
---

# Muse director (domain essentials)

## Order and gates

- Use [DEV_WORKFLOW.md](../../../docs/production/DEV_WORKFLOW.md) to resume, select the host image tool, verify the runtime and apply the gate order. Always ask the Owner before Muse IMAGE fallback.
- The 120-second The Last Train pilot uses the model-first contracts in [the craft reference](../../../docs/production/MODEL_FIRST_STUDIO_WORKFLOW.md). Record independent plate review with the actual reviewer identity. Hold video until the hash-bound continuity verdict and creative scratch-audio animatic pass. Dispatch authorized native Muse video from the verified DEV runtime.
- Legacy compiler commands remain available for regression fixtures. Keep their outputs separate from the fresh pilot.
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
- **Timed speech capacity.** Budget `required_s = pre_action + words/2.4 + pause + reaction + handles` inside the effective Muse request ceiling. Restage RED before stills. Verify contact sheets, full playback, timecoded cut boundaries and sound.
