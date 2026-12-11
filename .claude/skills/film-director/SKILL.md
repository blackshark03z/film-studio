---
name: film-director
description: Author or review a drama film package (01_story -> 04_shots -> plan).
---

# Film director
- Fix defects in the stage that should have caught them, then in the film (`docs/production/DIRECTOR_CRAFT_PLAYBOOK.md` & `docs/production/PIPELINE_CRAFT_AND_GATEWAY_ARCHITECTURE.md`).
- **Director's Treatment & Craft Audits (`director_treatment_v1`, `directing_craft_audit_v1`, opt-in default OFF)**:
  - Author `story_bible["director_treatment"]` (or `treatment.json` / `treatment.md` fenced JSON): scene `value_charge` (`+`/`-`/`+-`/`-+`, no flat >=3 runs without `flat_justified`), emotional intensity curve (`0..5`, no `|delta| > 2` jumps without `jump_cause_beat`), 3-stage `motifs` (`plant -> develop -> payoff`), and `reserved_devices` (`first_closeup`, `first_dolly_push_in`, `first_silence`).
  - Write playable physical micro-behaviors (`SUBTEXT_TO_BEHAVIOR`), never abstract mind-reading prose (`feels betrayed`, `remembers`); avoid metronome editing (`>=5` shots within `±0.4s`) and leave post-turn silent reaction landings after `is_scene_turn` lines.
- **3-Contract Continuity & Jump-Cut Guards (`cinema_staging_v2`)**:
  - Enforce `SceneWorld` (asymmetric barrier surfaces & locked fixtures), `ShotState` (`RoleActionChain` occupational tasks + `PropCustodyLedger` + `posture_lock` + wearer-left handedness, `horizontal_flip=False`), and `ShotView` (`Z0..Z3` sightlines).
  - Never cut on the same bank/plate dropping or adding a partner at `<1.75x` lens step (**Gate 9B `CS2_SAME_BANK_VANISH_JUMPCUT`**) or repeat identical-plate multi-person setups at `<1.75x` (**Gate 9C `CS2_AXIAL_JUMPCUT_MULTI_SUBJECT`**); step in `>=1.75x` (`>=85mm` Close-Up), hold the two-shot, or cut to the opposite bank.
  - Use **4-Beat Dramatic Arrival** (`arrival_tilt_feet_to_hand` 3/4 rear exterior `0.25m->1.05m` face-free -> `character_entrance` Match-on-Action -> `occupant_turn_reaction` -> center-left End-Mark-locked `character_cross`) for high-tension entrances.
- **Cinematography Craft v3.5 (`world_rules.cinema_camera_craft_v3: true`, requires `cinema_staging_v2: true`)**:
  - Phase 1 static: `environment_static` (≤4.0s, zero cast refs), `high_diagonal_35_static` (≤4.0s, dedicated elevated plate, roll `0°`), `authority_low_static` (`+10°`, face in Frame 0), `footwear_detail_static` (≤2.5s, locked camera, zero face prose).
  - Phase 2A/2B motion: `environment_lateral_slider`, `dolly_push_in_slow`, `rack_focus_static`, `arrival_tilt_feet_to_hand` (face-free `<=3.4s`, Gate 3E profile-face + line-orientation roll verified). Never author single-clip shoes→face tilts without verified end-frame anchoring.
  - Phase 3 static compositions: `frame_within_frame_static` (architectural edge 10–18%, face unobstructed), `short_sided_tension_static` (`65mm`, `look_room_grammar="short_sided_tension"`, 55–65% negative space behind), `depth_layer_two_shot_static` (FG/MG-BG depth separation preserving 180° & bank order).
  - Enforce restraint budget (`<= 20%` specialty shots on final timeline, 0 consecutive, never splitting `entrance -> cross`).
- **Human–Machine Causality & Cross-Artifact Integrity (`L-PREVIEW-002` `machine_causality.py`)**:
  - Never depict an operable vehicle/machine idling or reacting without an operator at controls (acting *before* the reaction) or an established running prior shot; parked vehicles with active engine events require explicit wheel-lock wording; Gate 3E-Object catches self-moving parked vehicles during camera moves without banning valid camera motion.
  - Keep screenplay/beat/manifest/first-frame/effective-prompt SHA-256 synced; post-approval edits invalidate stale receipts; reject copy-pasted loop PASS receipts or missing media marked PASS (`NOT_RUN` / `UNVERIFIED` instead).
- **Spotted Sound Direction (`sound_spotting_v1`, opt-in default OFF)**: spot `music_cue` (`silent`/`enter`/`hold`/`swell`/`drop_to_silence`), true-zero `silence_pocket_s` before turning lines, and per-cut `sound_bridge_prelap_s` across location transitions rather than wall-to-wall music.
- Validate the **effective provider request** post-adaptation; restage RED beats before stills; Muse sends need no spend approval (`OWNER_POLICY.md`), other providers (Flow) require Owner approval; report `TECHNICAL PASS`, `PRODUCT PROOF`, and `OWNER ACCEPTANCE` separately.
