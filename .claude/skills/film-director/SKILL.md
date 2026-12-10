---
name: film-director
description: Author or review a drama film package (01_story -> 04_shots -> plan).
---

# Film director
- Fix defects in the stage that should have caught them, then in the film (`docs/production/PIPELINE_CRAFT_AND_GATEWAY_ARCHITECTURE.md`).
- Enforce `SceneWorld` (asymmetric barrier surfaces & locked fixtures), `ShotState` (`RoleActionChain` occupational tasks + `PropCustodyLedger` + `posture_lock` + wearer-left handedness, `horizontal_flip=False`), and `ShotView` (`Z0..Z3` sightlines).
- **Cinematography & Editing Craft (`cinema_camera_craft_v3`, see shared `film-craft/references/cinematography-and-editing.md`)**:
  - Author specialty camera setups explicitly in source beats (`camera_craft: {version: 3, technique, motivation, view_id, ...}`) under opt-in `world_rules.cinema_camera_craft_v3: true` (requires `cinema_staging_v2: true`).
  - Phase 1 static-first registry: `environment_static` (≤4.0s, zero people/refs), `high_diagonal_35_static` (≤4.0s, dedicated elevated plate, roll `0°`, preserves banks & sole armchair), `authority_low_static` (`+10°`, face in Frame 0), `footwear_detail_static` (≤2.5s, locked camera, retains footwear, zero face prose → cut to ordinary anchored face shot). Never author single-clip shoes→face tilts without verified end-frame anchoring.
  - Enforce restraint budget (`<= 20%` specialty shots on final expanded timeline, 0 consecutive, never splitting `character_entrance -> character_cross`), validate effective route capability, approve profile-specific stills before video, review neighboring cuts with sound (J/L boundaries & reaction holds), and record failed craft hypotheses in the lessons ledger.
- Validate the **effective provider request** post-adaptation (`Muse` multi-ref ~10s vs `Google Flow v2` `max_refs=0`, `first_frame`+`last_frame`, `Veo 3.1 - Lite` `4..8s` timed speech capacity, unique visual cast descriptors).
- Restage RED beats before stills; locked looks are never re-described in prompts.
- Muse sends need no spend approval (`OWNER_POLICY.md`); other providers (Flow) require Owner approval.
- Report technical PASS, product proof, and Owner acceptance separately.
