# One project "Film Studio": rename and single folder (O2)

Owner, 2026-11-23: "Tiếp tục bước đổi tên, gộp về dự án duy nhất". O2 in `M3_MERGE_PLAN.md` (rename of the GitHub
repo and local folder to "Film Studio") is now ordered by the Owner. Technical choices below are the tech lead's.

## Facts (checked 2026-11-23)

- Git dir: `D:\AI FILM MAKER\AI-Film-Pipeline\.git` (505 MB). `AFP-stable` and 10 `wt-*` folders are worktrees of it;
  so are the runtime trees `D:\film-work\_rt\studio-rt-20261123-5` (and C:), a Codex worktree and two `D:\MAR` trees.
- Integrated line: `feature/drama-preprod-p0`. `origin/main` (ecaa129c) is its ancestor; local `main` has one extra
  Oct-18 policy commit (3d432432) that conflicts only in `AGENTS.md`.
- All `studio/*` and `feature/s2-lite` branches are merged. Not merged: `feature/muse-flight-pilot` (+2, dirty
  worktree), `codex/muse-video-gateway` (same tip), `mission/quality-v2-022-120s` (+3, old), many local-only
  film07/film08/codex branches.
- Runtime state (`~/.afp/*.sqlite3`, `C:/film-work`, `D:/film-work`) holds no path under `D:\AI FILM MAKER`
  (text-column scan, token/hash columns skipped). Runtime manifests pin commit + tree id, not the repo path.
- Ignored film data in `AFP-stable/films/` = 5.6 GB. Legacy Flow tools hard-code `D:\AI FILM MAKER\Flow-Claude-*`
  (Flow is paused; left as is).
- No Claude session is running.

## Decisions

- D1 Name: GitHub repo `blackshark03z/film-studio` (renamed in place: history, branches and PRs kept, GitHub
  redirects the old URL). Local folder `D:\FilmStudio` (no space in the path).
- D2 One line: `main` becomes the working branch. Merge local `main` into `feature/drama-preprod-p0` (AGENTS.md:
  keep the studio version), fast-forward `main` to it, push both. No force push.
- D3 New folder = fresh clone from GitHub (clean, normal `.git`, not a worktree), plus the local-only
  `studio-rt-*` tags fetched from the old repo (runtime tags stay local, never pushed).
- D4 Safety net before anything else: `git bundle create D:\_film_archive\afp-all-refs-20261123.bundle --all`
  of the old repo (every local branch and tag), verified with `git bundle verify`.
- D5 Film data is moved (same drive, rename, no copy) from `AFP-stable/films/<film>/` ignored files into
  `D:\FilmStudio\films/<film>/`, after a file-count + byte-total check on both sides.
- D6 The old folder `D:\AI FILM MAKER` stays in place, untouched, until the Owner says yes to a delete list: the
  current runtime trees and other tools' worktrees point at its `.git`. The next `studio runtime build` runs from
  `D:\FilmStudio`.
- D7 Claude context moves with the project: the root `D:\AI FILM MAKER\CLAUDE.md` rules go into the repo
  `CLAUDE.md`; the project memory folder is copied to the new project key.

## Steps

1. Bundle the old repo (D4). Unify the branch (D2), push.
2. Rename the GitHub repo (D1); point every local clone's `origin` (old repo, `D:\Muse` docs mention) at the new URL.
3. Clone to `D:\FilmStudio`, fetch `studio-rt-*` tags, check `git fsck`, branch = `main` tracking origin.
4. Move film data (D5); verify counts; the moved paths are git-ignored in the new clone (`git status` clean).
5. Carry the Claude rules + memory (D7); targeted smoke test from `D:\FilmStudio` (collect-only + 2 fast test files).
6. Record in STATUS (both locations, committed on `main`), list the old-folder delete candidates for the Owner.

Rollback: steps 1-3 are additive (old repo untouched; GitHub rename is reversible by renaming back). Step 4 reverses
by moving the same file list back.
