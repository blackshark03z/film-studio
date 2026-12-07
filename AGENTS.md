# Film Studio — Agent Policy

- **Read first:** `docs/drama/STATUS.md`, `docs/production/SHIP_STOP_LINE.md`, `docs/production/OWNER_POLICY.md` (`docs/operating/CURRENT_SLICE.md` & `IMPLEMENTATION_STATUS.md` are historical `2026-11-10`, never live state).
- **Roles:** Coordinator picks bounded work and verifies diffs/outputs; Workers build & test in their own branch without editing `STATUS.md` or frozen `docs/sot/`.
- **Verification & flags:** Keep `TECHNICAL PASS`, `PRODUCT PASS`, and `OWNER ACCEPTANCE` separate. A flag with an open High finding stays `OFF`. Never weaken a test or boundary guard (`test_provider_boundary_constants.py`, `test_rule_scope_guards.py`).
- **Live sends & junctions:** Real sends run strictly through a runtime-tag lane (`studio-rt-<yyyymmdd>-<n>`), never from the dev tree or `D:\Muse`. Remove NTFS junctions with `rmdir` only (never `rmdir /s` or recursive delete that wipes `C:\Temp\afp_ntfs_offload\`).
- **Safety:** Never reset dirty worktrees, leak credentials/cookies/profiles, or use `--approve-storyboard`. Stop after 2 ineffective cycles and reassess.
- **Test runner:** `D:\FilmStudio\.venv\Scripts\python.exe -m pytest` (with `PYTHONPATH=src`, `PYTHONIOENCODING=utf-8`).
