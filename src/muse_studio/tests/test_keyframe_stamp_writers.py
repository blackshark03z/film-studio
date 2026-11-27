"""L71 writers: the keyframe composer / pool stamp the key a shot-id still was drawn under (keyframe_bindings.stamp)."""
from __future__ import annotations

from pathlib import Path

from muse_studio.core import keyframe_bindings as kfb
from muse_studio.core.keyframe_composer import KeyframeComposer as KC


def _manifest():
    return {"shots": [
        {"shot_id": "S1", "keyframe_key": "K1"},
        {"shot_id": "S2", "keyframe_key": "K1"},    # same key as S1 (shared still), bound by shot id to another file
        {"shot_id": "S3", "keyframe_key": "K3"},    # key is not drawn here
        {"shot_id": "S4"},                           # no key
    ]}


def test_a_shot_id_bound_to_the_drawn_still_is_stamped_with_the_key(tmp_path):
    dest = tmp_path / "assets" / "keyframes" / "K1.png"
    index = {"K1": str(dest), "S1": str(dest), "S2": str(tmp_path / "other.png")}
    assert KC.stamp_shot_bindings(tmp_path, _manifest(), "K1", dest, index) == ["S1"]
    rec = kfb.load(tmp_path)
    assert rec == {"S1": {"keyframe_key": "K1", "still": str(dest)}}
    assert kfb.status(rec["S1"], index["S1"], "K1") == "current"
    assert kfb.status(rec["S1"], index["S1"], "K1b") == "stale"        # the key moved on: the binding is stale


def test_a_still_drawn_under_the_shot_id_itself_is_stamped(tmp_path):
    dest = tmp_path / "S3.png"
    assert KC.stamp_shot_bindings(tmp_path, {"shots": [{"shot_id": "S3", "keyframe_key": "S3"}]}, "S3", dest,
                                  {"S3": str(dest)}) == ["S3"]
    assert kfb.load(tmp_path)["S3"]["keyframe_key"] == "S3"


def test_nothing_bound_writes_nothing(tmp_path):
    dest = tmp_path / "K3.png"
    assert KC.stamp_shot_bindings(tmp_path, _manifest(), "K3", dest, {"K3": str(dest)}) == []
    assert not (Path(tmp_path) / "assets" / "keyframes" / kfb.SIDECAR).exists()    # legacy behaviour: no sidecar
