"""Shared fixture for the blocking_v1 tests: a small 4-person yard scene + a second location.

``digest(project)`` hashes everything the flag could change (manifest, KF plan prompts/refs, plate plan) with the
temp path normalised, so a flag-off compile can be compared with the hash taken on the pre-change HEAD.
"""

from __future__ import annotations

import copy
import hashlib
import json
import random
from pathlib import Path
from typing import Any, Dict, List, Tuple

from PIL import Image

CHARS = [
    {"id": "CHAR_ANDRE", "name": "Andre", "axis_gaze": "looking screen-left", "anchor_image": "andre.png",
     "look_verbatim": "A broad-shouldered man in his forties with dark-brown skin, in a faded plaid work shirt.",
     "voice_profile": "low calm voice"},
    {"id": "CHAR_BRYCE", "name": "Bryce", "axis_gaze": "looking screen-right", "anchor_image": "bryce.png",
     "look_verbatim": "A muscular blond man in his thirties, in a black sleeveless shirt.",
     "voice_profile": "loud cocky voice"},
    {"id": "CHAR_DEB", "name": "Deb", "axis_gaze": "looking screen-left", "anchor_image": "deb.png",
     "look_verbatim": "A grey-haired woman in her sixties with wire-rimmed glasses, in a cardigan.",
     "voice_profile": "steady warm voice"},
    {"id": "CHAR_KID", "name": "Kid", "axis_gaze": "looking screen-right", "anchor_image": "kid.png",
     "look_verbatim": "A wiry young man with a brown buzz cut, in a grey hoodie.",
     "voice_profile": "smug voice"},
]

LOCS = [
    {"id": "LOC_YARD", "name": "Farmyard", "look_verbatim": "A dusty farmyard beside a white wooden cottage.",
     "set_facts": ["The gravel drive and a black pickup truck sit on screen-left",
                   "The white cottage porch with wooden steps stands on screen-right facing left",
                   "A bucket of nails sits beside the fence post"],
     "lighting_mood": "overcast daylight"},
    {"id": "LOC_GYM", "name": "Gym", "look_verbatim": "A dark martial-arts gym.",
     "set_facts": ["Mirrors line the back wall"]},
]


def beats() -> List[Dict[str, Any]]:
    b = [
        ("B1", "LOC_YARD", ["CHAR_ANDRE"], None, None, "Wide Establishing Shot", "Andre stands by the fence post."),
        ("B2", "LOC_YARD", ["CHAR_BRYCE", "CHAR_KID"], None, None, "Medium Wide Two-Shot",
         "Bryce walks forward from the truck with the kid behind him."),
        ("B3", "LOC_YARD", ["CHAR_BRYCE"], "CHAR_BRYCE", "You call this a farm?", "Medium Close-up",
         "Bryce sneers across the yard."),
        ("B4", "LOC_YARD", ["CHAR_ANDRE"], "CHAR_ANDRE", "It is my farm.", "Medium Close-up", "Andre does not move."),
        ("B5", "LOC_YARD", ["CHAR_BRYCE"], None, None, "Medium Shot", "Bryce kicks the bucket over."),
        ("B6", "LOC_YARD", ["CHAR_ANDRE"], None, None, "Medium Shot", "Andre kneels and gathers the nails."),
        ("B7", "LOC_YARD", ["CHAR_DEB"], "CHAR_DEB", "That is enough.", "Medium Wide Shot",
         "Deb steps out onto the porch."),
        ("B8", "LOC_YARD", ["CHAR_KID", "CHAR_DEB"], None, None, "Medium Two-Shot",
         "The kid steps up to the porch edge toward Deb."),
        ("B9", "LOC_YARD", ["CHAR_DEB"], None, None, "Close-up", "Deb grips the railing."),
        ("B10", "LOC_YARD", ["CHAR_BRYCE"], None, None, "Medium Close-up", "Bryce's smirk fades."),
        ("B11", "LOC_YARD", ["CHAR_ANDRE"], None, None, "Wide Shot", "Andre rises with the nails in his fist."),
        ("B12", "LOC_GYM", ["CHAR_BRYCE"], None, None, "Medium Shot", "Bryce stares at his phone."),
    ]
    out = []
    for bid, loc, chars, spk, line, framing, action in b:
        beat = {"beat_id": bid, "chapter_id": "CH01", "location": loc, "characters_present": chars,
                "framing": framing, "action_summary": action}
        if spk:
            beat["speaker"] = spk
            beat["dialogue"] = line
        out.append(beat)
    # the one movement beat: B8 shows the kid crossing to the porch, so his mark changes from B9 on
    out[7]["blocking"] = {"moves": {"CHAR_KID": {"side": "right", "depth": "mid", "at": "the porch edge"}}}
    return out


def bible(*, blocking: bool = False, extra_rules: Dict[str, Any] | None = None) -> Dict[str, Any]:
    rules: Dict[str, Any] = {"visual_style": "cinematic photorealistic", "ref_pack_v2": True, "take_chaining_v1": True}
    if blocking:
        rules["blocking_v1"] = True
    rules.update(extra_rules or {})
    return {"characters": copy.deepcopy(CHARS), "locations": copy.deepcopy(LOCS), "props_ledger": [],
            "world_rules": rules}


def _noise_png(path: Path, seed: int, size: Tuple[int, int] = (320, 180), mirror_of: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mirror_of is not None:
        Image.open(mirror_of).transpose(Image.FLIP_LEFT_RIGHT).save(path)
        return
    rng = random.Random(seed)
    im = Image.new("RGB", size)
    # blocky structure (survives the 64x36 reduction) + noise to pass MIN_IMAGE_BYTES
    w, h = size
    for _ in range(40):
        x0, y0 = rng.randrange(w), rng.randrange(h)
        x1, y1 = min(w, x0 + rng.randrange(20, 120)), min(h, y0 + rng.randrange(10, 80))
        col = tuple(rng.randrange(256) for _ in range(3))
        for x in range(x0, x1):
            for y in range(y0, y1):
                im.putpixel((x, y), col)
    px = im.load()
    for x in range(0, w, 2):
        for y in range(0, h, 2):
            r, g, b = px[x, y]
            n = rng.randrange(-12, 13)
            px[x, y] = (max(0, min(255, r + n)), max(0, min(255, g + n)), max(0, min(255, b + n)))
    im.save(path)


def make_project(root: Path, *, blocking: bool = False, reverse_mirror: bool = False,
                 extra_rules: Dict[str, Any] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "story_bible.json").write_text(json.dumps(bible(blocking=blocking, extra_rules=extra_rules)), encoding="utf-8")
    (root / "beats.json").write_text(json.dumps(beats()), encoding="utf-8")
    anchors = root / "assets" / "anchors"
    for i, c in enumerate(CHARS):
        _noise_png(anchors / c["anchor_image"], 100 + i)
    setups = root / "assets" / "setups"
    _noise_png(setups / "LOC_YARD__master_plate.png", 1)
    _noise_png(setups / "LOC_GYM__master_plate.png", 2)
    if reverse_mirror:
        _noise_png(setups / "LOC_YARD__reverse_plate.png", 0, mirror_of=setups / "LOC_YARD__master_plate.png")
    return root


def digest(project: Path) -> Tuple[str, Dict[str, Any]]:
    """sha256 of the compile + KF plan + plate plan of ``project`` (paths normalised)."""
    from muse_studio.core.keyframe_composer import KeyframeComposer
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    bible_doc = json.loads((project / "story_bible.json").read_text(encoding="utf-8"))
    kfs = KeyframeComposer.plan_missing_scene_keyframes(bible_doc, manifest, project)
    plates = KeyframeComposer.plan_missing_location_plates(bible_doc, project / "assets" / "setups", manifest=manifest)
    doc = {
        "manifest": manifest,
        "kf": [{"id": k.kf_id, "prompt": k.prompt, "refs": [Path(r).name for r in k.reference_images]} for k in kfs],
        "plates": [{"id": k.kf_id, "prompt": k.prompt, "refs": [Path(r).name for r in k.reference_images]} for k in plates],
    }
    return document_digest(project, doc), doc


def document_digest(project: Path, doc: Dict[str, Any]) -> str:
    text = json.dumps(doc, sort_keys=True, ensure_ascii=False, default=str)
    for p in {str(project), str(project).replace("\\", "/"), str(project).replace("\\", "\\\\"),
              json.dumps(str(project))[1:-1]}:
        text = text.replace(p, "<P>")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
