# Business and creative decisions - 2026-12-02

Authority: Owner, 2026-12-02: "Không hỏi mình về nghiệp vụ nhé, hãy tự nghiên cứu và thảo luận với gpt sol 6.1 về
nghiệp vụ sáng tạo nội dung, làm phim, ..." (do not ask the Owner content/filmmaking business questions; research,
discuss with gpt-6.1-sol, decide). Recorded in `OWNER_POLICY.md` item 6.

Method for each decision: primary evidence (repo files, source script, platform policy pages), then a
`gpt-6.1-sol high` consult (read-only, `codex-review.sh`), then the agent decides. Where sol and the evidence
disagree, the evidence wins and the reason is written down.

Signed: `agent:tech-lead (delegated by owner-khoikk03, OWNER_POLICY.md)`.

## D1. N2 "Witness Mark" (Content Studio pilot): APPROVED as the CS->FS route pilot

- Evidence: main story `st_6889fb9f2c` READY, blind judge 50/70, hard gates pass, no causal hole, 270.0 s; fork
  rev 7 `st_645573c5a6` 49/70 (CS doc `docs/pilots/N2_st_645573c5a6.md`, commit 2baa210). Same IR scored 49 and 50,
  so a further fix round chasing 1-2 points has no measurable value.
- Sol (agrees): the dramatic engine holds (the father gives up a contract worth 70 % of future work; the daughter
  accepts a career cost instead of hiding her conflict). Open judge notes (Dean too villainous, B029 reversal
  telegraphed, B027-B028 resolves fast, B049 softens the loss) are real but belong to later scripts, not this pilot.
- Required before delivery: fix the B029 `camera_angle_note` so it frames the carbon receipt only (it still names
  Dean's printed summary, which B011 removed). Keep artifact and certification provenance aligned.
- Not delivered yet: delivery to FS and the route comparison (CS->FS A5/A6) stay parked until after ship.
- Casting check at A5: N2's family and antagonist are written as white; the target channel is a Black family drama
  channel. N2 validates the route, not editorial fit. At A5, cast for the channel and check that no beat depends on
  ethnicity; if one does, rewrite that beat before any send.

## D2. SRT-route films (re-made from existing YouTube videos): INTERNAL BENCHMARK ONLY

- Decision: films made from another channel's video script (the farmer samples, ship runs) are production
  benchmarks. They are not published once Content Studio originals exist. Ship runs on farmer stay valid: they
  prove the pipeline, not the story.
- Evidence: YouTube channel monetization policies, "inauthentic content" (renamed 2025, clarified July 2026 into
  three categories, not a new policy): judged across the whole channel; reused content with minimal change is a
  violation; AI use itself is allowed; meaningful transformation (for example rewritten dialogue or voice-over) can
  qualify, but there is no percentage formula. A second channel is no protection: using related channels to get
  around monetization limits is itself prohibited.
  - https://support.google.com/youtube/answer/1311392
  - https://techcrunch.com/2026/07/20/youtube-clarifies-policies-around-ai-slop-and-upsetting-videos/
  - https://www.tubefilter.com/2026/07/13/youtube-inauthentic-content-monetization-policy-update/
- Sol (agrees, high confidence): new pictures and voices do not settle eligibility of a borrowed plot; upside is
  too small against the channel-wide risk.
- Exception rule (studio threshold, not a YouTube guarantee): an adaptation may be published only with documented
  rights clearance AND substantial narrative authorship (different character objectives, causal chain, decisive
  choice and ending, not renamed characters), confirmed by an independent comparison written before any send.
- Publishing itself stays the Owner's action (OWNER_POLICY "Still reserved").

## D3. farmer25_s4 bible fact FACT_ANDRE_PROMISE: corrected to the source

- Old text claimed Andre "promised Deborah never to use his fighting skills again, and only Deborah knows why"
  (relationship unstated, exclusivity invented).
- Full source (`farmer/English [en].srt`, Owner pilot folder) states: Deborah Quinn, 68, lives in the cottage behind
  the main house; Andre "promised his mother he never would again"; "I promised my mother I would never use what I
  was trained to do"; he "kept that promise for 9 years".
- New text in `projects/farmer25_s4/story_bible.json` (backup `_review/story_bible.pre_fact_fix_20261202.json`):
  "Deborah Quinn is Andre's mother. She made Andre promise never to use what he was trained to do, and she knows
  why; he kept the promise for nine years."
- Sol saw only the s4 excerpt and advised "relationship unspecified"; the full source settles it, so the source wins.
- Not propagated: the old wording is still in s4 `beats.json`, `preprod/answers/bible.json`,
  `preprod/answers/chunk_01.json`, `preprod/director/director_task_r01.md`. s4 is not running; if s4 is ever
  resumed, regenerate those from the corrected bible first.
- Left as is: Deborah's look age 64 vs source 68 (locked anchor, no story effect).
