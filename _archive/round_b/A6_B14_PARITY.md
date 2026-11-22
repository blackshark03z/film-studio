# A6 - B14 `--simulate` parity (executor) - 2026-11-22

**Result: PASS.** `b14_parity.py` exit 0: `B14_PARITY_OK: 21 children, 8 batches, 448 fields identical`.
No code, normalizer or fixture was touched. No real send, no `--clear-halt`, nothing in muse-data.

| | sha | pool_runner exit | stdout |
|---|---|---|---|
| Baseline | `c011774f6413e7367dca791ba489c6ee491641bb` (merge-base with `feature/drama-preprod-p0`, before Round B) | 1 | `INCOMPLETE`, 19/21 passed |
| Run | `2049764f1a53decdb47191c5a98689266fb18c45` (`studio/round-b` HEAD at run time) | 1 | `INCOMPLETE`, 19/21 passed |

**Exit code is 1, not 0.** Both sides exit 1 / INCOMPLETE / 19 of 21, which is exactly what `fixtures/muse_b14/MANIFEST.json`
(`baseline.expected_result`) pins: S08 has an empty `first_frame_path`, which fails its whole batch and S07 with it
(known fixture + code defect, unchanged by Round B). Parity (identical after normalization) holds; "exit 0" would
mean a fixed fixture or code.

## Fixture
- `fixtures/muse_b14/MANIFEST.json` path `D:\Muse\_director_review_B14_20261119`, read-only. Recomputed before copying
  (sorted `relpath<TAB>size<TAB>sha256` lines, LF): 318 files, 236738764 bytes,
  `file_list_sha256 = b546570b8831b729bdabff7fcf9326634f69e7609f652204de2872591b96fcca` = MANIFEST value (**match**).
- The 4 supplement images were copied into each copy's root; their sha256 equal the MANIFEST values
  (`f2d4fcfd...`, `565ff014...`, `196a1771...`, `2b51e995...`).
- One fresh copy per run: `C:\b14\fx_base`, `C:\b14\fx_head` (cwd of the run = the copy, per MANIFEST `run.cwd`).

## Commands (bash; `run.sh <name> <src root>`)
```
git worktree add --detach C:/b14/base c011774f        # removed afterwards
mkdir C:/b14/data_<n> C:/b14/afp_<n>; echo '{"test": true}' > C:/b14/data_<n>/MIGRATED_FROM.json
cd C:/b14/fx_<n>
env -u AFP_HALT_FILE PYTHONPATH=<src> MUSE_DATA_DIR=C:/b14/data_<n> MUSE_HALT_FILE=C:/b14/data_<n>/muse_halt.json \
    MUSE_LEASES_FILE=C:/b14/data_<n>/lane_leases.json AFP_STATE_DIR=C:/b14/afp_<n> PYTHONIOENCODING=utf-8 \
  python -m muse_studio.pool_runner videos C:/b14/fx_<n> --simulate
# <src> = C:/b14/base/src (baseline)  |  D:/AI FILM MAKER/wt-round-b/src (run)
python tools/b14_parity.py C:/b14/fx_base C:/b14/fx_head --baseline-stdout out_base.json --run-stdout out_head.json \
  --baseline-root C:/b14/fx_base --baseline-root C:/b14/data_base --run-root C:/b14/fx_head --run-root C:/b14/data_head \
  --baseline-data-sha base_data.sha256 --run-data-dir C:/b14/data_head --dump C:/b14/dump
```
- `MIGRATED_FROM.json` `{"test": true}` is the same test marker `pytest_isolation` writes. Both trees refuse with exit 7
  `RUNTIME_DATA_NOT_MIGRATED` without it (the first baseline attempt did). It lives only in the scratch data dirs.
- `base_data.sha256` = `sha256 *./projects/<proj>/clips/S*.mp4` of the baseline scratch data dir (19 clips), the same
  format as `clone_data_dir_new_files.sha256` in the archive.
- Synthetic accounts `sim_acc_*`, no browser. `tools/b14_parity.py` sha256 `9fbb0cd4...`.

## Diff
None. The normalized records are byte-identical (`baseline.normalized.json` = `run.normalized.json`, 25249 bytes each,
sha256 prefix `4663ae72fa939b0e`). So Round B changes nothing in `--simulate` custody (state per child, batch/slot/request ids,
receipt sha256, quarantine decisions, ledger sequence, send attempts, clips).

## Notes
- Control: comparing the new run with the archived r15 `full/` baseline, without supplying the data-clip arguments, reports 153
  differences (all "only in run" clip rows), so the tool does report differences; that comparison is not valid parity
  and is not part of the verdict.
- Cleanup: the temporary `C:\b14\base` worktree is removed after this file is written.
