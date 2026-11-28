# Film Studio - agent policy (model/worker agnostic)

This file on `main` is the single agent-policy entrypoint for this repository (`D:\FilmStudio`, product name
**Film Studio**). It changes only through a normal reviewed commit on `main`. There is no `POLICY_REF` SHA pin
(Owner decision 2026-11-29). A worktree on an older commit follows `main`'s `AGENTS.md`; do not reset, merge or
overwrite its work to sync it.

## Read first
1. `docs/drama/STATUS.md` - current state: goal, main blocker, Owner items, work in flight, flags that must stay OFF.
2. `docs/production/SHIP_STOP_LINE.md` - the finish line, scope freeze and caps.
3. `docs/production/OWNER_POLICY.md` - what is delegated to agents and what stays with the Owner.
4. Only for the area you touch: product/system truth in `docs/sot/film/` and `docs/sot/development/` (frozen; change
   it only through an explicit, Owner-approved truth delta). `CLAUDE.md` adds Claude context-budget rules.
`docs/operating/CURRENT_SLICE.md` and `docs/operating/IMPLEMENTATION_STATUS.md` are historical (last updated
2026-11-10); do not use them as current state.

## Roles
- **Owner:** product intent, scope and trade-offs, creative acceptance, anything OWNER_POLICY reserves.
- **Coordinator (Tech Lead):** picks the next work item within Owner scope, writes the brief, reviews and merges
  worker results, keeps `docs/drama/STATUS.md` current. One coordinator writes STATUS.md at a time.
- **Worker:** builds and verifies one bounded item in its own worktree/branch. Any model or tool may be the worker.
  Reports to the coordinator; does not edit STATUS.md, accepted truth or acceptance criteria.

## How work is chosen
- Work only on the evidenced blocker of the ship goal in STATUS.md. Before opening a new work package, answer: does
  it remove the blocker that stops the current benchmark? If not, log it in the backlog instead.
- A benchmark changes one thing at a time (one fix or one flag group) so its result can be attributed.
- After two cycles without measured progress on the goal, stop and reassess the approach with the Owner instead of
  adding more hardening.
- Respect the caps in SHIP_STOP_LINE (director rounds, attempts per still/take, Codex rounds per WP).

## Proof
- Keep TECHNICAL PASS, PRODUCT PASS and OWNER ACCEPTANCE separate. A passing test or a placeholder film is not
  product proof; agent self-review is not Owner acceptance.
- Focused tests during build; the wider suite at merge or release. Never weaken a test or an acceptance criterion
  to pass. When external state cannot be established, report INCONCLUSIVE, not success.
- A flag with an open High finding stays OFF.
- The coordinator checks a worker's evidence itself (diff, commands, outputs) before it updates STATUS.md, merges
  or hands out the next item. A worker report alone is not proof.

## Protected work and safety
- Never reset, clean, rebase or overwrite a dirty worktree or another worker's files. One writer per file set.
- No disclosure of credentials, cookies, DPAPI data, account or profile lists, source assets or custody journals. No unauthorized paid generation, publishing, deploy,
  account/budget/proxy change, blind retry, force push or new remote. OWNER_POLICY lists the exceptions.
- If sources contradict each other or authority is unclear, stop that decision and state exactly what could not be
  verified.

## Tools
Codex, OpenCode, BMAD and other skills or orchestrators are optional. Use the tools actually available. The
`.agents/skills/codex-techlead/` kit is an optional method; repo truth and Owner decisions override it.

## Report
Worktree/branch/HEAD, what changed, evidence (commands + short output), what is not verified, the remaining blocker
and the next step.

## Muse lane (merged)
Muse (`src/muse_studio/`) has been part of this repo since M3.
- Muse operating rules: `docs/muse/MUSE_AGENTS.md` (non-Claude agents) and `docs/muse/MUSE_CLAUDE.md` (Claude); stage
  skills in `.claude/skills/muse-director/` and `.agents/skills/muse-filmmaker/`.
- Lane contract (one copy): `docs/muse/AFP_MUSE_LANE_CONTRACT.md`. SOT: `docs/muse/PIPELINE_SOT_NATIVE_FILM.md`.
- Run from the repo root with `PYTHONIOENCODING=utf-8`; `muse_studio` is importable via `pip install -e .` or
  `PYTHONPATH=src`. Primary CLI: `studio` (`studio test`, `studio runtime build|check`, `studio data migrate`).
  Muse module entry points (`python -m muse_studio.pool_runner`, `python -m muse_studio.cli`) are what the lane
  launcher runs inside the runtime tree; run them from the dev tree only for dev work and offline `--simulate`.
- Real sends only through a runtime-tag lane (`film_studio.runtime.build_lane_argv`, tag `studio-rt-<yyyymmdd>-<n>`);
  never from the dev tree and never from `D:\Muse` (standalone sends there are stopped by design).
