# Muse chain probe: 6 chained shots, ordered actions, Vietnamese dialogue between 2 characters

Date: 2026-11-29. Follows `MUSE_MULTIACTION_PROBE.md` (18 sends, Owner reviewed every take by eye).

## Owner review of the 18-take probe (verbatim gist) and what caused each defect

| case | Owner | cause found in the sent prompt (evidence: `C:/Temp/muse_ma_probe/shots_manifest.json`) |
|---|---|---|
| 1 wide, A/B/C | all three OK | - (the model reviewer failed 1_A on face drift; Owner eye passed it: reviewer stricter than Owner here) |
| 2 wide shed | "pushes the door wider? coming in from outside or going out? if you are unclear the model can't be clear" | The prompt placed Andre in 3 places at once: layout lock = camera INSIDE the shed, door at screen-left; opening state = "Andre stands outside the CLOSED shed door"; continuity line = "Andre on screen-right in the foreground by the metal trunk". a1 "pushes the door WIDER" contradicts "closed". Defect class: position/direction contradiction. Origin: PIPELINE (compiler concatenates layout lock + continuity + opening state with no agreement check) + PROBE AUTHOR (my "wider"). |
| 3 C dialogue | "acceptable" | Words right (ASR exact, line at 6.6-8.7 s). Also found: s3's S006 opening-state text says "bench", "mug beside his hand", "white letter at the far end" — the real keyframe shows Andre in a wooden ARMCHAIR, the mug on its right ARMREST, no letter in view. Text vs keyframe mismatch. Origin: PIPELINE. |
| 4 two-shot | "why are both crying?" | Only Jaylen was meant to be teary ("puffy eyes glistening with tears" in his opening state). The prompt also pasted the character bible's habit lines into the video prompt ("eyes that go red when he cries", "quick to tear up", "wipes his face", and for Andre "holding something back", "ashamed"), and never stated Andre's own face state. Muse spread the tears to both faces. Defect class: emotion not bound per character. Origin: PIPELINE (bible traits copied into every prompt). |
| 5 MS trunk | looks OK | - |
| 6 MWS bag | OK | - |

Prompt rules this probe applies (candidates for the "preprod converges" WP, not code yet):
- R1 One position statement per character, stated once, consistent everywhere (no separate layout/continuity/blocking
  lines that can disagree). Movement names start, end and direction in frame terms (screen-left/right, toward/away
  from camera, in/out through which door).
- R2 Opening state is written FROM THE ACTUAL FIRST FRAME (look at it), never copied from planning text.
- R3 Each character's face/emotion is stated separately in every shot ("Andre: eyes dry, no tears"). No bible
  habit/trait lines in a video prompt: appearance only.
- R4 Dialogue: name speaker, addressee, language, exact words; every non-speaker's lips stated closed; sound line
  lists exactly the lines that are spoken.
- R5 Actions are ordered, 2-3 per 10 s, each finished before the next; then hold.

## Design (fixed; the executor does not change it)

- Scene: s3 porch, Deborah (mother, early 60s) and Andre (son, early 40s). Dialogue = s3 S007-S010 lines translated
  to Vietnamese, plus 3 short Andre replies written for this probe only (not story canon; the film's story stays
  the Owner's).
- Camera: the S006 set-up, locked, same angle for all 6 shots (a chain from the last frame cannot change angle).
- Shot 1 first frame = `projects/farmer25_s3/assets/setups/KF_S006.png` (1280x720). Shot n+1 first frame = the
  LAST frame of take n (scaled/padded to exactly 1280x720). Sends are strictly sequential (6 x ~3.5 min).
- Refs on every shot: `assets/anchors/CHAR_ANDRE.png`, `assets/anchors/CHAR_DEBORAH.png`. No porch plate, no
  chain refs beyond the first frame.
- One take per shot, no QC retakes. A lane/infra failure is re-sent once. The chain continues whatever the take
  shows (the test is what the chain does), unless a take has no usable last frame (black/corrupt): then stop and
  report.
- Amendment (2026-11-29, after CH_2 cut to a close-up at ~6.5 s): a scene cut is not a chain point. Chain from the
  last clean frame BEFORE the cut (the usable window's end), record the cut as defect `CUT`. The close-up CH_3 that
  had already been sent from the post-cut frame is kept off-chain as `CH_3_cu.mp4`.
- R2 in practice: before sending shot n+1, LOOK at take n's last frame and rewrite ONLY the `[0-0.5s]` opening
  state line to what it really shows (who sits where, hands, mug position, gaze). Actions/lines stay as below.

### Prompt template (English frame, Vietnamese spoken lines)

```
Image 1 is the exact first frame of the shot. Start exactly from image 1. Locked-off static tripod shot of exactly
10 seconds in 16:9: the camera does not move, pan, tilt or zoom; framing stays identical. Single continuous take,
no cuts. Photoreal cinematic drama, natural dusk light, 35mm film grain. Setting: the weathered wooden front porch
of a small white farmhouse at dusk, low warm sunset light, fields and a barn in the background; the light stays the
same for the whole take.
Characters (appearance only): Deborah = image 3 (Black woman in her early 60s, short grey hair, glasses, beige
cardigan over a floral dress). Andre = image 2 (Black man in his early 40s, short black hair, trimmed beard, faded
olive work shirt, jeans, work boots).
Positions for the whole take: Deborah sits at screen-left of centre facing screen-right toward Andre; Andre sits
in a wooden armchair at screen-right facing screen-left toward her. Nobody stands up, leaves, or enters.
Faces: <per-shot face line>.
[0-0.5s] Hold the exact opening state of image 1: <opening state, written from the real first frame>.
[0.5-9.5s] Actions in this exact order, each one finished before the next begins: (1) ...; (2) ...; (3) ....
After the last action, hold the final position still, breathing naturally, natural blinks, no new action.
<lips line>
Voices: Deborah speaks natural fluent Vietnamese in a warm, low, slow elderly woman's voice. Andre speaks natural
fluent Vietnamese in a deep, quiet, tired man's voice.
Sound: evening crickets, light wind, faint creak of the wooden chair, no music; the only speech is: <lines>.
No on-screen text, subtitles, watermarks or logos. Nobody looks into the lens.
```

### The 6 shots

| # | actions in order (speaker -> addressee: "line") | face line | lips line |
|---|---|---|---|
| 1 | (1) Andre lifts the coffee mug from the right armrest of his chair with his right hand and takes one slow sip; (2) he lowers the mug and holds it in both hands between his knees, eyes on the mug; (3) Deborah turns her face to Andre and says to him: "Bố con đã giữ mảnh đất này bằng tấm lưng của ông." | Deborah: gentle, calm, eyes dry. Andre: tired, jaw tight, eyes dry, no tears. | Andre's lips stay closed. Deborah's lips stay closed until action 3. |
| 2 | (1) Andre, eyes still on the mug, says to Deborah quietly: "Con biết, mẹ."; (2) Deborah rests her right hand on Andre's left forearm; (3) Deborah says to Andre: "Con giữ nó bằng những gì Chúa ban cho con." | same | Each speaks only their own line; the other's lips stay closed while one speaks. |
| 3 | (1) Andre sets the mug down on the right armrest of his chair; (2) Deborah draws her hand back to her lap; (3) Andre looks past Deborah toward the fields at screen-left and says to her: "Con đã hứa với mẹ rồi." | Deborah: calm, eyes dry. Andre: guarded, eyes dry, no tears. | Deborah's lips stay closed. Andre's lips stay closed until action 3. |
| 4 | (1) Deborah folds her hands in her lap; (2) she says to Andre, softly and firmly: "Mẹ biết mẹ đã bắt con hứa điều gì, và mẹ biết vì sao."; (3) she keeps her eyes on Andre and waits. | Deborah: firm, eyes dry. Andre: still, eyes on the fields, eyes dry. | Andre's lips stay closed. Deborah's lips stay closed except during action 2. |
| 5 | (1) Deborah leans slightly closer to Andre and says: "Nhưng thằng bé sẽ không dừng lại đâu. Con biết mà."; (2) Andre's eyes slowly move from the fields to Deborah's face. | Deborah: pressing, eyes dry. Andre: shaken but holding, eyes dry, no tears. | Andre's lips stay closed. Deborah's lips stay closed after action 1. |
| 6 | (1) Andre breathes out slowly and lowers his head; (2) he says to Deborah quietly: "Con không muốn nó giống con."; (3) Deborah takes Andre's clasped hands in both of hers. | Deborah: tender, eyes dry. Andre: worn out, eyes dry, no tears. | Deborah's lips stay closed. Andre's lips stay closed except during action 2. |

Shot 2 is the only one with two speakers in one generation (the "direct exchange" test); the rest alternate
speakers across shots. Ref order on every send: image 1 = first frame, image 2 = CHAR_ANDRE, image 3 =
CHAR_DEBORAH (if the lane orders refs differently, rewrite the "image N" words to match; never leave them wrong).

## Run

- Scratch project `C:/Temp/muse_chain_probe` (new, empty; never `farmer25_s3`). Same lane as the 18-probe
  (`afp-film lane ...`), only the ACTIVE account (the two ACCOUNT_NOT_ACTIVE accounts are not used).
- Seed 20261129. Shot ids `CH_1` .. `CH_6`.

## Output for the Owner

`D:/FilmStudio/projects/_muse_chain_probe_review/` (git-ignored):
- `takes/CH_<n>.mp4` (original bytes), `chain_full.mp4` = the 6 takes joined end to end, full 10 s each, with audio
  (re-encode allowed for the join only).
- `frames/CH_<n>_first.jpg` (the first frame actually sent) - proves the chain.
- `sheets/CH_<n>.jpg` 5x4 timestamped contact sheets.
- `index.html`: `chain_full.mp4` on top, then one row per shot: video, the actions + Vietnamese lines sent, the
  opening-state line actually sent, and the reviewer verdict line. Plain HTML, relative paths, no autoplay.
- `verdicts.jsonl`: per shot, per ordered action done/ok/end_s; per line: right speaker, words heard (ASR in
  Vietnamese if a Vietnamese model is available locally, else `"asr": "NOT_RUN"`), other character's lips closed;
  face state per character (tears where none asked = defect `EMOTION_SPREAD`); defects.
- `SUMMARY.md`: table per shot + chain-level notes (identity drift across 6 links, light drift, voice consistency).

Done = 6 takes received in order (or each missing one explained), page + sheets + verdicts + summary written,
report with path, send count, first error. No code changes to `src/`.
