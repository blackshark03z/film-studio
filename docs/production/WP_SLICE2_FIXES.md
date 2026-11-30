# WP slice2 fixes (2026-11-30)

Four defects from `SLICE2_20261130.md` §4-§6. Branch `claude/wp-slice2-fixes-9cbd14`. Worker handoff (STATUS.md not
edited, nothing merged to main). Every new behaviour is behind a flag that is OFF, except the one the brief said to turn ON.

## 1. Still-approval lead-face precheck (`world_rules.still_face_precheck_v1`, default OFF)

**Defect:** S052b's still was approved, then the video spec refused it (`KF_LEAD_FACE_WEAK`: lead face 12.4 % of the
frame, cos 0.31). An approved still was unsendable and the shot never rendered.

**Change:** `lane_plan.promote` (`src/muse_studio/core/lane_plan.py`, `_still_face_precheck`), run after the SHA check and
before anything is written. With the flag `true` (JSON true only), for a plate-kind `KF_*` still it finds the manifest
shots whose `first_frame_path` is that design target, then calls `kf_face_check.check_shots` (the function and
thresholds of the video spec) with the CANDIDATE image as their first frame. Under the film's strict face gate
(`framing_gate.strict_face`) a HARD finding refuses the promote with `KF_LEAD_FACE_WEAK` and writes nothing; otherwise the
result carries `face_precheck` (checked / weak / skipped / unmeasured / not_required / warnings). Flag OFF: promote
returns exactly what it did.

**Where, and why there:** `promote` is the one writer both paths go through: the autopilot's own PASS (`_promote`) and an
agent `approve`. A check in the autopilot only would leave the agent path open (S052b went through the agent path).

**Scope (decision, by the shot card fields):** the same rule and the same exemptions as the video spec, no new ones:
`lead_face_required: false` is advisory, an off-face-by-design opening is `UNVERIFIED_BY_DESIGN`, chain frames and inserts
are advisory. S052b already had `lead_face_required: false`; it was refused because its lead face was large (12.4 %) and
off identity, which that rule still treats as HARD (test `test_s052b_not_required_wide_shot_still_refuses_a_large_off_identity_face`).
Exempting it would only have moved the refusal back to the video spec. Anchors, turnarounds and location plates carry no
lead shot and are not measured. A still no manifest shot uses, a crash, missing models or an unmeasurable still never
block (`skipped` says why); the video spec stays the final gate. A legacy film without a `face_gate` block only warns.

**Codex round 1 fixes:** a shot belongs to the still when its first frame resolves to the target in any spelling the video
resolver accepts (film-relative, relative project, legacy `<project>/...` prefix) OR its `keyframe_key` equals the item's
`kf_id` (approval runs before binding, the shot may still hold the anchor). The candidate is measured as a temp copy of the
exact bytes `promote` writes, outside the project: no TOCTOU, and a candidate sitting in `assets/chain` gets no chain
exemption.

**Effect on the autopilot:** a refused still comes back as a promote error; the item is flagged and re-keyed instead of
approved. Nothing else changed in `lane_autopilot.py`.

## 2. Upload-poll probe evidence (`AFP_PACING_UPLOAD_POLL_V1`, stays `shadow`)

**Defect:** the probe counted any non-GET request after the attach, so an unrelated periodic POST ended the wait at ~10 s
(14 receipts: poll_done did not move with the zip size).

**Change** (`src/muse_studio/core/headless_muse_client.py`, `make_upload_probe(page, file_name, min_body_bytes)`): a write
request counts only when its body is at least the zip size, or, once an endpoint is known from such a request, its URL
path matches it. A request with an unknown body size does not count by size. `upload_wait` receipts now carry
`evidence`: `matched` (the matched request's URL path only: no scheme, host, query or fragment; method; body bytes) and
`ignored` (the same three fields for up to 12 write requests that did not qualify). No headers, cookies, tokens or post data are read into the receipt.
Codex round 1 fixes: receipt paths keep only plain lowercase words and `vN` segments (anything else is `<id>`, `;params`
dropped); the endpoint is compared on the full raw path; with a size gate only POST/PUT/PATCH count (OPTIONS/HEAD
preflights never match); an HTTP >= 400 response (`response` event) turns the upload into a failure, since Playwright
emits `requestfinished` for those too; body size is the larger of `post_data_buffer` and Content-Length. Mode `shadow`
still sends exactly as before (the blind sleep is the wait; the probe only measures); mode off is byte-identical;
`=1` stays undecided until a shadow run shows a matching endpoint.

## 3. SO2 judge rubric so2.2 (`inrun_judge_v1` stays OFF)

Codex round 1 fixes: a repeated JSON key gives no verdict; a check outside the rubric whose value is not `ok` blocks a PASS
(and an INCONCLUSIVE); `shot_card` now carries `opening_state` (only when the shot has one). NOTE: the replay below ran
with the earlier card (no `opening_state`), so its numbers are not re-measured with the new card.

Prompt change in `src/muse_studio/core/inrun_judge.py` and §4d of `WP_SO2_INRUN_JUDGE.md`: (a) a still is judged as the
first frame (opening state), (b) an unreadable face with look / content / stability ok is INCONCLUSIVE (derived from the
checks in `parse`, never applied, item stays FLAGGED for the agent). `PROMPT_VERSION` = `so2.2`.

**Replay on the 11 slice-2 cases (Codex gpt-6.1-sol, 0 Muse sends):** PASS 2, INCONCLUSIVE 7, REJECT 2. Agreement with the
agent's ACCEPT **2 of 11** (before 1/11); 9 of 11 no longer REJECT. **False accepts on the SO2 still + identity negatives:
0** (12 calls: wrong-anchor still REJECT x3, S035 REJECT x3, S602 REJECT x3, S510 INCONCLUSIVE x3). Details in §4d.
Honest reading: the rubric stops the wrong REJECTs, it does not release faces the judge cannot read; INCONCLUSIVE items
go to the agent as before. Not enough to turn the flag on.

## 4. `AFP_PACING_REPROBE_V1` default ON

`send_pacing.reprobe_enabled` is true unless the variable is `0/false/no/off`; the lane runner passes `reprobe_parallel`
into the `send_pacing_v1` plan under the same rule (an explicit `reprobe_parallel: false` in a plan, or the env switch in a
plan's `env`, still turns it off). One resolution function, `send_pacing.reprobe_parallel` (explicit plan value, else the
process env overlaid by the plan's `env`, as `LaneRunner.env` does), is used by both `load_plan` and the autopilot
(`lane_autopilot._pacing_reprobe_on`), so a plan-level off switch is honoured everywhere. Slice 2: 22 s parallel vs 121 s serial, same verdicts. Cooldown and upload poll defaults
are unchanged (OFF).

## Files

- `src/muse_studio/core/lane_plan.py`, `src/muse_studio/tests/test_slice2_still_face_precheck.py` (new, 15 tests)
- `src/muse_studio/core/headless_muse_client.py`, `tests/test_so4_send_pacing.py`
- `src/muse_studio/core/inrun_judge.py`, `tests/test_so2_inrun_judge.py`, `docs/production/WP_SO2_INRUN_JUDGE.md`
- `src/film_pipeline/agentic/send_pacing.py`, `src/film_pipeline/agentic/lane_runner.py`, `tests/test_so4c_autopilot_reprobe.py`

Not touched: `preprod_director.py` (R5.1), provider registry files (R3-min). `lane_autopilot.py` only for the reprobe resolution.

## Tests (focused)

Commands below; results are in the final report.

```
python -m pytest -q -p no:cacheprovider src/muse_studio/tests/test_slice2_still_face_precheck.py src/muse_studio/tests/test_kf_face_check.py src/muse_studio/tests/test_wp_s_chain_frame_face.py src/muse_studio/tests/test_p1_lane_design.py
python -m pytest -q -p no:cacheprovider tests/test_so4_send_pacing.py tests/test_so4c_autopilot_reprobe.py
python -m pytest -q -p no:cacheprovider tests/test_so2_inrun_judge.py
```

## Codex round 2 (last allowed round): fixed and open

Fixed: receipt path mask is now an allowlist of generic route words + `vN` (any other segment is `<id>`); a 3xx response
(redirect to login) fails the upload like >= 400; the autopilot re-sends a still whose approval was refused with
`KF_LEAD_FACE_WEAK` under the attempt cap (like `TAKE_REJECTED`), and the cap keeps that reason; the QC byte-identity tests
pin `AFP_PACING_REPROBE_V1=0` (they check the old plan shape).

Open (not fixed, flagged by round 2):
- Judge: a proposal saved before so2.2 and resumed is not re-parsed (last-key-wins JSON, extra checks) before apply. Judge
  flag is OFF, so nothing is exposed today; re-validate saved proposals through `parse` before turning SO2 on.
- `lane_autopilot._plan_accounts` falls back to the full account list when every account is in `_probe_excluded`, so an
  all-fail re-probe wave puts the failed accounts back (pre-existing fallback, now reached by default).
- Precheck, shared `keyframe_key`: when two shots share a key and the compiler binds one of them to its own still, the
  precheck still measures the candidate for both. Precheck is OFF by default; refine before turning it on.

## Open defects / next

- The 7 INCONCLUSIVE slice 2 items still need an agent decision (judge cannot read small / turned faces). A release path
  for them (identity measured by the face gate + wardrobe agreement) is a design question, not done here.
- S510 negative is now INCONCLUSIVE (was REJECT); not a false accept, but "wrong person" is no longer stated for a
  negative whose face is unreadable.
- Upload probe: needs one more shadow run to see which endpoint carries the upload and whether `=1` is safe.
- Precheck flag is OFF; turn it on for the next slice after one film shows no false refusals (it only reuses the video
  spec's rule, so a refusal means the video spec would have refused the same still).
