"""T2 framing gate: settle every lead framing the take face gate cannot verify BEFORE any still is drawn.

farmer25 CH05-06 (2026-11-24/25): 60 of 88 gated takes failed the lead face gate, almost all of them on wide,
small-face, head-down, back-to-camera or hands-only framings. Each one cost a restage, 1-3 still rounds (27-35 min each)
and a video resend. The keyframe face check (``kf_face_check``, L69b) only runs once the still exists; this module
reads the beat/shot TEXT (framing, camera_angle, opening_state, action_summary) and decides up front, with
deterministic rules and no model call, one of:

- ``OK``            the lead's face is framed for the gate (or already restaged by this module): the gate stays on;
- ``NOT_LEAD``      the lead is not in the shot: untouched;
- ``NOT_REQUIRED``  the lead is off-face by design (prop/hands insert, over the lead's shoulder, lead in soft focus
                    behind another speaker, silhouette, wide establishing/travel shot), OR the framing is unverifiable
                    (back, head down, profile) and the shot's intent does not need the lead's face, OR the framing is
                    a wide (always: the gate never tightens a wide). The framing is KEPT and the item is marked
                    ``lead_face_required: false``: identity is carried by costume and continuity, and the face gates
                    judge the lead advisory only (a large off-identity face still fails). A wide whose beat needs the
                    face keeps ``face_needed`` and ``advice: WIDE_KEPT_FACE_NEEDED`` for the T5 coverage pass;
- ``RESTAGE``       a non-wide framing is unverifiable AND the shot needs the lead's face (``face_needed``: a dialogue
                    single or an emotion beat with the lead alone in frame). Camera-only fix, the shot size is never
                    changed: back / profile -> front three-quarter camera; head down -> low front three-quarter under
                    the eye line. ``opening_state`` and ``action_summary`` are never touched;
- ``UNRESOLVED``    the author declared ``lead_face_required: true`` on a by-design off-face framing or on a wide: only
                    a human restage can fix it (HARD under strict face).

Owner 2026-11-25: the face gate must not push the film to close-ups. Wides, establishing shots, two-shots, back, OTS
and insert shots stay as they are; the shot-size mix is owned by the T5 director pass, which can read this module's
per-shot output (``assess`` / the ``framing_gate`` block written on each settled beat).

An explicit ``lead_face_required: false`` written by the author is always respected. A ``false`` this gate wrote
itself (the beat's ``framing_gate.action`` is ``NOT_REQUIRED``) is re-assessed on every run.

The gate only settles items it can write back: authored beats of ``beats.json``. Shots the staging planner or the
compiler made (``staging`` / ``staging_plan`` / ``cutaway_type`` / ``__st_`` beat ids) are never findings and never
written. Beats whose still is already bound (``keyframes_index.json`` holds the shot id or its ``keyframe_key``) are
frozen: the framing/camera are part of the keyframe key, so a rewrite would unbind an approved still. They are
reported, never rewritten.

The compiler (``screenplay_compiler``) does not copy ``lead_face_required`` into the manifest, so consumers look the
flag up on the shot first and then on its beat (``beats.json`` by ``beat_id``): ``lead_face_required()``.

Strict face (T2): ``strict_face(bible, cli_value)`` - an explicit CLI value wins, else the film's ``story_bible.json``
``face_gate.strict``. A bible without a ``face_gate`` block is a legacy film: WARN only, until the first
``framing-gate --apply`` (or the orchestrator's pre-still stage) writes ``face_gate.strict: true``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    from . import kf_staging
    from .film_ledger_lock import film_ledger_lock
except ImportError:  # pragma: no cover - script-style import (see cli.py)
    from core import kf_staging
    from core.film_ledger_lock import film_ledger_lock

SOURCE = "framing_gate"
VERSION = "2026-11-25.3"

OK, NOT_LEAD, RESTAGE, NOT_REQUIRED, UNRESOLVED = "OK", "NOT_LEAD", "RESTAGE", "NOT_REQUIRED", "UNRESOLVED"
ADVICE_WIDE = "WIDE_KEPT_FACE_NEEDED"   # a wide whose beat needs the lead's face: size kept, coverage left to T5

# classes (also the evidence table of docs/production/T2_FRAMING_GATE.md)
C_DECLARED = "DECLARED_OFF_FACE"      # author set lead_face_required: false
C_INSERT = "INSERT_OR_BODY_PART"      # prop insert, hands/feet/chest only, top-down
C_SECONDARY = "LEAD_SECONDARY"        # over the lead's shoulder, lead in soft focus / behind another character
C_SILHOUETTE = "SILHOUETTE"           # lead lit as a silhouette by design
C_ESTABLISH = "WIDE_ESTABLISHING"     # wide establishing / travel / entrance shot (geography beat)
C_WIDE = "WIDE_OR_SMALL_FACE"         # wide / full / medium-wide lead framing: face under the gate's size threshold
C_BACK = "BACK_TO_CAMERA"             # lead's back / seen from behind
C_FACE_DOWN = "HEAD_DOWN"             # head down / looking down / eyes lowered
C_PROFILE = "PROFILE_SIDE_ON"         # side-on camera: the lead's face in profile
C_GENERATED = "COMPILER_STAGING"      # a staging insert / cutaway the planner or compiler made: not an authored beat

# the camera phrases a restage writes; FACE_READABLE marks an item this gate already restaged (idempotent re-runs)
FACE_READABLE = "face is readable"
_FRONT_34 = "cinematic three-quarter angle across the sightline of {name} so the " + FACE_READABLE
_LOW_34 = "low front three-quarter, camera below {name}'s eye line so the lowered " + FACE_READABLE
_RESTAGED_RE = re.compile(re.escape(FACE_READABLE), re.I)

# ---------------------------------------------------------------------------------------------------------- text rules
_WIDE_EXTRA_RE = re.compile(r"medium[- ]wide|medium[- ]long|\bmws\b|\bmls\b|\blong shot\b|\bfull[- ]?(?:body|shot|figure|length)\b"
                            r"|\bwide\b|\bestablishing\b", re.I)
_BODY = r"(?:hands?|fists?|gloves?|feet|foot|boots?|shoes?|wrists?|fingers?|knuckles?|palms?|chest|torso|arms?|legs?|knees?)"
_BODY_CAMERA_RE = re.compile(r"\bon (?:(?:\w+|the lead)'s )?(?:open |big |gloved |bare |two |both )*" + _BODY + r"\b"
                             r"|\btop[- ]down\b|\boverhead insert\b", re.I)
_BODY_SUBJECT_RE = re.compile(r"^\s*(?:\w+'s|his|her|their|a|the)\s+(?:big |left |right |gloved |bare |open |calloused |two )*"
                              + _BODY + r"\b", re.I)
_SILHOUETTE_RE = re.compile(r"\bsilhouett", re.I)
_TRAVEL_RE = re.compile(
    r"\b(?:walks?|walking|strides?|drives?|driving|rides?|riding|crosses|crossing|runs?|running|arrives?|arriving|"
    r"enters?|entering|approaches|approaching|leaves|leaving|heads (?:out|off|down|up|toward)|"
    r"steps? (?:through|in|into|out|onto|up to|inside)|comes? (?:in|up|through|down))\b", re.I)
_ESTABLISHING_RE = re.compile(r"\bestablishing\b", re.I)
_EMOTION_RE = re.compile(
    r"\b(?:tears?|tearful|cries|crying|weeps?|weeping|sobs?|sobbing|smiles?|smiling|grins?|grinning|laughs?|laughing|"
    r"frowns?|winces?|flinches|realis\w*|realiz\w*|expression|reacts?|reaction|breaks? down|chokes? up|"
    r"eyes (?:well|fill|glisten|close|shut|widen|harden|soften)\w*|jaw (?:tightens|sets|clenches)|swallows hard|"
    r"face (?:falls|hardens|softens|crumples|tightens)|breath catches|stunned|shocked|grief|grieving|anguish|relief|"
    r"relieved|defeated|ashamed|humiliated|furious|heartbroken)\b", re.I)
_SIDE_ON_RE = re.compile(r"\bside[- ]on\b|\bfrom the side\b|\bin profile\b|\bprofile\b", re.I)
_HEAD_LOW_RE = re.compile(r"\bhead (?:kept |held |hung )?low\b|\bhangs? (?:his|her|their) head\b|\bchin (?:on|to) (?:his|her|their) chest\b", re.I)
_BACK_RE = re.compile(r"\b(?:back|rear) (?:is |mostly |half )?(?:to|toward|towards) (?:the )?(?:camera|lens|us|viewer)\b"
                      r"|\b(?:seen|shown|shot|filmed|framed|viewed) from behind\b|\bwith (?:his|her|their) back (?:mostly )?to\b", re.I)


def _names(lead: str, chars: Sequence[Mapping[str, Any]]) -> List[str]:
    """Lower-case words that name the lead in beat text: the first name and the id without ``CHAR_``."""
    out = {lead.lower().replace("char_", "").replace("_", " ")}
    for c in chars:
        if isinstance(c, Mapping) and str(c.get("id")) == lead and c.get("name"):
            out.add(str(c["name"]).split()[0].lower())
    return sorted(n for n in out if n)


def _display_name(lead: str, chars: Sequence[Mapping[str, Any]]) -> str:
    for c in chars:
        if isinstance(c, Mapping) and str(c.get("id")) == lead and c.get("name"):
            return str(c["name"]).split()[0]
    return lead.replace("CHAR_", "").replace("_", " ").title()


def _lead_back(text: str, lead: str, present: Sequence[str], chars: Sequence[Mapping[str, Any]]) -> bool:
    subjects = {str(c.get("id")): _names(str(c.get("id")), chars) for c in chars if c.get("id")}
    subjects.setdefault(lead, _names(lead, chars))
    for clause in re.split(r"[.;\n]|\b(?:while|but|and)\b", text, flags=re.I):
        for back in _BACK_RE.finditer(clause):
            named = [(m.start(), cid) for cid, names in subjects.items() for name in names
                     for m in re.finditer(r"\b" + re.escape(name) + r"\b", clause[:back.start()], re.I)]
            if named:
                local = [n for n in named if n[0] > clause[:back.start()].rfind(",")]
                named = local or named
                # A possessive pronoun refers to the clause's subject, not the object it faces/watches.
                subject = min(named)[1] if back.group(0).lower().startswith("with ") else max(named)[1]
                if subject == lead:
                    return True
                continue
            following = clause[back.end():].lstrip(" ,:")
            named_after = [cid for cid, names in subjects.items() for name in names
                           if re.match(re.escape(name) + r"\b", following, re.I)]
            if named_after:
                if lead in named_after:
                    return True
            elif list(present) == [lead] and not any(
                    re.search(r"\b" + re.escape(name) + r"\b", text, re.I)
                    for cid, names in subjects.items() if cid != lead for name in names):
                return True
    return False


def _secondary_re(names: Sequence[str]) -> re.Pattern:
    n = "(?:" + "|".join(re.escape(x) for x in names) + ")"
    return re.compile(
        r"\bover (?:the )?" + n + r"'s (?:left |right )?shoulder\b"
        r"|\b" + n + r"\b[^.;]{0,60}?\b(?:in soft focus|out of focus|soft-focus|in the background|blurred)\b"
        r"|\b(?:in soft focus|out of focus|soft-focus|blurred)\b[^.;]{0,40}?\b" + n + r"\b"
        r"|\bbehind (?:him|her|them)\b[^.;]{0,12}?\b" + n + r"\b", re.I)


def _is_wide(framing: str) -> bool:
    f = framing.lower()
    if kf_staging.framing_tier(f) in ("mcu", "close"):
        return False
    return kf_staging.framing_tier(f) == "wide" or bool(_WIDE_EXTRA_RE.search(f))


def _speaks(item: Mapping[str, Any], lead: str) -> bool:
    return str(item.get("speaker") or "") == lead


def _text(item: Mapping[str, Any], *keys: str) -> str:
    return " ".join(str(item.get(k) or "") for k in keys)


# ---------------------------------------------------------------------------------------------------------- assess
def _humans(present: Sequence[str], chars: Sequence[Mapping[str, Any]]) -> List[str]:
    from studio_face.characters import is_cast
    background = {str(c.get("id")) for c in chars if isinstance(c, Mapping) and not is_cast(dict(c))}
    return [c for c in present if c not in background]


def face_needed(item: Mapping[str, Any], lead: str, chars: Sequence[Mapping[str, Any]] = ()) -> Optional[str]:
    """Why this shot's intent needs the lead's face to read, or None (Owner 2026-11-25: only emotion and dialogue
    singles; masters, two-shots, OTS, wides and inserts carry identity by costume and continuity)."""
    if item.get("lead_face_required") is True:
        return "declared lead_face_required: true"
    if _humans([str(c) for c in item.get("characters_present") or []], chars) != [lead]:
        return None                       # two-shots / groups stay as they are (T5 owns their coverage)
    if _speaks(item, lead) and str(item.get("dialogue") or "").strip():
        return "dialogue single: the lead speaks alone in frame"
    if kf_staging.framing_tier(str(item.get("framing") or "")) in ("mcu", "close"):
        return f"close framing ('{item.get('framing')}'): the shot is about the lead's face"
    if item.get("is_climax_closeup") is True or str(item.get("shot_role") or "").lower() in ("reaction", "emotion"):
        return f"emotion: shot_role {item.get('shot_role') or 'climax close-up'}"
    m = _EMOTION_RE.search(_text(item, "action_summary", "action", "opening_state"))
    return f"emotion: '{m.group(0)}'" if m else None


def compiler_owned(item: Mapping[str, Any]) -> Optional[str]:
    """Why ``item`` is a shot the staging planner / compiler made (``state_insert`` / ``source_action`` reframed to a
    prop insert / ``reaction`` cutaway), or None for an authored beat. Such items are not this gate's to settle: their
    framing is the planner's, and ``apply`` has no authored beat to write them back to."""
    plan = item.get("staging_plan")
    if item.get("staging"):
        return "compiler staging block"
    if isinstance(plan, Mapping) and plan:
        return f"staging_plan {plan.get('kind') or ''}".strip()
    if item.get("cutaway_type"):
        return f"cutaway_type {item.get('cutaway_type')}"
    if "__st_" in str(item.get("beat_id") or ""):
        return "generated staging beat id"
    return None


def machine_marked(item: Mapping[str, Any]) -> bool:
    """True when ``lead_face_required: false`` on ``item`` was written by this gate (re-assessed on every run), not
    declared by the author."""
    fg = item.get("framing_gate")
    return item.get("lead_face_required") is False and isinstance(fg, Mapping) and fg.get("action") == NOT_REQUIRED


def assess(item: Mapping[str, Any], lead: Optional[str], chars: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    """The verdict for one beat or compiled shot (same field names). Pure, deterministic.

    Returns ``{"verdict", "classes", "reasons", "patch", "face_needed"}`` (+ ``advice`` for a face-needed wide);
    ``patch`` (RESTAGE only) holds a new ``camera_angle``. It never holds ``framing``: the shot size is never changed
    (Owner 2026-11-25: never tighten a wide, keep the shot-size mix)."""
    out: Dict[str, Any] = {"verdict": OK, "classes": [], "reasons": [], "patch": {}, "face_needed": None}
    present = [str(c) for c in item.get("characters_present") or []]
    if not lead or lead not in present:
        out["verdict"] = NOT_LEAD
        return out
    gen = compiler_owned(item)
    if gen:
        # staging inserts / reframed source actions / reaction cutaways: never restaged or marked here. Inserts are
        # off-face; a reaction cutaway (Medium Close-up of a listener) keeps the face gates on.
        insert = (kf_staging.is_insert_item(dict(item)) or item.get("cutaway_type") == "prop_insert"
                  or str(item.get("shot_role") or "").lower() == "insert" or "insert" in str(item.get("framing") or "").lower())
        out.update(verdict=NOT_REQUIRED if insert else OK, classes=[C_GENERATED],
                   reasons=[f"made by the staging planner / compiler ({gen}): not an authored beat"])
        return out
    declared = item.get("lead_face_required")
    if declared is False and not machine_marked(item):
        out.update(verdict=NOT_REQUIRED, classes=[C_DECLARED], reasons=["lead_face_required: false (declared)"])
        return out
    if declared is False:
        declared = None                   # this gate's own mark: assess again (rules or beat text may have changed)
    names = _names(lead, chars)
    framing = str(item.get("framing") or "")
    camera = str(item.get("camera_angle") or "")
    opening = str(item.get("opening_state") or "")
    action = str(item.get("action_summary") or item.get("action") or "")
    restaged = bool(_RESTAGED_RE.search(camera))
    wide = _is_wide(framing)

    # 1. off-face by design -> NOT_REQUIRED (or UNRESOLVED when the author insists on the lead's face)
    design: List[Tuple[str, str]] = []
    if kf_staging.is_insert_item(dict(item)) or _BODY_CAMERA_RE.search(f"{framing} {camera}") \
            or (kf_staging.framing_tier(framing) == "close" and _BODY_SUBJECT_RE.search(action)):
        design.append((C_INSERT, "the camera is on a prop or the lead's hands/body, not the face"))
    if len(present) > 1 and not _speaks(item, lead) and _secondary_re(names).search(_text(item, "framing", "camera_angle",
                                                                                           "opening_state", "action_summary", "action")):
        design.append((C_SECONDARY, "the lead is over-the-shoulder / soft focus / behind another character"))
    if _SILHOUETTE_RE.search(f"{opening} {action} {item.get('lighting_mood') or ''}") and not restaged:
        design.append((C_SILHOUETTE, "the lead is a silhouette by design"))
    if wide and (_ESTABLISHING_RE.search(f"{framing} {camera}") or _TRAVEL_RE.search(action)):
        design.append((C_ESTABLISH, "wide establishing / travel shot: a geography beat"))
    if design:
        out["classes"] = [c for c, _ in design]
        out["reasons"] = [r for _, r in design]
        out["verdict"] = UNRESOLVED if declared is True else NOT_REQUIRED
        return out

    # 2. framings the take face gate cannot verify
    if item.get("director_angle_locked") is True:
        return out
    name = _display_name(lead, chars)
    risk: List[Tuple[str, str, Dict[str, Any]]] = []
    if wide:
        risk.append((C_WIDE, f"framing '{framing}' puts the lead's face under the gate's size threshold", {}))
    if not restaged:
        face_text = f"{opening} {action}"
        if any(_lead_back(text, lead, present, chars) for text in (opening, action)):
            risk.append((C_BACK, "the lead's back is to the camera", {"camera_angle": _FRONT_34.format(name=name)}))
        if kf_staging.face_away_phrase(opening) or _HEAD_LOW_RE.search(face_text) or kf_staging.face_away_phrase(action):
            risk.append((C_FACE_DOWN, "the lead's head/eyes are down", {"camera_angle": _LOW_34.format(name=name)}))
        elif _SIDE_ON_RE.search(camera) and not any(n in camera.lower() for n in _other_names(item, lead, chars)):
            risk.append((C_PROFILE, "side-on camera shows the lead in profile", {"camera_angle": _FRONT_34.format(name=name)}))
    if not risk:
        return out
    out["classes"] = [c for c, _, _ in risk]
    why = face_needed(item, lead, chars)
    out["face_needed"] = why
    if wide:
        # Owner 2026-11-25: never tighten a wide (keep the long shots and the shot-size mix). The size is kept even when
        # the beat reads the lead's face; that coverage (an added closer angle, a cut) is the T5 director pass's call.
        risks = [r for _, r, _ in risk]
        if declared is True:
            out.update(verdict=UNRESOLVED, reasons=risks + [
                "lead_face_required: true on a wide: the gate never tightens a wide; restage by hand or drop the flag"])
            return out
        out["verdict"] = NOT_REQUIRED
        out["reasons"] = risks + ["wide size kept (the gate never tightens a wide)" + (
            f"; the beat reads the lead's face ({why}): coverage is the T5 director pass's call" if why else
            ": identity is carried by costume and continuity")]
        if why:
            out["advice"] = ADVICE_WIDE
        return out
    if not why:
        # 3. the shot does not need the face: keep the framing (the shot-size mix is T5's), stop gating the lead
        out["verdict"] = NOT_REQUIRED
        out["reasons"] = [r for _, r, _ in risk] + ["the shot's intent does not need the lead's face: identity is "
                                                    "carried by costume and continuity"]
        return out
    # 4. face-needed non-wide shot: camera-only restage (shot size and action untouched)
    patch: Dict[str, Any] = {}
    for _, _, p in risk:
        patch.update(p)               # a later camera rule (head down) wins over an earlier one (back)
    out.update(verdict=RESTAGE, patch=patch,
               reasons=[f"{r}, and the shot needs the face ({why}) -> {p}" for _, r, p in risk])
    return out


def _other_names(item: Mapping[str, Any], lead: str, chars: Sequence[Mapping[str, Any]]) -> List[str]:
    others = [str(c) for c in item.get("characters_present") or [] if str(c) != lead]
    return [n for o in others for n in _names(o, chars)]


# ---------------------------------------------------------------------------------------------------------- film level
def _lead_of(items: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    from studio_face.characters import lead_character  # neutral package (import boundary)
    chars = [c for c in (bible or {}).get("characters") or [] if isinstance(c, dict)]
    return lead_character([dict(i) for i in items if isinstance(i, Mapping)], chars, bible=bible), chars


def look_findings(bible: Mapping[str, Any], lead: Optional[str]) -> List[Dict[str, Any]]:
    """WARN when the lead's bible look text itself puts the head down (farmer25: 'head kept low' went into every
    still prompt). A character change is the author's call, so this is reported, never rewritten."""
    for c in (bible or {}).get("characters") or []:
        if isinstance(c, dict) and str(c.get("id")) == lead:
            look = str(c.get("look_verbatim") or c.get("look") or "")
            m = _HEAD_LOW_RE.search(look) or (kf_staging.face_away_phrase(look) and re.search(re.escape(kf_staging.face_away_phrase(look)), look))
            if m:
                return [{"source": SOURCE, "class": "FRAMING_GATE_LEAD_LOOK_HEAD_DOWN", "severity": "WARN",
                         "beat_id": None, "shot_id": None,
                         "finding": f"the lead's bible look says '{m.group(0)}': every still prompt draws the head down",
                         "fix": "drop the head-down posture from look_verbatim (keep it in the beats that need it)"}]
    return []


def lead_face_required(item: Mapping[str, Any], beat: Optional[Mapping[str, Any]] = None) -> bool:
    """False only when the shot, or else its beat, carries an explicit ``lead_face_required: false``."""
    for src in (item, beat or {}):
        val = src.get("lead_face_required") if isinstance(src, Mapping) else None
        if isinstance(val, bool):
            return val
    return True


def load_beats(project_dir: Path) -> Dict[str, Dict[str, Any]]:
    """``{beat_id: beat}`` of ``project_dir/beats.json`` (list or ``{"beats": [...]}``); empty when unreadable."""
    try:
        data = json.loads((Path(project_dir) / "beats.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    beats = data.get("beats") if isinstance(data, dict) else data
    return {str(b.get("beat_id")): b for b in beats or [] if isinstance(b, dict) and b.get("beat_id")}


_BEATS_CACHE: Dict[str, Tuple[Optional[float], Dict[str, Dict[str, Any]]]] = {}


def shot_with_beat_flag(shot: Mapping[str, Any], project_dir: Path) -> Dict[str, Any]:
    """``with_beat_flags`` for one shot, reading ``project_dir/beats.json`` once per file version (the QC audit calls
    this for every shot)."""
    bp = Path(project_dir) / "beats.json"
    try:
        mtime: Optional[float] = bp.stat().st_mtime
    except OSError:
        mtime = None
    key = str(bp.resolve()) if mtime is not None else str(bp)
    hit = _BEATS_CACHE.get(key)
    if hit is None or hit[0] != mtime:
        hit = (mtime, load_beats(Path(project_dir)) if mtime is not None else {})
        _BEATS_CACHE[key] = hit
    return with_beat_flags([shot], hit[1])[0]


def with_beat_flags(shots: Sequence[Mapping[str, Any]], beats_by_id: Mapping[str, Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Copies of ``shots`` carrying their beat's ``lead_face_required`` (the compiler drops it). A shot's own explicit
    value wins."""
    out: List[Dict[str, Any]] = []
    for s in shots:
        s = dict(s)
        b = beats_by_id.get(str(s.get("beat_id"))) or {}
        if "lead_face_required" not in s and isinstance(b.get("lead_face_required"), bool):
            s["lead_face_required"] = b["lead_face_required"]
            if "framing_gate" not in s and isinstance(b.get("framing_gate"), Mapping):
                s["framing_gate"] = dict(b["framing_gate"])     # tells this gate's own mark from the author's
        elif ("framing_gate" not in s and isinstance(s.get("lead_face_required"), bool)
              and s["lead_face_required"] is b.get("lead_face_required") and isinstance(b.get("framing_gate"), Mapping)):
            # a shot that carries the flag but lost the provenance: without it this gate's own mark reads as authored
            s["framing_gate"] = dict(b["framing_gate"])
        out.append(s)
    return out


def keyframe_index(project_dir: Path) -> Dict[str, Any]:
    """``assets/keyframes/keyframes_index.json`` (shot id / keyframe key -> still), the map the compiler binds stills
    from; empty when missing or unreadable."""
    try:
        data = json.loads((Path(project_dir) / "assets" / "keyframes" / "keyframes_index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def has_keyframes(project_dir: Path) -> bool:
    """True once any scene still exists (a keyframes index entry or an image under ``assets/keyframes``)."""
    if keyframe_index(project_dir):
        return True
    kd = Path(project_dir) / "assets" / "keyframes"
    return kd.is_dir() and any(p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") for p in kd.rglob("*"))


def frozen_beats(project_dir: Path, beats: Sequence[Mapping[str, Any]] = ()) -> Dict[str, str]:
    """``{beat_id: why}`` of beats this gate must not rewrite: a still is bound to one of their shots by shot id or by
    the current ``keyframe_key`` (which contains the framing / angle slug: a rewrite would unbind it and change the
    take fingerprint). With stills on disk but no manifest to map them, every beat is frozen."""
    idx = keyframe_index(project_dir)
    if not idx and not has_keyframes(project_dir):
        return {}
    try:
        man = json.loads((Path(project_dir) / "shots_manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        man = None
    shots = man.get("shots") if isinstance(man, dict) else man
    shots = [s for s in shots or [] if isinstance(s, dict)]
    out: Dict[str, str] = {}
    if not shots:
        for b in beats:
            if isinstance(b, Mapping) and b.get("beat_id"):
                out[str(b["beat_id"])] = "stills exist but no shots_manifest.json maps them to beats"
        return out
    for s in shots:
        bid = s.get("beat_id")
        if not bid:
            continue
        for key in (s.get("shot_id"), s.get("keyframe_key")):
            if isinstance(key, str) and key in idx:
                out[str(bid)] = f"still bound to {s.get('shot_id')} ({'shot id' if key == s.get('shot_id') else 'keyframe key'})"
                break
    return out


def check(items: Sequence[Mapping[str, Any]], bible: Mapping[str, Any], *, strict: bool = True,
          beat_ids: Optional[Collection[str]] = None, frozen: Optional[Mapping[str, str]] = None
          ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Read-only. ``(findings, summary)`` for beats or compiled shots (merge beat flags first: ``with_beat_flags``).

    A finding is an item still to settle: ``FRAMING_GATE_RESTAGE`` (a camera fix not yet applied),
    ``FRAMING_GATE_MARK`` (off-face by design but not yet marked ``lead_face_required: false``),
    ``FRAMING_GATE_STALE_MARK`` (this gate's own mark no longer holds) or ``FRAMING_GATE_UNRESOLVED`` (declared
    required on an off-face design). Only items ``apply`` can settle are HARD (under ``strict``): an item whose beat
    is not in ``beat_ids`` (when given) or is ``frozen`` (a bound still) is a WARN. Shots the staging planner or the
    compiler made are never findings."""
    items = [i for i in items if isinstance(i, Mapping)]
    lead, chars = _lead_of(items, bible)
    frozen = dict(frozen or {})
    summary: Dict[str, Any] = {"lead": lead, "version": VERSION, "counts": {}, "rows": [], "frozen": []}
    findings: List[Dict[str, Any]] = []
    if not lead:
        summary["skipped"] = "NO_LEAD"
        return findings, summary
    for it in items:
        a = assess(it, lead, chars)
        summary["counts"][a["verdict"]] = summary["counts"].get(a["verdict"], 0) + 1
        if C_GENERATED in a["classes"] or a["verdict"] == NOT_LEAD:
            continue
        marked = it.get("lead_face_required") is False
        if a["verdict"] == OK and machine_marked(it):
            code = "FRAMING_GATE_STALE_MARK"
        elif a["verdict"] == OK or (a["verdict"] == NOT_REQUIRED and marked):
            continue                                   # settled: face framed, or marked (by the author or this gate)
        else:
            code = {RESTAGE: "FRAMING_GATE_RESTAGE", NOT_REQUIRED: "FRAMING_GATE_MARK",
                    UNRESOLVED: "FRAMING_GATE_UNRESOLVED"}[a["verdict"]]
        bid = str(it.get("beat_id") or "")
        why_not = (f"beat frozen: {frozen[bid]}" if bid in frozen else
                   "no authored beat in beats.json" if beat_ids is not None and bid not in beat_ids else None)
        summary["rows"].append({"beat_id": it.get("beat_id"), "shot_id": it.get("shot_id"), **a,
                                **({"not_settleable": why_not} if why_not else {})})
        if bid in frozen:
            summary["frozen"].append(bid)
        fix = {"FRAMING_GATE_RESTAGE": f"apply the camera restage {a['patch']} (`framing-gate <project> --apply`, "
                                       "then compile) before any still",
               "FRAMING_GATE_MARK": "mark the beat lead_face_required: false (`framing-gate <project> --apply`) so the "
                                    "face gates skip the lead",
               "FRAMING_GATE_STALE_MARK": "`framing-gate <project> --apply` drops the stale lead_face_required: false",
               "FRAMING_GATE_UNRESOLVED": "restage the beat by hand (a framing that shows the lead's face) or drop "
                                          "lead_face_required: true"}[code]
        if why_not:
            fix = f"{why_not}: framing-gate will not rewrite it; settle it by hand if the take gate keeps failing ({fix})"
        sev = "HARD" if strict and not why_not and code != "FRAMING_GATE_STALE_MARK" else "WARN"
        findings.append({"source": SOURCE, "class": code, "severity": sev, "beat_id": it.get("beat_id"),
                         "shot_id": it.get("shot_id"), "classes": a["classes"],
                         "finding": f"{'/'.join(a['classes']) or 'NO_RISK_CLASS'}: "
                                    f"{'; '.join(a['reasons']) or 'the face is framed'}",
                         "fix": fix})
    findings.extend(look_findings(bible, lead))
    return findings, summary


def check_project_shots(shots: Sequence[Mapping[str, Any]], bible: Mapping[str, Any], project_dir: Path, *,
                        strict: bool) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """``check`` on compiled shots of ``project_dir``: beat flags merged; only authored, unfrozen beats can be HARD."""
    beats = load_beats(Path(project_dir))
    flagged = with_beat_flags([s for s in shots if isinstance(s, Mapping)], beats)
    return check(flagged, bible, strict=strict, beat_ids=set(beats),
                 frozen=frozen_beats(Path(project_dir), list(beats.values())))


def apply(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any], *,
          frozen: Optional[Mapping[str, str]] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """``(new_beats, report)``: RESTAGE patches ``framing``/``camera_angle`` (the old values kept in the beat's
    ``framing_gate.from``), NOT_REQUIRED sets ``lead_face_required: false``, a stale mark of this gate is dropped.
    UNRESOLVED items are left as they are and listed. Beats in ``frozen`` (a bound still) and beats the staging
    planner made are never written: frozen ones are listed in ``report["frozen"]`` whatever their verdict (a frozen
    UNRESOLVED is not in ``report["unresolved"]``, so it never blocks a resume). Idempotent: a second run changes
    nothing. Never touches opening_state/action/dialogue."""
    new = [copy.deepcopy(dict(b)) for b in beats if isinstance(b, Mapping)]
    frozen = dict(frozen or {})
    lead, chars = _lead_of(new, bible)
    report: Dict[str, Any] = {"lead": lead, "version": VERSION, "restaged": [], "marked": [], "unmarked": [],
                              "unresolved": [], "frozen": [], "changed": False,
                              "warnings": look_findings(bible, lead) if lead else []}
    if not lead:
        report["skipped"] = "NO_LEAD"
        return new, report
    for b in new:
        a = assess(b, lead, chars)
        bid = b.get("beat_id") or b.get("shot_id")
        if C_GENERATED in a["classes"]:
            continue
        stale = a["verdict"] == OK and machine_marked(b)
        todo = (a["verdict"] in (RESTAGE, UNRESOLVED) or stale
                or (a["verdict"] == NOT_REQUIRED and b.get("lead_face_required") is not False))
        if todo and str(b.get("beat_id")) in frozen:
            # a bound still keeps its beat frozen whatever the verdict (UNRESOLVED included): reported, never a
            # blocker on resume (Codex T2c)
            report["frozen"].append({"id": bid, "verdict": "STALE_MARK" if stale else a["verdict"],
                                     "classes": a["classes"], "patch": a["patch"], "why": frozen[str(b.get("beat_id"))]})
            continue
        if a["verdict"] == RESTAGE:
            frm = {k: b.get(k) for k in a["patch"]}
            if machine_marked(b):
                b.pop("lead_face_required", None)      # the face is now needed and framed
            b.update(a["patch"])
            if "camera_angle" in a["patch"]:
                prov = list(b.get("camera_angle_provenance") or []) if isinstance(b.get("camera_angle_provenance"), list) else []
                prov.append({
                    "pass": "framing_gate",
                    "angle": str(a["patch"]["camera_angle"]),
                    "reason": "; ".join(a["reasons"])[:160],
                })
                b["camera_angle_provenance"] = prov
            b["framing_gate"] = {"action": "RESTAGED", "classes": a["classes"], "face_needed": a["face_needed"],
                                 "from": frm, "to": dict(a["patch"]), "version": VERSION}
            report["restaged"].append({"id": bid, "classes": a["classes"], "from": frm, "to": a["patch"]})
            report["changed"] = True
        elif stale:
            b.pop("lead_face_required", None)
            b.pop("framing_gate", None)
            report["unmarked"].append({"id": bid})
            report["changed"] = True
        elif a["verdict"] == NOT_REQUIRED and b.get("lead_face_required") is not False:
            b["lead_face_required"] = False
            b["framing_gate"] = {"action": NOT_REQUIRED, "classes": a["classes"], "version": VERSION,   # framing kept
                                 **({"face_needed": a["face_needed"], "advice": a["advice"]} if a.get("advice") else {})}
            report["marked"].append({"id": bid, "classes": a["classes"]})
            report["changed"] = True
        elif a["verdict"] == UNRESOLVED:
            report["unresolved"].append({"id": bid, "classes": a["classes"], "reasons": a["reasons"]})
    return new, report


def _dump(data: Any) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _replace_bytes(path: Path, data: bytes) -> None:
    """Atomic write: a temp file next to ``path``, then ``os.replace`` (a reader never sees half a file)."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.framing_gate.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _keep_preprod_sha(project_dir: Path, name: str, old: bytes, new: bytes) -> None:
    """preprod refuses to overwrite inputs it did not write (``_guard_overwrite``: ``preprod/manifest.json``
    ``written[name]`` == the file's sha256). A file preprod wrote stays preprod's after this gate edits it."""
    mp = project_dir / "preprod" / "manifest.json"
    try:
        man = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    written = man.get("written") if isinstance(man, dict) else None
    if isinstance(written, dict) and written.get(name) == hashlib.sha256(old).hexdigest():
        written[name] = hashlib.sha256(new).hexdigest()
        _replace_bytes(mp, json.dumps(man, indent=2, ensure_ascii=False).encode("utf-8"))


def apply_project(project_dir: Path, *, write: bool = True) -> Dict[str, Any]:
    """Run ``apply`` on ``project_dir/beats.json`` (keeps its list / ``{"beats": [...]}`` shape) with the film's bible.
    Beats with a bound still are frozen (reported, never rewritten).

    Writes only when ``write``: under the film ledger lock, each file atomically (temp + ``os.replace``), keeping
    preprod's ``written`` sha of a file preprod wrote. It also opts a legacy film (bible without a ``face_gate``
    block) into strict face, ``face_gate: {"strict": true}``, but only when no beat is frozen: a film with stills
    keeps its legacy WARN mode until someone sets ``face_gate.strict`` by hand. A missing beats.json or bible is
    ``skipped``. ``report["strict_face"]``: ``explicit`` (the bible already says), ``enabled`` (written now) or
    ``legacy``."""
    project_dir = Path(project_dir)
    bp, sp = project_dir / "beats.json", project_dir / "story_bible.json"

    def run() -> Dict[str, Any]:
        try:
            raw_beats, raw_bible = bp.read_bytes(), sp.read_bytes()
            data, bible = json.loads(raw_beats.decode("utf-8")), json.loads(raw_bible.decode("utf-8"))
        except (OSError, ValueError) as exc:
            return {"skipped": f"NO_BEATS_OR_BIBLE: {type(exc).__name__}", "restaged": [], "marked": [],
                    "unmarked": [], "unresolved": [], "frozen": [], "changed": False, "warnings": [], "written": False}
        bible = bible if isinstance(bible, dict) else {}
        beats = (data.get("beats") if isinstance(data, dict) else data) or []
        frozen = frozen_beats(project_dir, [b for b in beats if isinstance(b, Mapping)])
        new, report = apply(beats, bible, frozen=frozen)
        legacy = not isinstance(bible.get("face_gate"), Mapping)
        report["strict_face"] = "legacy" if legacy else "explicit"
        report["written"] = False
        if not write:
            return report
        if report["changed"]:
            out = _dump({**data, "beats": new} if isinstance(data, dict) else new)
            _replace_bytes(bp, out)
            _keep_preprod_sha(project_dir, "beats.json", raw_beats, out)
            report["written"] = True
        if legacy and not frozen and not report.get("skipped"):
            nb = _dump({**bible, "face_gate": {"strict": True, "since": VERSION,
                                               "why": "T2 framing gate applied before any still"}})
            _replace_bytes(sp, nb)
            _keep_preprod_sha(project_dir, "story_bible.json", raw_bible, nb)
            report["strict_face"] = "enabled"
        return report

    if not write:
        return run()
    with film_ledger_lock(project_dir):
        return run()


def strict_face(bible: Optional[Mapping[str, Any]], cli_value: Optional[bool] = None) -> bool:
    """T2 strict face for lead video shots. An explicit CLI value wins; else the film's ``story_bible.json``
    ``face_gate.strict`` (a ``face_gate`` block without a boolean ``strict`` means strict). A bible without a
    ``face_gate`` block is a legacy film: not strict (WARN) until ``framing-gate --apply`` writes
    ``face_gate.strict: true``, so films mid-production do not hard-block on a default they never opted into."""
    if isinstance(cli_value, bool):
        return cli_value
    fg = (bible or {}).get("face_gate") if isinstance(bible, Mapping) else None
    if isinstance(fg, Mapping):
        return bool(fg["strict"]) if isinstance(fg.get("strict"), bool) else True
    return False


def format_finding(f: Mapping[str, Any]) -> str:
    return kf_staging.format_finding(dict(f))
