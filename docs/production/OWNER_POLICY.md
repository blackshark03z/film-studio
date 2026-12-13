# Owner policy

Read this standing delegation with the active [DEV checkpoint](../drama/STATUS.md) and [ship stop line](SHIP_STOP_LINE.md). The latest Owner task sets the scope. Only the Owner may widen it. [DEV_WORKFLOW.md](DEV_WORKFLOW.md) defines the shared operating procedure.

## Current DEV round · 2026-12-13

- **The Last Train** is the fresh 120-second native pilot. The Last Reading is regression and recovery evidence only. Keep both projects separate.
- The Owner authorizes native Muse video for The Last Train after the pre-send gates pass and the DEV runtime tag, commit, manifest and route are verified. Stable and Flow are outside this round. Vilao remains paused.
- Prefer the native image tool of the active host that has an authorized image capability. On Codex use built-in GPT Image first. On Antigravity use its native image tool. Always ask the Owner before falling back to Muse IMAGE. Use the verified DEV runtime for every live FilmStudio dispatch.
- The Owner authorizes a public push of the code and docs for this round to the existing origin. Verify visibility and the exact outgoing diff before pushing. Exclude media, project data, secrets, accounts and runtime artifacts. This is a round-specific exception and confers no authority on later work.

## Delegated decisions

- The Tech Lead decides implementation, restaging, coverage, development story and dialogue, and ordinary integration. A script supplied by the Owner authorizes that film within applicable live-provider, account and task scope. The Owner decides publication, system behavior changes, final master acceptance, changes to a locked look, accounts and purchases.
- Agents approve anchors, turnarounds, plates, keyframe contact sheets, animatics and kept takes within the assigned scope. Record PASS or RESTAGE per item with identity and look, relation and gaze evidence, and continuity against adjacent cuts. Sign with the actual delegated agent identity. The `human:owner-*` identity is reserved for the Owner.
- The agent selects takes within the current stop line and attempt caps. Keep take dispatches for the same shot in separate batches. Restage RED before sending. Seek independent advice when useful and record the actual model or reviewer identity.
- Local code and docs commits are delegated. Stage by explicit path and preserve other sessions' work. Plain pushes to existing origin are delegated while the repo is PRIVATE, subject to the current task. Verify remote visibility before every push. New remotes, force pushes and making a repository public remain reserved. The current public exception is specified above.

## Provider and account authority

- Muse is the standing video provider. Send live only from a verified runtime tag lane. Use the highest available quality within the selected route and account capability. No separate credit approval applies to authorized Muse video. Preserve provider parity, per-account limits, lease and cooldown rules, current attempt caps, and receipt-first recovery. Reconcile earlier effects before another submit.
- The Owner adds accounts and supplies logins or verification codes. An authorized Muse lane process may use an Owner-added account's cookie or login details from the store in memory and write refreshes back there atomically. All other tools leave cookies and profiles unread. Never put account secrets, proxy addresses, credentials, cookies or profiles in output, prompts, logs, traces, screenshots, receipts or version control.
- The approved per-account Muse proxy is used only by the lane's browser. Re-login only for expiry, at most once per account per two hours across restarts. After two consecutive failures, mark NEEDS_LOGIN and tell the Owner. A re-login must never resend a job. On quota exhaustion, notify the Owner and use remaining eligible accounts for authorized work. If none remain, stop.
- On CAPTCHA, verification or unusual activity, stop all Muse sends, quarantine the account, set the halt and notify the Owner. Never solve, evade or route around it. A historical `OWNER_PAUSE` allowance never clears a security halt. No anti-bot, stealth, fingerprint or proxy rotation tooling.
- Flow and Vilao stay paused for new sends. Earlier work may be reconciled under its own authority. Every Flow spend requires separate Owner approval even if Flow is later re-enabled.
- Use only authorized host tools and official clients under their terms. Keep private media and story material on surfaces authorized for that material. External CLI worker contexts are isolated, bounded and exclude unrelated private inputs. Never extract or reuse an OAuth token, entitlement or account. Prior special-purpose external worker and content-studio rules confer no standing model or media-review mandate on this pilot.

## Stop and report

Stop unattended work at master assembly, loss of the last eligible account, a decision reserved to the Owner, two ineffective cycles, or the same defect recurring three times after pipeline fixes. Apply whichever stop comes first. Reconcile unknown effects from their receipts. The Owner approves the final master separately after playback and product review.

Preserve dirty work and frozen truth. Never commit `uv.lock`, credentials, `.env`, account stores, leases, cookies, profiles or film work folders. Never use curl or `--approve-storyboard`. Run independent reviews read-only.

## Policy history

The November 2026 merge consolidated AFP and standalone Muse operator guidance, retired the old Flow and Vilao defaults and per-film credit cap, and delegated creative approvals. Dated role assignments for Opus, Carbon, Neon, older GPT models and named creative consultations are historical. The earlier 17-file P1 public-push exception was consumed under that assignment. Git history and the status archive retain the original decisions and provenance.
