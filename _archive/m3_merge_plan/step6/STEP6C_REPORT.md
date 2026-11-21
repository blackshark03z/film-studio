# M3 Step 6c report (executor: Sonnet 5.5)

Branch `studio/m3-step6c` (worktree `D:\AI FILM MAKER\wt-m3-6b`), base 99c20071. `git status` clean. Nothing pushed.

## Commits
- b7edce05 M3 step 6c: halt default parity, migrate holds locks for the whole move, safe rollback, ACL copy (a, b, c, f, g-cli)
- f7247970 M3 step 6c: exact scanner allowlist, runtime halt inheritance, strict B14 normalizer (d, g-runtime, e)

`secret_scan --staged` before each: 0 hits. Tests: targeted 193 passed, 1 skipped (ACL test, see Deviation 2); `--fast` GREEN (AFP 157, Muse 165 passed, canary unchanged).

## Findings (change -> proving test)
- a Halt default parity: `src/film_studio/paths.py:46` `default_muse_data_dir` mirrors Muse (absolute LOCALAPPDATA required, else `~/.film-studio/muse-data`); `:75` `machine_muse_halt_file`.
  Tests `test_m3_data_migrate.py:303` (8 env combinations vs Muse `_real_halt_file()`), `:325` (relative LOCALAPPDATA rejected).
- b Hold lock for the whole operation: `data_migrate.py:121` `_HOLDER` child, `:159` `_LockHolder`, `:368` `migrate` (locks held through copy, verify, marker, rename).
  Tests `:364` (halt writer times out while held, no leftover child), `:394` (holder gone after a refusal), `:124`.
- c Never delete unverified data: `:335` `_quarantine`, `:349` `_undo_move`, `:431` `rollback` (dest renamed to `.ROLLBACK_<ts>`, diffed against the backup,
  quarantine removed only when equal; mismatch restores dest and raises `ROLLBACK_MISMATCH` with names only).
  Tests `:172`, `:407`, `:427`, `:446`, `:468`.
- d Scanner: `runtime.py:225` `allowlist_problems`, `:245` `scanner_problems` (noise rules and scope skip removed; any hit not covered by an exact `(path, rule)` row with a reason fails).
  Tests `test_m3_runtime_check.py:249-288` (unlisted, wrong path, wrong rule, malformed/glob/`*` rows, tests/ path, mocked output, shipped allowlist valid).
- e B14 normalizer: `tools/b14_parity.py` (`expected_request_id`, `Normalizer`, `VOLATILE_KEYS`, `retry_at` relative, run roots, CLI `--baseline-root/--run-root`).
  Tests `test_m3_runtime_check.py:416` (foreign request_id stays verbatim), `:434` (derivation, shots and keyframes), `:447` (only listed fields), `:458` (retry_at kept/relative),
  `:471` and `:484` (known roots only, distinct targets distinct).
- f ACLs via robocopy: `data_migrate.py:268-335` `_robocopy`, `_copy_tree` (`/COPY:DATS`; DAT fallback and no-robocopy fallback record `acl_preserved: false`; PASS line says so).
  Tests `:477`, `:493`, `:511`, `:522` (ACE survival, skipped here).
- g Halt inheritance: `cli.py:46` `_export_machine_halt_file` before `data` (:91) and `runtime` (:96); `runtime.py:147` `_clean_child_env` passes `MUSE_HALT_FILE`;
  `runtime.py:399` `build_lane_argv` always sets an absolute `MUSE_HALT_FILE`.
  Tests `test_m3_data_migrate.py:269,280,293`, `test_m3_runtime_check.py:194,209,220`.
  The `test` verb is unchanged: `film_studio.pytest_isolation` overrides `MUSE_HALT_FILE` per test, so tests never touch the machine halt.

## Halt-writer lock answer
`send_halt.halt_file_lock` takes `<halt_path>.lock` (`muse_halt.json.lock`). It is a `.lock` outside `profiles/`, so the holder takes it while migrate runs.
The tool never creates lock files (the source stays byte-identical); a lock or halt created late is caught by the post-rename re-verify. Test `:364` proves the writer times out.

## Allowlist rows added: 102 (file now 114), every row reviewed, no real credential, no STOP
`*.take.json` sha256/media tails; numeric `fetch_token` in `tests/fixtures/v2_010c/poll_downlink_observation.json`; broker SQL legacy lease literal; `PLACEHOLDER_*` templates;
`tok:abc` start tokens and dummy `lease_token` in tests; sentinel strings; `SYNTHETIC_CANARY`; `msToken: RUNTIME`; a resolution regex; 7 committed film mp4 cuts (`large-media`);
dummy cookie fixture in `tests/test_flow_preflight.py`. Rescan of the worktree: 0 hits, 241 allowed.

## B14 parity (dev-tree baseline vs the Step 6b run output in `D:\m3tmp_s6b\fixture`, data `D:\m3tmp_s6b\lane\data`)
`B14_PARITY_OK: 21 children, 8 batches, 448 fields identical` (was 446; the two qc paths are now compared under `<RUN_ROOT>` instead of dropped).
Command: `b14_parity.py <step2 b14_custody/full> D:/m3tmp_s6b/fixture --baseline-root C:/m3tmp/b14_plus --run-data-dir D:/m3tmp_s6b/lane/data --dump D:/m3tmp_s6c/logs/parity`.
All 19 manifest request_ids matched the derivation (19 labels per side, no raw 64-hex id left). No new simulate run (no runtime build drill allowed); the existing run output was re-compared.

## Deviations
1. On Windows the holder is released just before the directory rename (open handles block it, WinError 5); the post-rename re-verify covers the gap.
2. `robocopy /COPY:DATS` exits 8 here (no SeSecurityPrivilege): DATS then DAT retry, `acl_preserved: false` recorded; exit >= 8 is a failure only when the DAT retry also fails. ACE test skipped.
3. `_sha256_file` returns the empty-file sha for size-0 files (a locked byte range blocks reads).
4. `build_lane_argv` derives the halt path from the supplied environ's `MUSE_DATA_DIR` when `environ` is not `os.environ`.
5. Lock files are only held if they exist; the tool creates none.
6. The parity test runs in-process: the pytest Popen guard injects `MUSE_HALT_FILE` into children.
7. `film_studio.paths._resolve` does not `expanduser` or require an absolute `MUSE_DATA_DIR` (unlike Muse); outside the brief.
8. b14_parity: with no anchor timestamp a wall-time `retry_at` stays verbatim (fails closed); free-text timestamps are no longer rewritten.
9. Two commits instead of seven: mixed files (`runtime.py`, both test files) are grouped by file set.

## Left
Nothing open. Not run: the full suite, a runtime build, a real migration.

## Step 6d (Codex re-review 99c20071..cfc92898: 2 High + 2 Medium, all in data_migrate.py)
Changes (`src/film_studio/data_migrate.py`):
- Migrate builds in `<dest>.STAGING_<ts>` (migrate ~563): copy, hash, ACL verify, marker; source -> `.MOVED_PRE_M3`, backup re-hash,
  then `_publish` (~504) = no-overwrite `os.rename(staging, dest)`; the old copy-into-existing-dest path is gone.
  Dest appeared -> `_undo_blocked` (~523): backup renamed back, dest untouched, staging kept, `MIGRATE_DEST_APPEARED` + names.
  Post-publish dest manifest != source manifest + marker, or source path back -> `_undo_published` (~543), `POST_PUBLISH_VERIFY_FAILED`.
  Pre-publish failures move staging to `<dest>.FAILED_<ts>`; nothing is deleted.
- Rollback (~640): after quarantine compare and backup -> source, a dest name that exists again keeps everything and fails with
  `ROLLBACK_DEST_RECREATED` (file names + "Owner moves the halt by hand"). Source-name-exists refusal already existed (kept, now tested).
- ACLs: `_copy_tree` (~395) robocopy DATS, else data copy + `_icacls_restore` (~351; save names rewritten to the staging name), then
  `_acl_map`/`_acl_diff` (~304/342) compare the DACL ACE sets of every file and dir incl. root (parsed apart from the path text).
  Mismatch -> `MIGRATE_ACL_NOT_PRESERVED`, staging -> `.FAILED_<ts>`, source untouched. Marker: `acl_method` (replaces `acl_preserved`).
Tests (`tests/test_m3_data_migrate.py`, ~499-735): dest appears before publish; never writes the live dest name; empty pre-created dest;
  post-publish mismatch undone; rollback dest recreated; rollback source name exists (nothing changes); robocopy-missing and
  DATS-fail -> icacls chain; ACL mismatch token; icacls parser ignores path text; extra-ACE survival (runs, no skip).
  Targeted file: 56 passed, 1 skipped (POSIX-only test). `--fast`: GREEN (AFP 157 passed, MUSE 165 passed).
ACL outcome on this machine (account DESKTOP-4847JD8\ADMIN, no SeSecurityPrivilege/restore): robocopy /COPY:DATS fails ("Copying NTFS
  Security ... Access is denied", exit 0 with nothing copied) and `icacls /restore` fails ("Not all privileges or groups referenced are
  assigned"). So a tree with an explicit extra ACE is REFUSED (`MIGRATE_ACL_NOT_PRESERVED`); a tree whose DACLs are all inherited
  defaults migrates with `acl_method: inherited-verified` (DACLs verified equal). 6-live therefore works here only if the real data
  dir has no explicit ACEs; otherwise run migrate from an elevated account.
Deviations: (1) extra method label `inherited-verified` when icacls restore failed but every DACL is equal (brief lists robocopy|icacls only).
  (2) An empty pre-created dest dir is `rmdir`-ed right before the rename (empty only, no data lost) instead of refusing.
  (3) ACL / dest-appeared / rollback-recreated tokens exit 1 (Failed), not 2. (4) TOOL_VERSION 3. (5) icacls restore could not be
  exercised end to end here (no rights); its name rewriting is untested against a real restore.

## Step 6e (Codex review cfc92898..019c0f32: 2 High, both in data_migrate.py)
- Rollback (`rollback`, `_dest_recreated`): order is quarantine dest -> compare -> backup -> source -> dest absent? -> remove
  quarantine -> dest absent AGAIN? -> PASS. A dest found at the second look is `ROLLBACK_DEST_RECREATED` (exit 1, names only,
  recreated dest kept, same Owner message). migrate re-checks the old source path after the holder is gone, immediately before
  PASS (`MIGRATE_SOURCE_RECREATED`, exit 1, published dest and backup kept). Module docstring and the PASS output (`NOTE: ...`)
  state the limit: writes to the old path after the tool exits are outside its reach; precondition Muse idle, halt writers
  resolve the path from MUSE_HALT_FILE.
- ACL verification (`_sddl_map`, `_sddl_parts`, `_acl_key`, `_acl_diff`): one PowerShell `Get-Acl ... .Sddl` call per tree
  (`-EncodedCommand`, root from an env var) over root + every dir + file (`-Force`); JSON `[{rel, sddl}]`. Compared per path:
  owner `O:` and the whole `D:` section (flags + ACE order); `G:` and SACL ignored. Fail closed: non-zero exit, timeout, bad
  JSON, empty descriptor, duplicate path, any expected path missing on either side, any extra path -> `MIGRATE_ACL_NOT_PRESERVED`
  (`ACL_VERIFY_FAILED` in the message), nothing deleted (staging -> `.FAILED_<ts>`). The icacls text parser is gone.
  Label `inherited-verified` -> `sddl-verified`. robocopy / icacls stay the COPY methods.
- Tests (`tests/test_m3_data_migrate.py`): 14 bad-enumeration cases through migrate (Windows) and through `_acl_diff`, `_sddl_map`
  fail-closed cases, SDDL parser, real-tree enumeration, rollback recreated during quarantine removal, migrate source-recreated at
  the end, PASS note. Fallback tests now enumerate the full populated tree. Targeted file 100 passed + 1 skipped (POSIX-only).
- ACL outcome on this machine: a plain tree migrates with `acl_method=sddl-verified` (robocopy/icacls restore cannot write
  security here); a tree with an explicit extra ACE is refused with `MIGRATE_ACL_NOT_PRESERVED` (file DACL differs), source untouched.
  So 6-live works here only if the real data dir has no explicit ACEs; otherwise run migrate from an elevated account.
- Deviations: (1) `MIGRATE_SOURCE_RECREATED` keeps everything as is (no undo of the publish) and exits 1. (2) PowerShell
  enumeration timeout 30 min per tree (large `profiles/` trees take time). (3) TOOL_VERSION unchanged (3).

## Step 6f
Codex High (`_sddl_parts` counted parentheses inside quoted conditional ACE strings): SDDL text parsing removed.
- `src/film_studio/data_migrate.py`: `_SDDL_SCRIPT` emits `{rel, owner, dacl}` via `Get-Acl` + `GetSecurityDescriptorSddlForm('Owner'|'Access')`; `_sddl_map` returns `{rel: (owner, dacl)}` and fails closed (`ACL_VERIFY_FAILED`) unless owner starts `O:` and dacl starts `D:` (missing/empty/non-string included); `_sddl_parts` and `_acl_key` deleted; `_acl_diff` compares the tuples (reports `owner` or `DACL`, no descriptor text).
- `tests/test_m3_data_migrate.py`: fakes return tuples; Codex counterexample DACLs -> `[DACL]` difference; 9 new fail-closed map cases (owner/dacl missing, empty, bad prefix, wrong type, old `sddl` field); real-tree test asserts `O:`/`D:` prefixes; ACE-survival test unchanged.
- Tests: `test_m3_data_migrate.py` 105 passed, 1 skipped (POSIX-only branch); `--fast` GREEN (AFP 157, MUSE 165), logs `D:\m3tmp_s6c\logs\fast6f`.
- Deviation: the "empty-descriptor"/"no-dacl" `_acl_diff` cases moved to `_sddl_map` fail-closed tests (the map now rejects them before `_acl_diff`).
