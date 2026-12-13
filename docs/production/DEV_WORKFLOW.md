# FilmStudio DEV workflow

## Resume after any host switch

1. Open [AGENTS.md](../../AGENTS.md), [the current checkpoint](../drama/STATUS.md), [Owner policy](OWNER_POLICY.md) and [the ship stop line](SHIP_STOP_LINE.md). Match the task, checkout, branch, HEAD and dirty paths using `git rev-parse --show-toplevel`, `git branch --show-current`, `git rev-parse HEAD` and `git status --short`. Resume in the recorded checkout and project.
2. Confirm runtime and active-process identity plus the last gate receipt, input hashes and pending effects. Reconcile mismatches from the originating command, journal, leases and artifacts. Missing process exit or mismatched evidence is `UNVERIFIED`. An unknown submission requires reconciliation before retry or redispatch.
3. One coordinator records the exact stage, last verified command and artifact hashes, git and runtime identity, dirty paths, in-flight effects, holds, authority and next action in the checkpoint at handoff and milestone boundaries. Keep worker findings and completed receipts in the existing durable task record. If another writer still owns the stage, wait for the handoff.
4. Resolve film skills by name on the current host. Follow the repo pointers or read the skill file directly if discovery is unavailable. Missing skill material, reply provenance or media-viewing capability is a review hold wherever required. Host hooks suggest skills and never run commands or pass gates.

## Roles and tools

- The coordinator integrates and verifies bounded work. Clear, low-risk changes stay with the lead. Substantial independent changes may use a bounded worker with assigned paths. Independent reviewers read only and report criterion-specific findings.
- Codex DEV defaults are **GPT-6.3 Astra medium** for the lead and reviewer, and **GPT-6.2 Sol high** for workers. See `.codex/config.toml` and `.codex/agents/`. Other hosts use an available authorized model with the needed capability. Record the actual backend and model in evidence when supported. Coding-host selection does not choose a filmmaking provider.
- For images, use built-in **GPT Image** first on Codex and the **native image tool** on Antigravity. Use only explicitly authorized image capabilities on other hosts. **Always ask the Owner before falling back to Muse IMAGE.** Host-native images are authored inputs. Preserve the actual tool, exact image path and SHA-256, prompt and reference lineage, then review the bytes before project intake. FilmStudio provider sends, including any approved Muse IMAGE fallback, require the verified DEV runtime.
- Use an independent reviewer that can inspect the actual pictures and, where needed, hear the actual audio. Review capability and authority apply even if a host reports a supported model.

## Direct a native camera before generating frames

For a new model-first DEV pilot set both `world_rules.model_first_contracts_v1` and `world_rules.camera_direction_v1` to true in the story bible. Leave existing reviewed projects pinned. An older project needs a separate shot revision with fresh visual approvals.

1. Start with the scene turn, screen marks, eye-line targets and a reason to cut. Establish geography with a wider view. Choose the closer view or lower/higher camera when it changes what the audience can infer. Screen-left describes a position. Looking screen-right describes a gaze. Supply the primary character and avoid a generic gaze for inserts.
2. Write the opening still and one playable action independently. Put framing, camera_angle, lens_mm, motivation and motion_primitive in each camera_contract. A locked setup can be the right ending. A focus change shifts attention on a stationary camera. Travel needs distinct from_mark and to_mark, move_start_s and move_end_s inside both generated duration and retained edit. Use left/right for lateral_slider, a fixed focal length for dolly_push_in, fg_to_bg or bg_to_fg for rack_focus, and forbid_faces for vertical_tilt_up_face_free.
3. Inspect camera_coverage in the adaptation report before ordering stills. Look at long runs, angle, focal length, framing, action, view, light source and screen geography together. Resolve a repeated setup by explaining its purpose or redesigning the sequence. Never invent a move just to raise a count. A cut to another camera island needs its own view. Never flip a master plate.
4. The compiler versions still paths by setup, authored composition and reference paths. Never substitute an old file by shot ID. Verify actual image hashes, cast, props, opening, lighting and sight lines again. Flow uses the same opening and timed cue on the video request. On the operator path pass a structured camera in plan version 2. Keep lens, height, movement type, purpose and timing within the existing compact prompt limits.
5. Compare script, both effective prompts and the actual approved first frame. Check every spoken span, breathing and action time, location sound, hand and prop continuity. A dry compilation with missing references stays on hold. Only an authorized runtime take can show the camera actually travelled. Check direction, parallax, roll and the end hold on background features, then watch the cut with sound. Keep unmeasurable trajectories open.

For an offline blind comparison freeze a source and two opaque route IDs per film. Have a reader infer the turn before viewing the route variants. Score causal intent, emotion, performance, axis, rhythm, composition, motif, written sound, opening and action preservation independently. Use 0 for broken, 1 for partial, 2 for strong and NA when evidence is absent. A zero for intent or axis holds the shot. Keep the original score after corrections until a new independent review exists.

## Pilot and stage gates

**The Last Train** is the fresh 120-second native Muse pilot. **The Last Reading** is a separate regression fixture with earlier receipts. Use the [model-first craft and contract reference](MODEL_FIRST_STUDIO_WORKFLOW.md) for the pilot's design, scene and shot contracts. The [Muse Cinema Studio v5 workflow](../muse/PIPELINE_SOT_NATIVE_FILM.md) records historical standalone behavior.

1. Initialize or inspect the project route with `python -m muse_studio.cli route-init <project_dir> --route muse_native --target-minutes 2`. Compare the emitted target, route, effective stage findings and next step with the active checkpoint. A route plan is guidance. Owner policy and verified run evidence govern authorization.
2. Record source coverage and target, then author the treatment, bible, scene packages and shot contracts. Plan native dialogue and offscreen narration against the actual clip speech budget. Keep the original speaker, words and intended audio coverage accountable through QC and playback. Use `preprod` to prepare and finish task files where applicable. At WAIT, each answerer reads one named task and writes only its named JSON answer. Give answerers no shell or pipeline execution. Use independent lenses, preserve paths, validate the answers and resume with the same coordinator command and project. A host-specific tool or injected callable is optional. Read gate rejection details before retry.
3. Compile effective contracts, review anchors and plates, bind observed plate evidence, then review every retained keyframe. Use the hash-bound cold-audience keyframe continuity verdict and scratch-audio animatic. Require a fully playable `CREATIVE_ANIMATIC_ELIGIBLE` result with zero placeholders, preserved source coverage and no open pre-send holds.
4. For live **Muse native video**, pin the approved DEV runtime tag, commit, manifest hash, route, project, inputs and active authorization. Check the manifest before spawning with `studio runtime check <manifest> --manifest-sha256 <sha256>` and let the child enforce its launch guard. Dispatch only from that verified lane. Neither the DEV source checkout nor standalone `D:\Muse` is a live runner. Stable, Flow and Vilao are outside this pilot.
5. Reconcile every wave and retain provider receipts, lease closure and accepted artifact lineage. Run technical QC, independent playback and dailies selects, then assemble and review the master. Apply the [ship stop line](SHIP_STOP_LINE.md) and report technical, product and Owner decisions separately. Master assembly does not authorize publication or promotion.

## Parallel Muse video and native post

Use the current DEV broker inventory when preparing a new plan. Include only approved, available accounts in the plan's `accounts` list. One worker runs per distinct account. For independent video shots, use one shot per wave and one clip per ZIP. Preserve `after` dependencies and any per-wave account restrictions. A worker still needs a broker lease for each job. Keep the cooldown, capacity, halt, disk, custody and QC checks in force. Cached availability can change before acquisition.

The runner counts `max_account_waits` consecutively per account. A confirmed grant resets the count. A failed spec or a wave rejected before acquiring a lease leaves it unchanged. Check every saved wave and the custody journal when resuming. Reconcile submitted or ambiguous jobs before planning any outstanding work. Never replay completed shots for a throughput test.

For a native soundtrack with its own action sounds, pass `--native-post` to `assemble` and any matching `assemble-prewarm` command. This skips automatic Foley and concatenates picture alone before adding the mixed audio. The ambience, score, dialogue processing, stem checks and loudness targets still apply. Name overlays are controlled separately by `--no-character-tags`. Export each review variant to its own directory so its master and EDL locks stay together. Verify the frame count, audio length, actual dialogue and cut points against the selected edit. A new soundtrack needs its own playback review.

## Host image handoff

Plan the still targets with `lane-design <project_dir> plan` and enable `world_rules.host_images_v1` for the host image workflow. Export the exact planned still IDs with `lane-design <project_dir> host-export --ids <ids> --host <codex|antigravity|other>`. Supply `--image-tool <tool>` for Antigravity or another authorized host. These are local file operations. The agent invokes the selected host tool with the reviewed request.

Review the returned PNG bytes and record the reviewer, rationale, SHA-256 and actual UTF-8 prompt. Use `lane-design <project_dir> host-import --request <request.json> --shot-id <id> --take <png> --expect-sha256 <sha256> --reviewer <id> --review-note <note> --effective-prompt-file <prompt.txt>`. Keep the original request and receipt through host switches. Re-export if any input changes.

When the host tool is unavailable, export its specific unavailability with `--host-image-unavailable <reason>`. Ask the Owner before requesting any Muse stills. After explicit confirmation, record the exact request hash, wave, DEV runtime tag, shot version, take index, parallel setting and max quality. The Muse stills spec requires the original `--host-request` and scoped `--muse-image-approval`. The project retains this authorization under `host_images/approved_waves`. A tagged runtime rechecks the wave, approved task IDs, prompt, aspect and reference hashes when it freezes the job. Keep this directory local. Use the runtime checks above before any approved fallback dispatch.

For an approved restage, preserve the reviewed file and its receipt. Assign a new key and target in the authored contract for every shot sharing that opening. Recompile, export the missing designs again and review the amended cut pairs. Importing a different image over a reviewed target is refused. A changed document or picture invalidates the previous continuity packet. Retain failed verdicts with their original packet and request a new review of the current bytes.

## Local visual reviewer interface

Set `FILMSTUDIO_VISION_RUNNER` to a JSON array with an authorized absolute executable and any absolute file arguments in the launching process.

```powershell
$env:FILMSTUDIO_VISION_RUNNER = ConvertTo-Json -InputObject @(
    'C:/approved/python.exe',
    'C:/approved/visual_review_adapter.py'
) -Compress
```

The adapter reads one UTF-8 JSON object from stdin. Request fields are `schema` (`filmstudio.vision-review/v1`), `request_id`, `prompt` and `images` (absolute paths). Exit 0 with one stdout object containing `schema`, `request_id`, `backend`, `model` and `output`. Echo the schema and ID, report the actual backend and model, and give the reviewer output text for those media. The coordinator applies the existing review parser and checks the evidence.

Use an operator-controlled executable. It runs with the current process permissions in a temporary directory. Missing, stale or invalid replies yield no verdict. With no variable set, the read-only Codex compatibility route applies. The adapter covers still, identity and scene proposals, still continuity and advisory take judging. Take chaining and shot authoring are separate. Offline coverage exists for all three callers. Real cross-host reviewer provenance is still pending.

## Earlier workflow evidence

The workflow audit at `cb58460d` screened 115 tracked Markdown documents and 14 host integration files. The old operating profile, prior work packages, LOOP_BACKLOG and legacy AFP/Flow RUNBOOK are historical. Frozen SoTs and guardrails still apply. The earlier Flow capacity assessment covered source inspection and eight offline tests for pacing, wait/resume, capacity and reconciliation. At the inspected defaults, the bridge used six in flight, eight seconds between submits and shared waves. The last submit initiated a minimum 45-second settle with 15-second polling. The tests demonstrated six simulated concurrent jobs and twelve across two mock endpoints. The .pytest_cache/r10/offline.xml receipt may still be available in this checkout. The simulation measured no live capacity and confers no live authority.
