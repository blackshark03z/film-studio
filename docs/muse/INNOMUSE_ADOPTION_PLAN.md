# InnoMuse techniques: adoption plan for Film Studio's Muse lane

Source: `docs/muse/research/Bao-cao-tong-hop-kiem-chung-Muse-FINAL.md` §8 (copied from the Owner's research folder
2026-11-22). That report covers static extraction only. None of its modules has run against muse.ai or on our code.
Decided by the coordinator (tech lead) on 2026-11-22.

## Where the report's targets live now
The report points at `D:\Muse\muse_studio\...`. After the Round B merge the same code lives in
`src/muse_studio/` on `studio/round-b`, and its line numbers have shifted. Every target still exists:
- `account_manager.py` `parse_usage_from_settings_text` (~L775, used at ~L921);
- `headless_muse_client.py` `expect_download` (~L466);
- `video_processor.py` `merge_project_videos` (~L79);
- `app.py` `allow_origins=["*"]` (~L61).

## Timing
The Owner's rule is that nothing outside the merge lands until B7 is merged. So nothing here starts before B7.
Each wave gets one executor, tests per item, and a Codex read-only review. A wave never touches the lane custody
code (broker check, ledger, intake) in the same commit as anything else.

| Wave | When | Items (report §) | Condition |
| --- | --- | --- | --- |
| I1 | Right after B7 merge + push, before the P1 farmer demo sends | Quota fast-path via the server action, keeping the regex fallback (8.3). Local API guard: same-origin CORS + local bearer on `/api/*` (8.8, API part). Concat quote escaping + atomic write + copy→re-encode fallback (8.7, merge part). RAM image shrink under the 8 MB upload limit (8.7). Chrome orphan cleanup that only kills the profile whose lease this process holds, with no profile sweep (8.6, cleanup part) | Unit tests. A quota read never gates a send by itself; the broker stays the allocator |
| I2 | After the P1 demo is delivered (Owner 2026-11-25: start once AP1 finishes) | `window.__mss` RPC only as a fallback when the Download button is missing (8.4). Write `session_id` into the job-dir ledger | First a read-only spike on one real session. Adding `session_id` changes the lane contract, so update the contract + intake parity first. The RPC is never used to send or cancel a send |
| I3 | Delivery stage of the full P1 film | 2K/4K upscale (FFmpeg; Real-ESRGAN Vulkan if a GPU is present), low priority (8.7, upscale part) | Only on the locked cut, never on review takes |
| I4 | Only if the Owner asks | FastMCP server (8.8, MCP part) | Must respect halt + approval |

## Rejected
- **8.5 `VISIBLE_SHIM` + `offscreen` mode + `patchright` (and phase 4 of §8.9).** Their stated purpose is to keep
  working "if Muse tightens headless", which makes them bot-detection evasion. Standing rule: no anti-detection
  tooling. If muse.ai blocks headless, we stop and the Owner decides the route (a normal visible browser, an
  official API, or manual).
- **8.6 `AsyncSendGate` randomized 15-20 s spacing** "to reduce spam risk". Send pacing stays with the existing
  caps (6 per batch, 200 per day, the broker lease). We add no jitter designed to look human.

## Guard rails
- No item may weaken `pre_submit_gate`, `CHALLENGE_PROBE_JS`, the halt files, the lane leases or broker check, or
  the unconfirmed-submissions ledger. A CAPTCHA, verification or unusual-activity halt is never cleared by code.
- InnoMuse is Innonet's proprietary product. We implement from the described technique in our own code; we do not
  paste extracted InnoMuse source into the repo.
