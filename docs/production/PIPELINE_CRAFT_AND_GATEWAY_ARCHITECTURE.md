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

## 5. Lessons Ledger Additions (`L071`–`L076`, `film-lessons` Format)

### L071 OTS concave/convex counter-zone inversion (`1:25`, `2:01`) — status: `CHECK_ADDED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_018, 021, 025, 027`
- **defect**: On OTS shots over inner-staff (`Dr. Ortiz`, `Nurse Miriam`) toward visitor `Claire`, staff appeared outside on the convex visitor rim next to the hand-sanitizer pump while background shelves swapped on reverse cuts.
- **defect class**: `spatial-barrier-topology`
- **stage that should have caught it**: `Stage 3/4 (keyframe_composer & cinema_staging_v2)` — `keyframe_composer.py:1202-1205` indexed `bank_zone_locks` by projected OTS screen side (`tgt_side_key`/`shd_side_key`) instead of character `world_zone_id`, and attached lateral `master_plate` instead of camera-sightline `ShotView` backdrop.
- **new check**: `resolve_ots_camera_view` (`production_design.py`) + `CS2_OTS_WORLD_ZONE_INVERTED` (`cinema_staging_v2.py`) + unit test in `test_production_design.py`.

### L072 Tight-shot seated posture drift & horizontal badge mirror (`0:30`) — status: `CHECK_ADDED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_009_CH01`
- **defect**: Standing Nurse Miriam appeared seated with elbows on a table and her wearer-left badge reel mirrored onto her right lapel.
- **defect class**: `posture-and-handedness`
- **stage that should have caught it**: `Stage 4 (keyframe_composer & still_continuity)` — `is_tight_closeup_role` omitted `standing` posture/support locks and manual horizontal mirroring inverted asymmetric costume handedness.
- **new check**: Standing torso/no-table lock + `wearer-left` asymmetry lock in `keyframe_composer.py`, `CS2_ASYMMETRIC_MIRROR_FORBIDDEN`, and expanded `still_continuity` checks.

### L073 Unattended background cabinet door self-opening (`2:19`) — status: `CHECK_ADDED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_029_CH01`
- **defect**: Far-right glass cabinet door (`x=83%–96%`) swung wide open by itself at `139.1s–142.8s` while global `camera_drift_px` stayed near zero.
- **defect class**: `background-fixture-instability`
- **stage that should have caught it**: `Stage 3 (FixtureAffordanceSanitizer)` & `Stage 7 (FilmQCEngine Gate 3B)` — prompt named `"glass-doored storage cabinet"` on an `8.0s` idle hold, and Gate 3 only checked global camera translation/zoom.
- **new check**: `sanitize_fixture_affordances` (`production_design.py`) + `CS2_UNPINNED_ARTICULATED_FIXTURE` + `FilmQCEngine.analyze_unattended_background_motion` (`DEFECT_UNATTENDED_BACKGROUND_MOTION`, calibrated directly against `SHOT_029_CH01.mp4`).

### L074 Solo aftermath frozen nodding & missing Role-Task-Action chain (`2:26`) — status: `CHECK_ADDED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_016, 029, 030`
- **defect**: Action sanitization replaced hand/prop verbs with generic stillness (`"maintains grounded occupational poise"`), causing `13.5s` of Nurse Miriam standing alone nodding at an empty room.
- **defect class**: `occupational-dramaturgy`
- **stage that should have caught it**: `Stage 3 (production_design & cinema_staging_v2)` — lacked `RoleActionChain` per-phase occupational micro-tasks and allowed `>6s` empty solo holds.
- **new check**: `plan_scene_role_action_and_custody` (`RoleActionChain`) + `CS2_UNMOTIVATED_SOLO_IDLE_HOLD` validator.

### L075 Bank-keyed occupational prop pop-in (`#05/#06 -> #07`) — status: `CHECK_ADDED`
- **film / shot**: `tunnel_road_2m_cinema_v6` / `SHOT_005, 006, 007`
- **defect**: Miriam entered and crossed Room 214 empty-handed (`#05–#06`), then a clipboard popped into her hands in `#07`.
- **defect class**: `prop-state`
- **stage that should have caught it**: `Stage 3 (production_design._occupational_hand_poise)` — synthesized clipboard from `side == "right"` instead of tracking `PropCustodyLedger` from character entry.
- **new check**: `PropCustodyLedger` continuity across `arrival -> cross -> dialogue -> aftermath` + `CS2_PROP_CUSTODY_POP_IN` validator.

### L076 Effective Flow v2 request drift (Veo 8s speech capacity & visual label collision) — status: `CHECK_ADDED`
- **film / module**: `flow_film_bridge.py`
- **defect**: `snap_duration_for_bridge` ignored `veo-3.1-lite`'s `[4, 8]s` cap; `_build_char_visual_map` missed unhyphenated hair colors (`[a-z-]+`), dropped wardrobe above 95 chars, lowercased acronyms via `.capitalize()`, and hardcoded a male narrator.
- **defect class**: `gateway-contract-adaptation`
- **stage that should have caught it**: `Stage 5 (Effective Provider Request Preflight)` — checks ran only on upstream `shots_manifest.json`, not post-bridge Flow requests.
- **new check**: Model-aware duration & timed speech capacity validator `validate_flow_effective_request`, fixed `_build_char_visual_map` uniqueness & hair/wardrobe extraction, story-bible narrator voice routing, and `plan_flow_endpoint_frames`.
