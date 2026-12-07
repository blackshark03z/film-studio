# Film Studio — Agent Policy

- **Read first:** `docs/drama/STATUS.md`, `docs/production/SHIP_STOP_LINE.md`, `docs/production/OWNER_POLICY.md`.
- **Roles:** Coordinator picks bounded work and verifies diffs/outputs; Workers build & test in their own branch without editing `STATUS.md` or frozen `docs/sot/`.
- **Verification:** Keep `TECHNICAL PASS`, `PRODUCT PASS`, and `OWNER ACCEPTANCE` separate. Never weaken a test or boundary guard (`test_provider_boundary_constants.py`, `test_rule_scope_guards.py`).
- **Safety:** Never reset dirty worktrees, leak credentials/cookies/profiles, or use `--approve-storyboard`. Stop after 2 ineffective cycles and reassess.
- **Test runner:** `D:\FilmStudio\.venv\Scripts\python.exe -m pytest` (with `PYTHONPATH=src`, `PYTHONIOENCODING=utf-8`).
