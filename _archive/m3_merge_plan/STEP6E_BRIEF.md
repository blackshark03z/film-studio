# M3 Step 6e brief: last two Codex Highs on data migrate (executor: Sonnet worker)

Coordinator: Opus. Date: 2026-11-22. Codex review of `cfc92898..019c0f32` is `D:\m3tmp_s6m\review\out3.md` (read it
first): REVISE with 2 High. Everything else FIXED or accepted. Decisions below are final.

## Where
Worktree `D:\AI FILM MAKER\wt-m3-6b`, branch `studio/m3-step6c`, from tip 019c0f32. Same Environment and Never
rules as `STEP6D_BRIEF.md` (same folder). A full suite is running in `wt-m3-merge`: never touch that worktree.

## Fixes
1. **Rollback re-checks dest after the quarantine is removed (High 1).** Order becomes: quarantine dest -> compare
   -> `backup -> source` -> dest absent? -> remove quarantine -> dest absent AGAIN? -> PASS. If the second check
   finds dest, exit 1 with `ROLLBACK_DEST_RECREATED` (names only), keep everything that still exists, same Owner
   message as now. Do the same final re-check at the end of migrate for the OLD source path (after everything,
   immediately before PASS). Document in the module docstring and in the PASS output: "writes to the old path after
   this tool exits are outside its reach; precondition: Muse idle (lease-live refusal), halt writers resolve the
   path from MUSE_HALT_FILE". New test: monkeypatch the quarantine removal so it recreates dest with a file while
   it runs -> `ROLLBACK_DEST_RECREATED`, nothing else deleted.
2. **ACL verification fails closed and compares the whole security descriptor (High 2).** Replace the icacls text
   parser for VERIFICATION with one PowerShell call per tree (`powershell -NoProfile -Command`, script passed via
   `-EncodedCommand` or a temp .ps1 under TEMP) that enumerates root + every dir + every file
   (`Get-ChildItem -LiteralPath <root> -Recurse -Force`), and prints JSON `[{rel, sddl}]` from
   `(Get-Acl -LiteralPath p).Sddl`. Compare per path: the owner (`O:`) and the full DACL part (`D:` with its flags,
   e.g. `P`/`AI`, and ACEs in order) must be equal; ignore `G:` and SACL. Fail closed: non-zero exit, unparsable JSON,
   any expected path (from the copy manifest plus its dirs and the root) missing on either side, an empty sddl, or an
   extra path -> `MIGRATE_ACL_NOT_PRESERVED` (or `ACL_VERIFY_FAILED` subtoken in the message), nothing deleted. Rename
   the method label `inherited-verified` -> `sddl-verified` (meaning: the copy method could not restore ACLs but the
   full owner+DACL of every path was verified equal). Keep robocopy/icacls as the COPY methods. Tests: empty/failed
   enumeration refuses; a missing path on one side refuses; an extra path refuses; DACL order or protection flag
   difference refuses; owner difference refuses; the real Windows ACE-survival test from 6d still behaves as reported
   (refuses on this account when an explicit ACE exists; plain tree migrates with `sddl-verified`). Fix the
   fallback tests Codex named (`test_m3_data_migrate.py:628`) so their mocks enumerate the full populated tree.

## Done
Targeted tests green, then `--fast` green (do not run the full suite). One commit on `studio/m3-step6c`, explicit
paths, secret scan exit 0 checked BEFORE commit (never piped through tail), message ends with
`Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Append "## Step 6e" (<= 20 lines) to
`AFP-stable/_archive/m3_merge_plan/step6/STEP6C_REPORT.md`.
