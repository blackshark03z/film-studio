# M3 Step 6d brief: close the remaining Codex findings on data migrate/rollback (executor: Sonnet worker)

Coordinator: Opus. Date: 2026-11-22. Codex re-review of `99c20071..cfc92898` (`D:\m3tmp_s6m\review\out2.md`, read it
first) returned REVISE: 2 High + 2 Medium, all in `src/film_studio/data_migrate.py` and its tests. Everything else is
FIXED. Decisions below are final.

## Where
- Worktree `D:\AI FILM MAKER\wt-m3-6b`, branch `studio/m3-step6c`, continue from its tip cfc92898.
- Prior report: `D:\AI FILM MAKER\AFP-stable\_archive\m3_merge_plan\step6\STEP6C_REPORT.md`.

## Design (Windows cannot hold an in-directory lock across a directory rename, so: never write into the live
## destination name, never overwrite, and detect every late write; nothing is ever deleted unless verified)
1. **Migrate builds in staging.** Copy into `<dest>.STAGING_<ts>` (a sibling of dest; refuse if it exists), never into
   `dest` itself. Under the source lock holder: copy, hash, verify staging vs source manifest. Release holder, rename
   source -> backup, re-hash backup vs manifest (as now). Then publish with a no-overwrite rename `staging -> dest`
   (`os.rename`; on Windows it fails if dest exists, on POSIX use `os.link`-free check: refuse if dest exists right
   before, and after the rename verify dest's manifest equals staging's). If dest appeared meanwhile (a late halt
   writer created it), do NOT touch it: rename backup back to source, keep staging, exit non-zero with token
   `MIGRATE_DEST_APPEARED` and the names (not contents) of what is in dest. Remove `_copy_tree` into an existing dest.
2. **Post-publish checks.** After `staging -> dest`: dest manifest == source manifest (minus the marker the tool
   writes), old source path absent. Any failure: undo (dest -> staging name, backup -> source) and exit non-zero.
3. **Rollback detects a recreated destination.** After quarantine compare and `backup -> source`: check the dest path
   does not exist again. If it does (a halt writer recreated it), keep everything (restored source, quarantine, the
   recreated dest), exit non-zero with token `ROLLBACK_DEST_RECREATED` and the file names in the recreated dest, and
   print that the Owner must move any halt there into the restored source by hand (the tool never writes or clears a
   halt). Same check for the source side at the start: refuse rollback if the source name already exists.
4. **ACLs must be preserved or migrate refuses (§1.4 requires it; no override flag).** Try robocopy `/COPY:DATS`; if
   it fails, fallback `icacls <src> /save <aclfile> /T /C` then `icacls <staging-parent> /restore <aclfile> /C` (ACL
   file under TEMP, deleted after). Then VERIFY: for every file and dir, the DACL of staging equals the source's
   (compare normalized ACE lists from `icacls` per path, parsed independently of the path text: strip the leading
   path, compare the set of `SID-or-name:(perms)` entries). Any mismatch or both methods failing: refuse with token
   `MIGRATE_ACL_NOT_PRESERVED`, delete nothing (staging is renamed `<dest>.FAILED_<ts>`), source untouched.
   Record which method worked (`acl_method: robocopy|icacls`) in the migration record. Non-Windows: keep copy2 and
   `acl_method: posix-copystat`.
5. **Fix the ACL test parser** (Codex Medium at `tests/test_m3_data_migrate.py:544`): parse ACEs independently of
   the filename. The ACE-survival test must actually RUN on this machine now (no skip on Windows): create a scratch
   file with an extra ACE (`icacls <f> /grant *S-1-5-32-545:(R)`), migrate, assert the ACE is on the dest copy.
   If neither method can preserve it on this account, the test asserts migrate refuses with `MIGRATE_ACL_NOT_PRESERVED`
   and you say so in the report (that decides whether 6-live can run on this machine).

## Tests (each a new test, scratch dirs only)
dest appears between copy and publish (simulate by creating dest from a hook/monkeypatched step) -> refuse, source
restored, dest untouched, staging kept; post-publish manifest mismatch -> undone; rollback with dest recreated after
quarantine -> `ROLLBACK_DEST_RECREATED`, nothing deleted; rollback when source name exists -> refuse; ACL survival
(item 5); ACL mismatch -> `MIGRATE_ACL_NOT_PRESERVED`, nothing deleted. Existing 6c tests keep passing.

## Done
- Targeted tests green, then `--fast` green. Do not run the full suite (the coordinator runs it).
- Commits on `studio/m3-step6c` only, explicit paths. Secret scan before each commit with the CORRECT syntax:
  `python tools/secret_scan.py --staged . --allow tools/secret_scan_allow.txt` and check its exit code is 0 BEFORE
  `git commit` (do not chain it through `| tail`). Messages end with
  `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. `git status` clean.
- Append a "## Step 6d" section (<= 30 lines) to `STEP6C_REPORT.md`: changes (file:line), tests, ACL outcome on this
  machine, deviations.

## Environment
Same as `STEP6C_BRIEF.md` (same folder): venv `D:\m3tmp_s6b\venv\Scripts\python.exe` (never modify it),
`PYTHONPATH=D:\AI FILM MAKER\wt-m3-6b\src`, `TEMP`/`TMP` = `D:\m3tmp_s6c\tmp`,
`PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers`, logs `D:\m3tmp_s6c\logs`. A full suite is running in `wt-m3-merge`
with the same venv: never touch that worktree. If `rm` is denied, leave the files and say so; never work around it.

## Never
Same list as `STEP6C_BRIEF.md` "Never". In particular: no real migration, never create, write or clear a halt
outside scratch dirs, never open real `muse_halt.json`/`lane_leases.json`/`accounts.json*`/`profiles/`/cookies.
