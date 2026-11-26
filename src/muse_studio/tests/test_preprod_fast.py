"""Fast pre-production (core/preprod.py): segmenter, chunker, validation, merge defaults, coverage, rater, restage,
end-to-end with a fake llm_callable. Offline: tmp_path only, no provider, no browser."""

import json
import re
from pathlib import Path

from muse_studio.core import preprod as pp

SRT = """1
00:00:00,000 --> 00:00:03,000
The hell is that smell? Oh, it's the

2
00:00:02,500 --> 00:00:05,000
farm boy. >> Bryce shoved Andre in front of

3
00:00:05,000 --> 00:00:08,000
800 people. [laughter] >> Look at this clown.

4
00:00:08,000 --> 00:00:11,000
>> Mr. Holden, I'm just here for the bet.

5
00:00:11,000 --> 00:00:14,000
Andre wiped his feet on the mat and waited.
"""

LOOK = ("A broad-shouldered man in his early forties with a weathered tan face, short dark hair, a two-day beard, "
        "calm brown eyes, wearing a faded red flannel shirt over a grey t-shirt, worn jeans and bare feet.")
LOC_LOOK = ("A county fair boxing ring under white floodlights at night, sagging ropes, a canvas floor stained "
            "with sweat, wooden bleachers packed with spectators in the dark beyond the ring.")


def _bible():
    return {
        "project_title": "Test Farmer",
        "world_rules": {"visual_style": "photoreal 35mm", "audio_policy": "native clip audio"},
        "characters": [
            {"id": "CHAR_ANDRE", "name": "Andre Quinn", "age": "42", "gender": "male", "look_verbatim": LOOK,
             "voice_profile": "low calm", "axis_gaze": "looking screen-right", "wardrobe_by_chapter": {"CH01": "flannel"}},
            {"id": "CHAR_BRYCE", "name": "Bryce Holden", "age": "30", "gender": "male", "look_verbatim": LOOK,
             "voice_profile": "loud", "axis_gaze": "looking screen-left", "wardrobe_by_chapter": {"CH01": "trunks"}},
        ],
        "locations": [{"id": "LOC_RING", "name": "Fair ring", "look_verbatim": LOC_LOOK,
                       "set_facts": ["Andre screen-left, Bryce screen-right"]}],
        "props": [{"id": "PROP_TOWEL", "name": "towel", "description": "white towel", "keywords": ["towel"]}],
        "must_show": [{"what": "the shove", "chapter_id": "CH01"}],
        "treatment": {"theme": "quiet strength", "value_at_stake": "dignity", "emotional_curve": [], "motifs": []},
    }


def _write(tmp_path, text=SRT):
    p = tmp_path / "src.srt"
    p.write_text(text, encoding="utf-8")
    return p


def _beat(ids_field, ids, **kw):
    b = {"scene_id": "S1", "location": "LOC_RING", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"],
         "framing": "Medium Two-Shot", "action_summary": "Andre and Bryce face each other in the ring.",
         "opening_state": "Andre screen-left, Bryce screen-right, hands empty, mouths closed.",
         "dialogue": [], "narration": [], "sound": []}
    b[ids_field] = ids
    b.update(kw)
    return b


# ------------------------------------------------------------------------------------------------ segmenter

def test_segmenter_turns_tags_fragments_and_abbrev(tmp_path):
    segs, dropped = pp.segment_srt(_write(tmp_path))
    texts = [s["text"] for s in segs]
    assert texts[0] == "The hell is that smell?"
    assert texts[1] == "Oh, it's the farm boy."          # fragment joined across cues
    assert texts[2] == "Bryce shoved Andre in front of 800 people."
    assert segs[2]["turn_start"] and not segs[1]["turn_start"]
    assert segs[3]["kind"] == "sound" and segs[3]["text"] == "[laughter]"
    assert texts[5] == "Mr. Holden, I'm just here for the bet."  # Mr. is not a sentence end
    assert [s["id"] for s in segs] == [f"L{n:04d}" for n in range(1, len(segs) + 1)]
    # overlapping cue 1 ends where cue 2 starts; times monotonic
    assert all(a["start_s"] <= b["start_s"] for a, b in zip(segs, segs[1:]))
    assert dropped == []


def test_segmenter_drops_cta(tmp_path):
    srt = SRT + "\n6\n00:00:14,000 --> 00:00:16,000\nIf you haven't already, subscribe to the channel.\n"
    segs, dropped = pp.segment_srt(_write(tmp_path, srt))
    assert dropped and all("subscribe" not in s["text"].lower() for s in segs)


def test_text_script_speaker_hint(tmp_path):
    p = tmp_path / "s.txt"
    p.write_text("ANDRE: I'm here for the bet. Nothing else.\n\nThe crowd laughs.\n", encoding="utf-8")
    segs, _ = pp.segment_text_script(p)
    assert segs[0]["speaker_hint"] == "ANDRE" and segs[0]["turn_start"]
    assert len(segs) == 3 and segs[1]["start_s"] > segs[0]["start_s"]


def test_chunker_respects_chapters_and_turns():
    segs = [{"id": f"L{n:04d}", "kind": "text", "text": "word " * 5, "start_s": n * 3.0, "end_s": n * 3.0 + 2,
             "turn_start": n % 7 == 0, "chapter_id": "CH01" if n <= 70 else "CH02"} for n in range(1, 101)]
    chapters = [{"chapter_id": "CH01", "title": "a", "start_s": 0, "end_s": 212},
                {"chapter_id": "CH02", "title": "b", "start_s": 212, "end_s": 400}]
    chunks = pp.build_chunks(segs, chapters, target=30)
    assert sum(len(c["segment_ids"]) for c in chunks) == 100
    for c in chunks:
        chs = {s["chapter_id"] for s in segs if s["id"] in c["segment_ids"]}
        assert len(chs) == 1
        assert len(c["segment_ids"]) <= 45 + pp.MIN_TAIL_SEGMENTS
    first_of = {c["segment_ids"][0] for c in chunks}
    for c in chunks[1:]:
        s = next(x for x in segs if x["id"] == c["segment_ids"][0])
        assert s["turn_start"] or s["id"] == "L0071" or len(next(
            p for p in chunks if p["chunk_id"] == f"chunk_{int(c['chunk_id'][-2:]) - 1:02d}")["segment_ids"]) >= 45
    assert "L0071" in first_of


# ------------------------------------------------------------------------------------------------ validation

def _prepared(tmp_path):
    P = tmp_path / "proj"
    man = pp.prepare(P, _write(tmp_path))
    segs = json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
    return P, man, segs


def test_validate_rejects_bad_chunk(tmp_path):
    P, man, segs = _prepared(tmp_path)
    seg_by_id = {s["id"]: s for s in segs}
    chunk = man["chunks"][0]
    ids = chunk["segment_ids"]
    bad = {"chunk_id": chunk["chunk_id"], "beats": [
        _beat("dialogue", ids[:2], speaker="CHAR_NOBODY"),
        _beat("narration", [ids[3]], framing="Weird Shot"),          # ids[2] never used, sound in narration
    ]}
    errors, _ = pp.validate_chunk(bad, chunk, seg_by_id, _bible())
    joined = " | ".join(errors)
    assert "speaker" in joined and "framing" in joined and "never used" in joined and "sound segment" in joined


def test_validate_rejects_out_of_order_and_duplicates(tmp_path):
    P, man, segs = _prepared(tmp_path)
    seg_by_id = {s["id"]: s for s in segs}
    chunk = man["chunks"][0]
    text_ids = [i for i in chunk["segment_ids"] if seg_by_id[i]["kind"] == "text"]
    snd = [i for i in chunk["segment_ids"] if seg_by_id[i]["kind"] == "sound"]
    ans = {"beats": [_beat("narration", text_ids[3:]), _beat("narration", text_ids[:3] + [text_ids[0]]),
                     _beat("sound", snd)]}
    errors, _ = pp.validate_chunk(ans, chunk, seg_by_id, _bible())
    assert any("more than once" in e for e in errors) and any("order" in e for e in errors)


def test_validate_bible_errors():
    b = _bible()
    b["characters"][1]["id"] = "CHAR_ANDRE"
    b["characters"][0]["axis_gaze"] = "looking down"
    errors, _ = pp.validate_bible(b, [])
    assert any("duplicate" in e for e in errors) and any("axis_gaze" in e for e in errors)


# ------------------------------------------------------------------------------------------------ merge

def _fake_answers(P, segs, man, beats_for):
    ans = P / "preprod" / "answers"
    (ans / "bible.json").write_text(json.dumps(_bible()), encoding="utf-8")
    for ch in man["chunks"]:
        (ans / f"{ch['chunk_id']}.json").write_text(
            json.dumps({"chunk_id": ch["chunk_id"], "beats": beats_for(ch)}), encoding="utf-8")


def _good_beats(segs):
    by = {s["id"]: s for s in segs}

    def build(ch):
        out = []
        for sid in ch["segment_ids"]:
            s = by[sid]
            if s["kind"] == "sound":
                out.append(_beat("sound", [sid]))
            elif s["text"].startswith(("Look", "Mr.")):
                out.append(_beat("dialogue", [sid], speaker="CHAR_BRYCE" if s["text"].startswith("Look")
                                 else "CHAR_ANDRE"))
            else:
                out.append(_beat("narration", [sid]))
        return out
    return build


def test_merge_fills_contract_defaults(tmp_path):
    P, man, segs = _prepared(tmp_path)
    _fake_answers(P, segs, man, _good_beats(segs))
    bible, beats, stats = pp.merge_answers(P, man, segs)
    assert bible["characters"][0]["anchor_image"] == "CHAR_ANDRE.png"
    dlg = [b for b in beats if b.get("dialogue")]
    andre = next(b for b in dlg if b["speaker"] == "Andre Quinn")
    assert andre["addressee"] == "CHAR_BRYCE" and andre["listener_anchor"] == "VISIBLE"
    assert andre["gaze"].startswith("looking screen-right")
    assert andre["dialogue"] == "Mr. Holden, I'm just here for the bet."
    assert [b["beat_id"] for b in beats] == [f"B{n:03d}" for n in range(1, len(beats) + 1)]
    assert any(b.get("sound_cues") == ["laughter"] for b in beats)
    assert stats["defaults"]["addressee"] >= 2


def test_merge_drops_gaze_against_axis(tmp_path):
    P, man, segs = _prepared(tmp_path)
    base = _good_beats(segs)

    def build(ch):
        bs = base(ch)
        for b in bs:
            if b.get("speaker") == "CHAR_ANDRE":
                b["gaze"] = "looking screen-left at Bryce"
        return bs
    _fake_answers(P, segs, man, build)
    _, beats, stats = pp.merge_answers(P, man, segs)
    assert stats["gaze_dropped"]
    assert "screen-left" not in next(b for b in beats if b.get("speaker") == "Andre Quinn")["gaze"]


def test_dialogue_split_keeps_text_verbatim():
    long = ("I came here with nothing but these hands, and I will leave with my land, my name, and the respect "
            "my father never got from any of you, no matter how long it takes or what it costs me tonight.")
    groups = pp._dialogue_groups([long])
    assert len(groups) >= 2 and " ".join(groups) == long
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    assert all(ScreenplayCompiler.estimate_dialogue_timing(g)["status"] != "OVER_CAPACITY" for g in groups)


def test_coverage_detects_missing_text(tmp_path):
    P, man, segs = _prepared(tmp_path)
    _fake_answers(P, segs, man, _good_beats(segs))
    _, beats, _ = pp.merge_answers(P, man, segs)
    assert pp.coverage_check(segs, beats)["passed"]
    beats[1]["narration"] = "changed words"
    cov = pp.coverage_check(segs, beats)
    assert not cov["passed"] and cov["text_missing_ids"]


# ------------------------------------------------------------------------------------------------ rater

def _shot(action, opening="Andre stands, hands empty, mouth closed.", present=("CHAR_ANDRE",), **kw):
    s = {"shot_id": "S001", "beat_id": "B001", "action_summary": action, "opening_state": opening,
         "characters_present": list(present)}
    s.update(kw)
    return s


def test_rater_levels():
    bible = pp.build_story_bible(_bible(), "x.srt")
    assert pp.rate_shot(_shot("Andre looks at Bryce, jaw set."), bible)["level"] == "GREEN"
    assert pp.rate_shot(_shot("Andre walks into the ring."), bible)["level"] == "AMBER"
    assert pp.rate_shot(_shot("Bryce shoves Andre's chest.", present=("CHAR_ANDRE", "CHAR_BRYCE")),
                        bible)["level"] == "AMBER"
    assert pp.rate_shot(_shot("Andre picks up the keys from the table."), bible)["level"] == "RED"
    assert pp.rate_shot(_shot("Andre pours coffee."), bible)["level"] == "RED"
    assert pp.rate_shot(_shot("Andre stands still.", opening="Andre's hand rests on the towel."),
                        bible)["level"] == "RED"
    assert pp.rate_shot(_shot("Andre turns toward the crowd."), bible)["level"] == "UNKNOWN"
    r = pp.rate_shot(_shot("Andre looks at Bryce.", dialogue="25 grand says I win."), bible)
    assert r["level"] == "AMBER" and r["takes"] == 2
    assert pp.rate_shot(_shot("Andre holds the look.", opening="hands below the frame edge"), bible)["level"] == "GREEN"


def test_restage_red_frames_out_and_keeps_original():
    bible = pp.build_story_bible(_bible(), "x.srt")
    beats = [{"beat_id": "B001", "shot_id": "S001", "characters_present": ["CHAR_ANDRE"], "speaker": None,
              "location": "LOC_RING", "framing": "Insert", "action_summary": "Andre picks up the towel and the keys.",
              "opening_state": "Andre's hand rests on the towel."}]
    manifest = {"shots": [{"shot_id": "S001", "beat_id": "B001", **beats[0]}]}
    ratings = pp.rate_manifest(manifest, bible)
    assert ratings["S001"]["level"] == "RED"
    log = pp.restage_red(beats, manifest, ratings, bible, cinematic_cutaways=False)
    assert log and beats[0]["restage_from"][0]["action_summary"].startswith("Andre picks up")
    assert pp.rate_shot({**beats[0], "shot_id": "S001"}, bible)["level"] != "RED"


# ------------------------------------------------------------------------------------------------ end to end

def test_end_to_end_with_fake_callable(tmp_path):
    P = tmp_path / "proj"
    pp.prepare(P, _write(tmp_path))
    segs = json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
    build = _good_beats(segs)
    man = json.loads((P / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    chunks = {c["chunk_id"]: c for c in man["chunks"]}
    prompts = []

    def fake_llm(prompt):
        prompts.append(prompt)
        if "story bible for" in prompt:
            return json.dumps(_bible())
        cid = re.search(r"beats for (chunk_\d+)", prompt).group(1)
        return "```json\n" + json.dumps({"chunk_id": cid, "beats": build(chunks[cid])}) + "\n```"

    run = pp.run_with_callable(P, fake_llm, max_workers=4)
    assert not run["errors"] and "STORY BIBLE" in prompts[-1]
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error") or rep.get("validation")
    assert rep["coverage"]["passed"]
    assert rep["counts"]["characters"] == 2 and rep["counts"]["beats"] >= 6
    m = json.loads((P / "shots_manifest.json").read_text(encoding="utf-8"))
    assert all("generability" in s for s in m["shots"])
    assert (P / "generability_review.md").is_file() and (P / "treatment.md").is_file()
    assert (P / "preprod_report.json").is_file()
    # second finish overwrites its own files; an authored beats.json is protected
    assert pp.finish(P)[0] == 0
    (P / "beats.json").write_text("[]", encoding="utf-8")
    code, rep = pp.finish(P)
    assert code == 5 and "--force" in rep["error"]
    assert pp.finish(P, force=True)[0] == 0


def test_finish_lists_only_bad_chunks_for_rerun(tmp_path):
    P = tmp_path / "proj"
    man = pp.prepare(P, _write(tmp_path))
    code, rep = pp.finish(P)
    assert code == 2 and "bible" in rep["validation"]["rerun"]
    segs = json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
    _fake_answers(P, segs, man, lambda ch: [_beat("narration", ch["segment_ids"][:1])])
    code, rep = pp.finish(P)
    assert code == 3 and rep["validation"]["rerun"] == [c["chunk_id"] for c in man["chunks"]]
    st = pp.status(P)
    assert {r["task"]: r["state"] for r in st["tasks"]}["bible"] == "answered"


def test_reprepare_with_new_source_moves_answers_aside(tmp_path):
    P = tmp_path / "proj"
    pp.prepare(P, _write(tmp_path))
    (P / "preprod" / "answers" / "bible.json").write_text("{}", encoding="utf-8")
    pp.prepare(P, _write(tmp_path, SRT.replace("waited", "waited again")))
    assert list((P / "preprod").glob("answers_stale_*/bible.json"))
    assert not (P / "preprod" / "answers" / "bible.json").exists()


# ------------------------------------------------------------------------------------------ chapters + condense

def _long_srt(n_cues=130, step=5):
    """~650 s story: 300 s fallback bins give 3 chapters. Andre/Bryce named mid-sentence."""
    lines = []
    for i in range(n_cues):
        a, b = i * step, i * step + 4
        fmt = lambda t: f"00:{t // 60:02d}:{t % 60:02d},000"
        lines += [str(i + 1), f"{fmt(a)} --> {fmt(b)}",
                  f">> Then Andre Quinn walked to the barn and Bryce Holden said line number {i} out loud today.", ""]
    return "\n".join(lines)


def _condensed_prepared(tmp_path, target=6.0):
    P = tmp_path / "proj"
    man = pp.prepare(P, _write(tmp_path, _long_srt()), target_minutes=target)
    return P, man


def test_prepare_writes_chapter_files_name_index_and_budgets(tmp_path):
    P, man = _condensed_prepared(tmp_path, target=6.0)
    chs = man["chapters"]
    assert len(chs) >= 2
    cdir = P / "preprod" / "chapters"
    for ch in chs:
        text = (cdir / f"{ch['chapter_id']}.md").read_text(encoding="utf-8")
        assert "TIME BUDGET" in text and "Andre" in text
        assert (P / "preprod" / "tasks" / f"condense_{ch['chapter_id']}_task.md").is_file()
        assert ch["segments"] > 0 and ch["words"] > 0
        assert any(n == "Andre" for n, _ in ch["name_index"]["names"])
    assert abs(sum(c["budget_s"] for c in chs) - 6.0 * 60) < 3.0
    lines = pp.chapter_summary_lines(chs)
    assert len(lines) == len(chs) and "budget" in lines[0] and "Andre" in lines[0]
    # a chapter file holds only its own segments
    first = (cdir / f"{chs[0]['chapter_id']}.md").read_text(encoding="utf-8")
    last = (cdir / f"{chs[-1]['chapter_id']}.md").read_text(encoding="utf-8")
    ids_first = set(re.findall(r"^(L\d{4}) ", first, re.M))
    ids_last = set(re.findall(r"^(L\d{4}) ", last, re.M))
    assert ids_first and ids_last and not (ids_first & ids_last)


def test_prepare_without_target_has_no_budget_or_condense_task(tmp_path):
    P, man, _segs = _prepared(tmp_path)
    assert "budget_s" not in man["chapters"][0]
    assert not list((P / "preprod" / "tasks").glob("condense_*"))
    assert (P / "preprod" / "chapters" / "CH01.md").is_file()


def _write_condense(P, man, keep_fn):
    segs = json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
    for ch in man["chapters"]:
        ids = [s["id"] for s in segs if s["chapter_id"] == ch["chapter_id"]]
        ans = {"chapter_id": ch["chapter_id"], "keep": keep_fn(ids), "story_cost": []}
        (P / "preprod" / "answers" / f"condense_{ch['chapter_id']}.json").write_text(json.dumps(ans), encoding="utf-8")


def test_condense_apply_keeps_only_kept_ids_and_rebuilds_chunks(tmp_path):
    P, man = _condensed_prepared(tmp_path)
    n_full = man["segments_total"]
    _write_condense(P, man, lambda ids: ids[::2])
    rep = pp.apply_condense(P)
    assert rep["ok"] and rep["segments_full"] == n_full
    assert rep["segments_kept"] < n_full
    kept = json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
    full = json.loads((P / "preprod" / "segments_full.json").read_text(encoding="utf-8"))
    assert len(full) == n_full and len(kept) == rep["segments_kept"]
    kept_ids = {s["id"] for s in kept}
    man2 = json.loads((P / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    chunk_ids = {i for c in man2["chunks"] for i in c["segment_ids"]}
    assert chunk_ids == kept_ids and man2["condensed"] is True
    assert (P / "preprod" / "condense_report.json").is_file()


def test_condense_apply_lists_bad_and_missing_chapters_for_rerun(tmp_path):
    P, man = _condensed_prepared(tmp_path)
    _write_condense(P, man, lambda ids: ids[::2])
    c0, c1 = man["chapters"][0]["chapter_id"], man["chapters"][1]["chapter_id"]
    (P / "preprod" / "answers" / f"condense_{c0}.json").write_text(
        json.dumps({"chapter_id": c0, "keep": ["L9999"], "story_cost": []}), encoding="utf-8")
    (P / "preprod" / "answers" / f"condense_{c1}.json").unlink()
    rep = pp.apply_condense(P)
    assert rep["ok"] is False and set(rep["rerun"]) == {c0, c1}
    man_after = json.loads((P / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    assert man_after["condensed"] is False  # nothing changed


def test_condense_apply_flags_chapters_off_budget(tmp_path):
    P, man = _condensed_prepared(tmp_path, target=2.0)
    _write_condense(P, man, lambda ids: ids)  # keep everything: far over a 2-minute budget
    rep = pp.apply_condense(P)
    assert rep["ok"] and rep["off_tolerance"]


def test_coverage_after_condense_counts_kept_segments_only(tmp_path):
    P, man = _condensed_prepared(tmp_path)
    _write_condense(P, man, lambda ids: ids[::2])
    pp.apply_condense(P)
    man2 = json.loads((P / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    segs = json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
    assert man2["segments_total"] == len(segs)
    st = pp.status(P)
    assert st["segments"] == len(segs) and st["chunks"] == len(man2["chunks"])


def test_reprepare_after_condense_discards_stale_answers(tmp_path):
    P, man = _condensed_prepared(tmp_path)
    _write_condense(P, man, lambda ids: ids[::2])
    pp.apply_condense(P)
    man3 = pp.prepare(P, tmp_path / "src.srt", target_minutes=6.0)
    assert man3["condensed"] is False and man3["segments_total"] > 0
    assert not (P / "preprod" / "segments_full.json").exists()
    assert list((P / "preprod").glob("answers_stale_*"))


# ------------------------------------------------------------------------------------------------ WP1 item 4
def test_wp1_shot_budget_from_the_measured_cut_rhythm():
    b = pp.shot_budget(3.0)
    assert (b["target_s"], b["shots_min"], b["shots_max"]) == (180.0, 35, 38)
    assert pp.shot_budget(None) is None and pp.shot_budget(0) is None and pp.shot_budget("x") is None
    assert pp.shot_budget(3.0, 36)["note"] == ""
    assert "run short" in pp.shot_budget(3.0, 27)["note"]
    assert "cut to reach" in pp.shot_budget(3.0, 52)["note"]
    assert "plan 35-38 shots, planned 52" in pp.shot_budget_line(pp.shot_budget(3.0, 52))


def test_wp1_prepare_manifest_and_review_report_carry_the_shot_budget(tmp_path: Path):
    from muse_studio.core import preprod_review as rv
    P = tmp_path / "proj"
    man = pp.prepare(P, _write(tmp_path, _long_srt()), target_minutes=3.0)
    assert man["shot_budget"]["shots_min"] == 35
    assert pp.prepare(tmp_path / "p2", _write(tmp_path, _long_srt()))["shot_budget"] is None
    got = rv._shot_budget(P, {"shots": [{}] * 30})
    assert got["shots_planned"] == 30 and "run short" in got["note"]
    assert rv._shot_budget(tmp_path / "nowhere", {"shots": []}) is None


def test_preprod_finish_and_helpers_work_on_copied_project_without_touching_source(tmp_path: Path):
    import shutil
    import pytest
    from muse_studio.core import preprod_axis as ax

    orig = tmp_path / "orig_proj"
    man = pp.prepare(orig, _write(tmp_path))
    segs = json.loads((orig / "preprod" / "segments.json").read_text(encoding="utf-8"))
    _fake_answers(orig, segs, man, _good_beats(segs))
    ax.inject_axis(orig)
    assert pp.finish(orig)[0] == 0

    # Copy the finished project to a new folder; manifest.json still stores orig's absolute paths.
    copy_dir = tmp_path / "copied_proj"
    shutil.copytree(orig, copy_dir)
    copy_man = json.loads((copy_dir / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    assert str(orig.resolve()) in copy_man["bible"]["answer"]

    # Mutate ONLY the copy's bible answer while orig still exists: finish must read copy_dir, never orig.
    orig_bible_before = (orig / "story_bible.json").read_text(encoding="utf-8")
    copy_bible_ans = copy_dir / "preprod" / "answers" / "bible.json"
    bdoc = json.loads(copy_bible_ans.read_text(encoding="utf-8"))
    bdoc["project_title"] = "Copied Farmer"
    copy_bible_ans.write_text(json.dumps(bdoc), encoding="utf-8")

    code, rep = pp.finish(copy_dir)
    assert code == 0, rep.get("error") or rep.get("validation")
    assert json.loads((copy_dir / "story_bible.json").read_text(encoding="utf-8"))["project_title"] == "Copied Farmer"
    assert (orig / "story_bible.json").read_text(encoding="utf-8") == orig_bible_before

    # Delete the source project completely: finish, status, validate, waves, and axis must still pass on the copy.
    shutil.rmtree(orig)
    assert pp.validate_answers(copy_dir)["rejected"] == {}
    st = pp.status(copy_dir)
    assert all(r["state"] == "answered" and str(copy_dir.resolve()) in r["answer_file"] for r in st["tasks"])
    cp = pp.plan_waves(copy_dir, "chunks", wave_size=2)
    assert cp["pending"] == []
    assert ax.verify_briefs(copy_dir)["ok"]
    code2, rep2 = pp.finish(copy_dir)
    assert code2 == 0, rep2.get("error") or rep2.get("validation")
    assert Path(rep2["outputs"]["manifest"]).parent == copy_dir.resolve()

    # Relative paths in manifest.json also resolve inside copy_dir, while escaping paths are refused.
    rel_man = json.loads((copy_dir / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    rel_man["bible"]["answer"] = "preprod/answers/bible.json"
    rel_man["bible"]["task"] = "preprod/tasks/bible_task.md"
    for ch in rel_man["chunks"]:
        ch["answer"] = f"preprod/answers/{ch['chunk_id']}.json"
        ch["task"] = f"preprod/tasks/{ch['chunk_id']}_task.md"
    (copy_dir / "preprod" / "manifest.json").write_text(json.dumps(rel_man), encoding="utf-8")
    assert pp.finish(copy_dir)[0] == 0
    with pytest.raises(ValueError, match="escapes|outside"):
        pp.resolve_preprod_path(copy_dir, "../outside.json")
    with pytest.raises(ValueError, match="escapes|outside"):
        pp.resolve_preprod_path(copy_dir, "D:/other/preprod/../../outside.json")

    # Unanswered copy: plan_waves must rebase task brief contents so agents write into the copy, never the source.
    src_unanswered = tmp_path / "src_unanswered"
    pp.prepare(src_unanswered, _write(tmp_path))
    copy_unanswered = tmp_path / "copy_unanswered"
    shutil.copytree(src_unanswered, copy_unanswered)
    assert src_unanswered.resolve().as_posix() in (copy_unanswered / "preprod" / "tasks" / "bible_task.md").read_text(encoding="utf-8")
    cp_u = pp.plan_waves(copy_unanswered, "chunks", wave_size=2)
    assert cp_u["next_wave"]["wave"] == "bible"
    bible_brief = (copy_unanswered / "preprod" / "tasks" / "bible_task.md").read_text(encoding="utf-8")
    assert src_unanswered.resolve().as_posix() not in bible_brief
    assert (copy_unanswered / "preprod" / "answers" / "bible.json").resolve().as_posix() in bible_brief
    for ch in json.loads((copy_unanswered / "preprod" / "manifest.json").read_text(encoding="utf-8"))["chunks"]:
        ctext = (copy_unanswered / "preprod" / "tasks" / f"{ch['chunk_id']}_task.md").read_text(encoding="utf-8")
        assert src_unanswered.resolve().as_posix() not in ctext
        assert (copy_unanswered / "preprod" / "answers" / f"{ch['chunk_id']}.json").resolve().as_posix() in ctext

    # Junction / symlink pointing copy/preprod -> src/preprod must be refused for BOTH absolute and relative paths.
    import os
    import subprocess
    linked = tmp_path / "linked_proj"
    linked.mkdir()
    link_pdir = linked / "preprod"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link_pdir), str(src_unanswered / "preprod")],
                       check=True, capture_output=True)
    else:
        os.symlink(src_unanswered / "preprod", link_pdir)
    with pytest.raises(ValueError, match="escapes|outside"):
        pp.resolve_preprod_path(linked, str(link_pdir / "answers" / "bible.json"))
    with pytest.raises(ValueError, match="escapes|outside"):
        pp.resolve_preprod_path(linked, "preprod/answers/bible.json")

    # Condense-task junction (`copy/preprod/tasks -> src/preprod/tasks`, answers local) must also be refused before write.
    src_cond = tmp_path / "src_cond"
    pp.prepare(src_cond, _write(tmp_path, _long_srt()), target_minutes=3.0)
    cond_task_src = src_cond / "preprod" / "tasks" / "condense_CH01_task.md"
    cond_before = cond_task_src.read_text(encoding="utf-8")
    linked_cond = tmp_path / "linked_cond"
    (linked_cond / "preprod" / "answers").mkdir(parents=True)
    shutil.copyfile(src_cond / "preprod" / "manifest.json", linked_cond / "preprod" / "manifest.json")
    link_tasks = linked_cond / "preprod" / "tasks"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link_tasks), str(src_cond / "preprod" / "tasks")],
                       check=True, capture_output=True)
    else:
        os.symlink(src_cond / "preprod" / "tasks", link_tasks)
    with pytest.raises(ValueError, match="escapes|outside"):
        ax.rebase_task_brief(linked_cond, link_tasks / "condense_CH01_task.md")
    with pytest.raises(ValueError, match="escapes|outside"):
        pp.plan_waves(linked_cond, "condense")
    assert cond_task_src.read_text(encoding="utf-8") == cond_before
