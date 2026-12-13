# FilmStudio DEV

Start with [the current checkpoint](docs/drama/STATUS.md), [Owner policy](docs/production/OWNER_POLICY.md) and [the ship stop line](docs/production/SHIP_STOP_LINE.md). Use [DEV_WORKFLOW.md](docs/production/DEV_WORKFLOW.md) for the operating procedure on every host. The current Owner task limits standing permissions. The old operating profile, `CURRENT_SLICE.md` and `IMPLEMENTATION_STATUS.md` are historical.

- Confirm the worktree, branch, HEAD, dirty paths and active receipts before resuming. Preserve existing changes. One coordinator owns the checkpoint and integrates bounded worker changes. Independent reviews are read-only. Workers leave `STATUS.md` and frozen `docs/sot/` to the coordinator.
- Run every FilmStudio provider dispatch through an authorized, verified `studio-rt-<yyyymmdd>-<n>` runtime lane. The host image choices and the Owner approval required before falling back to Muse IMAGE are in DEV_WORKFLOW.md. Reconcile ambiguous sends before taking further action.
- Track `TECHNICAL PASS`, `PRODUCT PASS` and `OWNER ACCEPTANCE` separately. Keep flags with open High findings OFF. Never weaken `test_provider_boundary_constants.py`, `test_rule_scope_guards.py` or other boundary guards.
- Never reset a dirty worktree, expose credentials or profiles, or use `--approve-storyboard`. Stop after two ineffective cycles and reassess. Remove NTFS junctions using plain `rmdir`. Avoid recursive deletion of junction targets.
- Run tests with `D:\FilmStudio\.venv\Scripts\python.exe -m pytest`, `PYTHONPATH=src` and `PYTHONIOENCODING=utf-8`.
