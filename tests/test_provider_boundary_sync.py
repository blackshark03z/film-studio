"""Guard (c) of docs/production/PROVIDER_BOUNDARY.md section 6: duplicate pairs from section 4 stay in sync.

Cheap pins only. When a move (M...) removes the duplicate, delete its pin here. Already pinned elsewhere:
D1 (tests/test_astra_post_merge_review.py:432-444), D12 (same file :385), D5 size ladder
(src/muse_studio/tests/test_take_drift_gate_v1.py:152).
"""
from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any, List

from film_pipeline.production import interaction
from muse_studio.core import addressee

ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=None)
def _tree(rel: str) -> ast.Module:
    return ast.parse((ROOT / rel).read_text(encoding="utf-8-sig"), filename=rel)


def _const(rel: str, name: str, cls: str | None = None) -> Any:
    body: List[ast.stmt] = _tree(rel).body
    if cls is not None:
        body = next(n for n in body if isinstance(n, ast.ClassDef) and n.name == cls).body
    for node in body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{rel}: no literal assignment {name}")


def test_d4_self_sentence_same() -> None:
    """D4: Muse addressee.gaze_line ported the AFP SELF sentence; a speaker talking to nobody reads the same."""
    muse = addressee.gaze_line("CHAR_ANN", "SELF", None, {"CHAR_ANN": "Ann"})
    pre = NS(scenes={"S1": NS(axis=NS(sides={}), location="L1")}, characters={}, locations={},
             preflight=NS(listener_unplaced_scenes=[], clear_eyeline_scenes=[], object_gaze_neutral_eyeline=False))
    decl = NS(scene_id="S1", generation_id="G1", subject="Ann", visible=["Ann"], dialogue=[1],
              addressees={1: ["SELF"]}, listener_anchors={}, gaze_target=None)
    afp = interaction.placement_sentences(pre, decl, {1: "Ann"})
    assert afp == [muse] == ["Ann speaks aloud to no one in particular."]


def _detector_calls(rel: str) -> List[str]:
    """ast dumps of every cv2.FaceDetectorYN.create / cv2.FaceRecognizerSF.create call."""
    out = []
    for node in ast.walk(_tree(rel)):
        f = getattr(node, "func", None)
        if (isinstance(node, ast.Call) and isinstance(f, ast.Attribute) and f.attr == "create"
                and getattr(f.value, "attr", None) in ("FaceDetectorYN", "FaceRecognizerSF")):
            out.append(f"{f.value.attr}:{ast.dump(ast.Tuple(elts=list(node.args), ctx=ast.Load()))}")
    return out


def test_d5_face_detector_args_same() -> None:
    """D5: drama/autoqc keeps a verbatim copy of the studio_face face backend; same models, same detector args."""
    shared, afp = "src/studio_face/backend.py", "src/film_pipeline/drama/autoqc.py"
    calls = _detector_calls(shared)
    assert len(calls) == 2 and calls == _detector_calls(afp)
    for name in ("YUNET_FILE", "SFACE_FILE"):
        assert _const(shared, name) == _const(afp, name)


def test_d10_batch_caps_same() -> None:
    """D10: the Muse 6-video / 4-still batch caps are written three times; they must agree."""
    bp, lp, ppe = ("src/muse_studio/core/batch_packager.py", "src/muse_studio/core/lane_producer.py",
                   "src/muse_studio/core/parallel_pool_engine.py")
    assert (_const(bp, "MAX_BATCH_SIZE", "BatchPackager") == _const(lp, "VIDEO_SLOTS_MAX")
            == _const(ppe, "VIDEO_BATCH_SIZE"))
    assert (_const(bp, "MAX_KEYFRAME_BATCH_SIZE", "BatchPackager") == _const(lp, "STILLS_SLOTS_MAX")
            == _const(ppe, "KEYFRAME_BATCH_SIZE"))
