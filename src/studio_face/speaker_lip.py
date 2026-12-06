"""Per-speaker lip check: does the SPEAKER's mouth move while the line is heard, and does nobody else's move instead?

The old lip gate (``FilmQCEngine.analyze_audio_signal_and_lipsync``) measures pixel change in a fixed centre box of the
frame, so a take where the listener talks (or the speaker is frozen while the camera drifts) passes. This module looks
at the faces themselves (2026-11-26 pipeline review finding 6):

* Sample the clip at ~``FPS`` inside the ASR speech span (``speech_start_s``..``speech_end_s``), detect faces (YuNet),
  align each face to the SFace 112x112 template (``alignCrop``: removes head translation / scale / roll) and embed it.
* Name each face by its best cosine to the reference faces of the shot's characters (greedy, one face per character,
  cosine >= ``ID_MIN``).
* Per character and pair of consecutive samples, the mean absolute change of the blurred, standardised aligned crop
  inside the mouth box and inside the nose box. The character's activity = median mouth change / median nose change
  (alignment jitter, head motion, blur and compression noise move both boxes; articulation moves the mouth only, so a
  talking mouth is > 1 and a still mouth < 1).
* ``judge_speaker_lip`` (pure): SPEAKER_MOUTH_IDLE when the speaker's activity is under ``IDLE_MAX``;
  WRONG_MOUTH_MOVING when another character's activity is over ``WRONG_MIN`` and at least ``WRONG_RATIO`` x the
  speaker's; else PASS. Missing speaker / anchors / face / speech span is NOT_RUN with a reason, never a silent PASS.

Thresholds come from ``tools/calibrate_speaker_lip.py`` (AP1 kept takes, 2026-11-26). The QC engine reports the result
as a WARNING unless the shot sets ``enforce_speaker_lip_qc: true``. Models are loaded by ``studio_face.backend``;
everything that reads a file or runs a model is injectable (``frames_fn`` / ``faces_fn``) so tests need no models.
"""
from __future__ import annotations

import re
from pathlib import Path
from statistics import median
from typing import Any, Callable

from studio_face.characters import is_animal, is_extra

SPEAKER_LIP_VERSION = "2026-11-26.1"
FPS = 12.0                 # samples per second inside the speech span
ID_MIN = 0.30              # cosine to a character's references to name a face (same as face_identity.OTHER_ID_MIN)
FACE_MIN_SCORE = 0.7
FACE_MIN_HEIGHT_PX = 40.0  # smaller faces are upscaled noise once aligned to 112x112
MIN_PAIRS = 4              # fewer measured pairs for the speaker than this is NOT_RUN (SPEAKER_FACE_NOT_SEEN)
# Aligned 112x112 SFace template: mouth corners ~(41.5, 92.4) / (70.7, 92.2), nose tip ~(56, 71.7).
MOUTH_BOX = (82, 108, 32, 80)     # rows y0:y1, cols x0:x1
NOSE_BOX = (52, 76, 40, 72)
BLUR_SIGMA = 1.5           # px on the 112x112 crop: damps landmark jitter on sharp edges (nostrils, teeth)
# Calibrated 2026-11-26 on farmer25_ap1 kept takes (tools/calibrate_speaker_lip.py, D:/film-work/_speaker_lip/ap1_v2.json):
# speakers over the speech span 0.69-1.78 (12 judged; S515 0.69 and S522 0.75 flag IDLE = 2/12 false positives);
# listeners 0.48-0.67 (3/3 swapped labels caught, 4 more NOT_RUN: listener face not named); speakers' own silent parts
# 0.63-1.17, silent-action faces 0.41-1.29 (14/35 under IDLE_MAX). Weak separation: a WARNING by default.
IDLE_MAX = 0.80            # speaker activity under this = mouth idle while the line is heard
WRONG_MIN = 1.20           # another face over this ...
WRONG_RATIO = 1.25         # ... and at least this x the speaker's activity = the wrong mouth is talking

PASS, NOT_RUN = "PASS", "NOT_RUN"
IDLE, WRONG = "SPEAKER_MOUTH_IDLE", "WRONG_MOUTH_MOVING"
LISTENER_MOVING = "LISTENER_MOUTH_MOVING"
PARAMS = {"fps": FPS, "id_min": ID_MIN, "blur_sigma": BLUR_SIGMA, "face_min_height_px": FACE_MIN_HEIGHT_PX, "min_pairs": MIN_PAIRS,
          "idle_max": IDLE_MAX, "wrong_min": WRONG_MIN, "wrong_ratio": WRONG_RATIO}

_SPOKEN_MODES = ("NATIVE_DIALOGUE", "DIALOGUE", "LIPSYNC")


# ------------------------------------------------------------------------------------------------ who speaks
def _name_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text).lower())


def shot_speaker(shot: dict[str, Any], chars: list[dict[str, Any]]) -> tuple[str | None, str]:
    """``(character id, how)`` of the on-screen speaker of a dialogue shot, or ``(None, reason)``.

    Order: explicit ``speaker_id``; ``speaker`` equal to a character id or full name; ``speaker`` equal to one name word
    of exactly one human character; no ``speaker`` at all in a spoken-dialogue shot -> ``primary_character_id``.
    A speaker who is not in ``characters_present`` is off-screen: ``(None, "SPEAKER_OFFSCREEN")``. A voice from an
    extra (``kind: extra``, a crowd) is never checked against one face: ``(None, "SPEAKER_EXTRA")``."""
    humans = {str(c["id"]): c for c in chars if isinstance(c, dict) and c.get("id") and not is_animal(c)}
    present = [str(c) for c in shot.get("characters_present") or [] if isinstance(c, str)]
    cid, how = None, ""
    explicit = shot.get("speaker_id")
    raw = shot.get("speaker")
    if isinstance(explicit, str) and explicit in humans:
        cid, how = explicit, "speaker_id"
    elif isinstance(raw, str) and raw.strip():
        words = _name_words(raw)
        cast = {k: c for k, c in humans.items() if not is_extra(c)}
        exact = [k for k, c in humans.items() if raw.strip() == k or _name_words(c.get("name") or "") == words]
        if len(exact) > 1:
            exact = [k for k in exact if k in cast]

        def loose(pool: dict[str, Any]) -> tuple[list[str], list[str]]:
            partial = [k for k, c in pool.items() if words and set(words) <= set(_name_words(c.get("name") or ""))]
            # the character's whole (short) name inside the speaker label: "Deborah Quinn" -> a character "Deborah"
            within = [k for k, c in pool.items() if _name_words(c.get("name") or "")
                      and set(_name_words(c.get("name") or "")) <= set(words)]
            return partial, within

        # an extra never competes with the cast for a short label ("Andre" beside a crowd "Andre's supporters")
        partial, within = loose(cast)
        if not partial and not within:
            partial, within = loose(humans)
        if len(exact) == 1:
            cid, how = exact[0], "speaker_name"
        elif len(partial) == 1:
            cid, how = partial[0], "speaker_name_partial"
        elif len(within) == 1:
            cid, how = within[0], "speaker_name_within"
        else:
            return None, "SPEAKER_UNRESOLVED"
    elif str(shot.get("audio_mode") or "").upper() in _SPOKEN_MODES:
        primary = shot.get("primary_character_id")
        if isinstance(primary, str) and primary in humans:
            cid, how = primary, "primary_character_id"
    if cid is None:
        return None, "NO_SPEAKER"
    if is_extra(humans[cid]):
        return None, "SPEAKER_EXTRA"
    if shot.get("speaker_in_frame") is False or str(shot.get("lip_visibility") or "").lower() == "offscreen_speaker":
        return None, "SPEAKER_OFFSCREEN"
    if cid not in present:
        return None, "SPEAKER_OFFSCREEN"
    return cid, how


def chars_from_ctx(shot: dict[str, Any], ctx: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Stand-in character list when the caller has no story bible (the QC engine only sees the shot record and its
    ``face_gate`` block): the anchored characters, named from their id (``CHAR_DEBORAH`` -> ``Deborah``). Animals are
    never anchored, so every entry is a human. Name resolution is then id-word based: a speaker label that matches no
    single id stays ``SPEAKER_UNRESOLVED`` (NOT_RUN), never a guess."""
    ids = [str(c) for c in ((ctx or {}).get("anchors") or {})]
    out = []
    for cid in ids:
        words = [w for w in _name_words(cid) if w != "char"]
        out.append({"id": cid, "name": " ".join(words)})
    return out


# ------------------------------------------------------------------------------------------------ measurement
def _iter_real_frames(clip: Path, start_s: float, end_s: float, fps: float = FPS):
    """Stream ``(t, BGR frame)`` at about ``fps`` between ``start_s`` and ``end_s`` using ``cap.grab()`` on skipped frames."""
    import cv2
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        raise OSError(f"cannot open {clip}")
    try:
        src_fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        step = max(1, round(src_fps / fps))
        first = max(0, int(start_s * src_fps))
        cap.set(cv2.CAP_PROP_POS_FRAMES, first)
        idx = first
        while True:
            t = idx / src_fps
            if t > end_s:
                break
            if not cap.grab():
                break
            if (idx - first) % step == 0:
                ok, frame = cap.retrieve()
                if not ok:
                    break
                yield (round(t, 3), frame)
            idx += 1
    finally:
        cap.release()


def real_frames(clip: Path, start_s: float, end_s: float, fps: float = FPS) -> list[tuple[float, Any]]:
    """``(t, BGR frame)`` at about ``fps`` between ``start_s`` and ``end_s`` (sequential read: exact frames)."""
    return list(_iter_real_frames(clip, start_s, end_s, fps))


_DEFAULT_REAL_FRAMES = real_frames


def real_faces(frame: Any) -> list[dict[str, Any]]:
    """Faces of a BGR frame: ``{"emb", "crop" (aligned 112x112 gray float32), "box" (cx, cy, h px), "score"}``."""
    import cv2
    import numpy as np
    from studio_face import backend
    out = []
    for b in backend.detect_faces(frame, min_score=FACE_MIN_SCORE):
        with backend._MODEL_LOCK:
            rec = backend._recognizer()
            aligned = rec.alignCrop(frame, backend._face_row(b))
            emb = [float(v) for v in rec.feature(aligned).flatten()]
        gray = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY).astype(np.float32)
        out.append({"emb": emb, "crop": gray, "box": (b.x + b.w / 2, b.y + b.h / 2, b.h), "score": b.score})
    return out


def _cos(a: list[float], b: list[float]) -> float:
    import math
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def name_faces(faces: list[dict[str, Any]], refs: dict[str, list[list[float]]],
               min_cos: float = ID_MIN) -> dict[str, dict[str, Any]]:
    """Greedy one-to-one naming: highest cosine pair first, each face and each character used once."""
    cands = [f for f in faces if float(f.get("score", 1.0)) >= FACE_MIN_SCORE
             and float((f.get("box") or (0, 0, FACE_MIN_HEIGHT_PX))[2]) >= FACE_MIN_HEIGHT_PX]
    pairs = sorted(((max(_cos(f["emb"], r) for r in rs), cid, i)
                    for i, f in enumerate(cands) for cid, rs in refs.items() if rs), reverse=True)
    got: dict[str, dict[str, Any]] = {}
    used: set[int] = set()
    for cos, cid, i in pairs:
        if cos < min_cos or cid in got or i in used:
            continue
        got[cid] = {**cands[i], "cos": cos}
        used.add(i)
    return got


def _standardise(crop: Any) -> Any:
    import cv2
    import numpy as np
    a = cv2.GaussianBlur(np.asarray(crop, dtype=np.float32), (0, 0), BLUR_SIGMA)
    return (a - a.mean()) / (a.std() + 1e-6)


def pair_change(a: Any, b: Any) -> tuple[float, float]:
    """``(mouth change, nose change)`` between two aligned crops of the same face."""
    import numpy as np
    za, zb = _standardise(a), _standardise(b)
    (my0, my1, mx0, mx1), (ny0, ny1, nx0, nx1) = MOUTH_BOX, NOSE_BOX
    mouth = float(np.abs(za[my0:my1, mx0:mx1] - zb[my0:my1, mx0:mx1]).mean())
    nose = float(np.abs(za[ny0:ny1, nx0:nx1] - zb[ny0:ny1, nx0:nx1]).mean())
    return mouth, nose


def activity(changes: list[tuple[float, float]]) -> float | None:
    """Median mouth change / median nose change (None without pairs or with a still nose box)."""
    if not changes:
        return None
    nose = median(n for _m, n in changes)
    return round(median(m for m, _n in changes) / nose, 4) if nose > 1e-6 else None


def measure_mouths(clip: Path, refs: dict[str, list[list[float]]], start_s: float, end_s: float, *,
                   fps: float = FPS, frames_fn: Callable[..., list] | None = None,
                   faces_fn: Callable[[Any], list[dict[str, Any]]] | None = None) -> dict[str, dict[str, Any]]:
    """Per character ``{"activity": median pair activity or None, "pairs": n, "seen": samples with the face,
    "samples": n}`` over ``start_s``..``end_s``. A pair is two consecutive samples that both show the character."""
    frame_iter = (
        _iter_real_frames(clip, start_s, end_s, fps)
        if (frames_fn is None and real_frames is _DEFAULT_REAL_FRAMES)
        else (frames_fn or real_frames)(clip, start_s, end_s, fps)
    )
    detect = faces_fn or real_faces
    prev: dict[str, Any] = {}
    acts: dict[str, list[tuple[float, float]]] = {cid: [] for cid in refs}
    seen = dict.fromkeys(refs, 0)
    n_samples = 0
    for _t, frame in frame_iter:
        n_samples += 1
        got = name_faces(detect(frame), refs)
        for cid in refs:
            g = got.get(cid)
            if g is None:
                prev.pop(cid, None)
                continue
            seen[cid] += 1
            if cid in prev:
                acts[cid].append(pair_change(prev[cid], g["crop"]))
            prev[cid] = g["crop"]
    return {cid: {"activity": activity(v), "pairs": len(v), "seen": seen[cid],
                  "samples": n_samples} for cid, v in acts.items()}


# ------------------------------------------------------------------------------------------------ verdict
def judge_speaker_lip(mouths: dict[str, dict[str, Any]], speaker: str, *, idle_max: float = IDLE_MAX,
                      wrong_min: float = WRONG_MIN, wrong_ratio: float = WRONG_RATIO,
                      min_pairs: int = MIN_PAIRS) -> dict[str, Any]:
    """Pure verdict from ``measure_mouths`` output. ``status`` PASS / SPEAKER_MOUTH_IDLE / WRONG_MOUTH_MOVING /
    NOT_RUN (``reason`` SPEAKER_FACE_NOT_SEEN). WRONG_MOUTH_MOVING wins over SPEAKER_MOUTH_IDLE: it names the face that
    talks instead."""
    base = {"speaker": speaker, "mouths": mouths}
    sp = mouths.get(speaker) or {}
    if sp.get("activity") is None or int(sp.get("pairs") or 0) < min_pairs:
        return {**base, "status": NOT_RUN, "reason": "SPEAKER_FACE_NOT_SEEN"}
    act = float(sp["activity"])
    talkers = sorted((cid for cid, m in mouths.items()
                      if cid != speaker and m.get("activity") is not None and int(m.get("pairs") or 0) >= min_pairs
                      and float(m["activity"]) >= wrong_min and float(m["activity"]) >= wrong_ratio * max(act, 0.0)),
                     key=lambda c: -float(mouths[c]["activity"]))
    if talkers:
        return {**base, "status": WRONG, "moving": talkers, "speaker_activity": act}
    if act < idle_max:
        return {**base, "status": IDLE, "speaker_activity": act}
    return {**base, "status": PASS, "speaker_activity": act}


def speaker_lip_check(clip: Path, shot: dict[str, Any], chars: list[dict[str, Any]], ctx: dict[str, Any] | None,
                      speech_start_s: float | None, speech_end_s: float | None, *,
                      refs: dict[str, list[list[float]]] | None = None, **kw: Any) -> dict[str, Any]:
    """Full check of one take. ``ctx`` is the shot's ``face_gate`` block (anchors per character); ``refs`` (character
    -> reference embeddings) may be passed instead to skip loading the anchor images."""
    base: dict[str, Any] = {"version": SPEAKER_LIP_VERSION, "params": PARAMS}
    speaker, how = shot_speaker(shot, chars)
    if speaker is None:
        return {**base, "status": NOT_RUN, "reason": how}
    base.update(speaker=speaker, speaker_from=how)
    if speech_start_s is None or speech_end_s is None or float(speech_end_s) - float(speech_start_s) < 0.5:
        return {**base, "status": NOT_RUN, "reason": "NO_SPEECH_WINDOW"}
    if refs is None:
        anchors = (ctx or {}).get("anchors") or {}
        if not anchors.get(speaker):
            return {**base, "status": NOT_RUN, "reason": "NO_SPEAKER_ANCHOR"}
        from studio_face.backend import models_available
        if not models_available():
            return {**base, "status": NOT_RUN, "reason": "NO_FACE_MODELS"}
        from studio_face.face_identity import reference_embeddings_from_paths
        refs = reference_embeddings_from_paths({c: [p for p, _sha in v] for c, v in anchors.items()})
    if not refs.get(speaker):
        return {**base, "status": NOT_RUN, "reason": "NO_SPEAKER_ANCHOR"}
    mouths = measure_mouths(Path(clip), refs, float(speech_start_s), float(speech_end_s), **kw)
    res = judge_speaker_lip(mouths, speaker)
    return {**base, **res, "window_s": [round(float(speech_start_s), 2), round(float(speech_end_s), 2)]}


def judge_listener_silence(
    mouths: dict[str, dict[str, Any]],
    listener: str,
    *,
    wrong_min: float = WRONG_MIN,
    min_pairs: int = MIN_PAIRS,
) -> dict[str, Any]:
    """Pure verdict for listener-reaction coverage (`offscreen_speaker` / `back_of_speaker`):
    the visible listener must keep their mouth quiet (`activity < wrong_min`) while the speaker's line plays."""
    base = {"listener": listener, "mouths": mouths, "mode": "listener_silence"}
    ls = mouths.get(listener) or {}
    if ls.get("activity") is None or int(ls.get("pairs") or 0) < min_pairs:
        return {**base, "status": NOT_RUN, "reason": "LISTENER_FACE_NOT_SEEN"}
    act = float(ls["activity"])
    if act >= wrong_min:
        return {**base, "status": LISTENER_MOVING, "moving": [listener], "listener_activity": act}
    return {**base, "status": PASS, "listener_activity": act}


def listener_silence_check(
    clip: Path,
    shot: dict[str, Any],
    ctx: dict[str, Any] | None,
    speech_start_s: float | None,
    speech_end_s: float | None,
    *,
    refs: dict[str, list[list[float]]] | None = None,
    **kw: Any,
) -> dict[str, Any]:
    """Verify the on-camera listener (`on_camera_listener` or `primary_character_id`) stays silent during O.S./back-shoulder speech."""
    base: dict[str, Any] = {"version": SPEAKER_LIP_VERSION, "params": PARAMS, "mode": "listener_silence"}
    listener = str(shot.get("on_camera_listener") or shot.get("primary_character_id") or "").strip()
    if not listener:
        return {**base, "status": NOT_RUN, "reason": "NO_LISTENER"}
    base["listener"] = listener
    if speech_start_s is None or speech_end_s is None or float(speech_end_s) - float(speech_start_s) < 0.5:
        return {**base, "status": NOT_RUN, "reason": "NO_SPEECH_WINDOW"}
    if refs is None:
        anchors = (ctx or {}).get("anchors") or {}
        if not anchors.get(listener):
            return {**base, "status": NOT_RUN, "reason": "NO_LISTENER_ANCHOR"}
        from studio_face.backend import models_available
        if not models_available():
            return {**base, "status": NOT_RUN, "reason": "NO_FACE_MODELS"}
        from studio_face.face_identity import reference_embeddings_from_paths
        refs = reference_embeddings_from_paths({listener: [p for p, _sha in anchors[listener]]})
    if not refs.get(listener):
        return {**base, "status": NOT_RUN, "reason": "NO_LISTENER_ANCHOR"}
    mouths = measure_mouths(Path(clip), refs, float(speech_start_s), float(speech_end_s), **kw)
    res = judge_listener_silence(mouths, listener)
    return {**base, **res, "window_s": [round(float(speech_start_s), 2), round(float(speech_end_s), 2)]}


def warning_message(res: dict[str, Any]) -> str | None:
    """One-line QC message for a non-PASS, non-NOT_RUN result (None otherwise)."""
    st = res.get("status")
    if st == IDLE:
        return (f"SPEAKER_MOUTH_IDLE: speaker {res.get('speaker')} mouth activity {res.get('speaker_activity')} < "
                f"{IDLE_MAX} while the line is heard ({res.get('window_s')}).")
    if st == WRONG:
        return (f"WRONG_MOUTH_MOVING: {', '.join(res.get('moving') or [])} moves the mouth more than speaker "
                f"{res.get('speaker')} ({res.get('speaker_activity')}) while the line is heard ({res.get('window_s')}).")
    if st == LISTENER_MOVING:
        return (f"LISTENER_MOUTH_MOVING: listener {res.get('listener')} mouth activity {res.get('listener_activity')} >= "
                f"{WRONG_MIN} while speaker delivers the line off-camera/from behind ({res.get('window_s')}).")
    return None
