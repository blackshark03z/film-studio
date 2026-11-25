"""Scratch film project + planner dump shared by the ref-pack-v2 tests and the flag-OFF golden generator.

Nothing here touches real state: every project lives under a caller-supplied tmp dir, images are small noise PNGs.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from PIL import Image

W_PLAIN = "a faded flannel shirt and jeans"
W_SUIT = "a charcoal suit with a loosened tie"


def png(path: Path, seed: int = 1) -> Path:
    """A 16:9 image that passes ``KeyframeComposer.verify_keyframe_image``."""
    rng = np.random.default_rng(seed)
    arr = rng.integers(60, 200, size=(180, 320, 3), dtype=np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, "RGB").save(path, "PNG")
    return path


def bible(extra_rules: Dict[str, Any] | None = None) -> Dict[str, Any]:
    rules: Dict[str, Any] = {"visual_style": "illustrated storybook style"}
    rules.update(extra_rules or {})
    return {
        "world_rules": rules,
        "characters": [
            {"id": "CHAR_ANDRE", "name": "Andre", "anchor_image": "CHAR_ANDRE.png", "look_verbatim": "a broad man of 42",
             "axis_gaze": "looking screen-left",
             "wardrobe_by_chapter": {"CH01": W_PLAIN, "CH02": W_SUIT, "CH03": W_SUIT}},
            {"id": "CHAR_BRYCE", "name": "Bryce", "anchor_image": "CHAR_BRYCE.png", "look_verbatim": "a lean man of 30",
             "axis_gaze": "looking screen-right", "wardrobe_by_chapter": {"CH01": "a black gi"}},
            {"id": "CHAR_CLEO", "name": "Cleo", "anchor_image": "CHAR_CLEO.png", "look_verbatim": "a girl of 9",
             "axis_gaze": "looking screen-right"},
            {"id": "CHAR_DOG", "name": "Rex dog", "anchor_image": "CHAR_DOG.png", "look_verbatim": "a brown dog"},
        ],
        "locations": [
            {"id": "LOC_ARENA", "name": "Arena", "look_verbatim": "a converted barn arena",
             "set_facts": ["a blue mat in the centre", "bleachers on the left"], "lighting_mood": "hard white rig light"},
            {"id": "LOC_SHED", "name": "Shed", "look_verbatim": "a dusty tool shed"},
        ],
        "props_ledger": [
            {"id": "PROP_TOWEL", "name": "white towel", "description": "A plain white cotton towel", "keywords": ["towel"],
             "state_tracking": {"B1": "on Andre's right shoulder", "B2": "gripped by Bryce, ripped off", "B3": "gone, in the crowd"}},
            {"id": "PROP_TRUNK", "name": "metal trunk", "description": "An olive-green metal trunk", "keywords": ["trunk"],
             "state_tracking": {"B4": "closed and padlocked", "B5": "closed and padlocked"}},
            {"id": "PROP_MUG", "name": "mug", "description": "A tin mug", "keywords": ["mug"],
             "state_tracking": {"B1": "held in Andre's hand"}},
        ],
    }


def _shot(sid: str, beat: str, loc: str, chars: List[str], primary: str | None, framing: str, gaze: str = "looking screen-right",
          chapter: str = "CH01", **extra: Any) -> Dict[str, Any]:
    shot = {"shot_id": sid, "beat_id": beat, "chapter_id": chapter, "location": loc, "characters_present": chars,
            "primary_character_id": primary, "framing": framing, "gaze": gaze, "keyframe_key": f"KEY_{sid}",
            "action_summary": f"action of {sid}", "is_multi_person": len(chars) >= 2}
    shot.update(extra)
    return shot


def manifest() -> Dict[str, Any]:
    shots = [
        _shot("S1", "B1", "LOC_ARENA", ["CHAR_ANDRE"], "CHAR_ANDRE", "Medium Close-up", gaze="looking screen-left"),
        _shot("S2", "B2", "LOC_ARENA", ["CHAR_ANDRE", "CHAR_BRYCE"], "CHAR_BRYCE", "Medium Close-up over-the-shoulder"),
        _shot("S3", "B3", "LOC_ARENA", ["CHAR_ANDRE", "CHAR_BRYCE"], "CHAR_ANDRE", "Wide Shot", chapter="CH02"),
        _shot("S4", "B4", "LOC_SHED", ["CHAR_CLEO"], "CHAR_CLEO", "Close-up", chapter="CH03"),
        _shot("S5", "B5", "LOC_ARENA", ["CHAR_ANDRE"], "CHAR_ANDRE", "Profile Close-up", chapter="CH02", gaze="looking screen-left"),
        _shot("S6", "B6", "LOC_ARENA", ["CHAR_ANDRE"], "CHAR_ANDRE", "Medium Shot", chapter="CH02",
              gaze="looking at the camera"),
        _shot("S7", "B7", "LOC_ARENA", ["CHAR_ANDRE"], "CHAR_ANDRE", "Extreme Close-up", cutaway_type="prop_insert",
              prop_continuity="The towel lies flat."),
        _shot("S8", "B1", "LOC_SHED", [], None, "Wide Establishing Shot"),
    ]
    return {"project_title": "fixture", "shots": shots}


def make_project(root: Path, *, rules: Dict[str, Any] | None = None, legacy_turnarounds: bool = False,
                 plates: bool = True) -> Path:
    """Anchors only (a fresh project) or anchors + the legacy three_quarter/full_body (an existing project)."""
    proj = Path(root) / "film"
    b = bible(rules)
    anchors = proj / "assets" / "anchors"
    for i, c in enumerate(b["characters"]):
        png(anchors / c["anchor_image"], seed=10 + i)
        if legacy_turnarounds:
            c["turnaround_images"] = {}
            for key in ("three_quarter", "full_body"):
                name = f"{Path(c['anchor_image']).stem}__{key}.png"
                png(anchors / name, seed=40 + i)
                c["turnaround_images"][key] = name
    for loc in b["locations"] if plates else []:
        png(proj / "assets" / "setups" / f"{loc['id']}__master_plate.png", seed=70)
    (proj / "story_bible.json").write_text(json.dumps(b, indent=2), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(manifest(), indent=2), encoding="utf-8")
    return proj


def _rel(p: Path, proj: Path) -> str:
    return Path(p).resolve().relative_to(proj.resolve()).as_posix()


def dump_planner(proj: Path) -> Dict[str, Any]:
    """Everything the flag-OFF golden pins: the three planners' items (id, prompt, refs) and the scene warnings."""
    from muse_studio.core.keyframe_composer import KeyframeComposer as KC
    b = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    m = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    dirs = KC.ensure_asset_dirs(proj)

    def items(lst):
        return [{"kf_id": i.kf_id, "prompt": i.prompt, "refs": [_rel(r, proj) for r in i.reference_images]} for i in lst]

    out = {
        "turnarounds": items(KC.plan_missing_character_turnarounds(copy.deepcopy(b), dirs["anchors"])),
        "plates": items(KC.plan_missing_location_plates(b, dirs["setups"])),
        "scenes": items(KC.plan_missing_scene_keyframes(b, copy.deepcopy(m), proj)),
        "scene_warnings": KC.last_plan_warnings,
        "turnaround_slot_targets": sorted(f"{c['id']}:{a}:{Path(t).name}" for c, a, _, t, _ in KC._turnaround_slots(b, dirs["anchors"])),
    }
    return json.loads(json.dumps(out))
