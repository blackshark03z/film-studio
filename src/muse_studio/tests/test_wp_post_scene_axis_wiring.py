"""POST stream: world_rules.scene_axis_v1 reaches FilmQCEngine._pair_facing_findings (per-shot blocking marks)."""
from muse_studio.core.film_qc_engine import FilmQCEngine

LEFT, RIGHT = "looking screen-left", "looking screen-right"


def _char(cid, gaze):
    return {"id": cid, "name": cid.title(), "axis_gaze": gaze}


def _bible(a_gaze, b_gaze, scene_axis=None):
    bible = {"characters": [_char("CHAR_ANDRE", a_gaze), _char("CHAR_BRYCE", b_gaze)]}
    if scene_axis is not None:
        bible["world_rules"] = {"scene_axis_v1": scene_axis}
    return bible


def _shot(marks=None):
    shot = {"is_multi_person": True, "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"]}
    if marks is not None:
        shot["blocking"] = {"marks": marks}
    return shot


def _marks(a, b):
    return {"CHAR_ANDRE": {"side": a}, "CHAR_BRYCE": {"side": b}}


def _run(shot, bible):
    return FilmQCEngine._pair_facing_findings("S01", shot, bible)


def test_flag_off_ignores_the_marks_and_keeps_the_film_wide_finding():
    bible = _bible(LEFT, LEFT)                                   # both look left: faces away film-wide
    out = _run(_shot(_marks("left", "right")), bible)            # the scene marks would clear it, but the flag is off
    assert len(out) == 1 and out[0]["error"].startswith("PAIR_FACES_AWAY")
    assert len(_run(_shot(_marks("left", "right")), _bible(LEFT, LEFT, scene_axis="true"))) == 1   # not JSON true = off
    assert _run(_shot(_marks("left", "left")), _bible(LEFT, RIGHT)) == []                          # flag off: marks unused


def test_flag_on_uses_the_scene_marks():
    away_wide = _bible(LEFT, LEFT, scene_axis=True)
    assert _run(_shot(_marks("left", "right")), away_wide) == []          # marks put them on opposite sides: clean
    clean_wide = _bible(LEFT, RIGHT, scene_axis=True)
    out = _run(_shot(_marks("left", "left")), clean_wide)                 # same side in this scene: cannot face each other
    assert len(out) == 1 and out[0]["severity"] == "HARD" and out[0]["error"].startswith("PAIR_FACES_AWAY")


def test_flag_on_without_marks_falls_back_to_the_film_wide_axis():
    assert len(_run(_shot(), _bible(LEFT, LEFT, scene_axis=True))) == 1
    assert _run(_shot(), _bible(LEFT, RIGHT, scene_axis=True)) == []
    assert len(_run(_shot({"CHAR_ANDRE": {"side": "left"}}), _bible(LEFT, LEFT, scene_axis=True))) == 1   # one mark only
