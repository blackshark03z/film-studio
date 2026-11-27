# WP-MF2 implementation handoff — 2026-11-28

Worker evidence for the coordinator; this does not promote project, film or Owner acceptance.
Worktree: `D:/film-work/_wt_codex_wp-mf2`.
Branch: `claude/wp-mf2-preprod-defects-2dc54e`.
Tip: `2aefc4c4bc0599e76adda40a278911f1bf1856ba`; changes deliberately uncommitted.
Policy: `45f71d6226c5ffc58b4e70f3bcea1bb0151b7003` verified from Git. The only AGENTS difference is the
Owner-reconciled additive Muse section. Initial worktree was clean; policy and protected paths are unchanged.

## Confirmed findings and fixes

All are Medium; references point to the final candidate.

| Source | Evidence / resulting fix |
|---|---|
| `preprod.py:speaker_turn_merges` | Repeated turn text or a turn longer than the old segment escaped `find`; source time boundaries now detect these cases, once per segment. |
| `preprod_review.py:_segment_rows` | Full-list segments discarded by condense blocked review; only selected ids are checked. |
| `preprod_review.py:_segment_rows` | Source read errors escaped or were merely WARN; unreadable/empty source is HARD/S1 and auto stops without director rounds. |
| `preprod_review.py:_segment_rows` | Valid JSON such as `[{}]` raised KeyError; manifest and segment row shape is validated before indexing. |
| `preprod_director.py:_fingerprint` | Editing source/segments left the source-check verdict cached; MF2 fingerprints now include these inputs. Flag-off hashing is unchanged. |
| `take_chaining.py`, `keyframe_composer.py` | Raw matching reintroduced parent prop windows downstream; both use the MF2 matcher. MF2 derivation 6 invalidates old differing continuity sentences; OFF remains 5 and in-flight payloads remain frozen. |
| `preprod.py:_restage_beat_id` | A nested `__mf_...__dp_...` id without staging source took the MF branch; DP ids explicitly retain the legacy target. |

New behavior requires `world_rules.mf_pipeline_v2` to be JSON `true`; default OFF. Regression tests compare actual
finish/review/auto bytes and the original fingerprint algorithm with the flag absent/false. The raw window matcher
and non-bridge matching are unchanged. No shared `studio_face` source was modified.

## Verification

- Initial WP baseline: 10 passed. Added regression cases reproduced the confirmed defects before fixes.
- Candidate WP suite before the final continuity revision adjustment: 29 passed in 7.02 s.
- Wide importer suite: 71 modules, including `tests/test_m3_import_boundary.py`.
  First run: 1635 passed, 47 failed, 6 errors in 220.95 s.
- Diagnostic comparison reran all 53 failing/error nodes with pristine HEAD bytes for the seven scoped source modules,
  using an in-process import loader that retains original module paths. It did not edit/restore the checkout.
  The same 47 failures and 6 errors reproduced in 24.85 s. Most are sandbox-denied FFmpeg/Chromium process launches
  (`WinError 5`, `spawn EPERM`); dependent assertions also fail. No test or threshold was weakened.
- Final take-chaining importer follow-up (all six direct importers + M3, after the final derivation adjustment):
  225 passed, 2 failed in 97.08 s. Both failures are the already-reproduced sandbox FFmpeg launch denials in
  `tests/test_astra_post_merge_review.py`; all 29 WP tests passed in this final candidate run.
- Final wide rerun: 1645 passed, 47 failed, 6 errors in 311.94 s. Its failure/error node set is identical to the first
  run and the HEAD diagnostic. It started before the localized continuity derivation adjustment; the follow-up above
  requalified every direct importer of that last changed source. Qualification remains PARTIAL; WP logic tests pass.
- Independent Codex review: one scoped review plus two localized fix readbacks; no remaining confirmed High/Medium.

Reproducible PowerShell setup (Windows PYTHONPATH separator is `;`):

```powershell
$env:TMP="$PWD/.codex_tmp"; $env:TEMP=$env:TMP
$env:PYTHONPATH="$PWD/src;$PWD/tests;$PWD/src/muse_studio/tests"
$env:PYTHONDONTWRITEBYTECODE='1'
& D:/FilmStudio/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider src/muse_studio/tests/test_wp_mf2_preprod.py
$testFiles=Get-Content .codex_tmp/wp-mf2-tests.txt
& D:/FilmStudio/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider @testFiles
& D:/FilmStudio/.venv/Scripts/python.exe .codex_tmp/check_head_failures.py
$testFiles=Get-Content .codex_tmp/final-tc-tests.txt
& D:/FilmStudio/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider @testFiles
```

Detailed commands, importer manifests and unmodified failure receipts remain under `.codex_tmp/`. External WP notes
were read-only; the local checklist/state is `.codex_tmp/WP_MF2.md`. No commit, merge, push or history operation ran.
`git diff --check` passes. Final D: free space is above the required 5.4 GB floor.

## Not done

- Real-film dry-copy proof and before/after counts (50/23/14/12, S1 9): not run. The supplied task excludes real film
  runs and protected project data; the prepared dry folder is outside this writable worktree. Synthetic regression
  proof covers stale segmentation -> BLOCKED at director round 0 and bridge restaging without parent damage.
- Provider/lens re-generation and Owner creative acceptance: not run or claimed. No provider network calls,
  Gemini or agy were invoked.
- DP restaging redesign and a code-only shortcut for the six lenses: intentionally not added; legacy DP behavior and
  full code-change review invalidation remain as scoped.
- Fixes to the 53 baseline failing/error cases: outside this WP; process execution also cannot be escalated in this
  sandbox. The coordinator must obtain broad green verification in an environment that permits the required tools.
- The known real-film defect-custody test is not a direct importer and was not in this targeted selection.
