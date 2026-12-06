# Live-Action Cinema Grammar (`live_action_grammar_v1`)

Empirically distilled from stratified multi-episode sampling of theatrical/broadcast Korean action-political cinema
(*The K2 / Mật Danh K2*, Episodes `1, 3, 6, 9, 15` — `15` continuous sequences, `240` frames, `80` calibrated shots,
`173.15 s` active screen time), measured with `tools/cinema_reference_analyzer.py` (`OpenCV` + `YuNet ONNX` 5-landmark
gaze + `LK/RANSAC` background optical flow + `LAB/HSV` chiaroscuro telemetry) and verified by dual frame-by-frame
cinematography audits.

Executable module: `src/muse_studio/core/live_action_grammar.py` (`world_rules.live_action_grammar_v1: true`).
Analyzer CLI: `python tools/cinema_reference_analyzer.py analyze|aggregate`.

---

## 1. Empirical Telemetry Benchmarks by Scene Archetype

| Archetype | Measured ASL (Mean / Median) | Cuts / Min | Tripod Lock-Off % | Moving Rig % | `push_in` Share | Foreground Occlusion (Dirty OTS / FG) | Silent Listener Hold % | Mean Contrast Ratio |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Global Corpus (`80` shots)** | `2.16 s` / `1.65 s` | `23.4` | `47.5%` | `52.5%` | **`2.5%`** | `36.2%` | `14.8%` | `3.95 : 1` |
| **Tactical / Chase / Stalking** | `1.36 s` / `1.20 s` | `39.0` | `46.7%` | `53.3%` | `3.3%` | `33.3%` | `18.8%` | `3.86 : 1` |
| **Action / Combat / Getaway** | `2.04–2.77 s` / `1.50 s` | `16.6–25.4` | `38.5%` | `61.5%` | `7.7%` | `23.1%` | `10.4%` | `3.32 : 1` |
| **Power Confrontation Dialogue** | `2.72 s` / `2.26 s` | `17.1` | **`51.6%`** | `48.4%` | **`0.0–5.0%`** | **`51.6%`** | **`21.0%`** | **`4.54 : 1`** |
| **Warm / Open Dialogue Exchange** | `2.01 s` / `1.50 s` | `24.9` | `50.0%` | `50.0%` | `0.0%` | `0.0–15%` | `15.0%` | `2.62 : 1` |
| **Intimate Parting / Grief Hold** | `3.01–6.76 s` | `8.8–19.9` | **`60.0%+`** | `<= 40%` | `<= 12%` | `50.0%` | **`35.0%+`** | `4.10 : 1` |

### Core Corrections to Synthetic AI Defaults
1. **Stop `push_in` Zoom Spam (`2.5%` real vs `~50%` synthetic)**: Live-action DPs almost never zoom/push on ordinary lines. `push_in` is hoarded (`<= 8%` of shots) for genuine psychological turns or grief realizations (e.g. `ep06_s1 f08–16` `+8.64%` slow push on desert grief).
2. **Tripod Lock-Off Carries High-Stakes Power (`51.6%` locked in confrontation)**: When dialogue reaches peak threat or emotional weight (`intensity >= 4`), the camera locks dead-still on sticks (`0.002–0.28%/s`) so micro-performance—blinks, eye shifts, smirks, jaw tension—lands without camera drift distraction (`ep09_s1 f09–16`, `ep09_s2`, `ep09_s3 f02–09`, `ep15_s1 f05–12`).
3. **Modulate Shot Scale by Archetype (Not a Flat `12%` Cap)**: Calm scenes open wide/medium (`ep06_s3`), whereas intimate confrontations and psychological standoffs compress heavily into `MCU` (`19.4%`), `CU` (`38.7%`), and `TIGHT_CU` (`12.9%`) on long lenses (`85mm–100mm`) with `51.6%` Dirty-OTS / Z-depth foreground presence.

---

## 2. Eight Directing & Editorial Rules for FilmStudio

### 2.1 Blocking & 3D Z-Depth Staging
- **Three-Plane Depth (`FG Occlusion -> Sharp Subject -> Active BG`)**: Over a third (`36.2%`) of all shots and **`51.6%` of power dialogue** place a blurred shoulder, architectural mullion, car roof/lightbar, steel guardrail, or passing pedestrian in the foreground, or stack secondary threat figures in rear bokeh (`ep03_s1 f04`, `ep06_s1 f13–16`, `ep15_s1 f01–12`).
- **Vertical Power Geometry**: Never stage unequal power at equal eye-level. Pair standing vs. seated blocking (`ep01_s2 f03–07`, `ep09_s1 f01–08`) with complementary vertical tilt: subtle **low-angle Dirty OTS** looking up at the standing dominant speaker, **high-angle Dirty OTS** looking down at the seated cornered listener (`asymmetric_vertical_power_ots`).
- **Telephoto Z-Stacking for Emotional Distance**: In fractured relationships (`ep15_s1`), stage characters staggered along Z-depth rather than toe-to-toe: foreground Choker CU in sharp focus while the partner stands offset in rear bokeh (`telephoto_z_stack_single`).

### 2.2 Camera Setup, Scale Calibration & Angle Jumps
- **30°+ Angle & 1-Rung Scale Jump on Every Cut**: Never cut between two near-identical sizes on the same axis. After an insert cutaway (`ep06_s3 f07–09`), re-angle the returning group shot by `>= 30°` (`f10–16`).
- **Open Lead-Room vs. Short-Sided Entrapment**:
  - Default dialogue uses **open look-room** (`subject_x ≈ 0.33` looking screen-right, paired with counter `subject_x ≈ 0.67` looking screen-left).
  - Deliberately **short-side** (`subject_x ≈ 0.71` looking right into the near frame edge with `60–90%` negative dark space behind, `ep09_s3 f02–09`) when a silent character is trapped, blackmailed, or absorbing a lie (`short_sided_entrapment_single`).
- **Calibrated 16:9 YuNet Forehead-to-Chin Scale Map**:
  - `< 0.06`: `EWS / WS` | `0.06–0.14`: `MWS` | `0.14–0.28`: `MS` | `0.28–0.54`: `MCU` | `0.54–0.70`: `CU` | `0.70–0.86`: `TIGHT_CU` (Choker) | `>= 0.86`: `ECU`.

### 2.3 Camera Movement Rig Discipline
- **Every Move Needs a Physical Trigger**:
  - **Blocking Settle (`tilt_down` / `tilt_up`)**: Camera moves only while an actor sits, rises, or steps out of a vehicle, then locks (`ep06_s3 f04–06`, `ep09_s1 f01–04`).
  - **Spatial Reveal Boom/Pan**: Skyline-to-windshield vertical boom (`ep06_s2 f03–07`), boot-to-operative tilt-up (`ep01_s3 f03–04`), orbital OTS corpse reveal (`ep06_s1 f01–05`).
  - **Kinetic Tracking**: Reserved strictly for active sprints, covert strides, and vehicle passes (`ep01_s1 f08–15`, `ep15_s2 f07–12`).

### 2.4 Dialogue, J/L-Cuts & Silent Listener Reaction Grammar
- **1-in-5 Confrontation Cuts Belong to the Silent Listener (`21.0%`)**: Hold `2.0–6.0 s` on the silent face absorbing the blow (`ep03_s1 f09–13` `3.76 s` cop eyeline pan; `ep09_s3 f02–09` `6.0 s` silent stare during phone call).
- **Mandatory J/L Split Edits**: Dialogue lines rarely start and stop on visual cuts. Trail the end of a threat (`L-cut`, `0.35–1.2 s`) onto the listener's silent reaction (`ep09_s2 f04–05`, `ep15_s1 f13`), and pre-lap the next line (`J-cut`, `~0.38 s`) before cutting back to the speaker (`ep09_s1 f11–12`, `ep15_s3 f07`).
- **Two-Shot Geography Bookends**: Open or close tense single/OTS runs with a Medium-Wide Two-Shot (`ep01_s2 f03 & f15`, `ep09_s1 f01`, `ep09_s3 f10`) to anchor physical proximity.

### 2.5 Action Choreography -> AI-Generability Translation (`Muse` / `Flow` / `Veo`)
Real live-action editors **do not** hold wide continuous takes of complex multi-limb grapples or tiny-prop fumbles—they cut them into `0.6–2.4 s` single-vector micro-beats! Use `decompose_red_action_to_generable_shots()` whenever a script beat contains `RED` physics risks:

| Script Hazard (`RED` in 1 AI Clip) | Live-Action Decomposition Pattern (*The K2* Evidence) | AI-Generable Shot Chain (`GREEN`) |
| :--- | :--- | :--- |
| **Two-person grapple / takedown** (`ep01_s2 f12–16`) | Never show full-body tangled limbs in one long wide shot. | **Shot A (`1.5s` MCU)**: Actor A steps/lunges along 1 clean vector -> **Shot B (`1.0s` CU)**: Tight shoulder/forearm momentum surge -> **Shot C (`2.0s` Locked MCU)**: Actor B lands on pillow/wall & holds fierce eyeline. |
| **Sprint / chase + small-prop action** (`ep01_s1 f13–16`, `ep15_s2 f07–16`) | Separate locomotion from fine finger/object contact. | **Shot A (`2.4s` MS/WS)**: Single-vector run/stride into mark, hand reaches off-frame -> **Shot B (`1.6s` 100mm Static Insert)**: Isolated prop/coins/device on surface (no body locomotion). |
| **High-speed vehicle / weapon stunt** (`ep03_s1 f06–16`) | Replace expensive/fragile collision physics with interior glare + whip pass + bystander reaction. | **Shot A (`1.5s` Windshield MCU)**: Driver glares forward -> **Shot B (`0.8s` Kinetic Pass)**: Fast lateral motion streak -> **Shot C (`3.5s` Locked MCU)**: Witness head/eyeline pans L->R in shock -> **Shot D (`2.2s` High WS)**: Distant vehicle clears intersection. |

### 2.6 Insert Shots & Visual Subtext
- Use **100mm Clean-Axis Inserts** (`8.8%` of global shots, `20.0%` in tactical suspense) to carry plot turns and dramatic irony without exposition:
  - *Subtextual threat*: PA loudspeaker overhead (`ep06_s3 f07–09`) turning a sunny family park ominous.
  - *Physical consequence*: Splinted forearm behind hospital bedrails (`ep03_s2 f15–16`).
  - *Cross-location bridge*: Smartphone video-call screen (`ep15_s3 f06–07`) anchoring remote confrontation before hard intercutting.

### 2.7 Lighting, Chiaroscuro Contrast & Color Separation
- **90.3% Directional Sculpted Light in Confrontation**: `64.5%` low-key chiaroscuro (`shadow_ratio >= 0.38`, `contrast_ratio ~4.5:1`) + `25.8%` dramatic split-contrast; flat `high_key_even` is `< 2%`.
- **Practical Rim Separation in Night Exteriors**: Car headlights (`ep03_s1`, `ep15_s2`), tactical weapon flashlights (`ep01_s3`), and wall sconces (`ep01_s2`, `ep09_s3`) carve dark clothing out of dark backgrounds.
- **Cold-vs-Warm Spatial Intercutting**: Assign contrasting color temperatures to opposing spaces (`cold_steel_cyan` bunker/garage/antagonist room vs `warm_amber_tungsten` car cabin/streetlamp/memory in `ep15_s2` & `ep15_s3`) so cross-cuts read instantaneously without re-establishing wide shots.

### 2.8 Accordion Pacing & Climax Escalation
- **Breathe Before and After the Burst**: Pair rapid `0.6–1.5 s` kinetic micro-cuts with deliberate `3.5–6.8 s` locked aftermath/reaction holds (`ep01_s2`, `ep03_s1`, `ep06_s1`). Monotone fast cutting numbs impact; monotone slow cutting drags.
