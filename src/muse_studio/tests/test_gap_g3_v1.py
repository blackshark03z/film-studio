"""WP G3 (gap_g3_v1, default OFF): chapter charge (F03), object-only prop sheets / grey anchor (N13), face-free insert
gaze/lips (insert-face), voice pin limits (F12). Flag OFF = byte-identical output."""
import dataclasses
import json
from pathlib import Path

from PIL import Image

from muse_studio.core import causal_state as cs
from muse_studio.core import ref_pack
from muse_studio.core.batch_packager import ShotItem
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

LOOK = ("A 42-year-old American man with deep dark-brown skin, broad-shouldered, weathered calm face, short black hair, "
        "steady dark eyes, wearing a faded flannel shirt")
CURVE = [{"chapter_id": "CH01", "note": "quiet arrival", "charge": 0.1},
         {"chapter_id": "CH02", "note": "the confrontation"},
         {"chapter_id": "CH03", "note": "an ordinary day"}]


def _bible(on, extra_chars=()):
    chars = [{"id": "CHAR_A", "name": "Andre", "anchor_image": "andre.png", "look_verbatim": LOOK,
              "voice_profile": "low warm baritone", "axis_gaze": "looking screen-left",
              "anchor_setting": "a busy cafe interior"}] + list(extra_chars)
    return {"project_title": "g3", "characters": chars,
            "locations": [{"id": "SHED", "name": "Shed", "look_verbatim": "a dim wooden shed"}],
            "props_ledger": [],
            "world_rules": ({"gap_g3_v1": True} if on is True else {"gap_g3_v1": False} if on is False else {})}


def _beat(bid, ch, **kw):
    b = {"beat_id": bid, "chapter_id": ch, "location": "SHED", "characters_present": ["CHAR_A"],
         "action_summary": "Andre waits by the trunk."}
    b.update(kw)
    return b


def _compile(tmp_path, on, beats, proj_curve=CURVE, extra_chars=()):
    proj = tmp_path / "proj"
    anchors = proj / "assets" / "anchors"
    anchors.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 36), (90, 70, 50)).save(anchors / "andre.png")
    if proj_curve is not None:
        (proj / "treatment.md").write_text(
            "# Treatment\n```json\n" + json.dumps({"emotional_curve": proj_curve}) + "\n```\n", encoding="utf-8")
    out = ScreenplayCompiler.compile_shots(_bible(on, extra_chars), beats, anchors_dir=anchors, treatment_dir=proj,
                                           long_shots=True, request_10s=True)
    return out, {s["beat_id"]: s for s in out["shots"]}


# ---------------------------------------------------------------------------------------------- F03 charge
def test_chapter_charge_reads_numbers_and_words_and_skips_unknown():
    charge = cs.chapter_charge({"emotional_curve": CURVE + [{"chapter_id": "CH04", "intensity": 8},
                                                            {"chapter_id": "CH05", "charge": 55}]})
    assert charge == {"CH01": 0.1, "CH02": 0.8, "CH04": 0.8, "CH05": 0.55}   # CH03: no signal, absent
    assert [cs.charge_band(charge.get(c)) for c in ("CH01", "CH02", "CH05", "CH03")] == ["low", "high", "mid", ""]


def test_chapter_charge_reads_a_markdown_curve():
    text = "## Emotional Curve\n- CH01 quiet, tender opening\n- CH02 the breaking point\n```\nCH03 tense\n```\n"
    assert cs.chapter_charge({}, text) == {"CH01": 0.2, "CH02": 1.0}


def test_read_charge_peak_only_without_a_climax_row(tmp_path):
    def write(curve):
        body = "```json\n" + json.dumps({"emotional_curve": curve}) + "\n```"
        (tmp_path / "treatment.md").write_text(body, encoding="utf-8")
    write([{"chapter_id": "CH01", "charge": 0.2}, {"chapter_id": "CH02", "charge": 0.9}])
    assert cs.read_charge(tmp_path) == {"charge": {"CH01": 0.2, "CH02": 0.9}, "peak": ["CH02"]}
    write([{"chapter_id": "CH01", "charge": 0.2}, {"chapter_id": "CH02", "charge": 0.5}])
    assert cs.read_charge(tmp_path)["peak"] == []   # below 0.8: no peak
    write([{"chapter_id": "CH01", "charge": 0.2}, {"chapter_id": "CH02", "note": "climax", "charge": 0.9}])
    assert cs.read_charge(tmp_path)["peak"] == []   # the treatment's own climax wins


def _charge_beats():
    return [_beat("B1", "CH01"), _beat("B2", "CH01", framing="Wide Shot"),
            _beat("B3", "CH02"), _beat("B4", "CH02", framing="Close-up"),
            _beat("B5", "CH03")]


def test_charge_sets_default_size_and_hold_and_authored_values_win(tmp_path):
    _, on = _compile(tmp_path / "on", True, _charge_beats())
    _, off = _compile(tmp_path / "off", None, _charge_beats())
    assert on["B1"]["framing"] == "Medium Wide Shot" and off["B1"]["framing"] == "Medium Shot"   # low charge
    assert on["B3"]["framing"] == "Medium Close-up"                                               # high charge
    assert on["B2"]["framing"] == "Wide Shot" and on["B4"]["framing"] == "Close-up"              # authored wins
    assert on["B5"]["framing"] == "Medium Shot"                                                   # no charge: untouched
    assert off["B1"]["target_trim_duration_s"] == off["B3"]["target_trim_duration_s"] == 8.0
    assert on["B1"]["target_trim_duration_s"] == 8.5     # low charge: breathes
    assert on["B3"]["target_trim_duration_s"] == 6.5     # high charge: tighter
    assert on["B5"]["target_trim_duration_s"] == 8.0
    assert on["B4"]["target_trim_duration_s"] == off["B4"]["target_trim_duration_s"]   # short use (close-up) untouched


def test_an_authored_trim_is_not_moved_by_the_charge(tmp_path):
    _, on = _compile(tmp_path, True, [_beat("B3", "CH02", target_trim_duration_s=8.0, duration_s=10)])
    assert on["B3"]["target_trim_duration_s"] == 8.0


def test_the_curve_peak_makes_its_close_up_the_climax(tmp_path):
    curve = [{"chapter_id": "CH01", "charge": 0.2}, {"chapter_id": "CH02", "charge": 0.95}]
    beats = [_beat("B1", "CH01", framing="Close-up"), _beat("B2", "CH02", framing="Close-up"),
             _beat("B3", "CH02", framing="Wide Shot")]
    _, on = _compile(tmp_path / "on", True, beats, curve)
    _, off = _compile(tmp_path / "off", None, beats, curve)
    assert [on[b]["is_climax_closeup"] for b in ("B1", "B2", "B3")] == [False, True, False]
    assert not any(s["is_climax_closeup"] for s in off.values())


def test_size_mismatch_warns_only_with_the_flag(tmp_path):
    beats = [_beat("B1", "CH01", framing="Extreme Close-up"), _beat("B2", "CH02", framing="Wide Shot")]
    out_on, _ = _compile(tmp_path / "on", True, beats)
    out_off, _ = _compile(tmp_path / "off", None, beats)
    w_on = [w for w in out_on["coverage_warnings"] if w.startswith("CHARGE_SIZE_MISMATCH")]
    assert len(w_on) == 2 and "CH01" in w_on[0] and "CH02" in w_on[1]
    assert not [w for w in out_off["coverage_warnings"] if "CHARGE" in w]


def test_flag_false_is_byte_identical_to_absent(tmp_path):
    a, _ = _compile(tmp_path, False, _charge_beats())
    b, _ = _compile(tmp_path, None, _charge_beats())
    drop = lambda o: json.dumps([{k: v for k, v in s.items() if k != "compiled_prompt_hash"} for s in o["shots"]],
                                sort_keys=True, default=str)
    assert drop(a) == drop(b)
    assert a["coverage_warnings"] == b["coverage_warnings"]


# --------------------------------------------------------------------------------------------- N13 prop / anchor
def test_prop_sheet_prompt_is_object_only_with_the_flag(tmp_path):
    prop = {"id": "PROP_MUG", "name": "Mug", "description": "white enamel mug with a chipped rim, on the kitchen counter"}
    strict = ref_pack._prop_prompt(prop, strict=True)
    assert "kitchen" not in strict and "counter" not in strict
    assert "white enamel mug" in strict and "chipped rim" in strict and "no room, interior" in strict
    assert "kitchen counter" in ref_pack._prop_prompt(prop)   # flag OFF: unchanged text
    bible = {"props_ledger": [dict(prop, state_tracking={"B1": "on shelf", "B2": "in hand"})]}
    off = list(ref_pack.prop_slots(bible, tmp_path))[0][3]
    on = list(ref_pack.prop_slots(dict(bible, world_rules={"gap_g3_v1": True}), tmp_path))[0][3]
    assert off == ref_pack._prop_prompt(bible["props_ledger"][0]) and on == strict


def test_character_anchor_has_a_grey_ground_with_the_flag(tmp_path):
    on = KeyframeComposer.plan_missing_character_anchors(_bible(True), tmp_path)[0].prompt
    off = KeyframeComposer.plan_missing_character_anchors(_bible(None), tmp_path)[0].prompt
    assert "busy cafe interior" in off
    assert "busy cafe" not in on and "plain mid-grey seamless backdrop" in on


def test_prop_ground_check_passes_plain_grey_and_fails_a_room_edge(tmp_path):
    plain = tmp_path / "plain.png"
    Image.new("RGB", (320, 180), (128, 128, 128)).save(plain)
    ok, m = ref_pack.prop_ground_check(plain)
    assert ok and m["ring_std"] == 0
    room = Image.new("RGB", (320, 180), (128, 128, 128))
    for x in range(0, 320, 8):   # a striped wall / window edge down the sides and top
        for y in range(0, 180):
            room.putpixel((x, y), (30, 30, 30))
    room_p = tmp_path / "room.png"
    room.save(room_p)
    assert ref_pack.prop_ground_check(room_p)[0] is False


# --------------------------------------------------------------------------------------------- insert-face
HANDS = {"framing": "Extreme Close-up", "lead_face_required": False,
         "action_summary": "Andre's fingers close around the brass key."}


def test_a_face_free_insert_has_no_gaze_or_lips_text_with_the_flag(tmp_path):
    _, on = _compile(tmp_path / "on", True, [_beat("B1", "CH01", **HANDS)], None)
    _, off = _compile(tmp_path / "off", None, [_beat("B1", "CH01", **HANDS)], None)
    p_on, p_off = on["B1"]["compiled_prompt"], off["B1"]["compiled_prompt"]
    for text in ("lips", "Lips", "gaze", "looking screen", "steady dark eyes", "facial emotion"):
        assert text not in p_on, text
    assert "skin" in p_on and "flannel" in p_on
    assert "Lips remain completely closed" in p_off and "looking screen-left" in p_off   # OFF: today's text


def test_face_required_and_by_design_off_face_prompts_are_unchanged_by_the_flag(tmp_path):
    beats = [_beat("B1", "CH01", framing="Close-up", lead_face_required=True),
             _beat("B2", "CH01", framing="Medium Shot", lead_face_required=False,
                   framing_gate={"classes": ["PROFILE_SIDE_ON"]}, action_summary="Andre stands in profile."),
             _beat("B3", "CH01", framing="Close-up", lead_face_required=False, action_summary="Andre's eyes close.")]
    _, on = _compile(tmp_path / "on", True, beats, None)
    _, off = _compile(tmp_path / "off", None, beats, None)
    for bid in ("B1", "B2", "B3"):
        assert on[bid]["compiled_prompt"] == off[bid]["compiled_prompt"], bid


# --------------------------------------------------------------------------------------------- F12 voice pin
def _talk(bid, speaker, line="I will wait here."):
    return _beat(bid, "CH01", speaker=speaker, dialogue=line, framing="Close-up")


def test_voice_pin_warnings():
    chars = [{"id": "CHAR_A", "name": "Andre", "voice_profile": "Low Warm baritone"},
             {"id": "CHAR_B", "name": "Bea", "voice_profile": "low  warm baritone"},
             {"id": "CHAR_C", "name": "Cy"}, {"id": "CHAR_D", "name": "Dee", "voice_profile": "bright alto"}]
    beats = [_talk("B1", "Andre"), _talk("B2", "CHAR_B"), _talk("B3", "Cy"), _talk("B4", "Andre"),
             _beat("B5", "CH01", speaker="Dee")]   # Dee has no dialogue: no warning
    out = ScreenplayCompiler.voice_pin_warnings(beats, chars)
    assert [w.split(":")[0] for w in out] == [
        "VOICE_PIN_UNSUPPORTED (CHAR_A)", "VOICE_PIN_UNSUPPORTED (CHAR_B)", "VOICE_PROFILE_SHARED (CHAR_A,CHAR_B)",
        "VOICE_PIN_UNSUPPORTED (CHAR_C)", "VOICE_PROFILE_MISSING (CHAR_C)"]


def test_voice_warnings_reach_the_manifest_only_with_the_flag(tmp_path):
    beats = [_talk("B1", "Andre")]
    on, _ = _compile(tmp_path / "on", True, beats, None)
    off, _ = _compile(tmp_path / "off", None, beats, None)
    assert any(w.startswith("VOICE_PIN_UNSUPPORTED (CHAR_A)") for w in on["coverage_warnings"])
    assert not [w for w in off["coverage_warnings"] if w.startswith("VOICE_")]


def test_muse_has_no_audio_reference_channel():
    """The provider-limit claim of F12: nothing in a Muse shot request carries a voice sample. If this fails, Muse gained
    an audio reference: revisit docs/production/WP_G3_DESIGN.md (F12)."""
    names = {f.name for f in dataclasses.fields(ShotItem)}
    assert not [n for n in names if "voice" in n or "audio_ref" in n or n.endswith("_audio_path")], names
    data = json.loads(Path(__file__).parents[2].joinpath(
        "film_pipeline/providers/registry/boundary/muse.json").read_text(encoding="utf-8"))
    assert data["fields"]["audio_reference"]["value"] is False
