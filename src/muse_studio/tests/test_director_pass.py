import copy
import json

from muse_studio.core.director_pass import (
    DirectorPassConfig,
    main,
    run_director_pass,
    size_class,
    validate,
)
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _bible():
    return {
        "characters": [
            {"id": "CHAR_ANNA", "name": "Captain Anna Reyes", "look_verbatim": "Anna wears a navy uniform."},
            {"id": "CHAR_IVAN", "name": "Officer Ivan Petrov", "look_verbatim": "Ivan wears a gray jacket."},
            {"id": "CHAR_CLERK", "name": "Desk Clerk", "look_verbatim": "The clerk wears a green vest."},
        ],
        "locations": [
            {"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "A small office with a walnut desk. Blinds.",
             "lighting_mood": "flat noon light"},
            {"id": "LOC_HALL", "name": "Hallway", "look_verbatim": "A long empty corridor."},
            {"id": "LOC_STREET", "name": "Street", "look_verbatim": "A wet street at night."},
        ],
        "props_ledger": [
            {"id": "PROP_CUP", "name": "coffee cup", "keywords": ["cup"],
             "state_tracking": {"B2": "the coffee cup lies on its side on the walnut desk"}},
        ],
    }


def _beat(i, action, *, loc="LOC_OFFICE", scene="SC01", framing="Medium Shot", chars=("CHAR_ANNA",),
          speaker=None, line=None, chapter="CH01", **extra):
    b = {
        "beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": chapter, "scene_id": scene,
        "location": loc, "characters_present": list(chars), "speaker": speaker, "dialogue": line,
        "framing": framing, "lens_mm": 50, "action_summary": action, "source_start_s": float(i),
        "source_end_s": float(i) + 1,
    }
    b.update(extra)
    return b


def _added(report, cls):
    return [a for a in report["added"] if a["class"] == cls]


def test_size_class_maps_muse_framings():
    assert size_class("Close-up") == "CU"
    assert size_class("Medium Close-up") == "MCU"
    assert size_class("Medium Shot") == "MS"
    assert size_class("Over-the-shoulder Medium Shot") == "OTS"
    assert size_class("Medium Two-Shot") == "TWO"
    assert size_class("Wide Two-Shot") == "WS"
    assert size_class("Medium Wide Shot") == "MWS"
    assert size_class("Wide Establishing Shot") == "WS"
    assert size_class("Macro Prop Insert") == "INSERT"
    assert size_class("Extreme Close-up") == "ECU"
    assert size_class("") == "UNKNOWN"


def test_new_location_opening_on_a_single_gets_an_environment_establishing_shot():
    beats = [
        _beat(1, "Anna studies the report at her desk.", framing="Close-up"),
        _beat(2, "Anna sets the report down.", framing="Medium Shot"),
    ]
    original = copy.deepcopy(beats)
    report = run_director_pass(beats, _bible())
    assert beats == original, "input must not be mutated"
    est = _added(report, "establish")
    assert len(est) == 1 and est[0]["anchor_beat_id"] == "B1"
    shot = report["beats"][0]
    assert shot["beat_id"] == "B1__dp_establish1"
    assert shot["framing"] == "Wide Establishing Shot" and shot["shot_role"] == "establishing"
    assert shot["characters_present"] == [] and shot["dialogue"] is None
    assert shot["lead_face_required"] is False
    assert shot["director_pass"]["story_event"] is False and shot["director_pass"]["new_dialogue"] is False
    assert "walnut desk" in shot["action_summary"]
    assert [b["order"] for b in report["beats"]] == list(range(1, len(report["beats"]) + 1))
    assert "MISSING_ESTABLISHING" in {f["code"] for f in report["findings_before"]}
    assert "MISSING_ESTABLISHING" not in {f["code"] for f in report["findings_after"]}


def test_scene_that_opens_wide_is_not_re_established():
    beats = [
        _beat(1, "Anna walks to her desk.", framing="Wide Shot"),
        _beat(2, "Anna sits.", framing="Medium Shot"),
    ]
    report = run_director_pass(beats, _bible())
    assert not _added(report, "establish")


def test_time_jump_gets_a_time_establishing_shot():
    beats = [
        _beat(1, "Anna locks the office.", framing="Wide Shot"),
        _beat(2, "Anna packs her bag.", framing="Medium Shot"),
        _beat(3, "Three hours later, Anna is still at the desk.", framing="Medium Close-up"),
    ]
    report = run_director_pass(beats, _bible())
    time_fill = _added(report, "time")
    assert len(time_fill) == 1 and time_fill[0]["anchor_beat_id"] == "B3"
    assert "three hours later" in time_fill[0]["action_summary"]


def test_result_without_action_gets_a_grounded_chain_step():
    beats = [
        _beat(1, "Ivan glares across the desk.", framing="Wide Shot", chars=("CHAR_IVAN", "CHAR_ANNA")),
        _beat(2, "Ivan, bored, has just tossed the coffee cup onto the desk.", chars=("CHAR_IVAN",)),
        _beat(3, "Anna looks at the cup.", framing="Medium Close-up"),
    ]
    report = run_director_pass(beats, _bible())
    chain = _added(report, "chain_step")
    assert len(chain) == 1
    step = chain[0]
    assert step["action_summary"] == "Ivan tosses the coffee cup onto the desk."
    assert step["source_beat_id"] == "B2"
    assert step["source_excerpt"] in beats[1]["action_summary"]
    ids = [b["beat_id"] for b in report["beats"]]
    assert ids.index(step["beat_id"]) == ids.index("B2") - 1, "the action comes right before its result"
    assert "CHAIN_RESULT_WITHOUT_ACTION" in {f["code"] for f in report["findings_before"]}
    assert "CHAIN_RESULT_WITHOUT_ACTION" not in {f["code"] for f in report["findings_after"]}


def test_result_without_an_object_is_not_invented():
    beats = [
        _beat(1, "Ivan waits.", framing="Wide Shot", chars=("CHAR_IVAN", "CHAR_ANNA")),
        _beat(2, "Ivan looks at what Anna has given him, then at her.", chars=("CHAR_IVAN",)),
    ]
    report = run_director_pass(beats, _bible())
    assert not _added(report, "chain_step")
    assert any(r["class"] == "chain_step" for r in report["rejected"])


def _setup_gap_beats():
    return [
        _beat(1, "Ivan lunges forward toward Anna, his arm reaching out of frame.", framing="Wide Shot",
              chars=("CHAR_IVAN", "CHAR_ANNA")),
        _beat(2, "Anna stands very still.", chars=("CHAR_ANNA",)),
        _beat(3, "Anna touches the red line on her neck.", chars=("CHAR_ANNA",)),
    ]


def test_setup_without_action_is_reported_and_not_filled_without_the_drafter():
    report = run_director_pass(_setup_gap_beats(), _bible())
    assert "CHAIN_SETUP_WITHOUT_ACTION" in {f["code"] for f in report["findings_before"]}
    assert not _added(report, "chain_step")
    assert any("drafter off" in r["reason"] for r in report["rejected"])


def test_drafter_output_must_quote_the_source_and_carry_no_line():
    calls = []

    def good(request):
        calls.append(request["kind"])
        return {"action_summary": "Ivan grabs the badge at Anna's collar and yanks it free.",
                "source_excerpt": "red line on her neck", "source_beat_id": "B3"}

    cfg = DirectorPassConfig(use_drafter=True)
    report = run_director_pass(_setup_gap_beats(), _bible(), cfg, drafter=good)
    assert calls == ["chain_gap"]
    chain = _added(report, "chain_step")
    assert len(chain) == 1 and chain[0]["source_beat_id"] == "B3"
    ids = [b["beat_id"] for b in report["beats"]]
    assert ids.index(chain[0]["beat_id"]) == ids.index("B1") + 1

    def invented(_):
        return {"action_summary": "Ivan grabs the badge.", "source_excerpt": "he grabs her badge",
                "source_beat_id": "B3"}

    def talking(_):
        return {"action_summary": "Ivan grabs the badge.", "source_excerpt": "red line on her neck",
                "source_beat_id": "B3", "dialogue": "Give me that!"}

    for drafter, why in ((invented, "exact substring"), (talking, "may not carry a line")):
        rep = run_director_pass(_setup_gap_beats(), _bible(), cfg, drafter=drafter)
        assert not _added(rep, "chain_step")
        assert any(why in r["reason"] for r in rep["rejected"])


def test_cu_budget_keeps_peaks_and_breaks_runs_but_respects_frozen_and_staged_beats():
    beats = [_beat(1, "Anna enters the office.", framing="Wide Shot")]
    beats += [_beat(i, f"Anna reads page {i}.", framing="Close-up") for i in range(2, 9)]
    beats[4]["action_summary"] = "Anna freezes; tears well up, breath held."
    beats[5]["staging"] = {"kind": "reaction"}
    cfg = DirectorPassConfig(frozen_beat_ids=frozenset({"B3"}))
    report = run_director_pass(beats, _bible(), cfg)
    by_id = {b["beat_id"]: b for b in report["beats"]}
    assert by_id["B5"]["framing"] == "Close-up", "the emotional peak keeps its close-up"
    assert by_id["B3"]["framing"] == "Close-up", "frozen beat untouched"
    assert by_id["B6"]["framing"] == "Close-up", "staged beat untouched"
    assert report["stats_after"]["histogram"].get("CU", 0) < report["stats_before"]["histogram"]["CU"]
    assert report["stats_after"]["max_cu_run"] <= 3
    for row in report["adjusted"]:
        if row["field"] == "framing":
            assert row["reason"] and row["before"] == "Close-up"
            assert by_id[row["beat_id"]]["lens_mm"] == 50


def test_dialogue_exchange_opens_on_a_master():
    kw = dict(chars=("CHAR_ANNA", "CHAR_IVAN"), framing="Medium Close-up")
    beats = [
        _beat(1, "Anna faces Ivan.", speaker="Anna", line="Where were you?", **kw),
        _beat(2, "Ivan shrugs.", speaker="Ivan", line="Out.", **kw),
        _beat(3, "Anna points at the door.", speaker="Anna", line="Then go back out.", **kw),
    ]
    report = run_director_pass(beats, _bible(), DirectorPassConfig(fill_gaps=False))
    assert report["beats"][0]["framing"] == "Medium Two-Shot"
    assert "DIALOGUE_NO_MASTER" not in {f["code"] for f in report["findings_after"]}


def test_listener_shot_after_three_lines_only_when_the_listener_is_there():
    def lines(chars):
        return [_beat(1, "Anna and Ivan stand in the office.", framing="Wide Shot", chars=chars)] + [
            _beat(i, "Ivan leans on the desk.", speaker="Officer Ivan Petrov", line=f"Line {i}.", chars=chars,
                  contract={"speaker": "CHAR_IVAN", "addressee": "CHAR_ANNA"})
            for i in range(2, 6)
        ]

    report = run_director_pass(lines(("CHAR_IVAN", "CHAR_ANNA")), _bible())
    listener = _added(report, "listener")
    assert len(listener) == 1 and listener[0]["anchor_beat_id"] == "B4"
    shot = next(b for b in report["beats"] if b["beat_id"] == listener[0]["beat_id"])
    assert shot["characters_present"] == ["CHAR_ANNA"] and shot["dialogue"] is None
    assert shot["framing"] == "Medium Shot" and shot["lead_face_required"] is True

    alone = run_director_pass(lines(("CHAR_IVAN",)), _bible())
    assert not _added(alone, "listener")
    assert "LONG_MONOLOGUE_NO_LISTENER" in {f["code"] for f in alone["findings_after"]}


def test_movement_between_places_keeps_one_travel_direction_per_pair():
    beats = [
        _beat(1, "Anna packs her bag.", framing="Wide Shot"),
        _beat(2, "Anna stands by the window.", loc="LOC_HALL", scene="SC01"),
        _beat(3, "Anna stands at the desk again.", scene="SC01"),
        _beat(4, "Anna stands by the window again.", loc="LOC_HALL", scene="SC01"),
    ]
    report = run_director_pass(beats, _bible(), DirectorPassConfig(max_fill_ratio=1.0))
    moves = _added(report, "movement")
    assert [m["anchor_beat_id"] for m in moves] == ["B2", "B3", "B4"]
    assert "left to right" in moves[0]["action_summary"] and "left to right" in moves[2]["action_summary"]
    assert "right to left" in moves[1]["action_summary"], "the way back runs the other way"
    assert not _added(report, "establish"), "the movement wide establishes the new place"


def test_cut_to_a_new_scene_is_established_not_walked_into():
    beats = [
        _beat(1, "Anna packs her bag.", framing="Wide Shot"),
        _beat(2, "Anna sits at a cafe table.", loc="LOC_STREET", scene="SC02_STREET", framing="Medium Close-up"),
    ]
    report = run_director_pass(beats, _bible())
    assert not _added(report, "movement")
    assert [a["anchor_beat_id"] for a in _added(report, "establish")] == ["B2"]


def test_role_named_character_reads_as_a_role_in_new_shots():
    beats = [
        _beat(1, "Anna waits at the counter.", framing="Wide Shot"),
        _beat(2, "The clerk slides a form across.", chars=("CHAR_ANNA", "CHAR_CLERK")),
    ]
    report = run_director_pass(beats, _bible())
    arrival = _added(report, "arrival")
    assert len(arrival) == 1
    assert arrival[0]["action_summary"].startswith("The desk clerk walks into Office")


def test_screen_direction_flip_is_reported():
    beats = [
        _beat(1, "Ivan stands screen-left, Anna screen-right.", framing="Wide Shot",
              chars=("CHAR_ANNA", "CHAR_IVAN")),
        _beat(2, "Ivan, now screen-right, raises a hand.", chars=("CHAR_IVAN",)),
    ]
    codes = [f["code"] for f in validate(beats, _bible())]
    assert codes.count("SCREEN_DIRECTION_FLIP") == 1
    beats[1]["action_summary"] = "Ivan crosses behind Anna and stops screen-right."
    assert "SCREEN_DIRECTION_FLIP" not in [f["code"] for f in validate(beats, _bible())]


def test_fill_cap_keeps_the_highest_priority_shots():
    beats = []
    for k, (loc, scene) in enumerate([("LOC_OFFICE", "SC01_A"), ("LOC_HALL", "SC02_B"), ("LOC_STREET", "SC03_C")]):
        for j in range(4):
            beats.append(_beat(len(beats) + 1, "Anna reads.", loc=loc, scene=scene, framing="Medium Close-up"))
    report = run_director_pass(beats, _bible(), DirectorPassConfig(max_fill_ratio=0.1))
    assert len(report["added"]) == 1
    assert report["fill_ratio"] <= 0.1
    assert any(r["reason"] == "fill cap reached" for r in report["rejected"])


def test_rerun_on_its_own_output_does_not_stack_inserts():
    beats = [
        _beat(1, "Anna studies the report.", framing="Close-up"),
        _beat(2, "Anna sets it down.", loc="LOC_HALL", scene="SC02_HALL", framing="Close-up"),
    ]
    first = run_director_pass(beats, _bible())
    second = run_director_pass(first["beats"], _bible())
    assert len(second["beats"]) == len(first["beats"])


def test_wides_without_lines_do_not_require_the_lead_face():
    beats = [
        _beat(1, "Anna walks away down the hall.", framing="Wide Shot"),
        _beat(2, "Anna, from behind, opens the door.", framing="Medium Shot"),
        _beat(3, "Anna turns.", framing="Medium Close-up", speaker="Anna", line="Who's there?"),
    ]
    report = run_director_pass(beats, _bible(), DirectorPassConfig(fill_gaps=False))
    by_id = {b["beat_id"]: b for b in report["beats"]}
    assert by_id["B1"]["lead_face_required"] is False
    assert by_id["B2"]["lead_face_required"] is False
    assert "lead_face_required" not in by_id["B3"]


def test_directed_beats_still_compile():
    beats = [
        _beat(1, "Anna studies the report.", framing="Close-up"),
        _beat(2, "Ivan, bored, has just tossed the coffee cup onto the desk.", chars=("CHAR_IVAN",)),
        _beat(3, "Anna faces Ivan.", speaker="Captain Anna Reyes", line="Pick it up.",
              chars=("CHAR_ANNA", "CHAR_IVAN"), framing="Medium Close-up"),
    ]
    report = run_director_pass(beats, _bible())
    compiled = ScreenplayCompiler.compile_shots(_bible(), report["beats"], strict_bible=False)
    shots = compiled["shots"]
    assert len(shots) == len(report["beats"])
    est = next(s for s in shots if "__dp_establish" in str(s.get("beat_id", "")) or
               "__dp_establish" in str(s.get("shot_id", "")))
    assert est.get("dialogue") in (None, "")


def test_cli_refuses_to_overwrite_input_and_writes_report(tmp_path, capsys):
    beats_path = tmp_path / "beats.json"
    bible_path = tmp_path / "bible.json"
    beats_path.write_text(json.dumps([_beat(1, "Anna reads.", framing="Close-up")]), encoding="utf-8")
    bible_path.write_text(json.dumps(_bible()), encoding="utf-8")
    assert main(["--beats", str(beats_path), "--bible", str(bible_path), "--out", str(beats_path)]) == 2
    out, rep = tmp_path / "out.json", tmp_path / "report.json"
    assert main(["--beats", str(beats_path), "--bible", str(bible_path), "--out", str(out),
                 "--report", str(rep)]) == 0
    assert len(json.loads(out.read_text(encoding="utf-8"))) == 2
    assert json.loads(rep.read_text(encoding="utf-8"))["added"][0]["class"] == "establish"
    assert "shots 1 -> 2" in capsys.readouterr().out


def test_loosened_framings_never_make_a_jump_cut_on_the_same_person():
    beats = [_beat(1, "Anna enters.", framing="Wide Shot"), _beat(2, "Anna sits.", framing="Medium Shot")]
    beats += [_beat(i, f"Anna reads page {i}.", framing="Close-up") for i in range(3, 8)]
    report = run_director_pass(beats, _bible(), DirectorPassConfig(fill_gaps=False))
    framings = [b["framing"] for b in report["beats"]]
    assert framings[2] != "Medium Shot", "B3 sits next to a Medium Shot of the same person"
    assert all(a != b for a, b in zip(framings, framings[1:]))
    assert "JUMP_CUT" not in {f["code"] for f in report["findings_after"]}
    assert "JUMP_CUT" in {f["code"] for f in validate(
        [_beat(1, "Anna sits.", framing="Medium Shot"), _beat(2, "Anna reads.", framing="Medium Shot")], _bible())}


def test_arrival_fill_keeps_the_anchor_time_of_day_and_frames_the_arriver_alone():
    # AP1 S505__dp_arrival1: the fill had no lighting_mood, so the compiler used the location's two-condition mood
    # ("flat overcast daylight; warm porch bulb at night") and the take came out in daylight between night shots;
    # "stops a few steps from the others" with only the arriver in frame made the model invent an extra person.
    bible = _bible()
    bible["locations"][0]["lighting_mood"] = "flat overcast daylight; warm porch bulb at night"
    beats = [
        _beat(1, "Anna waits at the counter.", framing="Wide Shot", lighting_mood="warm porch bulb at night"),
        _beat(2, "The clerk slides a form across.", chars=("CHAR_ANNA", "CHAR_CLERK"),
              lighting_mood="warm porch bulb at night", color_mood="amber night"),
    ]
    report = run_director_pass(beats, bible)
    arrival = [b for b in report["beats"] if (b.get("director_pass") or {}).get("class") == "arrival"]
    assert len(arrival) == 1
    assert arrival[0]["lighting_mood"] == "warm porch bulb at night"
    assert arrival[0]["color_mood"] == "amber night"
    assert "the others" not in arrival[0]["action_summary"]
    assert "alone" in arrival[0]["action_summary"]

