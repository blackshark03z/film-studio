# Fixed Regression Benchmark Shot Set (`BENCH_SHOT_SET`)

Fixed 12-shot regression set for NEXT-11 / Phase 5 throughput and quality gating (`docs/production/THROUGHPUT_PLAN.md`, line 155).
Every entry points to an existing read-only shot in the repository / production manifests (`projects/farmer25`, `projects/farmer25_s3`, `BLACK_PILOT_P0_20261120`, and `films/film06_six_am`) so prompt/compiler/QC/post changes can be regression-checked across the 12 core shot archetypes without inventing synthetic story beats.

> **Read-only rule:** Source directories (`D:/FilmStudio/projects/*`, `D:/FilmStudio/films/*`, `D:/film-work/BLACK_PILOT_P0_20261120`) are strictly read-only. Any benchmark or probe run copies only the selected manifest/bible slices into a scratch project directory.

---

## Summary Table (12 Archetypes)

| # | Archetype | Source Project / Package | Shot ID | Chapter & Location | Framing | What It Tests |
|---|---|---|---|---|---|---|
| 1 | **Dialogue two-shot** | `projects/farmer25` | `S509` | `CH05` / `LOC_FARMYARD` | `Two-shot` | Dual-character face identity hold (`characters_present=2`), single-speaker lip assignment (`R50` lip-sync mis-assignment guard: Deborah speaks while Andre's mouth stays closed), and two-shot framing preservation. |
| 2 | **OTS (over-the-shoulder)** | `projects/farmer25` | `S102` | `CH01` / `LOC_ARENA` | `Medium Close-up over-the-shoulder` | Foreground shoulder anchor (Andre) without stealing lip-sync or triggering wrong-lead face-gate rejection, 180-degree eyeline lock, and speaker face tracking (Bryce). |
| 3 | **Insert** | `BLACK_PILOT_P0_20261120` *(alt: `projects/farmer25` `S603`)* | `SH084__st_3faccf6f8628` | `CH05` / `LOC_AIRCRAFT_DOOR` | `Macro Prop Insert` | Hand-free `prop_at_rest` macro stability (ID card on snapped navy lanyard), `state_insert` prop continuity, face-gate exemption (`characters_present=[]`), and short trim (`2.5–4.5 s`) cut from a 10 s render. |
| 4 | **Walk-and-talk** | `projects/farmer25` *(VO alt: `S318`)* | `S911` | `CH09` / `LOC_COURTROOM` | `Close-up` (stepping forward with folder) | Forward body motion + spoken line synchronization (`Sarah Winters`), prop carry (`folder`) during movement without hand-morphing, and motion-fair QC scoring without false face-drift rejection. |
| 5 | **Crowd** | `projects/farmer25` *(dialogue alt: `S104`)* | `S702` | `CH07` / `LOC_ARENA` | `Wide Shot` | Dense crowd coherence (800 spectators + phone glows) without face-melt/extra-limb artifacts, `lead_face_required: false` wide-group routing, and `ambience_lint_v1` vocal-chatter stripping when paired with arena dialogue (`S104`). |
| 6 | **Prop hand-off** | `BLACK_PILOT_P0_20261120` *(surface alt: `projects/farmer25` `S323`)* | `SH120` | `CH06` / `LOC_JETBRIDGE` | `Medium Shot` | `prop_holder` custody transition (`STATE_IN -> ACTION -> STATE_OUT`) staged cleanly below frame / onto a surface (`S323` cash stack onto tomatoes) to avoid RED finger-entanglement defects while preserving causal continuity. |
| 7 | **Night** | `projects/farmer25_s3` | `S019` | `CH01` / `LOC_FARM_PORCH` | `Wide Shot` | `exposure.py` night luma floor verification and automatic gamma relift in `MasterAssembler` (`EXPOSURE_MAX_GAMMA` cap), keeping porch shadow detail readable without clipping practical phone-screen glow. |
| 8 | **Rain** | `films/film06_six_am` *(Muse plate base: `projects/farmer25` `S201`)* | `SC01_g1` | `SC01` / `loc_diner_night@1` | `WIDE` (`MASTER`) | Rain-streaked window specular continuity across a 7 s take, wet-glass lighting stability across two seated characters (`RUTH`, `SAM`), and SDH environmental `[rain]` sound-cue generation in dialogue-free gaps. *(Note: verified across all 313 shots of `farmer25` and 246 shots of `BLACK_PILOT_P0_20261120` that neither Muse feature manifest has literal weather rain; `SC01_g1` is the canonical repo rain shot.)* |
| 9 | **Phone call** | `BLACK_PILOT_P0_20261120` *(on-camera caller alt: `projects/farmer25` `S516`)* | `SH017` | `CH02` / `LOC_CAR` | `Medium Shot` | Speakerphone / `PHONE:` sound-perspective routing (`ambience_lint.perspective`), listener reaction inside moving car interior without mouthing the off-screen caller's words, and SDH `[SPEAKER, ON PHONE]` labelling when paired with off-screen caller dialogue. |
| 10 | **Silent reaction** | `BLACK_PILOT_P0_20261120` *(alt: `projects/farmer25_s3` `S005`)* | `SH011` | `CH01` / `LOC_AIRCRAFT_DOOR` | `Close-up` | `silent_mouth_v1` enforcement (lips stay closed, zero hallucinated speech), micro-expression restraint (steady gaze + single slow blink), and short-use reaction trim (`2.5–4.5 s`) selected from a 10 s clip. |
| 11 | **Establishing** | `projects/farmer25` *(alt: `projects/farmer25_s3` `S001`)* | `S201` | `CH02` / `LOC_FARM_FIELD` | `Wide Establishing Shot` | Empty-setting plate lock (`characters_present=[]`, zero hallucinated pedestrians), chapter/location super card overlay (`super_log`), and 10 s wide-landscape motion/freeze-frame QC stability. |
| 12 | **Credits / Closing** | `projects/farmer25` + `MasterAssembler` slate | `SA28` + `99_end_credits` | `CH10` / `LOC_FARM_FIELD` | `Wide Shot` + `1920x1080` credits slate | Final-shot tail fade-out, `DeliveryPackager.render_slate_clip(kind="credits")` conform and `End Credits` FFMETADATA chapter marker, score stop cue (`♪ [music stops]`), EBU R128 loudness across quiet tail + credits, and `master_lock.json` / `.otio` duration parity. |

---

## Usage in Regression & Throughput Checks

1. **Pre-production / Compiler Diffs:** Compile the 12 source beats with flag OFF vs ON and diff `compiled_prompt`, `blocking`, `target_trim_duration_s`, and `generability`.
2. **Post-production / Delivery Diffs:** Run `MasterAssembler.assemble_project` over normalized clips for the set and check `master_lock.json`, `.srt`, `.sdh.srt` (`world_rules.sdh_v1`), and `.otio` (`world_rules.otio_export_v1`).
3. **Throughput Reporting:** Measure any fresh chapter or probe project with:
   ```bash
   python tools/bench_report.py <muse_project> --json <out_report.json>
   ```
