# FilmStudio — Model-First Studio Operating Workflow (`model_first_contracts_v1`)

> **Core Principle (Converged Architecture & Craft Standard):**  
> Frontier Director Agents (**Antigravity / Claude / Codex**) own **100% of creative filmmaking decisions** across any genre, setting, or language. Python acts strictly as a **Thin Deterministic Kernel**: validating explicit contracts, replaying cross-shot state, tracking Planned vs Observed pixel truth, executing provider lanes, measuring media physically, and logging requested-vs-effective diffs — **never silently rewriting dramatic action or truncating authored prompts**.

---

## 1. The 9-Step Studio Operating Sequence

Run sequential passes under **one accountable Director** and **one integration writer** (no multi-agent bloat):

1. **Scene Intention (Dramatic Breakdown First)**
   - Before writing a single shot, answer four questions per scene:
     1. *Whose objective drives the scene?*
     2. *What force/person resists it?*
     3. *Where is the irreversible turn (`turn_beat_id`), and how does power/value shift (`+`, `-`, `+-`, `-+`)?*
     4. *What single physical detail or motif must the audience notice?*
2. **Look / Voice & Geography Lock (`scene_packages.json`)**
   - Lock character anchors, early voice profiles (`voice_profile`), and only the geography needed to stage the scene: `zones`, `doors`, `barriers`, `movement_lanes`, `camera_islands`, `lighting_motivation` (`key_source`, `key_screen_side_by_island`, `practicals`), and `approved_views` (dedicated master & reverse plates — `horizontal_flip=False` always).
   - After rendering plates, inspect pixels via independent review (`gpt-6-astra`) and bind **Observed State** (`compile-contracts <P> --record-observed-plate <plate_ref> --scene <SC> --landmarks "..." --reviewer agent:gpt-6-astra`). Editing a plate invalidates stale observed locks automatically.
3. **Coverage & Purposeful Performance Cards (`authored_shots.json`)**
   - Direct *purposeful playable action* (`"holds back the accusation until Elena lowers her gaze to the ledger"`), never generic reusable mannerisms (`"jaw tightens"` on every beat) or unfilmable mind-reading prose.
   - Design out AI-hostile micro-physics upfront: restage small-object handoffs, live handwriting, crowd choreography, and unanchored floor-to-face single-clip tilts into pre-placed prop inserts, off-screen sound causality, or 2-shot Match-on-Action cuts.
   - Declare explicit `state_pre` and `state_post` per shot (`present`, `visible_in_frame`, `zone`, `posture`, `screen_side`, `props_held`) so continuity is verified mathematically rather than guessed from English prose.
4. **Validated Shot Contracts (`compile-contracts`)**
   - Run `python -m muse_studio.cli compile-contracts <project_dir>`.
   - Zero silent semantic mutations (`total_semantic_mutations == 0` in `contract_adaptation_report.json`). Any state jump, duration overflow, prompt-budget overflow, empirical micro-action risk, **weather-vs-enclosure contradiction** (`WORLD_WEATHER_ENCLOSURE_CONTRADICTION`), **dropped set enclosure** (`WORLD_SET_ENCLOSURE_DROPPED`), **off-frame lower-body/footwear/waist-button tokens in tight/medium crops** (`FRAMING_OFFFRAME_LOWER_BODY_TOKEN`), **lateral head-only turn lacking 3/4 torso/shoulder yaw alignment** (`ANATOMY_HEAD_TORSO_TORSION_RISK`), **outer-garment buttoned-vs-open flip across cuts** (`WARDROBE_FASTENER_STATE_CONTRADICTION`), **consecutive same-subject `<1.75x` axial jump cut** (`STATE_AXIAL_JUMPCUT_SAME_SUBJECT`), **active prop erasure** (`PROP_NEGATION_CONTRADICTION`), **empty visible zone while occupied** (`VISIBLE_ZONE_MISSING_CHARACTER`), **cross-location teleport** (`NARRATIVE_LOCATION_TELEPORT` / `NARRATIVE_CAST_TELEPORT_ACROSS_SCENES`), or **unmotivated frozen entrance/exit** (`NARRATIVE_UNMOTIVATED_ENTRANCE` / `NARRATIVE_UNMOTIVATED_EXIT`) fails closed with structured finding IDs and a 2-round no-progress guard (`BLOCKED_NO_PROGRESS` forces scene restaging rather than endless paraphrasing).
5. **Keyframes, Forensic Continuity Gate (`continuity-audit`) & Scratch-Audio Animatic Edit Gate (`animatic --scratch-audio`)**
   - Render scene keyframes, then **BEFORE any video spend**, run `python -m muse_studio.cli continuity-audit <project_dir> build --stage keyframes` to generate:
     - `1280x776` **shadow-lifted (`gamma=1.45`) 4-Quadrant Forensic Anatomy Cards** (`Q1` full frame, `Q2` 2x Cervical Head–Neck–Shoulder zoom, `Q3` 2x Mid-Torso / Garment Fastener / Hands zoom, `Q4` 2x Lower-Body / Limb zoom — never grade anatomy from dark `420px` thumbnail grids!).
     - **Neutral `A | B` consecutive Cut-Pair cards** (`Shot N tail | Shot N+1 head` with spoken dialogue ONLY, zero `treatment.json` / author rationale).
     - Automated pixel telemetry (`AUTO_CANOPY_RAIN_STREAKS_DETECTED`, `AUTO_SAME_LOCATION_BACKDROP_DRIFT`, `AUTO_CROSS_LOCATION_HARD_JUMP`, `AUTO_NEW_CAST_APPEARANCE`).
   - Run an **independent Cold-Audience Reviewer** (blind to `treatment.json`/`authored_shots.json`) on the pack and lock its SHA-256-bound verdict (`continuity-audit <P> record --stage keyframes --verdict <json>` + `continuity-audit <P> check --stage keyframes`) covering all **7** fail-closed checks: `weather_roof_physics`, `set_architecture_match`, `anatomy_limb_count`, `cervical_head_torso_alignment`, `spatial_entrance_causality`, `visible_zone_honesty`, `wet_dry_costume_continuity`.
   - Build the timed Scratch-Audio + Sound-Cue Animatic: `python -m muse_studio.cli animatic <project_dir> --scratch-audio`.
   - Require `animatic_verdict_tier == "CREATIVE_ANIMATIC_ELIGIBLE"` (`0` placeholder slates, `0` clipped spoken lines, audible per-character voice contrast, J/L-cut overlaps, sound bridges, and true-zero `silence_pocket_s`) before dispatching video generation waves.
6. **Runtime-Lane Video Generation (`studio-rt-*`)**
   - Dispatch strictly through a verified runtime tag (`studio-rt-<yyyymmdd>-<n>`) across pooled Muse accounts.
7. **Technical QC & Compositional Trajectory Verification (`qc-audit`)**
   - Runs stream decode, freeze/blackout, luma flicker, YuNet face identity, Faster-Whisper ASR, and compositional Gate 3E (`camera_contract.motion_primitive`). Unsupported custom camera motions remain explicitly **`UNVERIFIED`** (`DEFECT_CAMERA_TRAJECTORY_UNVERIFIED`) — never inheriting a preset's `PASS`.
8. **Independent Dailies → Selects → Scene Recut (`dailies-recut`)**
   - Build dailies packet: `python -m muse_studio.cli dailies-recut <project_dir> packet`.
   - Independent reviewer (`gpt-6-astra`) selects takes & exact `[in_s, out_s]` edit points for **acting conviction, reaction timing, and adjacent-cut luma/motion match** — not merely "longest raw passing window" (eliminating dead air while `dailies_recut` enforces QC bounds and protects every spoken ASR word).
   - Apply recut EDL: `python -m muse_studio.cli dailies-recut <project_dir> apply --selects <selects.json>`. Generate pickup coverage only if the recut reveals a real storytelling gap.
9. **Final Sound Spotting, Master Assembly & Separated Acceptance (`assemble`)**
   - Assemble 1080p @ 24fps master with spotted score (`music_cue`), true-zero `silence_pocket_s` upstream of M&E bus, per-cut `sound_bridge_prelap_s`, `-16.0 LUFS`, and verified M&E stem null-sum (`stem_ok=true`).
   - Report **`TECHNICAL PASS`**, **`PRODUCT PROOF`**, and **`OWNER ACCEPTANCE`** strictly separately.

---

## 2. AI Video Production Realism Matrix (Muse / Flow)

| Tier | Filmmaking Techniques | Studio Rule |
|---|---|---|
| **High-ROI Backbone** | Image-conditioned compositions from approved plates/KFs, single clear physical actions, concise dialogue (`<= 18` words), listener reaction shots (L-cuts), static object inserts, off-screen sound causality, editorial sound bridges. | Default vocabulary for 80%+ of scene coverage. |
| **Measured Motion Primitives** | `lateral_slider`, `dolly_push_in`, `rack_focus`, `vertical_tilt_up_face_free` (`0.25m->1.05m`), doorway entrances, seated↔standing with clear start/end posture & edit handles. | Allowed when verified by calibrated Gate 3E primitives + independent dailies review. |
| **Restage by Default** | Finger-precise small-object handoffs (keys/coins/pills/clasps), live legible handwriting/documents in video, multi-speaker simultaneous blocking, crowd choreography, single-clip shoes-to-face tilts. | Rejected by `compile-contracts` unless explicitly flagged as an isolated R&D test; restage via cause/insert/reaction cuts. |
