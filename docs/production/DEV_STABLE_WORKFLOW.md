# Dev vs Stable Production Workflow (`D:\FilmStudio` vs `D:\FilmStudio-Stable`)

This document defines the zero-downtime separation between **Development (`Dev`)** and **Daily Production (`Stable`)** on internal SSD `D:\` (cold storage `E:\FilmStudio-Archive` is reserved strictly for one-time archival copies so the external USB enclosure never runs hot under sustained I/O).

## Directory Layout

| Role | Path | Purpose |
| :--- | :--- | :--- |
| **Dev Checkout** | `D:\FilmStudio` | Active code development, unit/integration pytest suites, code review, git commits on `main`. Holds no active daily production workspaces. |
| **Immutable Runtimes** | `D:\film-work\_rt\studio-rt-<YYYYMMDD>-<N>` | Detached read-only git worktree + pinned Python 3.11 `.venv` + Playwright `.browsers` + SHA-256 signed `.runtime_manifest.json`. |
| **Stable Pointer** | `D:\film-work\_rt\stable_runtime.json` | Atomic JSON pointer naming the verified `studio-rt-*` runtime currently serving daily production. Automatically protected (`stable_pinned`) from `studio runtime prune`. |
| **Stable Workspace** | `D:\FilmStudio-Stable\{projects,films,logs}` | Daily film production workspace (`run_stable.ps1` invokes the pinned Stable runtime with `PYTHONHASHSEED=0` and `PYTHONIOENCODING=utf-8`). |
| **Cold Archive** | `E:\FilmStudio-Archive\` | Write-once historical masters, `.srt` subtitles, and benchmark reports (never used as a live build/working directory). |

## Release & Promotion Lifecycle

1. **Develop & Verify in `D:\FilmStudio` (`Dev`)**:
   - Edit code on `D:\FilmStudio` (or a short-lived feature branch) while `D:\FilmStudio-Stable` continues running daily production uninterrupted on the previous `studio-rt-*` tag.
   - Run focused + regression pytest suites and independent diff review.
   - Commit clean tracked changes to `main`.
2. **Build Immutable Candidate Runtime**:
   ```powershell
   git -C "D:\FilmStudio" tag -a studio-rt-20261204-66 -m "Release candidate 66"
   studio runtime build studio-rt-20261204-66 --browsers-from "D:\film-work\_rt\studio-rt-20261203-65.browsers"
   ```
3. **Promote Verified Runtime to `Stable`**:
   ```powershell
   studio runtime promote studio-rt-20261204-66
   studio runtime stable --check
   ```
   `promote` runs `runtime.check` first (refusing any dirty/tampered/failing runtime) and atomically swaps `stable_runtime.json`. Any job already running on an older runtime finishes cleanly on its own immutable directory; every new command launched via `D:\FilmStudio-Stable\run_stable.ps1` picks up the newly promoted tag.
4. **Prune Retired Runtimes Safely**:
   ```powershell
   studio runtime prune --keep 1
   ```
   `prune` keeps the `stable_pinned` tag, the newest `keep` tag(s), and any tag referenced by a `QUEUED`/`ADMITTED` job, freeing disk space automatically.
