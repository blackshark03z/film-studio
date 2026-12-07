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
- Dialogue beats: `<= 20` words/line (`DIALOGUE_OVER_CAPACITY`), `addressee` + `listener_anchor` on every line, consistent `axis_gaze` (`screen-left` / `screen-right`). See [interaction-contract.md](references/interaction-contract.md).
- Restage `RED` actions (hands on small props like keys, pouring liquids, drops/spills) into `state_insert` / cut-arounds before stills; record ratings in `generability_review.md`. See [generability.md](references/generability.md).
- Review media as one downscaled contact sheet (`<= 1280px`) and judge whole clips with sound.
