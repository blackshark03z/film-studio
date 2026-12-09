# Film Studio — Canonical Mise-en-Scène, Continuity & Dual-Gateway Architecture

Updated: 2026-12-09 | Validated via empirical 30-shot drama pilot audit + dual-stream `gpt-6-astra` (`high`) architectural review.

## 1. Core Architectural Principle

**Screen composition is a camera projection, never persistent physical state.**
Using 2D screen labels (`screen-left` / `screen-right`), role defaults, or flat location prose as world state causes:
- **Counter/Barrier Inversion (`1:25`, `2:01`)**: Over-the-shoulder (`OTS`) reversals assign zones from projected frame edges instead of world coordinates, flipping inner staff outside onto public visitor rims.
- **Posture & Mirror Drift (`0:30`)**: Tight crops without posture/support locks default standing actors to seated desk poses, and horizontal image flips invert wearer-left badges/partings.
- **Prop Custody Teleportation (`#05–#06 -> #07`)**: Keying occupational props to screen bank synthesizes clipboards mid-scene without a pickup event.
- **Unattended Fixture Animation (`2:19`)**: Unpinned articulated background nouns (`glass-doored cabinet`, exterior windows) animate autonomously while global camera drift stays near `0 px`.
- **Mannequin / Idle-Nod Acting (`2:26`)**: Sanitizing risky hand verbs into generic stillness erases dramatic task progression during solo and aftermath beats.

Every compiler, keyframe planner, gateway bridge (`Muse` and `Google Flow v2`), still gate, and video QC gate must consume **three shared authoritative contracts**:

1. **`SceneWorld`** — Immutable room coordinate frame, named walls, floor zones (`staff_well`, `visitor_corridor`, `near_bedside_lane`, `armchair_window_zone`), asymmetric barriers (`concave_inner` vs `convex_outer` surfaces), fixed landmarks, and articulated `Fixture` locks (`motion_policy: "locked"` unless targeted by an authorized event).
2. **`ShotState`** — Per-character and per-prop causal state across `[state_in -> action -> state_out]`:
   - `CharacterShotState`: `(role_archetype, duty_goal, phase, world_zone_id, posture_lock{in, out, support_id}, hand_custody_in/out, micro_action_phase, attention_target, wearer_asymmetry_locks)`.
   - `PropCustodyLedger`: Single physical location per prop (`held(cid, hands)` | `surface(surface_id)` | `stored(container_id)`); every change requires an explicit `CustodyEvent`.
   - `RoleActionChain`: Preserves dramatic/occupational intent through executable low-risk representations (`single_generated_action` | `split_action_with_insert` | `motivated_occlusion` | `editorial_ellipsis`), never erasing tasks into aimless nodding.
3. **`ShotView`** — Camera-derived sightline projection (`camera_zone_id`, viewing azimuth, depth layers `Z0` foreground shoulder -> `Z1` dividing barrier surface -> `Z2` subject plane -> `Z3` sightline background wall, `visible_at_start` / `visible_at_end`, azimuth-matched setup references with `horizontal_flip = False`).

---

## 2. Canonical Domain Vocabulary

| Concept | Definition & Single Responsibility |
|---|---|
| `SceneWorld` | Right-handed room layout: walls, floor zones, asymmetric barrier surfaces, landmarks, and articulated fixtures. |
| `BarrierSurface` | Named side of an asymmetric divider (`staff_inner`, `visitor_outer`, `counter_top`, `near_bed_rail`, `headboard`). |
| `FixtureLock` | Articulated set element (`door`, `cabinet`, `drawer`, `window`) locked to `closed/static` unless an authorized beat mutates it. |
| `CharacterShotState` | Character's occupational duty, `world_zone_id`, `posture_lock`, `hand_custody`, active micro-task, and gaze target at shot `k`. |
| `RoleActionChain` | Causal sequence of occupational/dramatic micro-tasks (`arrival -> cross -> active_exchange -> listening -> solo_aftermath`). |
| `PropCustodyLedger` | Invariant tracking of who holds or which surface supports every story and occupational prop across cuts. |
| `WearerHandedness` | Anatomical garment/prop side (`wearer-left lapel badge`), invariant under body rotation; horizontal flipping is forbidden. |
| `ShotView` (`Z0..Z3`) | Camera position + sightline order (`Z0` FG occluder, `Z1` barrier, `Z2` focal actor, `Z3` sightline backdrop). |
| `TimingPlan` | `(pre_action_s, required_speech_s, pause_s, reaction_s, handle_s)` mapped to `(generated_duration_s, retained_trim_window_s)`. |
| `EffectiveProviderPlan` | Final post-bridge request (`model`, `duration_s`, `first_frame`, `last_frame`, `extra_refs`, transformed prompt) validated before send. |

---

## 3. Shared Core vs Gateway-Specific Contract (`Muse` vs `Google Flow v2`)

| Dimension | Shared Core Contract | `Muse` Gateway (`MiniMax H3 / Muse Studio`) | `Google Flow v2` Gateway (`Veo 3.1 - Lite` & `Omni 1.2 Flash`) |
|---|---|---|---|
| **Reference Semantics** | Approved setup still (`T0`) + cast identity + world geometry | Up to `9` refs (`Image 1` = `T0` setup + `Image 2..N` = cast face/turnaround anchors); strong multi-ref identity retention | `Khung hình` start-frame lane has **`max_refs = 0`** and dedicated `first_frame` + `last_frame` slots; identity relies on endpoints + unique visual descriptors |
| **Duration & Speech Budget** | `required_s = pre + words/2.4 + pause + react + handles` | Native `~10s` generation (`4..15s` schema), trimmed by `trim_quality` to longest clean passing window (`<= 20` words comfortable) | **`Veo 3.1 - Lite` hard ceiling `[4, 8]s`** (`<= 14` words max with handles!); `> 8s` or dense dialogue must split beat or route to `Omni 1.2 Flash` (`3..15s`, tiered `3 cr/s <=10s`, `6 cr/s >10s`) |
| **Low-Action & Snapped Holds** | Every hold requires an active task or stimulus; no empty time | Holds `> 5.5s` without task cause background door/cabinet hallucinations -> cap non-speech solo shots at `<= 5.0s` + concrete task | `hybrid_saver` snapping (`5->6s`, `7->8s`) adds `+1s` tail -> must budget explicit `[T-1s..Ts]` occupational settle or pin `last_frame` |
| **Endpoint (`T_end`) Control** | `state_out` must match next shot's `state_in` | Standard multi-ref I2V pins `T0` only -> constrain trajectory via one principal action + `Gate 3B` defensive trim | Native **`first_frame` + `last_frame`** -> exploit dual endpoints on `character_cross`, `prop_state_change` (`binder_close`), and static-fixture locks |
| **Prompt Entity Resolution** | Structured `speaker_id`, `addressee`, quoted `dialogue` | Accepts character names + explicit `Image 1..N` slot bindings | Strict celebrity/proper-name filter -> `_build_char_visual_map` must retain hair (`[a-z-]*`) + proportional wardrobe tokens so all cast labels stay **100% unique**, case-insensitive, without mutating acronyms (`RN`, `MD`) or hardcoding narrator gender |
| **Lip Articulation** | Speaker lips clear; listeners silent | Flat `50mm` 2-shots frequently score `SPEAKER_MOUTH_IDLE < 0.8` -> favor `35mm/50mm` angled OTS or `MCU` for pivotal spoken lines | Strong native lip-sync within `8s` budget, provided speech rate stays `<= 145 WPM` |
| **Spend & Governance** | Runtime-tag execution + durable send ledger | Live sends delegated (`OWNER_POLICY.md`) | **Every Flow live send requires explicit Owner approval** (including `0-cr` relaxed mode capacity) |

---

## 4. Eight-Stage End-to-End Pipeline & Gate Contract

1. **Stage 1 — Story & Treatment (`film-treatment`)**: Establish value charge, emotional curve, plant->payoff motifs, restraint rules (`0%` unmotivated zoom), and indispensable visible actions.
2. **Stage 2 — Story Bible & World/Custody Design (`film-story-bible`, `production_design`)**: Lock `SceneWorld` zones, asymmetric barrier surfaces, `Fixture` states, character `role_archetype`, distinguishable `look_verbatim` (with `wearer-left` asymmetry markers), `PropCustodyLedger`, and narrator/character `voice_profile`.
3. **Stage 3 — Screenplay & Shot Compilation (`film-shot-compiler`, `cinema_staging_v2`)**: Plan coverage, 3-phase causal entrances/crossings, `RoleActionChain` micro-tasks, `ShotView` (`Z0..Z3`) sightlines, and timed speech budgets (`CS2_OTS_WORLD_ZONE_INVERTED`, `CS2_PROP_CUSTODY_POP_IN`, `CS2_UNMOTIVATED_SOLO_IDLE_HOLD`, `CS2_UNPINNED_ARTICULATED_FIXTURE`, `CS2_MID_SCENE_FADE_BLACK_LEAK`).
4. **Stage 4 — Keyframes & Hard Still-Topology Gate (`keyframe_composer`, `still_continuity`)**: Generate azimuth-matched setup stills (`horizontal_flip = False`), diegetic `readable_insert` textures, and verify `posture_support`, `world_zone_membership`, `barrier_surface_topology`, `wardrobe_anatomical_handedness`, and `prop_custody` before video spend.
5. **Stage 5 — Effective Provider Request Preflight (`preflight`, `flow_film_bridge`)**: Validate the **post-bridge effective request** (model duration range, timed WPM capacity, unique visual labels, preserved quoted dialogue, attached endpoints) and review animatic timing.
6. **Stage 6 — Generation & Identity-Bound Reconciliation (`pool_runner` / `flow_send`)**: Execute strictly from a tagged runtime (`studio-rt-*`), bind outputs by request identity, and reconcile ambiguous states without blind retries.
7. **Stage 7 — 5-Lens Video QC & Post Assembly (`film-qa-qc`, `FilmQCEngine`, `MasterAssembler`)**:
   - Gate 1–2: Stream decode, aspect, motion energy, freeze/blackout.
   - Gate 3A: Global tripod drift (`camera_drift_px`) & RANSAC radial zoom (`camera_zoom_pct`).
   - **Gate 3B (`analyze_unattended_background_motion`)**: Actor-masked `6x4` background grid residual from `T0` catching self-opening doors/cabinets (`DEFECT_UNATTENDED_BACKGROUND_MOTION`) and localized window strobes.
   - Gate 4–5: Hand ROI / face identity / Faster-Whisper ASR trim / speaker lip energy; full-clip diegetic `readable_insert`; EBU R128 `-16.0 LUFS` & M&E stem null check; post-assembly `blackdetect`.
8. **Stage 8 — Independent Creative Review & Three-Claim Delivery (`film-creative-review`, `film-lessons`)**: Separate **Technical PASS**, **Product Proof** (`gpt-6-astra` / independent timecoded audiovisual review), and **Owner Acceptance**, logging every escaped defect in `LESSONS_LEDGER.md`.

---

## 5. Lessons Ledger Additions (`L071`–`L089`, `film-lessons` Format)

### L071 OTS concave/convex counter-zone inversion (`1:25`, `2:01`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_018, 021, 025, 027`
- **defect**: On OTS shots over inner-staff (`Dr. Ortiz`, `Nurse Miriam`) toward visitor `Claire`, staff appeared outside on the convex visitor rim next to the hand-sanitizer pump while background shelves swapped on reverse cuts.
- **defect class**: `spatial-barrier-topology`
- **stage that should have caught it**: `Stage 3/4 (keyframe_composer, screenplay_compiler & cinema_staging_v2)` — `keyframe_composer.py` indexed `bank_zone_locks` by projected OTS screen side (`tgt_side_key`/`shd_side_key`) instead of character `world_zone_id`, and `screenplay_compiler.py` attached opposing `side_right_plate` into video `extra_refs`.
- **new check**: `resolve_ots_camera_view` (`production_design.py`) + `_suppress_ots_plate_v` (`screenplay_compiler.py`) + `CS2_OTS_WORLD_ZONE_INVERTED` (`cinema_staging_v2.py`) + unit test in `test_production_design.py`.

### L072 Tight-shot seated posture drift & horizontal badge mirror (`0:30`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_009_CH01`
- **defect**: Standing Nurse Miriam appeared seated with elbows on a table and her wearer-left badge reel mirrored onto her right lapel.
- **defect class**: `posture-and-handedness`
- **stage that should have caught it**: `Stage 4 (keyframe_composer & still_continuity)` — `is_tight_closeup_role` omitted `standing` posture/support locks and manual horizontal mirroring inverted asymmetric costume handedness.
- **new check**: Standing torso/no-table lock + `infer_wearer_asymmetry_lock` in `keyframe_composer.py` + `CS2_ASYMMETRIC_MIRROR_FORBIDDEN` (`cinema_staging_v2.py`).

### L073 Unattended background cabinet door self-opening (`2:19`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_029_CH01`, `SHOT_042_CH02`
- **defect**: Far-right glass cabinet door (`x=83%–96%`) swung wide open by itself while global `camera_drift_px` stayed near zero; root generator traced to `sequence_continuity.scrub_named_set_signage` rewriting `"Resident Property Cabinet B"` into `"glass-doored storage cabinet"`.
- **defect class**: `background-fixture-instability`
- **stage that should have caught it**: `Stage 3 (sequence_continuity & FixtureAffordanceSanitizer)` & `Stage 7 (FilmQCEngine Gate 3B)`.
- **new check**: Fixed `scrub_named_set_signage` -> `"closed flush wall storage panel"`, `sanitize_fixture_affordances` (`production_design.py`), `CS2_UNPINNED_ARTICULATED_FIXTURE`, and `FilmQCEngine.analyze_unattended_background_motion` (`DEFECT_UNATTENDED_BACKGROUND_MOTION` wired into `lane_autopilot.py:DEFECT_MAP`).

### L074 Solo aftermath frozen nodding & missing Role-Task-Action chain (`2:26`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_016, 029, 030`
- **defect**: Action sanitization (`_PROP_ACTION_REWRITES`) replaced hand/prop verbs (`closes the binder`) with generic stillness (`"maintains grounded occupational poise"`), causing `13.5s` of Nurse Miriam standing alone nodding at an empty room.
- **defect class**: `occupational-dramaturgy`
- **stage that should have caught it**: `Stage 3 (production_design & cinema_staging_v2)` — lacked sanitizer-safe `RoleActionChain` per-phase occupational micro-tasks and allowed `>6s` empty solo holds.
- **new check**: `synthesize_role_aftermath_action` (`production_design.py`) + `<= 5.0s` solo cap + `CS2_UNMOTIVATED_SOLO_IDLE_HOLD` (`cinema_staging_v2.py`).

### L075 Bank-keyed occupational prop pop-in (`#05/#06 -> #07`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_005, 006, 007`
- **defect**: Miriam entered and crossed Room 214 empty-handed (`#05–#06`), then a clipboard popped into her hands in `#07`.
- **defect class**: `prop-state`
- **stage that should have caught it**: `Stage 3 (production_design._occupational_hand_poise & cinema_staging_v2)` — skipped `anchored_prop_context` on `character_entrance` and stripped held clipboard on `character_cross`.
- **new check**: Scene-wide `PropCustodyLedger` continuity across `arrival -> cross -> dialogue -> aftermath` + `CS2_PROP_CUSTODY_POP_IN` validator.

### L076 Effective Flow v2 request drift (Veo 8s speech capacity & visual label collision) — status: `VERIFIED`
- **film / module**: `flow_film_bridge.py`
- **defect**: `snap_duration_for_bridge` ran before `effective_item_lane` routing and omitted `model="veo-3.1-lite"`; `validate_flow_effective_request` and `plan_flow_endpoint_frames` were not wired into `run_flow_bridge_for_project`.
- **defect class**: `gateway-contract-adaptation`
- **stage that should have caught it**: `Stage 5 (Effective Provider Request Preflight)`.
- **new check**: Wired `effective_item_lane` -> `eff_flow_model` -> `snap_duration_for_bridge(..., model=eff_flow_model)` -> `validate_flow_effective_request` hard gate + `resolve_shot_end_frame(..., next_shot=...)` in `flow_film_bridge.py`.

### L077 Internal production shot-ID leak in diegetic document insert (`SHOT_019_CH01`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_019_CH01`
- **defect**: `render_verified_readable_inserts` printed `REF: SHOT_019_CH01` onto the on-screen clinical chart sub-header.
- **defect class**: `diegetic-insert-typography`
- **new check**: Removed `sid` from on-screen headers, added 3D binder-gutter shadow + 3200K lamp cone + 35mm grain, and enforced `CS2_INSERT_STAGE_DIRECTION_LEAK` (`Gate 10`).

### L078 Camera placement deletion of established room windows & `< 30°` solo axial jump-cut (`2:19`) — status: `CHECK_ADDED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_029_CH01 -> SHOT_030_CH01` (Owner review `2:19`)
- **defect**: `ARCHETYPE_NURSES_STATION["bank_setting_overrides"]["left"]` banned exterior windows (`"NO exterior windows"`), deleting Scene S02's established dark rainy rear window behind the dual ECG monitors and sealing off the right exit corridor in a 90° beige corner box while cutting `< 10°` (`50mm -> 35mm` same `side_left` axis) between `#29` and `#30`.
- **defect class**: `3d-camera-placement-and-30deg-rule`
- **new check**: Preserved rear window & open corridor sweep in `ARCHETYPE_NURSES_STATION["bank_setting_overrides"]` + added `CS2_AXIAL_JUMPCUT_SAME_SUBJECT` (`Gate 9`, requiring distinct plate/angle or `>= 1.75x` focal ratio between consecutive solo shots).

### L079 `night-shift` / `strictly NO daylight` leak into `DAWN` and `DAY` chapters (`S11–S14`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_full_cinema_v1` / `29` shots across `S11..S14` (`CH05 DAWN`, `CH06 DAY`)
- **defect**: Multi-chapter locations (`LOC_NURSES_STATION`, `LOC_CONF_ROOM`) and hardcoded threshold prompts injected `"night-shift"` and `"dark nighttime window lighting"` into `DAWN` and `DAY` scenes, while `LOC_REHAB_GYM` fell back to `generic_interior`.
- **defect class**: `time-of-day-lighting-continuity`
- **new check**: Added `ARCHETYPE_REHAB_GYM`, `resolve_shot_time_of_day` (`CONTINUOUS` inheritance), `infer_shot_time_of_day_lock`, `adapt_prose_to_time_of_day`, and `CS2_TOD_LIGHTING_CONTRADICTION` (`Gate 11`).

### L080–L081 Multi-document insert theme mismatch & stage-direction prefix leak (`S04, S05, S09, S10`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_full_cinema_v1` / `SHOT_043, 057, 113, 120`
- **defect**: `must_show_evidence` summaries leaked `"Full-frame insert showing..."` into `readable_insert.text` and rendered Property Logbooks, Transfer Packets, Cashier's Checks, and USPS Incident Carbons under a green `MAR` header.
- **defect class**: `diegetic-insert-typography`
- **new check**: `normalize_diegetic_insert_text` + 6-theme `_classify_insert_document_theme` (`MAR`, `property_log`, `transfer_packet`, `cashier_check`, `incident_carbon`, `disclosure_form`) + `CS2_INSERT_STAGE_DIRECTION_LEAK` (`Gate 10`).

### L084 Continuous same-location scene bank-polarity flip (`S12 -> S13` `AXIS_JUMP_180`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_full_cinema_v1` / `SHOT_158_CH05 -> SHOT_159_CH05` (`LOC_CONF_ROOM`)
- **defect**: Independent per-scene Max-Cut partitioning swapped all 5 characters to opposite sides of the walnut conference table at the `S12 -> S13` continuous scene boundary.
- **defect class**: `180-axis-continuity`
- **new check**: Continuous same-location bank-polarity lock in `cinema_staging_v2.apply_cinema_staging_v2_pass` (`0` `AXIS_JUMP_180` across all 183 shots).

### L085–L089 Dev-Audit Hardening (`Gate 3B` settle-trim clobber, cross-film generic pronouns/labels, multi-actor `occupied_cols`) — status: `VERIFIED`
- **modules**: `film_qc_engine.py`, `production_design.py`, `cinema_staging_v2.py`
- **fixes & checks**: Preserved `defensive_trim_out_s` after `AUTO_SETTLE_TRIM` (`test_gate_3b_defensive_bg_trim_not_clobbered_by_auto_settle`), removed all pilot-specific nouns/pronouns (`_pronoun_possessive`, `test_cross_film_generic_no_pilot_leaks_and_tod_adaptation`), and added multi-actor mark fallback in `Gate 3B` `occupied_cols`.

### L091 `>= 44`-char 5-actor `slot_name` truncation infinite loop in `_build_canonical_kf_override` — status: `VERIFIED`
- **film / shot**: `tunnel_road_full_cinema_v1` / `S12` (`LOC_CONF_ROOM` 5-actor ensemble `MASTER5_CHAR_MIRIAM_CHAR_ORTIZ_CHAR_WALTER_CHAR_CLAIRE_CHAR_GAVIN`)
- **defect**: `_build_canonical_kf_override` truncated `slot_slug[:44]` without including full `slot_name` in `pw_bits`, so appending `_P1`/`_P2` for keyframe fatigue rotation on `>= 44`-char ensemble slots produced identical `cand_kf` strings and hung in `while cand_kf == prev_kf_override`.
- **defect class**: `compiler-termination-and-key-uniqueness`
- **new check**: Hash `f"slot:{raw_slug}"` into `pw_bits` whenever `len(raw_slug) > 44` + cap `v_bump <= 32` (`test_long_ensemble_slot_name_kf_override_never_collides_on_pbump`).

### L092 `HH:MM` timestamp colon-splitting in `render_verified_readable_inserts` (`SHOT_057, 113, 120`) — status: `VERIFIED`
- **film / shot**: `tunnel_road_full_cinema_v1` / `SHOT_057_CH02`, `SHOT_113_CH04`, `SHOT_120_CH04` (caught by visual gate `2c733b7e`)
- **defect**: `seg.split(":", 1)` split `HH:MM` clock timestamps (`PRINTED TUE 14:` / `10`, `10:` / `14 AM`, `22:` / `18`) across label/value typography rows.
- **defect class**: `diegetic-insert-typography`
- **new check**: Split labels strictly via `re.split(r"(?<!\d):\s+", seg, maxsplit=1)` with `len(label) <= 28` so `\d:\d` clock times stay intact on a single bold line.

### L093 Two-Stage Design-Still Dependency Barrier (`master_plate` & `turnaround` before `lane-design plan` scene keyframes) — status: `VERIFIED`
- **film / shot**: `tunnel_road_full_cinema_v1` / `LOC_CONF_ROOM` (`S05, S07, S12, S13`) & `LOC_REHAB_GYM` (`S14`)
- **defect**: `KeyframeComposer` attaches `LOC_*__master_plate.png` (and 2-bank `side_left`/`side_right` crops) to scene keyframe `extra_refs` only when `plate_path.exists()`. Planning and sending scene keyframes before foundation master plates exist on disk omits the room reference plate from all downstream keyframes of new locations.
- **defect class**: `design-still-dependency-ordering`
- **new check**: Always render & visually gate Stage 4A foundation stills (`turnarounds` + `LOC_*__master_plate` + restaged `S02` stills) first, generate 2-bank crop plates, and re-run `lane-design plan` before dispatching Stage 4B scene keyframes.

### L094 Off-screen speaker overwriting `primary_character_id` on listener close-up (`KF_SHOT_079_CH03` hybrid male/female prompt rejection) — status: `VERIFIED`
- **film / shot**: `tunnel_road_full_cinema_v1` / `SHOT_079_CH03` (`S06`, `B068` — offscreen Miriam speaking while camera frames listener Walter `in_frame=['CHAR_WALTER']`)
- **defect**: `ScreenplayCompiler.compile_shots` matched `on_cam_speaker='Miriam Hollis'` back onto `primary_character_id='CHAR_MIRIAM'` when `on_camera_listener` was unset, causing `KeyframeComposer` to inject Miriam's 49-year-old female scrub description alongside `CHAR_WALTER.png` (78-year-old male portrait), triggering `RECEIPT_EXPLICIT_FAILURE` in Muse image gen.
- **defect class**: `offscreen-speaker-listener-identity-split`
- **new check**: Auto-set `on_camera_listener` + `speaker_in_frame=False` in `cinema_staging_v2._finalize_and_append` whenever `speaker_id not in in_frame`, added `CS2_PRIMARY_CHARACTER_OFF_FRAME` hard gate, inferred listener fallback in `ScreenplayCompiler.listener_shot_cast`, and added `in_frame` defense-in-depth in `KeyframeComposer` (`test_offscreen_speaker_listener_shot_never_mixes_speaker_face_into_listener_keyframe`).

### L095–L097 Contact-Sheet Visual Gate Catches (`S04/S06/S10/S11/S12/S13`: asymmetric `1-vs-3` Nurses' Station partition, post-insert / 4-actor fake hallway entrances, 1-bank `master_anchor` counter bleed & stainless-elevator corridor prompt) — status: `VERIFIED`
- **film / shots**: `tunnel_road_full_cinema_v1` / `KF_SHOT_045, 046, 050, 052, 054, 077, 078, 080, 121, 135, 145, 153, 164, 172` (caught by `2c733b7e` on `CS_S03_S14` contact sheets before Stage 6 video generation)
- **defects**:
  1. `L095`: `detect_deferred_opening_arrivals` treated a leading prop-insert (`B106` `chars=[]`) and a 4th already-seated Conference Room occupant (`B129 -> B136` Claire) as hallway arrivals, injecting fake corridor entrances (`#121`, `#153`).
  2. `L096`: `partition_scene_banks` enforced `min_left = n // 2` (`2-vs-2` on 4-person `LOC_NURSES_STATION` scenes), forcing visitor Gavin (`S06`) or patient Walter (`S11`) into `bank_left` (`behind_inner_counter`).
  3. `L097`: `KeyframeComposer` sliced `S04__master_anchor_right_b50` from a 1-bank `side_left` nursing-counter shot (`#042`), leaking the inner counter onto visitor shots (`#046 -> #050/#052`), and open-plan threshold prompts requested `"brushed-metal elevator alcove"`, generating stainless-steel bar counters/elevators (`#045, #135, #164`).
- **new checks & fixes**: Asymmetric clinical-staff-vs-visitor pinning (`min_left = max_left = len(nursing_staff_cids)`) in `partition_scene_banks`, insert-skipping + arrival-cue guard in `detect_deferred_opening_arrivals`, 2-bank master requirement before `ensure_scene_master_crop`, and wood-trimmed corridor threshold prose forbidding stainless-steel elevators (`test_nurses_station_asymmetric_1_staff_vs_3_visitors_never_places_visitors_inside_counter`).

### L098–L106 Stage 6–7 Video Generation, ASR Homophones, Late-Result Env Propagation & Image-1 Prompt Sync — status: `VERIFIED`
- **film / shots**: `tunnel_road_full_cinema_v1` / `SHOT_029..183` (`studio-rt-20261209-189`, commit `8cb027f3`)
- **defects**:
  1. `L098`: Off-frame character mentions in solo-shot `camera_angle`/`opening_state` spawned unanchored extras (`#121`) and adjacent camel/burgundy coat color bleed (`#080`).
  2. `L100 & L104`: `4,052–6,297`-char video `compiled_prompt` walls (and un-recompiled `compiled_prompt`s after Stage 4B still redraws) described counters or extra actors absent from `Image 1`, triggering mid-take hard cuts/prop teleports at `t=1.2–2.0s` (`SHOT_046, 080`); additionally `acc_e8bc725b` VM session summarized prompts without `prompt_sha256` (all 18 caught and blocked by `FilmQCEngine`).
  3. `L101`: `FilmQCEngine.meaning_guard` & `WER` false-rejected exact spoken lines on single-letter designator homophones (`Cabinet B <-> cabinet be`), meridiem timestamps (`six A.M. / seven A.M. <-> 6am / 7am` parsed `'A'` as a missing proper name), and clitic homophones (`you're <-> your` 2-token split penalty).
  4. `L102`: `KF_SHOT_159_CH05` omitted Dr. Ortiz's long white clinical lab coat and `ensure_scene_master_crop` propagated the coatless crop into `KF_SHOT_160_CH05` (`+ SHOT_163_CH05`).
  5. `L103`: `lane_autopilot.reconcile_held()` invoked `_default_cmd` without merging `spec["env"]` (`MUSE_DATA_DIR`), failing `recover-result` with `rc=7 RUNTIME_DATA_NOT_MIGRATED` and leaving late-result accounts stuck in `HELD`.
  6. `L105 & L106`: Verbose prompts on silent `chars=[]` document inserts (`SHOT_057`) invited stray offscreen speech; false-positive `RED` keyword matches in `beats.json` (`"Morning sunshine pours..."` -> `"pouring"`) blocked `SHOT_039, 121, 169` under `RESTAGE_REQUIRED:beats.json`.
- **new checks & fixes**:
  - `FilmQCEngine` (`asr_currency_norm_v1`): meridiem normalization (`A.M./P.M.` <-> `am/pm`), neighbor-anchored single-letter designator homophone matching (excluding passive modal `"will ... be <verb-ed>"`), and `_align_spoken_homophones` (`test_l101_letter_designator_meridiem_and_clitic_homophone_alignment`).
  - `lane_autopilot._cmd_with_spec_env`: merges `spec["env"]` into child CLI calls across `run_autopilot`, `approve`, and `reject` (`test_l103_autopilot_cmd_with_spec_env_propagates_spec_env`), enabling clean `recover-result` + `--reconcile-late-result` recovery (`6/6 PASS` recovered on `ap13_video_11`).
  - Compact 1-to-1 `Image 1`-locked I2V prompt compiler (`< 2,400` chars, strict `in_frame` cast & zero-prop-spawn lock, silent tabletop lock for `chars=[]` inserts — raised Round 20 first-take video `PASS` rate to `85.1%`).

### L107–L108 Two-Body Prop-Spawn Hazards & Off-Frame Listener Clause Leak on Solo Entrance Narrowing — status: `VERIFIED`
- **film / shots**: `tunnel_road_full_cinema_v1` / `SHOT_032_CH02, SHOT_105_CH03` + proactive preflight fixes on `SHOT_133, 152, 155, 165, 169` (`studio-rt-20261209-190`, commit `f8cdc1b0`)
- **defects**:
  1. `L107`: Cross-body prop manipulation prose (`"Miriam wraps the blood-pressure cuff smoothly around Walter's upper left arm"`) when `Image 1` held only a wooden clipboard caused Muse I2V to spawn a phantom black cuff mid-take at `t=4.0s`.
  2. `L108`: `cinematic_camera_v2` emitted `"<Actor> steps across the threshold into the space while <OtherActor> turns attention toward the entrance"` before `cinema_staging_v2.py:1069` narrowed `blk_arr["in_frame"] = list(entering_now[:2])`, leaking off-frame `Claire` / `Dr. Ortiz` names into solo doorway shots (`SHOT_105, 155`) and spawning phantom background extras.
- **new checks & fixes**:
  - `cinema_staging_v2.py`: automatically strips `while <actor> turns attention toward the entrance/them` from `opening_state` whenever `already_arrival_beat` narrows `in_frame` to `entering_now[:2]`.
  - Proactive `L107/L108` hazard scanner cleaned all remaining `81` pending shots (`GATES: seq=0, cs2=0, preflight=0`).
