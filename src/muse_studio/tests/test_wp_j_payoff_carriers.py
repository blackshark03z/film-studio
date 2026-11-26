"""WP-J: payoff carriers (must_show plant_beat / payoff_beat / carrier_shot) in the preprod review. Offline."""

from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_preprod_review import _beat_mini, _bible_mini, _classes


def _payoff_bible(**row):
    bible = _bible_mini()
    bible["must_show"] = [{"what": "Andre shoves a rope", "chapter_id": "CH01", **row}]
    return bible


def _beats_ps():
    return [_beat_mini("B01", action_summary="Andre shoves a rope hard."),
            _beat_mini("B02", action_summary="Bryce answers."),
            _beat_mini("B03", action_summary="Andre shoves a rope again.")]


def _payoff(found):
    return [f for f in found if f["class"] == "PAYOFF_NO_PLANT"]


def test_payoff_without_a_shown_plant_warns_when_the_flag_is_on():
    bible = _payoff_bible(plant_beat="B03", payoff_beat="B01")       # plant comes AFTER the payoff
    bible["world_rules"] = {"payoff_v1": True}
    rows = _payoff(rv.code_checks(_beats_ps(), bible))
    assert len(rows) == 1 and rows[0]["severity"] == "WARN" and rows[0]["beat_id"] == "B01"


def test_payoff_check_covers_unknown_plant_and_unknown_carrier_shot():
    bible = _payoff_bible(plant_beat="B99", payoff_beat="B03")
    bible["world_rules"] = {"payoff_v1": True}
    assert len(_payoff(rv.code_checks(_beats_ps(), bible))) == 1
    bible = _payoff_bible(plant_beat="B01", payoff_beat="B03", carrier_shot="SH_NOPE")
    bible["world_rules"] = {"payoff_v1": True}
    manifest = {"shots": [{"shot_id": "SH_1", "beat_id": "B01"}]}
    assert len(_payoff(rv.code_checks(_beats_ps(), bible, manifest))) == 1


def test_a_plant_shown_before_the_payoff_is_clean():
    bible = _payoff_bible(plant_beat="B01", payoff_beat="B03", carrier_shot="SH_1")
    bible["world_rules"] = {"payoff_v1": True}
    manifest = {"shots": [{"shot_id": "SH_1", "beat_id": "B01"}, {"shot_id": "SH_3", "beat_id": "B03"}]}
    assert not _payoff(rv.code_checks(_beats_ps(), bible, manifest))


def test_payoff_check_is_off_by_default_and_a_missing_field_means_no_check():
    bad = _payoff_bible(plant_beat="B03", payoff_beat="B01")
    assert not _payoff(rv.code_checks(_beats_ps(), bad))                      # no flag
    bad["world_rules"] = {"payoff_v1": "true"}                                # only JSON true turns it on
    assert not _payoff(rv.code_checks(_beats_ps(), bad))
    for row in ({"payoff_beat": "B01"}, {"plant_beat": "B03"}, {}):          # a missing field: nothing to check
        bible = _payoff_bible(**row)
        bible["world_rules"] = {"payoff_v1": True}
        assert not _payoff(rv.code_checks(_beats_ps(), bible))
    assert "MUST_SHOW_UNSHOWN" not in _classes(rv.code_checks(_beats_ps(), _payoff_bible()))


def test_a_carrier_shot_of_another_beat_does_not_show_the_plant():
    bible = _payoff_bible(plant_beat="B01", payoff_beat="B03", carrier_shot="SH_2")
    bible["world_rules"] = {"payoff_v1": True}
    manifest = {"shots": [{"shot_id": "SH_1", "beat_id": "B01"}, {"shot_id": "SH_2", "beat_id": "B02"}]}
    assert len(_payoff(rv.code_checks(_beats_ps(), bible, manifest))) == 1
    manifest["shots"][1]["beat_id"] = "B01__b"      # a split shot of the plant beat counts
    assert not _payoff(rv.code_checks(_beats_ps(), bible, manifest))
