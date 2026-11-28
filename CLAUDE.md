# Film Studio — context budget rules

Project rules for agents: `AGENTS.md`. Owner policy: `docs/production/OWNER_POLICY.md`. Handoff: `docs/drama/STATUS.md`.

## Sessions
- One session = one milestone (one film, one WP, one fix). At a milestone, write the handoff, then tell the Owner
  it is a good point to start a fresh session.
  - Coordinator: update `docs/drama/STATUS.md` by OVERWRITING its sections (goal, blocker, Owner items, in flight,
    open flags, test commands, next step); keep it one page. Move entries that are no longer current to
    `docs/drama/STATUS_ARCHIVE_2026-11.md`; never append a dated log to STATUS.md.
  - Worker (WP/fix/film-exec session): do not edit STATUS.md. Put the handoff (decisions + why, files changed, open
    defects, test commands, next step) in the WP's own doc or report, and send it to the coordinator.
- After the 2nd auto-compact in a session, write the handoff (as above) and recommend a fresh session.
- Do not split mid-debug or with half-applied edits; finish or `/compact` with a focus instead.

## Images (frames, takes, screenshots)
- Each image read costs ~1.6k tokens and stays in context for every later turn.
- Review frames as a contact sheet: one grid image ≤1280 px wide (ffmpeg `tile` or PIL), not one
  Read per frame. Open a full-res frame only for the one in doubt.
- Bulk checks (many takes, pass/fail against a checklist) → subagent that returns verdict lines only.
- Browser: prefer page text / DOM queries over screenshots; scale screenshots down when needed.

## Command output
- Scripts print a short summary (status, output path, first error); full logs go to a file.
- Read logs with `rg -n "ERROR|FAIL" file | head`, never whole.

## Owner authority
- Before asking the Owner for any approval, read `docs/production/OWNER_POLICY.md`. What it delegates
  (still/board/take approval, Muse sends, technical decisions) needs no question; act and record it. Ask only for
  what it reserves to the Owner.

## Local data
- `films/<id>/` media, takes and caches are git-ignored. Some `audio/stems`, `media/cut` and `.render_cache` folders
  are NTFS junctions into `C:\Temp\afp_ntfs_offload\` (disk space). Never delete through a junction: remove the
  junction itself (`rmdir` without `/s`) first.
