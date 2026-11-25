# InnoMuse wave I2: notes (spike, design, reviews)

Branch `claude/admiring-greider-8c882a`. Plan row: `docs/muse/INNOMUSE_ADOPTION_PLAN.md` (I2).
Items:
- (a) A page-RPC download fallback, used ONLY when the result card's Download button is missing.
- (b) Write Muse's `session_id` into the job-dir ledger, so an AMBIGUOUS batch can be reconciled.

Our own code. Nothing from InnoMuse's source is copied; only the technique (read a finished file through the page's
own gateway) is used.

## 1. Read-only spike (2026-11-25T18:25Z)

### Setup
- Account `acc_aecf92e2` (READY, no proxy).
- Batch `4eec157c266a` (farmer25_ap1, 1 video). It was submitted 2026-11-25T17:26:46Z and its result zip was
  already downloaded through the button.
- Pre-checks:
  - The broker was live with no stop code. All of its leases were RELEASED; none was on this account.
  - No autopilot or pool_runner process was running.
  - Muse lane leases: only `acc_2d9dce62` and `acc_1dd1bc12` were held (BIKER), so this account was free.
- Lease: `LeaseRegistry.acquire("i2-spike-readonly", …, ["acc_aecf92e2"], ttl 0.5 h)`, taken the normal way. It
  was released in `finally` on both runs (`released: ["acc_aecf92e2"]`).
- Session: `HeadlessMuseClient._readonly_session` (no login), `goto muse_url`, then `_check_page_errors`.
  `chat_ready` was true and there was no challenge.
- What was done on the page:
  - The spike used three RPC methods, all reads: `sessions.list`, `chat.history` and `fs.raw`.
  - The JS wrapper refused any other method.
  - It did not upload, type, press Enter, send, cancel or delete anything.
- Script: a scratch file outside the repo. Its reports hold a signed VM media URL, so they are not copied here.

### What the page exposes
- `window.__mss` is **undefined**. It is InnoMuse's own injected wrapper; Muse does not ship it.
- `window.__hatchEarlyGatewayRuntimeState` is Muse's own gateway runtime.
  - Its keys: `activeRuntime`, `activeGatewayUrl`, `activeTargetKey`, `descriptors`, `scheduledSourceKeys`,
    `releaseDocument()`, `started`.
  - `activeRuntime` has `getSnapshot()`, `subscribe(1)`, `updateConfig(1)`, `updatePolicy(1)`, `isIdle()`,
    `prepare()`, `retain()` and `retainForDocument()`.
  - `getSnapshot()` returns the connection: `connectionState`, `isConnected`, `getConnectionHealth()`,
    **`sendRequest(method, params, opts)`**, `onEvent`, `onClientInvoke`, `ensureLiveConnection`, `reconnect` and
    `disconnect`.
  - Other globals: `__HATCH_GATEWAY_QUERY_QUEUE__`, `__HATCH_GATEWAY_ON_QUERY__`, `__hatch_store__` and
    `__HATCH_CLIENT_PRELOAD__`.
- So the RPC entry point is `__hatchEarlyGatewayRuntimeState.activeRuntime.getSnapshot().sendRequest(method, params)`.
  It returns a Promise.

### Methods and shapes
- **`sessions.list {}`** took 230-672 ms.
  - It returns `{sessions: [...]}`. The fields of each item: `session_id`, `title`, `snippet`, `status`,
    `created_at_ms`, `updated_at_ms`, `archived`, `pinned`, `is_primary`, `is_thread`, `unread_count`,
    `can_send_messages` and `can_send_actions`.
  - The account had 32 sessions, all `completed`.
  - **Every batch send is its own session.** The `snippet` holds the relay text, `AFP MUSE BATCH REQUEST <batch_id>`.
    Exactly one session named the batch.
- **`chat.history {session_id, limit}`** took 242-310 ms.
  - It returns `{chat_events: [...], has_more, …}`. Our session had 3 events: user, assistant, assistant.
  - The user event: `payload.metadata.attachments[]` = `{filename, path "workspace/user/files/<batch>_handoff.zip",
    mime_type, bytes_len, sha256}`. The relay text is in `payload.content` / `display_text`.
  - The assistant event: `payload.data.file` = `{label "<batch>_result.zip", path
    "sandbox://workspace/<batch>_result.zip", mime "application/zip", byte_len, missing: false, variants.original
    (a signed VM media URL; never used, never logged)}`. `payload.data.fallback_text` is `![name](sandbox://…)`.
- **`fs.raw {path}`** took 1146 ms.
  - The `path` is the sandbox path with `sandbox://` removed (`workspace/<batch>_result.zip`). Run 1 passed the
    bare display name and got `GatewayRequestError: path not found`, so the path has to come from
    `payload.data.file.path`.
  - It returns a `Blob` of 3,828,471 bytes, `application/octet-stream`.
  - Moving it to Python as 512 KiB base64 slices took 148 ms.

### Result
- The RPC bytes and the zip the button had saved were **byte-identical**. Size: 3,828,471 B.
- The sha256 matched in three places: in the page (crypto.subtle), in Python, and on the local file. First 16
  digits: `aaa2ff384edee115`.
- `dispatch_receipt.chat_url` for this batch is the **root** Muse URL. The chat URL does not name the session, so
  today nothing on disk links a batch to its Muse session. That is the gap item (b) closes.

## 2. Design

### 2.1 Item (a): the RPC download fallback

**Hook point.** `HeadlessMuseClient._download_from_card`, at the branch that today raises `GenerationFailedException("…
nhưng không thấy nút Download")`. This is after the card was clicked and the three Download locators all came back
empty.
- The fallback runs only there. The button path (`page.expect_download`) is unchanged and always tried first.
- Both callers get it:
  - the live send (`_dispatch_zip_and_wait_result`, render_wait → download);
  - late recovery (`recover_result_zip`, `honour_halt=True, exact_name=True`).
- Kill switch: env `MUSE_RPC_DOWNLOAD_FALLBACK=0` restores the old raise.

**Identity proof (fail closed).** Any check that fails re-raises the original "no Download button" error, and
nothing is written.
1. **Session id.**
   - First choice: `muse_session_id` from `dispatch_receipt.json` in `expected_result_zip.parent`.
   - Otherwise, discovery through `sessions.list`. The candidates are sessions whose `snippet` contains the batch id
     (the receipt's batch dir name, i.e. the zip name before `_result.zip` / `_kf_result.zip`). When the receipt has `submitted_epoch`, the session's `created_at_ms` must
     be at or after `(submitted_epoch − 600 s) × 1000`.
   - Each candidate is confirmed by `chat.history`. **Exactly one** may remain, otherwise the fallback stops.
2. **`chat.history` of that session.**
   - A user event must carry an attachment whose `filename` equals the receipt's `handoff_zip`. When the receipt
     has no handoff name, the fallback stops (no guessed handoff name).
   - There must be **exactly one** assistant `payload.data.file` with:
     - `label == expected_zip_name`;
     - `path == "sandbox://workspace/" + expected_zip_name`;
     - `missing` not true;
     - an integer `byte_len` > 0.
   - The path is built by us from the expected name and compared; it is never taken blindly from the page. Path
     grammar: `[A-Za-z0-9_.-]` only, no `..`.
3. **Halt gate.**
   - `_halt_gate()` (honours `honour_halt`, as the button path does) and `_check_page_errors` run right before
     `fs.raw`.
   - `_check_page_errors` runs again after the transfer.
   - A challenge trips the machine-wide halt (`BlockedException`), as the button path already does.
4. **Read.**
   - `fs.raw {path}` must return a Blob. The Blob is parked under a per-call random key on `window`, read in
     512 KiB base64 slices, and the key is deleted in `finally`.
   - Size must equal `byte_len`.
   - The bytes go to `<zip>.rpc.part` in the same directory and are fsync'd. Then the ZIP validity check runs (the
     same `zipfile.is_zipfile` check the button path uses, plus `testzip() is None`), then `os.replace` onto
     `expected_result_zip`.
   - Every failure deletes the `.part` file.
5. **Bookkeeping (best-effort).** When the session id was found by discovery and the batch's receipt exists, it is
   written into the receipt (`muse_session_id`, `muse_session_source: "download_fallback"`). This never raises.

**RPC surface.** One Python wrapper, `_muse_rpc_read(page, method, params, timeout_ms)`.
- An allowlist is enforced **twice**: a Python `frozenset({"sessions.list", "chat.history", "fs.raw"})` and the same
  list inside the JS.
- There is no generic `sendRequest` passthrough. `chat.send`, `cancel`, `delete` and every other write are never
  callable.
- Every call has a timeout race (10 s for list/history, 60 s for fs.raw).
- The runtime is reached only through `__hatchEarlyGatewayRuntimeState.activeRuntime.getSnapshot()`. If it is
  missing, the fallback stops; we never inject a wrapper.

**What stays the same.** Custody after a fallback download is unchanged.
- `classify_children` still verifies each slot's receipt and sha inside the zip.
- The fallback only replaces *how the bytes arrive*, never *what makes them a RESULT*.

### 2.2 Item (b): `session_id` into the job-dir ledger

**Capture (client).** In `_dispatch_zip_and_wait_result`, during render_wait and only after `submitted = True` (that
is, after Enter):
- At most one attempt every 20 s, until one succeeds.
- It calls `sessions.list` and keeps sessions whose `snippet` contains the batch id (the relay text is `AFP MUSE BATCH REQUEST <id>` or `AFP MUSE KEYFRAME BATCH <id>`) and whose
  `created_at_ms ≥ (submitted_epoch − 120 s) × 1000`.
- Exactly one candidate is needed. It is confirmed by `chat.history`: a user attachment `filename == handoff_zip`.
  The result is set as `receipt["muse_session_id"]` and `receipt["muse_session_source"] = "sessions.list"`, then
  `write_dispatch_receipt`.
- Best-effort: every exception is swallowed and the loop continues. It never raises, never changes `submitted` and
  never replaces the send's outcome.
- It can never create a receipt before Enter. The receipt already exists after Enter (`_note_chat_url(force=True)`).

**Ledger (engine).** In `_lane_send_inner`, `flush()` copies `muse_session_id` from
`read_dispatch_receipt(out_dir)` into every entry of the batch, best-effort, before each durable write.
- The value must match `^[A-Za-z0-9_.:-]{1,128}$`.
- An existing different value is never overwritten; the conflict is recorded as `muse_session_id_conflict: true`.
- `out_dir` is computed before the first `flush()`. The pre-send flush finds no receipt and adds nothing.
- `settle`, `unsettled` and the integrity path all go through `flush()`, so every outcome after Enter carries the id
  when the client found it.
- `lane_result.json` embeds the same entries (`build_result`, `unconfirmed_submissions`), so it carries the field too.

**What the field is.** It is **informational**: a pointer for the operator or reconcile tools to the Muse session to
inspect. It is **never custody evidence**.
- It never makes a slot NOT_SENT_PROVEN or RESULT.
- It never clears AMBIGUOUS by itself.
- It never ages or releases an entry.
- Its absence means nothing either: a capture can fail, and older jobs do not have it.

### 2.3 Lane contract and intake parity
- `AFP_MUSE_LANE_CONTRACT.md` §8: add `muse_session_id` (optional, informational) to the `unconfirmed_submissions.json`
  entry fields, and add `muse_session_id` / `muse_session_source` (optional) to the dispatch receipt. Add a §5 note
  that the field is never evidence.
- Intake (`lane_intake.py`):
  - It already copies both files byte-for-byte (`stage()`).
  - It reads only `status`, `reason`, `batch_id`, `slot_id`, `submitted_epoch` and the ineligible mark from entries
    (`read_job_marks`, `_job_ledger_entries`, `_send_traces`, the abandon-age logic).
  - So the field is ignored by construction, and no intake code changes.
  - Parity is pinned by tests: every intake verdict for a job dir is identical with and without `muse_session_id`
    on the entries and on the receipt. The verdicts covered are `read_job_marks`, `_send_traces`, the send-age
    lookup and `stage()` (the hashes change, the file set does not).
- B14 (`fixtures/muse_b14/`) predates the job-dir ledger and holds no `unconfirmed_submissions.json` or dispatch
  receipt, so B14 parity is unaffected. The B14-adjacent rule tests (review6/7/9, r15b) are run as the parity
  check.
- Runtime tag: the field changes what a lane writes, so a lane runtime built from this branch needs a new runtime tag
  at merge (contract §12 change rule). This branch does not tag; the merge does.

### 2.4 Invariant checklist
| Invariant | How I2 keeps it |
| --- | --- |
| `pre_submit_gate` | Not touched. Capture runs only after Enter; the fallback runs only after a card is found. |
| `CHALLENGE_PROBE_JS` / `_check_page_errors` | Not touched. Called before and after every fallback read; a challenge → halt. |
| Halt files | Not touched. The fallback honours `raise_if_halted` exactly as the button path does (`honour_halt`). |
| Lane leases / broker check / `BrokerLeaseGuard` | Not touched. No new lease path; the spike used the normal acquire/release. |
| Unconfirmed-submissions ledger | Statuses and transitions unchanged. One optional informational key is added, never read as evidence. |
| Film ledger (`lane record-attempt`) | Not touched. |
| RPC never sends or cancels | Allowlist of 3 reads in Python and JS; a test fails if any other method name or a passthrough appears. |
| Dispatch receipt semantics | Still written only when `submitted`. The extra keys are optional and the schema id is unchanged (readers ignore unknown keys). |
| No anti-detection | No shim, jitter or wrapper injection; we call Muse's own runtime as its UI does. |
| Secrets | The signed `variants.original` URL is never read or logged. No cookies or tokens. Only ids go to the receipt or ledger. |

### 2.5 Tests planned
- Commit A (custody):
  - The engine ledger stamps `muse_session_id` from the receipt, does not overwrite, and is inert with no receipt.
  - The client capture: exactly one match → receipt field; zero or two → nothing; an exception → swallowed; it never
    runs before Enter.
  - Intake parity, with and without the field.
- Commit B (fallback), on a mock page:
  - The button is present → no RPC.
  - The button is missing → bytes are saved and checked.
  - Each identity check failing → the original error and no file.
  - Size mismatch / invalid zip → no file.
  - A challenge → BlockedException.
  - Allowlist refusal.
  - Kill switch.
  - A source scan: no other RPC method literal.

## 3. Codex pre-review
- Run: `codex-review.sh` (gpt-6.1-sol, read-only) on the design in §2 plus the draft custody code, pinned at HEAD
  `1640f151`. Prompt `D:/film-work/_codex/review_i2_pre_prompt.md`, verdict `review_i2_pre_out.md`, exit 0.
- Verdict: **NO HIGH**. Codex also ran four in-memory intake checks and found marks, send traces, send ages and the
  staged file set unchanged with the session metadata added.
- Medium (accepted, goes to GAPS): the B14-adjacent rule tests do not replace contract §12/§14 parity. B14 fixtures
  hold no job-dir ledger, so they cannot show that the new `flush()` output keeps parity. At merge, the candidate
  runtime still needs the full B14 lanes→intake parity run and the runtime drills; the rule tests and the new parity
  tests only add to that. §2.3 is read with this correction.

## 4. Implementation, test output and diff review

### 4.1 Commits (branch `claude/admiring-greider-8c882a`)
| Commit | What |
|---|---|
| `d5f71152` | A, custody: `muse_rpc.find_batch_session` (read-only `sessions.list` + `chat.history`), `_capture_session_id` into the dispatch receipt, `note_session_id` in the lane ledger flush. Informational only; intake ignores it (parity tests). |
| `b25ae278` | B, download fallback: `muse_rpc.read_sandbox_file` (`fs.raw`, Blob parked under a random key, 512 KiB slices, size check), `result_file_entry`, `_rpc_fallback_download` hooked only where the Download button is missing. Kill switch `MUSE_RPC_DOWNLOAD_FALLBACK=0`. |
| `8317ddc8` | C, round-1 fix: every failed proof re-checks the page for a challenge (BlockedException); CRC-broken zip tests; a malformed `submitted_epoch` keeps the original typed error. |
| `fb65a8bf` | D, round-2 fix: a halt raised while the proof fails runs the caller's halt gate (HaltedException); the signed-URL scan also covers `_rpc_fallback_attempt`. |

### 4.2 Tests
Command (worktree has no .venv):
```
TMP=D:/film-work/_pytest_tmp TEMP=D:/film-work/_pytest_tmp PYTHONPATH="$PWD/src:$PWD/tests" \
D:/FilmStudio/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider \
  src/muse_studio/tests/{test_i2_rpc_download,test_i2_session_id,test_review6_fixes,test_review7_fixes,test_review9_fixes,test_r15b_fixes,test_late_result_recovery,test_late_result_discovery,test_round_a_lane_muse,test_lane_broker_gate}.py \
  tests/{test_i2_intake_parity,test_s2_lite_intake,test_round_a_ledger}.py
```
- HEAD `fb65a8bf`: `630 passed, 2 skipped in 381.34s` (log `D:/film-work/_pytest_tmp/i2_d.log`).
- New tests: `test_i2_session_id.py` 30, `tests/test_i2_intake_parity.py` 5, `test_i2_rpc_download.py` 48.
- Each review fix was shown to fail without it: round 1 (3 failed → pass), round 2 (2 failed → 48 passed).

### 4.3 Codex diff review (gpt-6.1-sol, read-only, scope = muse_rpc, the fallback, the capture/ledger, the I2 tests)
- Round 1 on `b25ae278` (`review_i2_diff1_out.md`): **High**, a challenge in the identity phase was swallowed into
  GenerationFailedException; **Medium**, the broken-zip test never reached `testzip()`. Both fixed in `8317ddc8`.
- Round 2 on `8317ddc8` (`review_i2_diff2_out.md`): both round-1 fixes verified. **High**, a halt raised while the
  proof fails surfaced as GenerationFailedException; **Medium**, the signed-URL test skipped `_rpc_fallback_attempt`.
  Both fixed in `fb65a8bf`.
- Round 3 on `fb65a8bf` (`review_i2_diff3_out.md`): **NO HIGH**, no new findings; both round-2 fixes verified.

### 4.4 GAPS
- B14 full lanes→intake parity and the runtime drills must run at merge on a new runtime tag (pre-review Medium).
- The 120 s capture slack against Muse's session creation time is not measured on a live send.
- `chat.history limit 50` is not verified for long sessions (a result past event 50 → the fallback refuses, the old
  error stands).
- No live Muse run of the fallback: a missing Download button was not reproduced in this wave.
