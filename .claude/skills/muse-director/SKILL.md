---
name: muse-director
description: Direct a film through muse_studio stages 1-8 (SRT -> bible -> compile -> keyframes -> preflight -> animatic -> videos -> qc-audit -> assemble -> deliver).
---

# Muse director (domain essentials)

## Order & Traps
- Stage 3 runs twice: `compile --beats <abs beats.json> [--cinematic-cutaways]` -> `keyframes` -> `compile` (same flags) -> `preflight <P> --no-srt-gate` (for excerpts).
- Pass `--beats` / `--srt` / `--output` as **absolute paths** with `PYTHONIOENCODING=utf-8`.
- Never hand-edit `compiled_prompt` or `shots_manifest.json`; fix `beats.json` / `story_bible.json` and recompile.
- Strict compile requires `id`, `look_verbatim`, `anchor_image` (ASCII filename) per character, and `look_verbatim` per location.
- **3-Contract Continuity (`SceneWorld` + `ShotState` + `ShotView`, see `docs/production/PIPELINE_CRAFT_AND_GATEWAY_ARCHITECTURE.md`)**:
  - Physical zones (`staff_well` vs `visitor_corridor`, bedside vs armchair) belong to `SceneWorld` and character marks, never to OTS screen-projection edges; OTS sightlines must lock `Camera Zone -> Z0 Shoulder -> Z1 Dividing Barrier -> Z2 Target -> Z3 Sightline Backdrop` with `horizontal_flip=False` (wearer-left badges/partings never mirrored).
  - Every shot requires an explicit `RoleActionChain` task/state (`arrival -> cross -> dialogue -> listening -> solo_aftermath`) and `PropCustodyLedger` continuity (props carried at entry stay carried across crossings; never invent props by screen side or leave solo characters nodding in >5s empty holds).
  - Pin articulated background fixtures (`doors, cabinets, windows`) closed/motionless unless targeted by an authored action, and verify static shots pass `FilmQCEngine` Gate 3A (drift + radial zoom) and Gate 3B (`analyze_unattended_background_motion`).
- **Timed Speech Capacity & Dual-Gateway Parity**: budget `required_s = pre_action + words/2.4 + pause + reaction + handles` within the active model ceiling (`Muse` ~10s / `<= 20` words; `Flow Veo 3.1 - Lite` `4..8s` / `<= 14` words; `Flow Omni 1.2 Flash` `3..15s`), with `addressee` + `listener_anchor` and consistent `axis_gaze`. See [interaction-contract.md](references/interaction-contract.md).
- Restage `RED` actions (hands on small props like keys, pouring liquids, drops/spills) into `state_insert` / cut-arounds before stills; record ratings in `generability_review.md`. See [generability.md](references/generability.md).
- Review media as downscaled contact sheets (`<= 1280px`) AND verify timecoded cut boundaries, background fixture stability, and full clips with sound.
