# Owner policy — standing delegation

This file is the Owner's standing authorisation. Every session reads it before asking the Owner anything.
Anything this file permits needs no further question to the Owner. Only the Owner may widen it.
The Tech Lead may tighten it or record what was done under it.

**Sources.** The Owner (khoikk03) wrote in chat:
- 2026-11-09: "Thoải mái đi, đừng hỏi quyền", "Tự quyết định kỹ thuật, đừng hỏi mình, tiếp tục",
  "Mặc định: approve mọi quyền", "Bạn tự duyệt. Nếu cần cố vấn thì hỏi chatgpt. Đừng dừng để hỏi mình".
- 2026-11-20 (this revision): "Ưu tiên muse làm nhà tạo video ở thời điểm hiện tại, loại bỏ toàn bộ policy cũ cho
  mình. Khi muse hỏng/ hết qouta phải báo, mình sẽ nạp tài khoản mới vào. Với muse thì độ phân giải cứ để max ping,
  trần cao nhất cho mình, ưu tiên chất lượng và tốc độ. Lưu ý về muse việc kiểm soát tạo video sẽ khác so với flow,
  bạn phải đảm bảo để không làm hỏng những thứ mà dự án muse đã làm tốt với muse"
- 2026-11-20, on the Muse accounts: "Tài khoản được mình thêm thủ công vào muse studio (giao diện), chạy headless, có
  đủ cookie, nếu die, AI tự dùng thông tin đăng nhập/ chạy headless".

- 2026-11-21, on approvals: "Về contact sheet thì agent duyệt." On merging the rules of the two projects:
  "Hợp nhất ngay".
- 2026-11-21, in the Muse coordinator session, asked to confirm the unified rules now in `D:\Muse\CLAUDE.md`
  (this single policy, agent-approved contact sheets, local commits by explicit path, no push): "Xác nhận".
- 2026-11-21, on push and pace: "Hãy push khi phù hợp, không cần hỏi mình. và đẩy nhanh tiến độ hợp nhất/ hoàn
  thành dự án. Nếu cần nâng effort vì độ khó thì nhắn mình".
- 2026-11-22, relayed by the Tech Lead session, on the public origin: "Chuyển repo private" (done:
  `blackshark03z/AI-Film-Pipeline` is PRIVATE, verified with `gh repo view`). The push hold of 2026-11-21 is lifted
  while origin stays private.
- 2026-11-22, on autonomy: "Tự chủ với vai trò techlead kỹ thuật, không hỏi mình nhé. Chỉ những thứ liên quan
  tới tài khoản, cách hoạt động của hệ thống mình mong muốn,... thì mới dừng hỏi. Mọi thứ liên quan tới việc triển
  khai, push, merge,... không cần hỏi".
- 2026-11-24, restated to the new coordinator: "Mọi yêu cầu liên quan tới kỹ thuật bạn toàn quyền quyết định, chỉ
  các quyết định về chức năng của hệ thống mới hỏi mình ( tức là what)".

- 2026-11-22, on real Muse sends and pace: "Với muse mình cho phép gửi thật để tăng tốc độ hoàn thành, không giới
  hạn credit, hết qouta/ tài khoản dùng được thì báo để nạp thêm. Ưu tiên cao nhất bây giờ là tốc độ hoàn thành
  việc hợp nhất, đưa dự án thành Film studio duy nhất stbale và chạy sản xuất". This lifts the `OWNER_PAUSE`
  production halt of 2026-11-21: real Muse sends (pilot, drills, production) are allowed, with no credit limit.
- 2026-12-03, on Tech Lead takeover and role assignment: "Bạn đọc handoff dự án tạo ngày 03/12/2026, sau đó tiếp quản
  với vai trò techlead / Lưu rõ vai trò: Điều phối: gemini 4 carbon high / worker: gọi gpt sol 6.2 high qua codex cli /
  reviewer: GPT 6 astra high / Tiếp tục điều phối và ship".
- 2026-12-04, Worker role update: "Tiếp tục: Lưu ý: worker hãy dùng carbon high từ bây giờ nhé / Tăng tốc ship tối đa
  cho mình", updated later 2026-12-04: "sub agent set model mặc định neon high cho mình nhé". Active role bindings:
  - **Coordinator / Tech Lead**: Gemini 4 Carbon (`high`) — orchestration, pipeline execution, integration; never judges
    film media/frames itself (item 5 below).
  - **Worker / Subagents (default)**: Gemini 4 Neon (`high`, `Model="pro"` in Antigravity `invoke_subagent` / `role-worker`
    `model: pro` / `gemini-4-neon-high`) — bounded code WPs, research, and worker authoring tasks.
  - **Reviewer**: `gpt-6-astra` (`high`) read-only via Codex CLI (`codex.exe exec -m gpt-6-astra -c
    model_reasoning_effort="high" -s read-only`) — code review and all contact-sheet / still / take / scene-row /
    creative reviews.

**Scope (2026-11-21).** This one file governs both projects, AFP (`D:\AI FILM MAKER\AFP-stable`) and Muse
(`D:\Muse`), as one studio (Film Studio). `D:\Muse\CLAUDE.md` defers to it. Where an older rule in either
project conflicts with this file, this file wins. An Owner instruction given in any session of either project is
valid in both: sessions record it here with the exact quote, and they do not ask the Owner to repeat it.

**What this revision removed (2026-11-20).** The old generation policy is withdrawn:
- the Flow route default (360p, Omni 1.2 Flash);
- the Vilao MiniMax H3 480P default for experiments, with its 50k VND/day cap;
- the per-film credit cap of 256.8;
- the attempt caps GREEN 1 / AMBER 2 / RED 0;
- the one-send `OWNER_GO_LIVE` switch for Muse sends.

The safety rules at the end of this file were NOT removed.

## Video provider

1. **Muse is the video and stills provider.** Sending frames, references and scripts to Muse is part of a send, not
   sharing.
   - **Quality:** use the highest resolution and the best model Muse offers. Quality and speed come first.
   - **Cap:** no request cap. Credits are not a constraint; the only limit is the accounts' own quota.
   - **Parallelism:** use as many lanes as there are usable accounts (up to 6 jobs per account batch).
2. **Flow and Vilao are paused for new sends.** Using them again needs the Owner. Finishing work already in flight
   (reconcile, download, review of earlier takes) is allowed.
   - **Flow spend always needs the Owner's approval**, for every send that can spend credits, even after Flow is
     re-enabled. Muse spend needs none. (Owner, 2026-11-20, in the Muse Tech Lead session: "Bỏ yêu cầu duyệt chi
     tiêu với Muse, flow vẫn cần".)
3. **Muse keeps what it already does well.** Its sending, guard and recovery rules (the Muse project's rounds
   r6-r12) are ported unchanged and proven by parity tests, never rewritten from scratch. Until the AFP Muse lane
   passes its pilot, production runs through the standalone Muse project.
4. **Real sends are live (Owner, 2026-11-22).** The `OWNER_PAUSE` halt is lifted: the first real run clears it with
   `--clear-halt`. Real-send pilots and drills are allowed and preferred over simulate-only proof when they finish
   the merge faster. A CAPTCHA, verification or unusual-activity halt is never cleared this way (see below). When
   quota or usable accounts run out, tell the Owner so they can add more.
5. **agy (Antigravity CLI) as a code worker only, under the Antigravity terms of 2026-12-01** (Owner, 2026-12-01:
   "Google vừa cập nhật ToS. Đọc xong xem xét gọi agy model 4 neon effort phù hợp làm worker nhé, tuân thủ ToS mới";
   replaces the 2026-11-25 ban). The terms (https://antigravity.google/terms, clause 6) allow headless CLI use and
   calling agy as a tool/subagent from another harness through the unmodified CLI. A violation suspends only the
   Antigravity access (appeal path), not the Google account. Rules:
   - Only the official `agy` CLI, unmodified: `agy -p ... --model gemini-4-neon-high --disable-slash-commands
     --sandbox` (`gemini-4-neon-medium` for mechanical edits). Never read, copy or reuse its OAuth tokens or
     entitlements, never use it as a raw model proxy or inference backend, never share the account.
   - One agy worker at a time, on implementation work with a decided plan, run in its own git worktree (tracked files
     only: no films/, projects/, cookies, leases, accounts, .env). Never run it in the main checkout. Interactions go to
     Google (clause 5, even with telemetry off).
   - Not a judge: no QC, take judging, preprod answers or story review on agy. The Gemini code paths
     (`film_pipeline/gemini_semantic.py`, `qc_media.gemini_advisory`) and the Gemini API stay unused.
   - Opus reviews and merges every agy diff (same as a Codex sol worker). A suspension or warning: stop agy, tell the
     Owner.
   - Design consultation (Owner, 2026-12-02: "Gọi AGY neon extra high, bàn xem ... content studio nên kết hợp với hệ
     thống đang làm thế nào"): agy `gemini-4-neon-xhigh` may also advise on system/pipeline design, read-only, with
     `--sandbox`, a `--settings` allow-list of read-only commands, and a copied context folder of docs only. It never
     sees film media, takes, stills, preprod answers or story drafts, and never judges them. The prompt carries no
     Owner identifiers. Its output is advice: Opus decides, and every agy number without a source is labelled as such.
   - Content Studio story worker (Owner, 2026-12-02: "Worker dùng neon nhé, effort bạn tự chọn"): agy
     `gemini-4-neon-xhigh` may write CS stories (StoryIR drafts and patches) through CS's own tools. It writes and
     does not judge: blind review runs on CS's Claude/Codex brain (`cs_run_blind_audit`), and the Owner approves the
     story. It never edits skill packs or code in the main CS checkout.
6. **Muse accounts may run through a proxy (Owner, 2026-12-02: "gắn thử proxy cho toàn bộ muse studio nhé").** This
   replaces the earlier "no proxy/VPN" rule for Muse, after Muse video answered 403 `video_not_available` (account
   country/region). Rules:
   - The proxy is set per account in the Muse Studio account store (`accounts.json` field `proxy`, outside the repo)
     and used only by the Muse lane's browser. It is a credential: never print, log, commit or put it in docs,
     prompts or messages to other sessions.
   - New Muse accounts are logged in by the Owner (or by agy run by the Owner); the agent does not enter login or
     verification codes. The agent registers them in the lease pool and the account store.
   - A CAPTCHA, verification or unusual-activity notice through the proxy: stop, quarantine the account, tell the
     Owner (same as without a proxy). No rotating proxies or other bot-detection evasion.

## Delegated to the agent (Tech Lead and film brain sessions, AFP and Muse)

1. **Approvals.**
   - Approve stills and storyboards, accept or reject takes, pass gates.
   - In Muse this covers anchors and turnarounds, location plates, keyframe contact sheets, the animatic and each
     kept take (stage 2.5 to 5). Each approval is a written film-creative-review, PASS or RESTAGE per cell, in
     the project's review file.
   - Sign as `agent:tech-lead (delegated by owner-khoikk03, OWNER_POLICY.md)` or
     `agent:film-<id> (delegated by owner-khoikk03, OWNER_POLICY.md)`. Never sign as `human:owner-*`.
   - The evidence field holds concrete review notes:
     - identity and look;
     - REL_ADDRESS, REL_LISTENER, REL_GAZE, REL_BARRIER;
     - continuity against the adjacent accepted cut.
   - Review frames as a contact sheet. Reject a take that fails any required check.
2. **Takes per shot.** The agent picks how many parallel takes to send and keeps the best by QC. Default: GREEN 1,
   AMBER 2, UNKNOWN 3, dialogue shots at least 2; a RED shot is restaged, never sent. Two takes of one shot never
   share a batch.
3. **Advice.** For a judgment call, consult ChatGPT. Treat it as advice; the agent decides.
4. **Technical decisions.** The agent decides design, restaging, coverage and fixes. The Owner decides only product
   meaning: story changes, publishing.
   Implementation, merging branches into the main line, plain pushes, new runtime tags and releases are the agent's
   (Owner, 2026-11-22): do not ask. Ask only about accounts and about how the Owner wants the system to behave.
5. **Starting a film.** A script the Owner hands over (with or without a brief card) is the authorisation to make
   that film end to end. Making a film nobody asked for still needs the Owner.
6. **Creative and business calls** (Owner, 2026-12-02: "Không hỏi mình về nghiệp vụ nhé, hãy tự nghiên cứu và
   thảo luận với gpt sol 6.1 về nghiệp vụ sáng tạo nội dung, làm phim, ..."). Content strategy, which pilot story
   to develop or deliver, story and dialogue fixes in development, bible facts against the source, take and cut
   taste: never ask the Owner. Research (sources, pro practice), consult `gpt-6.1-sol`, decide, and record the
   decision with evidence (example: `BUSINESS_DECISIONS_20261202.md`). This supersedes item 4's "story changes" and
   the story/dialogue line under "Still reserved". Still the Owner's: publishing, accounts and purchases, accepting
   the final master.

## Tell the Owner (and keep going where possible)

- **A Muse account is out of quota or cannot log in** (2 failed re-logins): mark it, keep working on the other
  accounts, and tell the Owner which account. The Owner adds new accounts.
- **No usable Muse account is left:** stop sending, tell the Owner, and wait for new accounts.
- **A CAPTCHA, verification page or unusual-activity notice on any Muse account:** stop ALL Muse sending at once,
  quarantine that account, set the production halt and tell the Owner. Never move the job to another account to
  get past it.

## Still reserved to the Owner (stop and ask)

- Publishing, uploading anywhere public, or sharing outside this machine.
- `git push` to a new remote, a force push, or making any repository public. (Plain pushes to the existing
  origin are delegated, see below.)
- Purchases, new accounts, and plan or credit top-ups. (The agent never creates accounts.)
- Changing a locked look. (Story meaning and dialogue changes are delegated since 2026-12-02, item 6 above.)
- Accepting the final master of a film. Technical PASS is not Owner acceptance.
- Sending on any provider other than Muse, and every Flow spend.

## Stop conditions for unattended runs

Stop and report when any of these happens:
- the film is assembled;
- no usable Muse account is left;
- a reserved item above is needed;
- the same defect has repeated three times after pipeline fixes.

## Unchanged safety rules

- Never print the GPM profile list.
- Never read cookies. **Exception (Owner, 2026-11-20, quoted above):**
  - **Who and what.** The Muse lane process may read the cookies and login details in the Muse Studio account store,
    only for accounts the Owner added there.
  - **How.** It uses them in memory only, to authenticate sends and re-logins. A refreshed cookie may be written back
    to that store, atomically.
  - **Never.** It never puts them in logs, traces, screenshots, receipts, events, the repo, exports, or any profile or
    file outside that store.
  - **Re-login limits.**
    - At most 1 attempt per account per 2 h, tracked across restarts; after 2 consecutive failures the account is
      marked NEEDS_LOGIN and the Owner is told.
    - Only an expired login triggers a re-login. Quota, payment and network errors never do.
    - A re-login never re-sends a job and never switches accounts to get past a warning.
  - **Stop rule.** On a CAPTCHA, a verification page or an unusual-activity notice: stop, quarantine the account and
    set the production halt. Never solve or evade it.
  - **Scope.** No other route or tool may read cookies.
- No anti-bot, stealth or fingerprint-evasion tooling.
- No curl; use Python.
- Never commit `uv.lock`.
- **Git in both repositories (Owner, 2026-11-21).** Local commits of source code and docs are allowed in AFP and
  in `D:\Muse` (this includes putting `muse_studio` under version control), staged by explicit path.
  - Never commit secrets or private data: `muse_studio/data/accounts.json*` (backups included), `muse_studio/data/profiles/`,
    `muse_studio/data/lane_leases.json`, any cookie or session file,
    `.env`, or film work folders.
  - Never clean, stash or reset another session's work.
  - `git push` (Owner, 2026-11-21): the agent pushes committed work to the existing `origin` remote when it is
    ready, without asking. Never `--force`, never a new remote or a public repository, never a branch holding
    secrets or film work folders. Muse has no remote yet; adding one stays with the Owner. Check
    `gh repo view --json visibility` before every push; push only while it reports PRIVATE.
- Codex reviews run read-only.
- Never use `--approve-storyboard`.
