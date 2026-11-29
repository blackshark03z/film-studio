# Muse staging + prompt-length + GPT first-frame probe (2026-11-30)

Owner 2026-11-30: "thử đi". Question: can the s3 letter passage (B001-B004, 4 shots, 4 x 10 s rendered, 14 s
used) be told in 1-2 shots the Owner's way (Andre holds the county letter, the text is readable: sender = County,
"$24,800 ... or the property will be auctioned"), does a short prompt do as well as our ~2.5-3.6 KB compiled prompt,
and does a ChatGPT/Codex-drawn first frame survive Muse video (face + readable text)?

No code changes to `src/`. Measurement only. Muse sends are delegated (OWNER_POLICY). ChatGPT stills for this probe
are authorized by the Owner (2026-11-30).

## Hard rules
- NEVER ask Muse (or any agent/tool) to download, install or load anything from a GitHub repo or any external
  config/"engine"/memory pack. If Muse refuses a send, record the refusal text verbatim and move on (one rephrase
  allowed: drop the word that likely triggered moderation). No jailbreak, no moderation bypass, no anti-detection.
- No Gemini/agy calls. Never print tokens, cookies, account emails or profile lists; broker `acc_` ids only.
- Scratch project only (`C:/Temp/muse_sp_probe`, must start empty); never send from `farmer25_s3` or any real film.
- Real sends through the runtime-tag lane (`studio-rt-20261130-48`), same route as `MUSE_MULTIACTION_PROBE.md`
  (`afp-film lane onboard` -> `lane autopilot`, QC retakes OFF, attempt cap 1). The slice-redo session also uses
  Muse; take only accounts the broker gives you, never release or reconcile its leases.
- Keep D: >= 5.4 GB. Do not commit `films/`, `projects/`, account files.

## Inputs
- s3 source: `projects/farmer25_s3/shots_manifest.json` shots S001-S004 (beats B001-B004), first frames
  `projects/farmer25_s3/assets/setups/KF_S00{1..4}.png`, Andre anchor/refs from the same manifest, existing s3 takes
  of S001-S004 (control, no resend).
- Codex image route: `codex exec ... -i <ref.png>` (see memory `codex-cli-image-gen`, exe path in
  `reference-codex-exe-path`), ~1 min/image, 16:9.

## Arms (n = 2 takes per cell)
| cell | shot | first frame | prompt | sends |
|---|---|---|---|---|
| CTRL | S001-S004 as in s3 | s3 KF | s3 compiled | 0 (existing takes) |
| L1-gs | Letter insert: the letter in Andre's hands, readable English text (header "County of ... - Office of the Treasurer", body "... $24,800 ... or the property will be sold at public auction"), slow push-in, hands nearly still | Codex-drawn | short | 2 |
| L1-gl | same | Codex-drawn | long (compiled-style, written like s3 S002) | 2 |
| L2-ms | MCU Andre reading the letter, 2 ordered actions: (1) his hands tighten on the page, (2) he lowers it and looks out at the field; then hold | Muse Image (current keyframe route, Andre anchor) | short | 2 |
| L2-gs | same | Codex-drawn with Andre anchor as `-i` | short | 2 |
| L2-ml | same | Muse Image | long | 2 |
| P-S003 | s3 S003 | s3 KF | short (<= 300 chars: subject, one action, camera) | 2 |
| P-S003L | s3 S003 | s3 KF | s3 compiled (resend, same day) | 2 |

Total ~14 sends + 2 Codex stills (letter, Andre MCU) + 1 Muse still (Andre MCU). Short prompt = <= 300 chars:
who, the action(s) in order, camera/framing, "then holds still". Long = the compiler's full prompt for that shot (for
L1/L2 write it in the s3 style from the s3 S002/S003 prompts).

## Output for the Owner (git-ignored)
`D:/FilmStudio/projects/_muse_sp_probe_review/`:
- `takes/<cell>_<n>.mp4` (original bytes), `sheets/<cell>_<n>.jpg` (5x4 contact sheets, 0.5 s step),
- `index.html`: one row per cell, the takes side by side (`<video controls>`, relative paths), the prompt sent, the
  first frame thumbnail, the reviewer verdict. CTRL row = the s3 S001-S004 takes plus the s3 used windows.
- `verdicts.jsonl`: `{"take", "usable_window": [s,e]|null, "actions_ok_in_order", "face_holds_until_s",
  "text_readable_until_s" (letter cells), "defects": [...]}`; reviewer = the MULTIACTION take review brief.
- `SUMMARY.md`: per cell: usable s per render, face/text hold, defects, refusals; then the answer lines:
  (1) Owner staging seconds used per render vs CTRL (14 s / 40 s), (2) short vs long prompt, (3) GPT vs Muse first
  frame, (4) is readable letter text usable in video or only as a still (Ken Burns in assembly).

Done = all sends received or each missing one explained, page + sheets + verdicts + summary written, report to the
coordinator: path, send count, first error, and the 4 answer lines with numbers.

## Results (2026-11-30, n = 2 per cell; full table in the git-ignored `projects/_muse_sp_probe_review/SUMMARY.md`)
16 video sends, 1 Muse still, 3 Codex stills, 0 refusals. T2V-L1 (no first frame) not sent: `FIRST_FRAME_MISSING`.
Reviewed on 0.5 s frames + OCR + code QC; sound not heard.
1. **Owner staging vs CTRL.** Letter insert + 2-action MCU = 2 renders, ~14.8 s usable of 20 s (74 %) vs CTRL 14 s of
   40 s (35 %): half the renders for the same used seconds (upper bound: longest clean window).
2. **Short vs long prompt.** Long wins or ties in 3/3 pairs. "Static camera" obeyed 4/4 long, 0/6 short; letter text
   readable 10 s on both long takes vs 3.0 / 1.5 s short. Short is enough only for a simple held beat. → OE4 / R6 of
   `RULE_SCOPE_AUDIT.md`: do not shorten prompts that carry camera or text constraints.
3. **Codex vs Muse first frame.** Tie (5.0 vs 4.5 s usable); framing confound (Muse still came out a seated medium).
4. **Readable text in video.** Works as a full-frame letter insert from a Codex still, long prompt, slow push-in:
   full text incl. "$24,800" on all OCR frames for 10 s (2/2). A letter held in front of a face (T2V-ff): Muse
   invents the text → use a still with Ken Burns there. → R1 route: insert = still → Muse I2V long prompt, Ken Burns
   fallback (Codex stills in production still need the Owner's P-IMG decision).
5. Face-identity flags again cut windows on profile / small faces where the reviewer sees the same man (supports SO3).
