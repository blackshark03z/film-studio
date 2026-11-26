"""WP-D: character kind (human / animal / extra), animal pairs never face away, per-scene axis (world_rules.scene_axis_v1)."""
from muse_studio.core import blocking, preprod_axis as ax
from muse_studio.core.film_qc_engine import FilmQCEngine
from studio_face.characters import character_kind, is_animal

LEFT, RIGHT = "looking screen-left", "looking screen-right"


def _c(cid, name, gaze=None, **extra):
    c = {"id": cid, "name": name}
    if gaze:
        c["axis_gaze"] = gaze
    c.update(extra)
    return c


ANDRE, BRYCE = _c("CHAR_ANDRE", "Andre", LEFT), _c("CHAR_BRYCE", "Bryce", RIGHT)


def _findings(chars, present, shot_extra=None):
    shot = {"is_multi_person": True, "characters_present": list(present), **(shot_extra or {})}
    return FilmQCEngine._pair_facing_findings("S01", shot, {"characters": chars})


# ---- character kind ----
def test_kind_defaults_from_is_animal_and_explicit_kind_wins():
    assert character_kind(_c("CHAR_ANDRE", "Andre")) == "human"
    assert character_kind(_c("CHAR_DOG", "Rex")) == "animal"
    assert character_kind(_c("CHAR_CROWD", "Crowd", kind="extra")) == "extra"
    assert character_kind(_c("CHAR_DOG", "Rex", kind="Human")) == "human"        # explicit, case-insensitive
    assert character_kind(_c("CHAR_BIRDIE", "Birdie", kind="animal")) == "animal"
    assert character_kind(_c("CHAR_X", "X", kind="robot")) == "human"            # unknown value ignored
    assert is_animal(_c("CHAR_BIRDIE", "Birdie", kind="animal")) is True
    assert is_animal(_c("CHAR_DOG", "Rex", kind="human")) is False
    assert is_animal(_c("CHAR_DOG", "Rex")) is True                              # no kind: unchanged


# ---- animal / extra skip ----
def test_human_vs_animal_pair_is_never_faces_away():
    dog = _c("CHAR_DOG", "Rex", LEFT)
    assert ax.pair_faces_away(ANDRE, dog) is False
    assert ax.pair_faces_away(dog, ANDRE) is False
    assert _findings([_c("CHAR_ANDRE", "Andre", LEFT), dog], ["CHAR_ANDRE", "CHAR_DOG"]) == []
    assert _findings([dog, _c("CHAR_ANDRE", "Andre", LEFT)], ["CHAR_DOG", "CHAR_ANDRE"]) == []


def test_human_vs_extra_pair_is_skipped():
    crowd = _c("CHAR_CROWD", "Crowd", LEFT, kind="extra")
    assert ax.pair_faces_away(_c("CHAR_ANDRE", "Andre", LEFT), crowd) is False


def test_human_pair_facing_away_is_still_hard():
    a, b = _c("CHAR_ANDRE", "Andre", LEFT), _c("CHAR_BRYCE", "Bryce", LEFT)     # both look left
    out = _findings([a, b], ["CHAR_ANDRE", "CHAR_BRYCE"])
    assert len(out) == 1 and out[0]["severity"] == "HARD" and out[0]["error"].startswith("PAIR_FACES_AWAY")
    assert ax.pair_faces_away(*ax.pair_placement(a, b)) is True
    assert _findings([ANDRE, BRYCE], ["CHAR_ANDRE", "CHAR_BRYCE"]) == []         # facing each other: clean


def test_explicit_human_kind_on_an_animal_looking_name_keeps_the_check():
    a, b = _c("CHAR_ANDRE", "Andre", LEFT), _c("CHAR_PUPPY", "Pup", LEFT, kind="human")
    assert ax.pair_faces_away(*ax.pair_placement(a, b)) is True


# ---- per-scene axis ----
def test_flag_is_json_true_only():
    assert ax.scene_axis_enabled({"world_rules": {"scene_axis_v1": True}}) is True
    for off in ({}, {"world_rules": {}}, {"world_rules": {"scene_axis_v1": "true"}},
                {"world_rules": {"scene_axis_v1": 1}}, None):
        assert ax.scene_axis_enabled(off) is False


def _marks(a, b):
    return {"CHAR_ANDRE": {"side": a, "depth": "front"}, "CHAR_BRYCE": {"side": b, "depth": "front"}}


def test_scene_marks_override_the_film_wide_axis_per_scene():
    # film-wide: Andre looks left (stands right), Bryce looks right (stands left) = a clean pair.
    assert ax.pair_faces_away(*ax.pair_placement(ANDRE, BRYCE)) is False
    # scene 1 keeps that side; scene 2 reverses sides: still a facing pair, no false finding.
    for marks in (_marks("right", "left"), _marks("left", "right")):
        left, right, away = ax.scene_pair_faces_away(ANDRE, BRYCE, marks)
        assert away is False
    left1, _, _ = ax.scene_pair_faces_away(ANDRE, BRYCE, _marks("right", "left"))
    left2, _, _ = ax.scene_pair_faces_away(ANDRE, BRYCE, _marks("left", "right"))
    assert (left1["id"], left2["id"]) == ("CHAR_BRYCE", "CHAR_ANDRE")            # opposite sides per scene
    # both on the same side in one scene cannot face each other -> flagged for that scene only.
    assert ax.scene_pair_faces_away(ANDRE, BRYCE, _marks("left", "left"))[2] is True
    assert ax.scene_pair_faces_away(ANDRE, BRYCE, _marks("right", "left"))[2] is False


def test_scene_axis_clears_a_film_wide_false_positive():
    # the film-wide gazes are wrong for this scene (both look left) but the blocking marks put them on opposite sides
    a, b = _c("CHAR_ANDRE", "Andre", LEFT), _c("CHAR_BRYCE", "Bryce", LEFT)
    assert ax.pair_faces_away(*ax.pair_placement(a, b)) is True
    assert ax.scene_pair_faces_away(a, b, _marks("left", "right"))[2] is False


def test_scene_pair_falls_back_to_film_wide_without_both_marks():
    a, b = _c("CHAR_ANDRE", "Andre", LEFT), _c("CHAR_BRYCE", "Bryce", LEFT)
    assert ax.scene_pair_faces_away(a, b, None)[2] is True
    assert ax.scene_pair_faces_away(a, b, {"CHAR_ANDRE": {"side": "left"}})[2] is True       # only one mark: not mixed
    assert ax.scene_pair_faces_away(a, b, {"CHAR_ANDRE": {"side": "up"}, "CHAR_BRYCE": {"side": "left"}})[2] is True
    assert ax.scene_pair_faces_away(ANDRE, BRYCE, None)[2] is False


def test_scene_pair_with_an_animal_is_never_away():
    dog = _c("CHAR_DOG", "Rex", LEFT)
    assert ax.scene_pair_faces_away(ANDRE, dog, _marks("left", "left"))[2] is False


def test_scene_pair_reads_real_blocking_marks_of_two_scenes():
    bible = {"characters": [ANDRE, BRYCE], "locations": [{"id": "L1", "name": "Yard"}],
             "scene_blocking": {"SC1": {"marks": {"CHAR_ANDRE": {"side": "right"}, "CHAR_BRYCE": {"side": "left"}}},
                                "SC2": {"marks": {"CHAR_ANDRE": {"side": "left"}, "CHAR_BRYCE": {"side": "right"}}}}}
    beats = [{"beat_id": "B1", "scene_id": "SC1", "location": "L1", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"]},
             {"beat_id": "B2", "scene_id": "SC2", "location": "L1", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"]}]
    st = blocking.resolve(bible, beats)
    res = [ax.scene_pair_faces_away(ANDRE, BRYCE, s["marks"]) for s in st]
    assert [r[2] for r in res] == [False, False]
    assert [r[0]["id"] for r in res] == ["CHAR_BRYCE", "CHAR_ANDRE"]


def test_flag_off_findings_unchanged_for_human_pairs():
    away = [_c("CHAR_ANDRE", "Andre", RIGHT), _c("CHAR_BRYCE", "Bryce", RIGHT)]
    assert ax.scene_axis_enabled({"characters": away}) is False
    assert len(_findings(away, ["CHAR_ANDRE", "CHAR_BRYCE"])) == 1
