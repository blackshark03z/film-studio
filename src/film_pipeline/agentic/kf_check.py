"""Keyframe check at lane intake (PIPELINE_V2 V5).

A stills job's registered keyframes are checked against their shot row in ``shots_manifest.json`` right after intake, so
a bad keyframe is found and resent inside the same wave instead of after a video credit. Three checks per keyframe:

* COUNT - the same character recognised on two faces (a clone) fails. A raw face count against ``characters_present`` is
  reported but never fails: background extras, crowds and people named only in ``opening_state`` made a strict count
  wrong on 98 of 312 good farmer25 keyframes.
* IDENTITY - every face is named by its SFace match against the character's reference portraits (anchor + turnarounds):
  top-1 at or above ``ID_MIN`` and ``ID_MARGIN`` above the runner-up, else unknown. A face named, with cosine at or
  above ``UNEXPECTED_MIN``, as a character neither in ``characters_present`` nor named in ``opening_state`` fails. PASS
  needs every expected (non-exempt) human named; some named, some not = NOT_RUN ``IDENTITY_PARTIAL`` (missing listed).
* SPEAKER - a dialogue shot's on-screen speaker (``speaker_lip.shot_speaker``) must be named on a face; not named =
  NOT_RUN ``SPEAKER_NOT_SEEN`` and the keyframe verdict is NOT_RUN (agent review), never covered by another PASS.
* LEAD - the lead character (an explicit ``lead``, else the most frequent human in the manifest) must look like its
  anchor at cosine ``LEAD_ID_MIN`` (stricter than ``ID_MIN``: off-identity farmer25 keyframes scored 0.28-0.35 and passed).
  Judged on the faces not named as another expected character; no such face is NOT_RUN. Needs ``lead=`` in ``judge_kf``.
* AXIS - in a two-person shot the screen side must follow the axis plan (the Muse keyframe composer's ``pair_placement``
  rule: whoever looks screen-right stands left). Only a strict plan counts: when both gazes agree there is no plan.

Each check is PASS / FAIL(reasons) / NOT_RUN; the keyframe verdict is FAIL if any check failed, UNVERIFIED_BY_DESIGN if a
face is exempted by the shot's own opening_state, PASS if any passed, else NOT_RUN. A missing model, image, manifest, bible or reference is NOT_RUN, never PASS. Calibration on farmer25 labels:
``docs/production/KF_INTAKE_CHECK_CALIBRATION.md``.

``judge_kf`` is pure (tests need no models); the rest needs OpenCV and the autoqc YuNet/SFace models.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from studio_face.characters import (  # noqa: F401 - re-exported
    ANIMAL_WORDS, REF_MIN_SCORE, TITLE_WORDS, human_counts, is_cast, lead_character, name_tokens as _name_tokens,
    ref_pack_enabled, ref_pack_gate_files, shot_lead,
)
from studio_face import kf_drift, kf_insert, kf_text
from studio_face.design_exempt import UNVERIFIED_BY_DESIGN, ots_foreground_character, unverified_by_design
from studio_face.speaker_lip import shot_speaker

FACE_MIN_SCORE = 0.7     # YuNet score of a face that counts
SIZE_FLOOR = 0.05        # autoqc.people_faces: a face shorter than max(0.05, 0.4 x largest) is background
SIZE_SHARE = 0.4
ID_MIN = 0.35            # SFace cosine of a named face (genuine median 0.70, impostor median 0.40 on farmer25)
ID_MARGIN = 0.10         # top-1 over runner-up
UNEXPECTED_MIN = 0.55    # an extra named as an unplanned character fails only this sure (extras reached 0.51)
LEAD_ID_MIN = 0.50       # the lead's best face must reach this cosine to its references (off-identity keyframes: 0.28-0.35)

PASS, FAIL, NOT_RUN = "PASS", "FAIL", "NOT_RUN"
KF_CHECK_VERSION = "2026-12-06.5"   # in ``params``: bump on any judging change (2: by-design exemption, extras, per-shot lead;
                                    # 3: identity PASS only when every expected face is named, missing speaker = NOT_RUN;
                                    # 4: axis_plan honours shot.blocking.marks before default axis_gaze;
                                    # 5: Editorial v5 OTS shoulder anchor, offscreen_speaker & distant_wide rules)
_SIDE_RE = re.compile(r"screen[^a-z]{0,3}(left|right)", re.I)

KfChecker = Callable[[Path, "list[dict[str, Any]]"], "dict[str, Any]"]


# ---- pure rules ---------------------------------------------------------------------------------------------------
def side(text: Any) -> str | None:
    """``"left"`` / ``"right"`` of a gaze like ``"looking screen-left"``, else None."""
    m = _SIDE_RE.search(text if isinstance(text, str) else "")
    return m.group(1).lower() if m else None


def axis_plan(shot: dict[str, Any], chars_by_id: dict[str, dict[str, Any]]) -> dict[str, str] | None:
    """``{char_id: "left"|"right"}`` for the composer's placed pair, or None when the shot places no pair or the gazes
    do not decide it (the composer then falls back to the listed order, which is not a plan to judge against)."""
    cp = [c for c in shot.get("characters_present") or [] if isinstance(c, str)]
    if not shot.get("is_multi_person") or len(cp) < 2:
        return None
    a, b = cp[:2]
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), dict) else None
    marks = blk.get("marks") if isinstance(blk, dict) and isinstance(blk.get("marks"), dict) else None
    if marks is not None:
        ma = marks.get(a) if isinstance(marks.get(a), dict) else {}
        mb = marks.get(b) if isinstance(marks.get(b), dict) else {}
        msa, msb = ma.get("side"), mb.get("side")
        if msa in ("left", "right") and msb in ("left", "right"):
            return {a: msa, b: msb} if msa != msb else None
        if msa in ("left", "right") and msb not in ("left", "right"):
            return {a: msa, b: "right" if msa == "left" else "left"}
        if msb in ("left", "right") and msa not in ("left", "right"):
            return {b: msb, a: "right" if msb == "left" else "left"}
    sa, sb = side((chars_by_id.get(a) or {}).get("axis_gaze")), side((chars_by_id.get(b) or {}).get("axis_gaze"))
    a_left = sa == "right" or sb == "left"
    b_left = sa == "left" or sb == "right"
    if a_left and not b_left:
        return {a: "left", b: "right"}
    if b_left and not a_left:
        return {b: "left", a: "right"}
    return None


def named_in_opening(shot: dict[str, Any], chars: list[dict[str, Any]]) -> set[str]:
    """Characters whose name appears in the shot's ``opening_state`` (they may be in frame without being listed)."""
    words = set(re.findall(r"[a-z]+", str(shot.get("opening_state") or "").lower()))
    return {str(c.get("id")) for c in chars if _name_tokens(c) & words}


def _people(faces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fs = [f for f in faces if float(f.get("score", 0.0)) >= FACE_MIN_SCORE]
    if not fs:
        return []
    floor = max(SIZE_FLOOR, SIZE_SHARE * max(float(f["hr"]) for f in fs))
    return [f for f in fs if float(f["hr"]) >= floor]


def _identify(cos: dict[str, float], humans: set[str]) -> tuple[str | None, float]:
    ranked = sorted(((float(v), k) for k, v in cos.items() if k in humans), reverse=True)
    if not ranked:
        return None, 0.0
    v1, k1 = ranked[0]
    v2 = ranked[1][0] if len(ranked) > 1 else 0.0
    return (k1 if v1 >= ID_MIN and v1 - v2 >= ID_MARGIN else None), v1


def judge_kf(shot: dict[str, Any], chars: list[dict[str, Any]], faces: list[dict[str, Any]],
             lead: str | None = None, lead_counts: dict[str, int] | None = None) -> dict[str, Any]:
    """Verdict of one keyframe. ``faces``: every detected face as ``{"cx": centre x 0-1, "hr": height / frame height,
    "score": detector score, "cos": {char_id: best cosine to that character's references}}``. ``lead`` (a character id)
    switches on the stricter LEAD check; it is judged on the shot's own lead (``shot_lead``: the film lead when the shot
    lists it, else the shot's primary / most frequent listed human, ``lead_counts`` = shots per human), so a shot led
    by a second character is checked too. A character that ``opening_state`` puts out of reach of any face check (back
    to camera, face down, cropped by the frame edge) is ``UNVERIFIED_BY_DESIGN`` (reason recorded): never PASS and never
    FAIL. Duplicates among extras (neither listed nor named in ``opening_state``) are noted, they do not fail."""
    by_id = {str(c.get("id")): c for c in chars}
    human_ids = {cid for cid, c in by_id.items() if is_cast(c)}
    lip_vis = str(shot.get("lip_visibility") or "").strip().lower()
    in_frame_list = (shot.get("blocking") or {}).get("in_frame") if isinstance(shot.get("blocking"), dict) else None
    offscreen_spk = shot.get("speaker_in_frame") is False or lip_vis == "offscreen_speaker"
    raw_present = [c for c in shot.get("characters_present") or [] if isinstance(c, str)]
    if offscreen_spk and isinstance(in_frame_list, list) and in_frame_list:
        in_set = {str(x) for x in in_frame_list if isinstance(x, str)}
        raw_present = [c for c in raw_present if c in in_set] or raw_present
    expected = [c for c in raw_present if c in by_id and c in human_ids]
    expected += [c for c in raw_present if c not in by_id and isinstance(c, str)]
    ots_cid = ots_foreground_character(shot, chars)
    focal_expected = [c for c in expected if c != ots_cid] if (ots_cid and ots_cid in expected) else []
    people = _people(faces)
    named = [_identify(f.get("cos") or {}, human_ids) for f in people]
    ids = [k for k, _ in named]
    known = [k for k in ids if k]
    notes: list[str] = []
    items: dict[str, dict[str, Any]] = {}

    # presence_edge_v1: a present neighbour staged partly in frame at the edge is allowed (never expected / lead)
    edge = {str(c) for c in ((shot.get("blocking") or {}).get("edge") or [])}
    allowed = set(expected) | named_in_opening(shot, chars) | edge
    exempt = unverified_by_design(shot, chars)

    # COUNT: a listed or named character on two faces is a clone; an extra matched twice is background, noted only
    dup_all = sorted({k for k in known if known.count(k) > 1})
    dup = [k for k in dup_all if k in expected]            # listed in characters_present only
    dup_extras = [k for k in dup_all if k not in expected]  # named in the opening text or unlisted: background
    if dup_extras:
        notes.append("COUNT_DUPLICATE_EXTRA:" + ",".join(dup_extras))
    count_detail = f"faces {len(people)}, humans expected {len(expected)}"
    if dup:
        items["count"] = {"status": FAIL, "reasons": ["COUNT_DUPLICATE:" + ",".join(dup)], "detail": count_detail}
    elif people or not expected:
        items["count"] = {"status": PASS, "reasons": [], "detail": count_detail}
    else:
        items["count"] = {"status": NOT_RUN, "reasons": ["NO_FACES"], "detail": count_detail}

    # IDENTITY: PASS only when every expected (non-exempt) human is named; one named face out of two is
    # IDENTITY_PARTIAL (NOT_RUN for the item, ``confirmed`` / ``missing`` listed), not a PASS for the whole cast.
    wrong = sorted({k for k, top in named if k and k not in allowed and top >= UNEXPECTED_MIN})
    seen_expected = [c for c in expected if c in known]
    ots_focal_confirmed = bool(focal_expected) and all(c in known for c in focal_expected)
    missing = [c for c in expected if c not in known and c not in exempt and not (ots_focal_confirmed and c == ots_cid)]
    if wrong:
        items["identity"] = {"status": FAIL, "reasons": ["IDENTITY_UNEXPECTED:" + ",".join(wrong)]}
    elif seen_expected and not missing:
        items["identity"] = {"status": PASS, "reasons": [], "confirmed": seen_expected}
    elif seen_expected:
        items["identity"] = {"status": NOT_RUN, "reasons": ["IDENTITY_PARTIAL:" + ",".join(missing)],
                             "confirmed": seen_expected, "missing": missing}
    else:
        items["identity"] = {"status": NOT_RUN, "reasons": ["NO_HUMANS_EXPECTED" if not expected else "NO_FACES"
                                                           if not people else "IDENTITY_UNCONFIRMED"]}
    if missing and (seen_expected or wrong or people):
        notes.append("IDENTITY_UNCONFIRMED:" + ",".join(missing))
    # SPEAKER: a dialogue keyframe must show the on-screen speaker's face (the take's lip check and the viewer both need
    # it). Not named -> NOT_RUN for the item AND for the keyframe verdict (lane: FLAGGED for agent review, no resend):
    # the face may be there in profile below ID_MIN, so it is never a FAIL.
    if shot.get("dialogue"):
        speaker, how = shot_speaker(shot, chars)
        listener_cid = str(shot.get("on_camera_listener") or "").strip()
        if speaker is None:
            items["speaker"] = {"status": NOT_RUN, "reasons": [how]}
        elif (lip_vis == "back_of_speaker" or ots_focal_confirmed) and ots_cid and speaker == ots_cid:
            verified_partner = listener_cid if (listener_cid and listener_cid in known) else (focal_expected[0] if ots_focal_confirmed else "")
            if verified_partner:
                items["speaker"] = {"status": PASS, "reasons": [], "speaker": speaker, "listener_verified": verified_partner}
            else:
                items["speaker"] = {"status": NOT_RUN, "reasons": [f"LISTENER_NOT_SEEN:{listener_cid or 'UNKNOWN'}"],
                                    "speaker": speaker, "blocking": True}
        elif speaker in exempt:
            items["speaker"] = {"status": UNVERIFIED_BY_DESIGN, "reasons": [], "speaker": speaker,
                                "reason": exempt[speaker]}
        elif speaker in known:
            items["speaker"] = {"status": PASS, "reasons": [], "speaker": speaker}
        elif lip_vis == "distant_wide":
            items["speaker"] = {"status": NOT_RUN, "reasons": [f"SPEAKER_DISTANT_WIDE:{speaker}"], "speaker": speaker}
        else:
            items["speaker"] = {"status": NOT_RUN, "reasons": [f"SPEAKER_NOT_SEEN:{speaker}"], "speaker": speaker,
                                "blocking": True}
    for c in expected:
        if c in exempt and c not in known:
            if ots_focal_confirmed and c == ots_cid:
                notes.append(f"OTS_SHOULDER_ANCHOR:{c}")
            else:
                notes.append(f"UNVERIFIED_BY_DESIGN:{c}")

    # LEAD (the shot's own lead; on explicit OTS shots, verify the focal face rather than the blurred back-of-shoulder)
    lead_shot = {**shot, "characters_present": focal_expected} if focal_expected else shot
    lead_pool = focal_expected if focal_expected else expected
    lead = shot_lead(lead_shot, chars, lead, lead_counts) if lead else None
    if lead and lead in lead_pool and lead in exempt:
        items["lead"] = {"status": UNVERIFIED_BY_DESIGN, "reasons": [], "lead": lead, "reason": exempt[lead]}
    elif lead and lead in lead_pool:
        others = {c for c in lead_pool if c != lead} | (edge - {lead})  # an edge neighbour's face is never the lead
        cands = [f for f, (k, _) in zip(people, named) if k not in others and lead in (f.get("cos") or {})]
        if not cands:
            items["lead"] = {"status": NOT_RUN, "reasons": ["LEAD_NOT_VISIBLE" if people else "NO_FACES"], "lead": lead}
        else:
            best = max(float(f["cos"][lead]) for f in cands)
            bad = best < LEAD_ID_MIN
            items["lead"] = {"status": FAIL if bad else PASS, "lead": lead, "cos": round(best, 3),
                             "reasons": [f"LEAD_IDENTITY_LOW:{lead}"] if bad else []}

    others_exempt = {
        c: why for c, why in exempt.items()
        if c in expected and c != lead and not (ots_focal_confirmed and c == ots_cid)
    }
    if others_exempt:
        items["design_exempt"] = {"status": UNVERIFIED_BY_DESIGN, "reasons": [], "characters": others_exempt}

    # AXIS
    plan = axis_plan(shot, by_id)
    if plan is None:
        items["axis"] = {"status": NOT_RUN, "reasons": ["AXIS_NO_PLAN"]}
    else:
        seen = {k: float(f["cx"]) for k, f in zip(ids, people) if k in plan and known.count(k) == 1}
        left = next(k for k, v in plan.items() if v == "left")
        right = next(k for k, v in plan.items() if v == "right")
        if len(seen) == 2:
            bad = seen[left] > seen[right]
            items["axis"] = {"status": FAIL if bad else PASS, "reasons": ["AXIS_REVERSED"] if bad else [],
                             "plan": plan}
        elif len(seen) == 1:
            k, cx = next(iter(seen.items()))
            bad = (plan[k] == "left" and cx > 0.5) or (plan[k] == "right" and cx < 0.5)
            items["axis"] = {"status": FAIL if bad else PASS, "reasons": [f"AXIS_SIDE:{k}"] if bad else [],
                             "plan": plan}
        else:
            items["axis"] = {"status": NOT_RUN, "reasons": ["AXIS_UNIDENTIFIED"], "plan": plan}

    statuses = [i["status"] for i in items.values()]
    # an exempted lead face is never covered by another item's PASS: the shot says UNVERIFIED_BY_DESIGN; a speaker
    # face not seen is never covered either: NOT_RUN
    blocked = any(i.get("blocking") for i in items.values())
    verdict = (FAIL if FAIL in statuses else UNVERIFIED_BY_DESIGN if UNVERIFIED_BY_DESIGN in statuses
               else NOT_RUN if blocked else PASS if PASS in statuses else NOT_RUN)
    reasons = [r for i in items.values() if i["status"] == FAIL for r in i["reasons"]]
    return {"verdict": verdict, "reasons": reasons, "items": items, "notes": notes,
            "faces": [{"cx": round(float(f["cx"]), 3), "hr": round(float(f["hr"]), 3),
                       "score": round(float(f["score"]), 3), "id": k, "top": round(top, 3)}
                      for f, (k, top) in zip(people, named)]}


def _display_name(chars_by_id: dict[str, dict[str, Any]], cid: str) -> str:
    return str((chars_by_id.get(cid) or {}).get("name") or cid)


def correction_for(result: dict[str, Any], chars: list[dict[str, Any]]) -> str:
    """One English sentence block (starting ``Correction: ``) that fixes the FAIL reasons of a keyframe ``result`` when
    appended to its still prompt; ``""`` when no reason maps. Unknown reasons are ignored."""
    by_id = {str(c.get("id")): c for c in chars if isinstance(c, dict)}
    reasons = [str(r) for r in (result.get("reasons") or [])]
    parts: list[str] = []

    def add(text: str) -> None:
        if text not in parts:
            parts.append(text)

    for r in reasons:
        kind, _, arg = r.partition(":")
        if kind == "COUNT_DUPLICATE":
            add("Each person appears exactly once in the frame: no twins, doubles or mirror copies of anyone.")
        elif kind == "IDENTITY_UNEXPECTED":
            names = ", ".join(_display_name(by_id, i) for i in arg.split(",") if i)
            if names:
                add(f"Nobody in the frame looks like {names}; only the characters described here are present.")
        elif kind == "LEAD_IDENTITY_LOW":
            add(f"{_display_name(by_id, arg)} must keep the exact face, age, skin tone, hair and build of the reference "
                f"portrait: the same person as in every other shot, not a lookalike.")
        elif kind in ("AXIS_REVERSED", "AXIS_SIDE"):
            plan = ((result.get("items") or {}).get("axis") or {}).get("plan")
            if isinstance(plan, dict):
                left = next((k for k, v in plan.items() if v == "left"), None)
                right = next((k for k, v in plan.items() if v == "right"), None)
                if left and right:
                    add(f"Strict placement: {_display_name(by_id, str(left))} stands on the left side of the frame "
                        f"and {_display_name(by_id, str(right))} on the right side of the frame.")
    for text in kf_drift.correction_text(result):   # KF_SIZE_DRIFT / KF_LIGHT_DRIFT exist only under take_drift_gate_v1
        add(text)
    for text in kf_insert.correction_text(result):  # INSERT_DRAWN_AS_WIDE exists only under insert_still_v1
        add(text)
    return "Correction: " + " ".join(parts) if parts else ""


# ---- io -------------------------------------------------------------------------------------------------------------
def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _manifest_shot(shots: dict[str, dict[str, Any]], shot_id: str) -> dict[str, Any] | None:
    if shot_id in shots:
        return shots[shot_id]
    return shots.get(shot_id[3:]) if shot_id.startswith("KF_") else None


def reference_embeddings(muse_film: Path, chars: list[dict[str, Any]], *,
                         ref_pack_v2: bool = False) -> dict[str, list[list[float]]]:
    """Per human character, the SFace embedding of the best face of its anchor and of each turnaround image
    (``ref_pack_v2``: front_neutral, 3/4 views, wardrobe variants, anchor, legacy views; see ``ref_pack_gate_files``)."""
    import cv2

    from film_pipeline.drama.autoqc import detect_faces, face_embedding
    out: dict[str, list[list[float]]] = {}
    for c in chars:
        if not is_cast(c):
            continue
        if ref_pack_v2:
            paths = [Path(p) for p in ref_pack_gate_files(c, muse_film / "assets" / "anchors")]   # already under the anchors dir
        else:
            turns = c.get("turnaround_images")
            names = [c.get("anchor_image")] + (list(turns.values()) if isinstance(turns, dict) else [])
            paths = [muse_film / "assets" / "anchors" / n for n in names if isinstance(n, str) and n]
        for path in paths:
            img = cv2.imread(str(path))
            found = detect_faces(img, min_score=REF_MIN_SCORE) if img is not None else []
            if found:
                out.setdefault(str(c["id"]), []).append(face_embedding(img, max(found, key=lambda b: b.score)))
    return out


def face_features(image: Path, refs: dict[str, list[list[float]]]) -> list[dict[str, Any]] | None:
    """The ``faces`` input of ``judge_kf`` for one image, or None when it cannot be read."""
    import cv2

    from film_pipeline.drama.autoqc import cosine, detect_faces, face_embedding
    img = cv2.imread(str(image))
    if img is None:
        return None
    out = []
    for b in detect_faces(img, min_score=FACE_MIN_SCORE):
        e = face_embedding(img, b)
        out.append({"cx": b.center_x_norm, "hr": b.height_ratio, "score": b.score,
                    "cos": {who: max(cosine(e, r) for r in rs) for who, rs in refs.items()}})
    return out


def _not_run(items: list[dict[str, Any]], reason: str) -> dict[str, Any]:
    return {"status": NOT_RUN, "reason": reason, "params": PARAMS, "resend": [],
            "corrections": {}, "results": [{"slot_id": i.get("slot_id"), "shot_id": i.get("shot_id"), "path": str(i.get("path")),
                         "verdict": NOT_RUN, "reasons": [], "items": {}, "notes": [reason]} for i in items]}


PARAMS = {"kf_check_version": KF_CHECK_VERSION, "face_min_score": FACE_MIN_SCORE, "ref_min_score": REF_MIN_SCORE, "id_min": ID_MIN, "id_margin": ID_MARGIN,
          "unexpected_min": UNEXPECTED_MIN, "lead_id_min": LEAD_ID_MIN}


def check_keyframes(muse_film: Path, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Check registered keyframes ``items`` (``slot_id``, ``shot_id``, ``path``) of a Muse project. Never raises for
    missing inputs: they make the affected keyframes (or all) NOT_RUN. ``resend`` lists the shot ids that FAILED."""
    muse_film = Path(muse_film)
    try:
        from film_pipeline.drama.autoqc import models_available
        import cv2  # noqa: F401
    except ImportError as exc:
        return _not_run(items, f"OPENCV_MISSING: {exc}"[:200])
    if not models_available():
        return _not_run(items, "MODELS_MISSING")
    manifest = _read_json(muse_film / "shots_manifest.json")
    shots_list = manifest.get("shots") if isinstance(manifest, dict) else manifest
    if not isinstance(shots_list, list):
        return _not_run(items, "MANIFEST_MISSING")
    bible = _read_json(muse_film / "story_bible.json")
    chars = bible.get("characters") if isinstance(bible, dict) else None
    if not isinstance(chars, list):
        return _not_run(items, "BIBLE_MISSING")
    chars = [c for c in chars if isinstance(c, dict) and c.get("id")]
    shots = {str(s["shot_id"]): s for s in shots_list if isinstance(s, dict) and s.get("shot_id")}
    pack_v2 = ref_pack_enabled(bible)
    drift_on = kf_drift.enabled(bible)   # world_rules.take_drift_gate_v1: size + light drift FAIL the keyframe (default OFF)
    insert_on = kf_insert.enabled(bible)  # world_rules.insert_still_v1: an insert drawn as the wide plate FAILs (default OFF)
    text_on = kf_text.enabled(bible)      # world_rules.blank_sign_v1: advisory REVIEW item for lettering rows (default OFF)
    locs = {str(l.get("id")): l for l in (bible.get("locations") or []) if isinstance(l, dict)} if text_on else {}
    refs = reference_embeddings(muse_film, chars, ref_pack_v2=True) if pack_v2 else reference_embeddings(muse_film, chars)
    if not refs:
        return _not_run(items, "NO_REFERENCES")
    lead = lead_character([s for s in shots_list if isinstance(s, dict)], chars, manifest=manifest, bible=bible)
    counts = human_counts([s for s in shots_list if isinstance(s, dict)], chars)
    results = []
    for it in items:
        row = {"slot_id": it.get("slot_id"), "shot_id": it.get("shot_id"), "path": str(it.get("path"))}
        shot = _manifest_shot(shots, str(it.get("shot_id") or ""))
        if shot is None:
            results.append({**row, "verdict": NOT_RUN, "reasons": [], "items": {}, "notes": ["NOT_A_SCENE_KEYFRAME"]})
            continue
        faces = face_features(Path(it["path"]), refs)
        if faces is None:
            results.append({**row, "verdict": NOT_RUN, "reasons": [], "items": {}, "notes": ["IMAGE_UNREADABLE"]})
            continue
        verdict = judge_kf(shot, chars, faces, lead=lead, lead_counts=counts)
        if drift_on:
            verdict = kf_drift.apply(shot, Path(it["path"]), _people(faces), verdict)
        if insert_on:
            verdict = kf_insert.apply(shot, Path(it["path"]), kf_insert.plates_for(muse_film / "assets" / "setups",
                                                                                   shot.get("location")), verdict)
        if text_on:
            loc = locs.get(str(shot.get("location"))) or {}
            verdict = kf_text.apply(shot, Path(it["path"]), verdict, kf_text.needs_clause(
                shot, loc.get("look_verbatim"), "; ".join(str(f) for f in (loc.get("set_facts") or []))))
        results.append({**row, **verdict})
    for r in results:
        if r["verdict"] == FAIL:
            r["correction"] = correction_for(r, chars)
    resend = sorted({str(r["shot_id"]) for r in results if r["verdict"] == FAIL})
    corrections = {str(r["shot_id"]): r["correction"] for r in results
                   if r["verdict"] == FAIL and r.get("correction") and str(r["shot_id"]) in resend}
    out_params = {**PARAMS, "ref_set": "v2"} if pack_v2 else PARAMS
    if insert_on:
        out_params = {**out_params, **kf_insert.params()}
    if text_on:
        out_params = {**out_params, **kf_text.params()}
    out = {"status": "RUN", "reason": "", "params": {**out_params, **kf_drift.params()} if drift_on else out_params,
           "results": results, "resend": resend,
           "corrections": corrections, "lead": lead}
    if drift_on:
        out["drift_gate"] = kf_drift.summary(results)
    if text_on:
        out["blank_sign"] = kf_text.summary(results)
    return out
