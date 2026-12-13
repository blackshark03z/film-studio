"""Model-First Authoring Contracts, Scene Package & Zero-Mutation Manifest Adapter (`model_first_contracts_v1`).

Implements the converged 2-round architecture:
- Agents (Antigravity / Claude / Codex) author cinematic decisions via open JSON contracts (`scene_packages.json` and
  `authored_shots.json`) + Skills/Playbooks, unrestricted by hospital/office archetypes or a closed 11-shot menu.
- Python acts strictly as a Thin Deterministic Kernel:
  1. Validates `ScenePackage` contracts and tracks Planned State vs Observed/Reviewed Pixel State (`plate_sha256`).
  2. Replays explicit cross-shot `state_pre` -> `state_post` transitions (presence, posture, zone, prop custody,
     screen-axis & motivated lighting side, same-view vanish / axial jump-cut) without guessing from English prose.
  3. Distinguishes physically impossible state from empirical AI-generator micro-action risk (opening a room door vs
     manipulating a tiny ring clasp) and emits structured diagnostics + 2-round no-progress retry control instead of
     silently rewriting dramatic action or truncating prompt clauses.
  4. Serializes validated contracts into `shots_manifest.json` while recording an explicit `requested_vs_effective`
     adaptation diff (`contract_adaptation_report.json`).

Opt-in flag: `story_bible.world_rules.model_first_contracts_v1 === true` (default OFF; zero impact when OFF).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .native_audio import model_first_dialogue_coverage
from . import camera_direction as camera

FLAG = "model_first_contracts_v1"
SCENE_PACKAGES_FILE = "scene_packages.json"
AUTHORED_SHOTS_FILE = "authored_shots.json"
ADAPTATION_REPORT_FILE = "contract_adaptation_report.json"
VALIDATION_HISTORY_FILE = "contract_validation_history.json"

MAX_AUTHORING_RETRY_ROUNDS = 2
DEFAULT_MAX_PROMPT_CHARS = 4000
_SPEECH_CADENCE_RATE = 2.45

VALID_MOTION_PRIMITIVES = frozenset({
    "locked_static",
    "static_face_free",
    "lateral_slider",
    "dolly_push_in",
    "vertical_tilt_up_face_free",
    "rack_focus",
    "custom_unverified",
})

VALID_ENCLOSURES = frozenset({"indoor_sealed", "covered_canopy", "open_sky"})
VALID_WEATHER_STATES = frozenset({"dry", "rain_outside_only", "rain_direct", "snow_outside_only", "snow_direct"})
VALID_SCENE_TRANSITION_KINDS = frozenset({"door_crossing_match", "spatial_bridge_shot", "time_ellipsis_dissolve"})
VALID_ENTRANCE_MODES = frozenset({"on_camera_arrival", "threshold_approach", "pre_established_offscreen"})

_INDOOR_HINT_RE = re.compile(
    r"\b(?:indoor|interior|waiting\s+(?:pavilion|room)|office|hospital\s+room|ward|corridor|hallway|apartment|lobby|parlor)\b",
    re.IGNORECASE,
)
_CANOPY_HINT_RE = re.compile(
    r"\b(?:canopy|overhang|porch|awning|covered\s+platform|roofed\s+platform|shelter(?:ed)?)\b",
    re.IGNORECASE,
)
_RAIN_HINT_RE = re.compile(r"\b(?:rain|rainy|drizzle|downpour|storm)\b", re.IGNORECASE)
_SHELTER_PIERCING_RAIN_RE = re.compile(
    r"\b(?:rain[- ]swept|rain\s+falls?\s+(?:steadily\s+)?(?:on|onto|across|under|through)|"
    r"falling\s+rain\s+(?:on|onto|under)|raindrops?\s+(?:glistening\s+)?on\s+(?:her|his|their|the)\s+(?:shoulders|coat|hair|bench)|"
    r"wet\s+(?:slatted\s+)?(?:dark[- ]?oak\s+)?bench|drenched\s+platform)\b",
    re.IGNORECASE,
)
_DRY_SHELTER_BOUNDARY_RE = re.compile(
    r"\b(?:dry\s+under\s+(?:the\s+)?(?:canopy|roof)|no\s+rain\s+under\s+(?:the\s+)?(?:canopy|roof)|"
    r"rain\s+strictly\s+outside\s+(?:the\s+)?(?:canopy|roof|drip[- ]?line)|"
    r"(?:beyond|outside)\s+the\s+(?:canopy|roof|drip[- ]?line))\b",
    re.IGNORECASE,
)
_INDOOR_RAIN_LEAK_RE = re.compile(
    r"\b(?:rain\s+falls?|falling\s+rain|rain[- ]splashed|wet\s+(?:walnut\s+|oak\s+)?bench|wet\s+floor|"
    r"raindrops?\s+on\s+(?:her|his|their|the)\s+(?:shoulders|coat|hair|bench|ledger)|"
    r"rain[- ]glass\s+bokeh|rain\s+bokeh)\b",
    re.IGNORECASE,
)
_INDOOR_GLASS_BOUNDARY_RE = re.compile(
    r"\b(?:outside\s+the\s+(?:glass|window)|beyond\s+the\s+(?:glass|window)|behind\s+(?:the\s+)?(?:exterior\s+)?(?:glass|window)|"
    r"on\s+exterior\s+(?:glass|window)|dry\s+(?:interior|indoor|walnut|oak|bench))\b",
    re.IGNORECASE,
)
_LAYOUT_DISCARD_RE = re.compile(
    r"\b(?:do\s+not\s+reproduce\s+the\s+(?:full\s+)?wide|ignore\s+(?:the\s+)?plate\s+layout|"
    r"open\s+sky|park\s+bench|forest\s+behind|trees?\s+behind|foliage\s+behind|"
    r"shallow[- ]dof\s+night\s+rain\s+bokeh\s+behind)\b",
    re.IGNORECASE,
)
_PALETTE_ONLY_CLAUSE_RE = re.compile(
    r"use\s+attached\s+(?:[\w-]+\s+)?plate\s+only\s+for[^.;\)]+[.;\)]?",
    re.IGNORECASE,
)
_CANOPY_ARCH_RE = re.compile(
    r"\b(?:canopy\s+(?:roof|beam|beams|column|columns|stanchion|stanchions|overhang|ceiling|girder|arch)|"
    r"(?:steel|iron|overhead|dark)\s+canopy|riveted\s+(?:dark[- ]green\s+)?(?:steel|iron)|"
    r"overhead\s+(?:roof|beam|girder|sodium\s+canopy\s+lamp)|corrugated\s+(?:steel\s+)?roof)\b",
    re.IGNORECASE,
)
_INDOOR_ARCH_RE = re.compile(
    r"\b(?:wall|walls|ceiling|mullioned\s+(?:night\s+)?glass|wainscot|doorway|vestibule|window|pendant|corridor|room\s+interior)\b",
    re.IGNORECASE,
)
_WIDE_OR_FOOT_FRAMING_RE = re.compile(
    r"\b(?:wide|full[- ]body|low[- ]angle|low\s+detail|foot|footwear|boot|shoe|floor|insert|macro|establishing)\b",
    re.IGNORECASE,
)
_TIGHT_FACE_FRAMING_RE = re.compile(
    r"\b(?:close[- ]?up|mcu|chest[- ]?up|head[- ]and[- ]shoulders|portrait)\b",
    re.IGNORECASE,
)
_NEGATED_WARDROBE_CLAUSE_RE = re.compile(
    r"\b(?:no|zero|without|never|do\s+not\s+show|cropped\s+off[- ]frame|off[- ]frame|below\s+(?:the\s+)?bottom|above\s+(?:the\s+)?top)\b[^.;\n\)]{0,55}",
    re.IGNORECASE,
)
_FOOTWEAR_TOKEN_RE = re.compile(
    r"\b(?:work\s+boots?|ankle\s+boots?|leather\s+boots?|boots?|oxford\s+(?:dress\s+)?shoes?|"
    r"dress\s+shoes?|heeled\s+boots?|heels?|sneakers?|loafers?|shoes?|socks?|ankles?)\b",
    re.IGNORECASE,
)
_LOWER_LEG_TOKEN_RE = re.compile(
    r"\b(?:trousers?|pants?|jeans?|skirt|knees?|thighs?|calves)\b",
    re.IGNORECASE,
)
_WAIST_HARDWARE_TOKEN_RE = re.compile(
    r"\b(?:waist[- ]level\s+buttons?|buttons?\s+on\s+(?:her|his|the\s+)?(?:left|right)\s+placket|"
    r"buttoned\s+(?:closed\s+)?(?:cleanly\s+)?at\s+the\s+waist|leather\s+belt|belt\s+buckle|"
    r"hip[- ]height\s+(?:[\w-]+\s+){0,3}(?:lever|handle)|waist[- ]height\s+(?:[\w-]+\s+){0,3}(?:lever|handle))\b",
    re.IGNORECASE,
)
_LATERAL_HEAD_GAZE_RE = re.compile(
    r"\b(?:(?:head|face|nose|chin|eyes|gaze)\b[^.;\n]{0,65}\b(?:screen[- ](?:left|right)|3/4\s+(?:screen[- ])?(?:left|right)|"
    r"points?\s+(?:left|right)|toward\s+(?:the\s+)?(?:near\s+)?(?:left|right)\s+(?:border|edge)|off[- ]frame\s+(?:left|right))|"
    r"looking\s+(?:[\w-]+\s+){0,3}screen[- ](?:left|right)|short[- ]sided)\b",
    re.IGNORECASE,
)
_TORSO_YAW_ALIGN_RE = re.compile(
    r"\b(?:"
    r"(?:torso|shoulders?|sternum|chest(?!\s*[- ]up\b)|upper[- ]body(?!\s*(?:framing|crop|-up)\b))"
    r"(?:\s*(?:,|and|&)\s*(?:torso|shoulders?|sternum|chest(?!\s*[- ]up\b)|upper[- ]body|hips?|chin|nose|head|eyes))*"
    r"\s+(?:are\s+|is\s+|sit(?:s|ting)?\s+|stay(?:s|ing)?\s+|kept\s+|held\s+)?"
    r"(?:firmly\s+|cleanly\s+|naturally\s+|openly\s+|sharply\s+)?"
    r"(?:angled|turned|oriented|rotated|facing\s+(?:3/4|three[- ]quarter)|in\s+(?:a\s+)?(?:3/4|three[- ]quarter))"
    r"|"
    r"(?:3/4|three[- ]quarter)[- ](?:angled|turned|profile|oriented)\s+(?:[\w-]+\s+){0,2}(?:torso|shoulders?|upper[- ]body|stance)"
    r"|"
    r"far\s+(?:left\s+|right\s+)?shoulder\s+foreshortened"
    r")\b",
    re.IGNORECASE,
)
_FRONTAL_TORSO_CONTRADICTION_RE = re.compile(
    r"\b(?:frontal\s+(?:torso|shoulders?|chest)|(?:shoulders?|torso|chest)\s+(?:square|parallel|facing\s+straight)\s+"
    r"(?:to|toward)\s+(?:the\s+)?(?:camera|lens)|dead[- ]frontal)\b",
    re.IGNORECASE,
)
_FASTENER_OPEN_RE = re.compile(
    r"\b(?:unbuttoned(?:\s+and\s+open)?|worn\s+open|unzipped|open\s+(?:[\w-]+\s+){0,2}(?:blazer|jacket|coat|cardigan|trench))\b",
    re.IGNORECASE,
)
_FASTENER_CLOSED_RE = re.compile(
    r"\b(?:buttoned(?:\s+closed|\s+shut|\s+cleanly)?|fastened\s+closed|zipped\s+(?:closed|up|shut)|closed\s+single[- ]breasted)\b",
    re.IGNORECASE,
)
_PROP_ERASURE_RE = re.compile(
    r"\b(?:zero\s+objects?\s+on|nothing\s+on\s+the\s+(?:bench|table|desk|counter)|"
    r"bare\s+[\w\s]{0,24}(?:bench|table|desk|counter)\s+surface|"
    r"completely\s+empty\s+(?:bench|table|desk|counter))\b",
    re.IGNORECASE,
)
_LOCOMOTION_BRIDGE_RE = re.compile(
    r"\b(?:walks?\s+(?:toward|out|in|through|into|onto|back|away|up)|"
    r"steps?\s+(?:through|into|out|onto|inside|outside|forward)|"
    r"pushes?\s+(?:open\s+)?(?:the\s+)?(?:[\w-]+\s+){0,3}(?:door|gate)|"
    r"pulls?\s+open|opens?\s+(?:the\s+)?(?:[\w-]+\s+){0,3}(?:door|gate)|"
    r"crosses?\s+(?:the\s+)?threshold|enters?\s+(?:through|from|the)|"
    r"exits?\s+(?:through|into|the)|heads?\s+(?:toward|out|inside)|"
    r"turns?\s+(?:toward|away\s+toward)\s+(?:the\s+)?(?:stairs?|door|exit|gate)|"
    r"approaches?|footsteps|latch\s+(?:click|handle))\b",
    re.IGNORECASE,
)
_FROZEN_DOOR_SPAWN_RE = re.compile(
    r"\b(?:stands?\s+(?:completely\s+)?motionless|standing\s+(?:quietly|still|motionless)|already\s+standing)\b",
    re.IGNORECASE,
)
_OFFFRAME_ZONE_NEGATION_RE = re.compile(
    r"\b(?:off[- ]frame|never\s+show|cropped\s+out|strictly\s+outside|not\s+visible)\b",
    re.IGNORECASE,
)

# Context-aware empirical micro-manipulation risks on current I2V generators (distinct from safe macro actions like
# pushing open a room door or resting a closed folder on a table).
_MICRO_HANDOFF_RE = re.compile(
    r"\b(?:hands?\s+over|passes?\s+(?:the\s+)?(?:coin|pill|key|ring|pen|watch|card|syringe|clasp|needle)|"
    r"threads?\s+|unclasps?\s+|unlocks?\s+with\s+a\s+key|pours?\s+(?:liquid|water|tea|coffee)|"
    r"catches?\s+mid-air|drops?\s+(?:and\s+shatters?|onto\s+floor))\b",
    re.IGNORECASE,
)
_FINE_LIVE_TEXT_RE = re.compile(
    r"\b(?:writes?\s+legible|signs?\s+his\s+name\s+close-up|camera\s+reads?\s+the\s+printed\s+paragraph|"
    r"legible\s+handwriting\s+forming)\b",
    re.IGNORECASE,
)
_UNANCHORED_FLOOR_TO_FACE_RE = re.compile(
    r"\b(?:tilt[s-]?\s+up\s+from\s+(?:shoes|feet|boots|ankles)\s+(?:all\s+the\s+way\s+)?to\s+(?:face|eyes|head))\b",
    re.IGNORECASE,
)


@dataclass
class SimpleKeyframePlanItem:
    """Lightweight duck-typed replacement for KeyframeItem used by `lane_plan._planned` without pulling Playwright."""
    kf_id: str
    prompt: str
    reference_images: List[Path]
    aspect_ratio: str = "16:9"


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and wr.get(FLAG) is True


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> Optional[str]:
    try:
        if path.is_file():
            h = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 19), b""):
                    h.update(chunk)
            return h.hexdigest()
    except OSError:
        return None
    return None


def _stable_finding_id(shot_id: str, code: str, subject: str = "") -> str:
    raw = f"{shot_id}|{code}|{subject}".encode("utf-8")
    return f"MFC_{code}_{hashlib.sha256(raw).hexdigest()[:8].upper()}"


# --------------------------------------------------------------------------- Scene Package & Observed State
def load_scene_packages(
    bible: Optional[Mapping[str, Any]] = None,
    project_dir: Optional[Path | str] = None,
) -> List[Dict[str, Any]]:
    if isinstance(bible, Mapping) and isinstance(bible.get("scene_packages"), list):
        return [dict(x) for x in bible["scene_packages"] if isinstance(x, Mapping)]
    if project_dir is not None:
        p = Path(project_dir) / SCENE_PACKAGES_FILE
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8"))
            items = raw.get("scenes") if isinstance(raw, Mapping) else raw
            if isinstance(items, list):
                return [dict(x) for x in items if isinstance(x, Mapping)]
    return []


def load_authored_shots(
    project_dir: Path | str,
    authored_doc: Optional[Mapping[str, Any] | Sequence[Mapping[str, Any]]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    if authored_doc is None:
        p = Path(project_dir) / AUTHORED_SHOTS_FILE
        raw = json.loads(p.read_text(encoding="utf-8"))
    else:
        raw = authored_doc
    if isinstance(raw, Mapping):
        meta = {k: v for k, v in raw.items() if k != "shots"}
        shots = [dict(s) for s in (raw.get("shots") or []) if isinstance(s, Mapping)]
        return meta, shots
    if isinstance(raw, Sequence):
        return {}, [dict(s) for s in raw if isinstance(s, Mapping)]
    raise ValueError("authored_shots must be a JSON object with 'shots' or a list of shot objects.")


def _infer_physical_world(sp: Mapping[str, Any]) -> Dict[str, Any]:
    """Resolve explicit or inferred physical enclosure/weather boundary metadata for a ScenePackage."""
    pw = sp.get("physical_world") if isinstance(sp.get("physical_world"), Mapping) else {}
    loc_id = str(sp.get("location_id") or "")
    light = sp.get("lighting_motivation") if isinstance(sp.get("lighting_motivation"), Mapping) else {}
    weather_txt = str(light.get("weather") or "")
    views = sp.get("approved_views") if isinstance(sp.get("approved_views"), Mapping) else {}
    plate_txts = " ".join(
        str(v.get("plate_prompt") or "") for v in views.values() if isinstance(v, Mapping)
    )
    geo = sp.get("geography") if isinstance(sp.get("geography"), Mapping) else {}
    geo_txt = " ".join(str(x) for k in ("zones", "doors", "barriers") for x in (geo.get(k) or []))
    blob = " ".join([loc_id, weather_txt, plate_txts, geo_txt])

    enclosure = str(pw.get("enclosure") or "").strip().lower()
    if not enclosure:
        if _INDOOR_HINT_RE.search(blob):
            enclosure = "indoor_sealed"
        elif _CANOPY_HINT_RE.search(blob):
            enclosure = "covered_canopy"
        else:
            enclosure = "open_sky"

    weather_state = str(pw.get("weather_state") or "").strip().lower()
    if not weather_state:
        if _RAIN_HINT_RE.search(weather_txt) or _RAIN_HINT_RE.search(plate_txts):
            weather_state = "rain_outside_only" if enclosure in ("indoor_sealed", "covered_canopy") else "rain_direct"
        else:
            weather_state = "dry"

    anchors_raw = pw.get("required_architecture_anchors")
    anchors = [str(a).strip().lower() for a in anchors_raw if str(a).strip()] if isinstance(anchors_raw, list) else []
    return {
        "explicit": bool(pw),
        "enclosure": enclosure,
        "weather_state": weather_state,
        "required_architecture_anchors": anchors,
        "connected_locations": pw.get("connected_locations") if isinstance(pw.get("connected_locations"), Mapping) else {},
    }


def _check_weather_enclosure_prompt(
    prompt: str,
    pw: Mapping[str, Any],
    *,
    shot_id: str,
    field_name: str,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not prompt:
        return out
    enc = str(pw.get("enclosure") or "open_sky")
    wx = str(pw.get("weather_state") or "dry")
    if enc == "covered_canopy" and wx == "rain_outside_only":
        m_bad = _SHELTER_PIERCING_RAIN_RE.search(prompt)
        if m_bad:
            tok = m_bad.group(0)
            out.append({
                "finding_id": _stable_finding_id(shot_id, "WORLD_WEATHER_ENCLOSURE_CONTRADICTION", f"{field_name}_{tok.lower()}"),
                "code": "WORLD_WEATHER_ENCLOSURE_CONTRADICTION",
                "severity": "HARD",
                "shot_id": shot_id,
                "detail": (
                    f"{shot_id!r} {field_name} describes shelter-piercing rain ({tok!r}) under covered_canopy "
                    "(rain_outside_only). Keep roof interior/bench/actors strictly dry and place rain strictly outside the canopy drip-line."
                ),
            })
        elif _RAIN_HINT_RE.search(prompt) and not _DRY_SHELTER_BOUNDARY_RE.search(prompt):
            # Only require explicit drip-line boundary when prompt describes rain falling actively in the scene
            if re.search(r"\b(?:rain\s+falls?|falling\s+rain|steady\s+rain|pouring\s+rain)\b", prompt, re.IGNORECASE):
                out.append({
                    "finding_id": _stable_finding_id(shot_id, "WORLD_WEATHER_ENCLOSURE_CONTRADICTION", f"{field_name}_undelimited_rain"),
                    "code": "WORLD_WEATHER_ENCLOSURE_CONTRADICTION",
                    "severity": "HARD",
                    "shot_id": shot_id,
                    "detail": (
                        f"{shot_id!r} {field_name} describes active falling rain in a covered_canopy set without an "
                        "explicit dry-shelter boundary ('outside the canopy drip-line' / 'dry under roof')."
                    ),
                })
    elif enc == "indoor_sealed":
        m_in = _INDOOR_RAIN_LEAK_RE.search(prompt)
        if m_in and not _INDOOR_GLASS_BOUNDARY_RE.search(prompt):
            tok = m_in.group(0)
            out.append({
                "finding_id": _stable_finding_id(shot_id, "WORLD_WEATHER_ENCLOSURE_CONTRADICTION", f"{field_name}_{tok.lower()}"),
                "code": "WORLD_WEATHER_ENCLOSURE_CONTRADICTION",
                "severity": "HARD",
                "shot_id": shot_id,
                "detail": (
                    f"{shot_id!r} {field_name} puts rain/wetness ({tok!r}) inside an indoor_sealed set without "
                    "isolating precipitation strictly outside exterior windows/glass and keeping interior surfaces dry."
                ),
            })
    return out


def audit_scene_packages(
    scene_packages: Sequence[Mapping[str, Any]],
    *,
    project_dir: Optional[Path | str] = None,
    require_observed_lock: bool = False,
) -> List[Dict[str, Any]]:
    """Validate ScenePackage completeness, physical world bounds, and Planned vs Observed plate SHA-256 reconciliation."""
    findings: List[Dict[str, Any]] = []
    pdir = Path(project_dir) if project_dir is not None else None
    for idx, sp in enumerate(scene_packages):
        sc_id = str(sp.get("scene_id") or f"SCENE_{idx + 1:02d}").strip()
        pw = _infer_physical_world(sp)
        if pw["explicit"]:
            if pw["enclosure"] not in VALID_ENCLOSURES:
                findings.append({
                    "finding_id": _stable_finding_id(sc_id, "INVALID_PHYSICAL_WORLD_CONTRACT", "enclosure"),
                    "code": "INVALID_PHYSICAL_WORLD_CONTRACT",
                    "severity": "HARD",
                    "shot_id": sc_id,
                    "detail": f"ScenePackage {sc_id!r} physical_world.enclosure={pw['enclosure']!r} not in {sorted(VALID_ENCLOSURES)}.",
                })
            if pw["weather_state"] not in VALID_WEATHER_STATES:
                findings.append({
                    "finding_id": _stable_finding_id(sc_id, "INVALID_PHYSICAL_WORLD_CONTRACT", "weather_state"),
                    "code": "INVALID_PHYSICAL_WORLD_CONTRACT",
                    "severity": "HARD",
                    "shot_id": sc_id,
                    "detail": f"ScenePackage {sc_id!r} physical_world.weather_state={pw['weather_state']!r} not in {sorted(VALID_WEATHER_STATES)}.",
                })
        for req_key in ("location_id", "dramatic_objective", "resistance_conflict", "audience_focus"):
            if not str(sp.get(req_key) or "").strip():
                findings.append({
                    "finding_id": _stable_finding_id(sc_id, "SCENE_PACKAGE_INCOMPLETE", req_key),
                    "code": "SCENE_PACKAGE_INCOMPLETE",
                    "severity": "HARD",
                    "shot_id": sc_id,
                    "detail": f"ScenePackage {sc_id!r} is missing required pre-production field {req_key!r}.",
                })
        geo = sp.get("geography") if isinstance(sp.get("geography"), Mapping) else {}
        if not geo or not (geo.get("zones") or geo.get("camera_islands")):
            findings.append({
                "finding_id": _stable_finding_id(sc_id, "SCENE_GEOGRAPHY_MISSING"),
                "code": "SCENE_GEOGRAPHY_MISSING",
                "severity": "HARD",
                "shot_id": sc_id,
                "detail": f"ScenePackage {sc_id!r} must declare geography.zones or geography.camera_islands before shot writing.",
            })
        light = sp.get("lighting_motivation") if isinstance(sp.get("lighting_motivation"), Mapping) else {}
        if not str(light.get("key_source") or "").strip():
            findings.append({
                "finding_id": _stable_finding_id(sc_id, "SCENE_LIGHTING_UNMOTIVATED"),
                "code": "SCENE_LIGHTING_UNMOTIVATED",
                "severity": "WARN",
                "shot_id": sc_id,
                "detail": f"ScenePackage {sc_id!r} has no lighting_motivation.key_source; reverse-view key side may drift.",
            })

        views = sp.get("approved_views") if isinstance(sp.get("approved_views"), Mapping) else {}
        obs_map = sp.get("observed_reconciliation") if isinstance(sp.get("observed_reconciliation"), Mapping) else {}
        seen_plate_by_side: Dict[str, str] = {}
        for vid, vinfo in views.items():
            if not isinstance(vinfo, Mapping):
                continue
            plate_ref = str(vinfo.get("plate_ref") or "").strip()
            plate_prompt = str(vinfo.get("plate_prompt") or "").strip()
            if plate_prompt:
                findings.extend(
                    _check_weather_enclosure_prompt(plate_prompt, pw, shot_id=f"{sc_id}:{vid}", field_name="plate_prompt")
                )
            axis_side = str(vinfo.get("axis_side") or "").strip().lower()
            if bool(vinfo.get("horizontal_flip")):
                findings.append({
                    "finding_id": _stable_finding_id(sc_id, "REVERSE_VIEW_REQUIRES_DEDICATED_PLATE", str(vid)),
                    "code": "REVERSE_VIEW_REQUIRES_DEDICATED_PLATE",
                    "severity": "HARD",
                    "shot_id": sc_id,
                    "detail": f"View {vid!r} in {sc_id!r} sets horizontal_flip=true; author a dedicated reverse view plate instead.",
                })
            if plate_ref and axis_side in ("master", "reverse"):
                other_side = "reverse" if axis_side == "master" else "master"
                if seen_plate_by_side.get(other_side) == plate_ref:
                    findings.append({
                        "finding_id": _stable_finding_id(sc_id, "REVERSE_VIEW_REUSES_MASTER_PLATE", str(vid)),
                        "code": "REVERSE_VIEW_REUSES_MASTER_PLATE",
                        "severity": "HARD",
                        "shot_id": sc_id,
                        "detail": f"View {vid!r} ({axis_side}) reuses identical plate {plate_ref!r} as {other_side} view.",
                    })
                seen_plate_by_side[axis_side] = plate_ref

            if pdir is not None and plate_ref:
                plate_p = pdir / plate_ref
                rec = obs_map.get(plate_ref) if isinstance(obs_map.get(plate_ref), Mapping) else None
                live_sha = file_sha256(plate_p)
                if live_sha is not None and rec is not None and rec.get("plate_sha256"):
                    if str(rec.get("plate_sha256")) != live_sha:
                        findings.append({
                            "finding_id": _stable_finding_id(sc_id, "OBSERVED_PLATE_DRIFT_INVALIDATED", plate_ref),
                            "code": "OBSERVED_PLATE_DRIFT_INVALIDATED",
                            "severity": "HARD",
                            "shot_id": sc_id,
                            "detail": (
                                f"Observed-state lock for {plate_ref!r} in {sc_id!r} is stale "
                                f"(recorded={str(rec['plate_sha256'])[:12]} != disk={live_sha[:12]}). Re-review rendered pixels."
                            ),
                        })
                elif require_observed_lock:
                    if live_sha is None:
                        findings.append({
                            "finding_id": _stable_finding_id(sc_id, "OBSERVED_PLATE_MISSING", plate_ref),
                            "code": "OBSERVED_PLATE_MISSING",
                            "severity": "HARD",
                            "shot_id": sc_id,
                            "detail": f"Plate {plate_ref!r} for view {vid!r} ({sc_id!r}) does not exist on disk yet.",
                        })
                    elif not rec or str(rec.get("status") or "") != "OBSERVED_VERIFIED":
                        findings.append({
                            "finding_id": _stable_finding_id(sc_id, "OBSERVED_STATE_UNRECONCILED", plate_ref),
                            "code": "OBSERVED_STATE_UNRECONCILED",
                            "severity": "HARD",
                            "shot_id": sc_id,
                            "detail": f"Plate {plate_ref!r} ({sc_id!r}) exists on disk but has no OBSERVED_VERIFIED pixel reconciliation.",
                        })
    return findings


def record_observed_plate(
    project_dir: Path | str,
    scene_id: str,
    plate_ref: str,
    *,
    observed_landmarks: Sequence[str],
    reviewed_by: str,
    notes: str = "",
) -> Dict[str, Any]:
    """Bind an independent reviewer's pixel observations to the exact SHA-256 of `<project_dir>/<plate_ref>`."""
    pdir = Path(project_dir)
    sp_path = pdir / SCENE_PACKAGES_FILE
    if not sp_path.is_file():
        raise FileNotFoundError(f"Missing {sp_path}")
    plate_path = pdir / plate_ref
    sha = file_sha256(plate_path)
    if not sha:
        raise FileNotFoundError(f"Plate file missing or unreadable: {plate_path}")
    doc = json.loads(sp_path.read_text(encoding="utf-8"))
    scenes = doc.get("scenes") if isinstance(doc, dict) else doc
    if not isinstance(scenes, list):
        raise ValueError("Invalid scene_packages.json structure")
    updated = None
    for sc in scenes:
        if isinstance(sc, dict) and str(sc.get("scene_id") or "") == scene_id:
            obs = sc.setdefault("observed_reconciliation", {})
            rec = {
                "status": "OBSERVED_VERIFIED",
                "plate_sha256": sha,
                "observed_landmarks": [str(x) for x in observed_landmarks if str(x).strip()],
                "reviewed_by": str(reviewed_by).strip(),
                "notes": str(notes).strip(),
                "verified_at": datetime.now(timezone.utc).isoformat(),
            }
            obs[plate_ref] = rec
            updated = rec
            break
    if updated is None:
        raise KeyError(f"scene_id={scene_id!r} not found in {sp_path}")
    sp_path.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return updated


# --------------------------------------------------------------------------- Compositional Camera Measurement Contract
def resolve_compositional_trajectory_contract(shot: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Map an open `camera_contract` onto composable CV measurement primitives (or explicit `UNVERIFIED`)."""
    cc = shot.get("camera_contract")
    if not isinstance(cc, Mapping):
        return None
    prim = str(cc.get("motion_primitive") or "").strip().lower()
    if not prim:
        return None
    forbid_faces = bool(cc.get("forbid_faces", False))
    req_face = bool(cc.get("require_face_continuous", False))
    max_roll = float(cc.get("roll_max_deg") if cc.get("roll_max_deg") is not None else 2.5)

    if prim not in VALID_MOTION_PRIMITIVES or prim == "custom_unverified" or (forbid_faces and req_face):
        reason = (
            "contradictory_face_flags"
            if (forbid_faces and req_face)
            else f"uncalibrated_motion_primitive:{prim}"
        )
        return {
            "kind": "unverified_custom_motion",
            "motion_primitive": prim,
            "unverified": True,
            "reason": reason,
        }
    if prim == "static_face_free" or (prim == "locked_static" and forbid_faces):
        return {
            "kind": "static_face_free",
            "technique": str(cc.get("preset_ref") or "open_static_face_free"),
            "forbid_faces": True,
            "require_face_continuous": False,
            "check_focus_shift": False,
        }
    if prim == "locked_static":
        return None
    if prim == "lateral_slider":
        direction = str(cc.get("direction") or "right").strip().lower()
        if direction not in ("left", "right"):
            return {
                "kind": "unverified_custom_motion",
                "motion_primitive": prim,
                "unverified": True,
                "reason": f"unsupported_lateral_direction:{direction}",
            }
        return {
            "kind": "lateral_slider",
            "direction": direction,
            "expected_tx_sign": -1 if direction == "right" else 1,
            "min_tx_px": float(cc.get("min_tx_px") or 8.0),
            "max_ty_ratio": float(cc.get("max_ty_ratio") or 0.45),
            "max_zoom_pct": float(cc.get("max_zoom_pct") or 6.5),
            "max_roll_deg": max_roll,
            "min_monotonicity": float(cc.get("min_monotonicity") or 0.65),
            "max_bg_residual_l1": float(cc.get("max_bg_residual_l1") or 18.0),
            "forbid_faces": forbid_faces,
            "require_face_continuous": req_face,
            "check_focus_shift": False,
        }
    if prim == "dolly_push_in":
        return {
            "kind": "dolly_push_in",
            "direction": "forward",
            "min_scale_pct": float(cc.get("min_scale_pct") or 2.0),
            "max_scale_pct": float(cc.get("max_scale_pct") or 22.0),
            "max_lateral_drift_px": float(cc.get("max_lateral_drift_px") or 42.0),
            "max_roll_deg": max_roll,
            "min_monotonicity": float(cc.get("min_monotonicity") or 0.60),
            "max_bg_residual_l1": float(cc.get("max_bg_residual_l1") or 20.0),
            "forbid_faces": forbid_faces,
            "require_face_continuous": req_face,
            "check_focus_shift": False,
        }
    if prim == "rack_focus":
        return {
            "kind": "rack_focus",
            "focus_direction": str(cc.get("focus_direction") or "fg_to_bg"),
            "max_drift_px": float(cc.get("max_drift_px") or 18.0),
            "max_zoom_pct": float(cc.get("max_zoom_pct") or 5.0),
            "max_roll_deg": min(max_roll, 2.0),
            "forbid_faces": forbid_faces,
            "require_face_continuous": req_face,
            "check_focus_shift": True,
        }
    if prim == "vertical_tilt_up_face_free":
        if not forbid_faces:
            return {
                "kind": "unverified_custom_motion",
                "motion_primitive": prim,
                "unverified": True,
                "reason": "vertical_tilt_up_with_face_lacks_end_frame_anchor_verification",
            }
        return {
            "kind": "vertical_tilt_up_face_free",
            "technique": str(cc.get("preset_ref") or "open_vertical_tilt_up_face_free"),
            "direction": "up",
            "expected_ty_sign": 1,
            "min_ty_px": float(cc.get("min_ty_px") or 10.0),
            "max_tx_ratio": float(cc.get("max_tx_ratio") or 0.65),
            "max_zoom_pct": float(cc.get("max_zoom_pct") or 18.0),
            "max_roll_deg": max_roll,
            "min_monotonicity": float(cc.get("min_monotonicity") or 0.60),
            "max_bg_residual_l1": float(cc.get("max_bg_residual_l1") or 22.0),
            "forbid_faces": True,
            "require_face_continuous": False,
            "check_focus_shift": False,
        }
    return None


# --------------------------------------------------------------------------- Shot Contract Validation & State Replay
def _action_risk_diagnostics(shot: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Differentiate high-risk empirical micro-actions from safe macro actions without banning verbs blindly."""
    out: List[Dict[str, Any]] = []
    sid = str(shot.get("shot_id") or "SHOT")
    perf = shot.get("performance_card") if isinstance(shot.get("performance_card"), Mapping) else {}
    pa = shot.get("prompt_authored") if isinstance(shot.get("prompt_authored"), Mapping) else {}
    probe = " ".join([
        str(perf.get("physical_action") or ""),
        str(shot.get("action_summary") or ""),
        str(pa.get("video_prompt") or ""),
    ])
    m_micro = _MICRO_HANDOFF_RE.search(probe)
    if m_micro and not bool((shot.get("overrides") or {}).get("empirical_action_pilot_approved")):
        tok = m_micro.group(0)
        out.append({
            "finding_id": _stable_finding_id(sid, "EMPIRICAL_MICRO_ACTION_RISK", tok.lower()),
            "code": "EMPIRICAL_MICRO_ACTION_RISK",
            "severity": "HARD",
            "risk_category": "empirical_generator_risk",
            "shot_id": sid,
            "action": tok,
            "violated_constraint": "small_object_handoff_or_fluid_physics",
            "detail": (
                f"Shot {sid!r} authors high-risk small-object/fluid action ({tok!r}). "
                "Restage via pre-placed prop insert, reaction cut + off-screen foley, or set "
                "overrides.empirical_action_pilot_approved=true only for a measured test take."
            ),
            "feasible_alternatives": [
                "Cut to stationary close-up insert of the object already resting on surface before/after touch",
                "Hold on listener reaction shot while off-screen foley carries the handoff/clasp sound",
            ],
        })
    m_txt = _FINE_LIVE_TEXT_RE.search(probe)
    if m_txt:
        tok = m_txt.group(0)
        out.append({
            "finding_id": _stable_finding_id(sid, "EMPIRICAL_LIVE_TEXT_GENERATION_RISK", tok.lower()),
            "code": "EMPIRICAL_LIVE_TEXT_GENERATION_RISK",
            "severity": "HARD",
            "risk_category": "empirical_generator_risk",
            "shot_id": sid,
            "action": tok,
            "violated_constraint": "live_video_legible_writing",
            "detail": f"Shot {sid!r} asks the video generator to form legible text live ({tok!r}); use deterministic readable insert or reaction cut.",
            "feasible_alternatives": [
                "Frame actor's upper chest/face signing while lower page stays below frame, then cut to deterministic static insert",
            ],
        })
    m_ftf = _UNANCHORED_FLOOR_TO_FACE_RE.search(probe)
    if m_ftf:
        tok = m_ftf.group(0)
        out.append({
            "finding_id": _stable_finding_id(sid, "UNANCHORED_SINGLE_CLIP_TILT_TO_FACE", tok.lower()),
            "code": "UNANCHORED_SINGLE_CLIP_TILT_TO_FACE",
            "severity": "HARD",
            "risk_category": "identity_unanchored_motion",
            "shot_id": sid,
            "action": tok,
            "violated_constraint": "face_absent_in_frame0_without_end_frame_anchor",
            "detail": f"Shot {sid!r} tilts from shoes/floor to face in one unanchored I2V clip ({tok!r}); split at waist/door handle (Match-on-Action).",
            "feasible_alternatives": [
                "2-shot Match-on-Action: face-free 0.25m->1.05m tilt to hand on door/rail, then cut to character-anchored waist-up shot",
            ],
        })
    return out


def validate_authored_contracts(
    shots: Sequence[Mapping[str, Any]],
    bible: Mapping[str, Any],
    *,
    scene_packages: Optional[Sequence[Mapping[str, Any]]] = None,
    project_dir: Optional[Path | str] = None,
    max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
    require_observed_lock: bool = False,
) -> Dict[str, Any]:
    """Validate ScenePackages + authored shots without mutating any authored field."""
    sps = list(scene_packages) if scene_packages is not None else load_scene_packages(bible, project_dir)
    findings: List[Dict[str, Any]] = []
    if sps:
        findings.extend(audit_scene_packages(sps, project_dir=project_dir, require_observed_lock=require_observed_lock))

    sp_by_id = {str(s.get("scene_id") or ""): s for s in sps if s.get("scene_id")}
    pw_by_scene = {sc_k: _infer_physical_world(sp_v) for sc_k, sp_v in sp_by_id.items()}
    known_chars = {str(c.get("id") or "") for c in (bible.get("characters") or []) if isinstance(c, Mapping) and c.get("id")}
    char_name_by_id = {
        str(c.get("id") or ""): str(c.get("name") or "").strip()
        for c in (bible.get("characters") or [])
        if isinstance(c, Mapping) and c.get("id")
    }
    known_locs = {str(l.get("id") or "") for l in (bible.get("locations") or []) if isinstance(l, Mapping) and l.get("id")}

    prev_by_scene: Dict[str, Mapping[str, Any]] = {}
    prev_global: Optional[Mapping[str, Any]] = None
    ever_seen_chars: set = set()
    scene_active_world_props: Dict[str, set] = {}
    char_fastener_state: Dict[str, Tuple[str, str]] = {}
    for idx, sh in enumerate(shots):
        sid = str(sh.get("shot_id") or f"SHOT_{idx + 1:03d}")
        sc_id = str(sh.get("scene_id") or "SC01")
        loc_id = str(sh.get("location") or "")
        view_id = str(sh.get("view_id") or "")
        overrides = sh.get("overrides") if isinstance(sh.get("overrides"), Mapping) else {}

        if known_locs and loc_id not in known_locs:
            findings.append({
                "finding_id": _stable_finding_id(sid, "UNKNOWN_LOCATION", loc_id),
                "code": "UNKNOWN_LOCATION",
                "severity": "HARD",
                "shot_id": sid,
                "detail": f"Shot {sid!r} references undeclared location {loc_id!r}.",
            })

        sp = sp_by_id.get(sc_id)
        if sp is not None:
            views = sp.get("approved_views") if isinstance(sp.get("approved_views"), Mapping) else {}
            if views and view_id and view_id not in views:
                findings.append({
                    "finding_id": _stable_finding_id(sid, "UNDECLARED_SCENE_VIEW", view_id),
                    "code": "UNDECLARED_SCENE_VIEW",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": f"Shot {sid!r} uses view_id={view_id!r} not declared in ScenePackage {sc_id!r} approved_views.",
                })

        # Prompt presence & non-destructive budget check
        pa = sh.get("prompt_authored") if isinstance(sh.get("prompt_authored"), Mapping) else {}
        kf_p = str(pa.get("keyframe_prompt") or "").strip()
        vid_p = str(pa.get("video_prompt") or "").strip()
        if not kf_p or not vid_p:
            findings.append({
                "finding_id": _stable_finding_id(sid, "MISSING_AUTHORED_PROMPT"),
                "code": "MISSING_AUTHORED_PROMPT",
                "severity": "HARD",
                "shot_id": sid,
                "detail": f"Shot {sid!r} must provide both prompt_authored.keyframe_prompt and prompt_authored.video_prompt.",
            })
        for p_label, p_val in (("keyframe_prompt", kf_p), ("video_prompt", vid_p)):
            if len(p_val) > max_prompt_chars:
                overflow = len(p_val) - max_prompt_chars
                findings.append({
                    "finding_id": _stable_finding_id(sid, "PROMPT_BUDGET_OVERFLOW", p_label),
                    "code": "PROMPT_BUDGET_OVERFLOW",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": (
                        f"Shot {sid!r} {p_label} is {len(p_val)} chars (limit={max_prompt_chars}, overflow=+{overflow}). "
                        "Condense authored phrasing directly; silent truncation is prohibited."
                    ),
                })

        # Aspect ratio & duration window vs spoken dialogue + pauses + handles + optional route capability bounds
        req_aspect = str(sh.get("aspect_ratio") or "16:9").strip()
        if req_aspect != "16:9" and not bool(overrides.get("allow_aspect_crop")):
            findings.append({
                "finding_id": _stable_finding_id(sid, "ASPECT_CONVERSION_CONFLICT", req_aspect),
                "code": "ASPECT_CONVERSION_CONFLICT",
                "severity": "HARD",
                "shot_id": sid,
                "detail": f"Shot {sid!r} requests aspect_ratio={req_aspect!r} (!= '16:9') without overrides.allow_aspect_crop.",
            })

        dur_req = float(sh.get("duration_s") if sh.get("duration_s") is not None else 5.0)
        trim_req = float(sh.get("target_trim_duration_s") if sh.get("target_trim_duration_s") is not None else dur_req)
        if dur_req <= 0.0 or trim_req <= 0.0:
            findings.append({
                "finding_id": _stable_finding_id(sid, "INVALID_NON_POSITIVE_DURATION"),
                "code": "INVALID_NON_POSITIVE_DURATION",
                "severity": "HARD",
                "shot_id": sid,
                "detail": f"Shot {sid!r} duration_s ({dur_req:.2f}s) and target_trim_duration_s ({trim_req:.2f}s) must be > 0.",
            })
        route_caps = bible.get("route_capabilities") if isinstance(bible.get("route_capabilities"), Mapping) else {}
        bounds_raw = route_caps.get("duration_bounds_s")
        if isinstance(bounds_raw, (list, tuple)) and len(bounds_raw) == 2:
            b_min, b_max = float(bounds_raw[0]), float(bounds_raw[1])
            if not (b_min - 1e-6 <= dur_req <= b_max + 1e-6):
                findings.append({
                    "finding_id": _stable_finding_id(sid, "DURATION_OUTSIDE_ROUTE_CAPABILITIES"),
                    "code": "DURATION_OUTSIDE_ROUTE_CAPABILITIES",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": (
                        f"Shot {sid!r} duration_s={dur_req:.2f}s is outside declared route_capabilities.duration_bounds_s "
                        f"[{b_min:.2f}s, {b_max:.2f}s]; silent clamping is prohibited."
                    ),
                })
        dlg = str(sh.get("dialogue") or "").strip()
        perf = sh.get("performance_card") if isinstance(sh.get("performance_card"), Mapping) else {}
        p_before = float(perf.get("pause_before_s") or 0.0)
        p_after = float(perf.get("pause_after_s") or 0.0)
        if dlg:
            words = len(dlg.split())
            min_needed_s = round(words / float(route_caps.get("speech_cadence_rate") or _SPEECH_CADENCE_RATE) + p_before + p_after + 0.35, 2)
            if min_needed_s > dur_req + 0.25:
                findings.append({
                    "finding_id": _stable_finding_id(sid, "DURATION_WINDOW_OVERFLOW"),
                    "code": "DURATION_WINDOW_OVERFLOW",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": (
                        f"Shot {sid!r} dialogue ({words} words) + pauses ({p_before + p_after:.2f}s) needs >={min_needed_s:.2f}s "
                        f"but duration_s={dur_req:.2f}s."
                    ),
                })
        if trim_req > dur_req + 1e-6:
            findings.append({
                "finding_id": _stable_finding_id(sid, "TRIM_EXCEEDS_CONTAINER_DURATION"),
                "code": "TRIM_EXCEEDS_CONTAINER_DURATION",
                "severity": "HARD",
                "shot_id": sid,
                "detail": f"Shot {sid!r} target_trim_duration_s ({trim_req:.2f}s) exceeds duration_s ({dur_req:.2f}s).",
            })

        # Empirical physical action risk checks
        findings.extend(_action_risk_diagnostics(sh))

        # Physical world weather-vs-enclosure, architectural anchor preservation, framing-scoped wardrobe, prop negation
        pw = pw_by_scene.get(sc_id)
        cc_cur = sh.get("camera_contract") if isinstance(sh.get("camera_contract"), Mapping) else {}
        lens_cur = float(cc_cur.get("lens_mm") or sh.get("lens_mm") or 50.0)
        framing_cur = str(cc_cur.get("framing") or sh.get("framing") or "")
        if pw is not None:
            findings.extend(_check_weather_enclosure_prompt(kf_p, pw, shot_id=sid, field_name="keyframe_prompt"))
            findings.extend(_check_weather_enclosure_prompt(vid_p, pw, shot_id=sid, field_name="video_prompt"))

            enc = str(pw.get("enclosure") or "open_sky")
            if (
                enc in ("covered_canopy", "indoor_sealed")
                and lens_cur <= 55.0
                and not re.search(r"\b(?:insert|macro|detail|low\s+detail)\b", framing_cur, re.IGNORECASE)
                and _LAYOUT_DISCARD_RE.search(kf_p)
            ):
                kf_no_palette = _PALETTE_ONLY_CLAUSE_RE.sub(" ", kf_p)
                custom_anchors = pw.get("required_architecture_anchors") or []
                has_custom = any(a in kf_no_palette.lower() for a in custom_anchors)
                has_default = bool(
                    _CANOPY_ARCH_RE.search(kf_no_palette)
                    if enc == "covered_canopy"
                    else _INDOOR_ARCH_RE.search(kf_no_palette)
                )
                if not (has_custom or has_default):
                    findings.append({
                        "finding_id": _stable_finding_id(sid, "WORLD_SET_ENCLOSURE_DROPPED", enc),
                        "code": "WORLD_SET_ENCLOSURE_DROPPED",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"Shot {sid!r} ({lens_cur:.0f}mm) discards wide plate layout inside {enc!r} set without "
                            "naming any visible structural enclosure cue (e.g. overhead steel canopy roof/columns or interior walls/glass). "
                            "Image generators will place the subject outdoors in an unrelated environment."
                        ),
                    })

        # Framing-scoped wardrobe guard: prevent off-frame boots/shoes/trousers/waist-fasteners in tight/medium crops
        # (prevents 3-leg mutations, wide-angle pull-backs, and waist-button/door-handle migration onto upper chest/sleeves!)
        is_tight_face = bool(_TIGHT_FACE_FRAMING_RE.search(framing_cur))
        kf_pos = _NEGATED_WARDROBE_CLAUSE_RE.sub(" ", kf_p) if kf_p else ""
        if kf_p and (lens_cur >= 50.0 or is_tight_face) and not _WIDE_OR_FOOT_FRAMING_RE.search(framing_cur):
            m_foot = _FOOTWEAR_TOKEN_RE.search(kf_pos)
            m_leg = _LOWER_LEG_TOKEN_RE.search(kf_pos) if (lens_cur >= 65.0 or is_tight_face) else None
            m_waist = _WAIST_HARDWARE_TOKEN_RE.search(kf_pos) if (lens_cur >= 65.0 or is_tight_face) else None
            bad_tok = (
                m_foot.group(0)
                if m_foot
                else (m_leg.group(0) if m_leg else (m_waist.group(0) if m_waist else ""))
            )
            if bad_tok and not bool(overrides.get("allow_offframe_wardrobe_tokens")):
                findings.append({
                    "finding_id": _stable_finding_id(sid, "FRAMING_OFFFRAME_LOWER_BODY_TOKEN", bad_tok.lower()),
                    "code": "FRAMING_OFFFRAME_LOWER_BODY_TOKEN",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": (
                        f"Shot {sid!r} ({lens_cur:.0f}mm {framing_cur!r}) includes off-frame lower-body/waist token {bad_tok!r} "
                        "in keyframe_prompt. Strip shoes/boots/trousers and waist-level buttons/belts/handles from medium/close-up "
                        "prompts to prevent wide-angle pull-backs, extra limbs, and hardware migrating onto chest/sleeves."
                    ),
                })

        # State declarations & cross-shot replay
        st_pre = sh.get("state_pre") if isinstance(sh.get("state_pre"), Mapping) else {}
        st_post = sh.get("state_post") if isinstance(sh.get("state_post"), Mapping) else {}
        chars_pre = st_pre.get("characters") if isinstance(st_pre.get("characters"), Mapping) else {}
        chars_post = st_post.get("characters") if isinstance(st_post.get("characters"), Mapping) else {}
        curr_vis_cids = [
            str(cid)
            for cid, crow in chars_pre.items()
            if isinstance(crow, Mapping) and bool(crow.get("present", True)) and bool(crow.get("visible_in_frame"))
        ]
        forbid_faces_cur = bool(cc_cur.get("forbid_faces"))
        is_insert_detail_early = bool(re.search(r"\b(?:insert|macro|detail|low\s+detail|footwear)\b", framing_cur, re.IGNORECASE))

        # Cervical Head-Torso Yaw Alignment Gate: prevent frontal-shoulders + wrenched-sideways-head "owl-neck" ("co veo")
        if (
            kf_p
            and len(curr_vis_cids) == 1
            and not forbid_faces_cur
            and not is_insert_detail_early
            and (lens_cur >= 45.0 or is_tight_face)
            and not bool(overrides.get("allow_head_over_shoulder_turn"))
        ):
            look_room_cur = str(cc_cur.get("look_room") or "").strip().lower()
            has_lat_head = bool(_LATERAL_HEAD_GAZE_RE.search(kf_p)) or look_room_cur == "short_sided_tension"
            has_frontal_contra = bool(_FRONTAL_TORSO_CONTRADICTION_RE.search(kf_p))
            has_torso_yaw = bool(_TORSO_YAW_ALIGN_RE.search(kf_p))
            if has_lat_head and (has_frontal_contra or not has_torso_yaw):
                why_torsion = (
                    "contradicts lateral head gaze with square/frontal shoulders"
                    if has_frontal_contra
                    else "turns head/face/eyes laterally without explicitly angling torso and shoulders 3/4 in the same direction"
                )
                findings.append({
                    "finding_id": _stable_finding_id(sid, "ANATOMY_HEAD_TORSO_TORSION_RISK", curr_vis_cids[0]),
                    "code": "ANATOMY_HEAD_TORSO_TORSION_RISK",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": (
                        f"Shot {sid!r} ({lens_cur:.0f}mm {framing_cur!r}, {curr_vis_cids[0]!r}) {why_torsion}. "
                        "Image generators default to 0-deg passport-frontal shoulders + 55-deg wrenched 'owl-neck'. "
                        "Explicitly angle torso and shoulders 3/4 toward the gaze direction (near shoulder foreground, "
                        "far shoulder foreshortened, |head_yaw - torso_yaw| <= 20 deg) or set overrides.allow_head_over_shoulder_turn=true."
                    ),
                })
        world_props_pre = st_pre.get("world_props") if isinstance(st_pre.get("world_props"), Mapping) else {}
        active_sc_props = scene_active_world_props.setdefault(sc_id, set())
        explicitly_removed_props: set = set()
        for wp_name, wp_row in world_props_pre.items():
            if isinstance(wp_row, Mapping) and ("present" in wp_row) and not bool(wp_row.get("present")):
                active_sc_props.discard(str(wp_name))
                explicitly_removed_props.add(str(wp_name))
            else:
                active_sc_props.add(str(wp_name))
        # Also track props mentioned on benches/tables in scene's audience_focus unless explicitly removed via world_props
        if not world_props_pre and sp is not None and re.search(r"\b(?:ledger|folder|bag|case|book|box|cup)\b", str(sp.get("audience_focus") or ""), re.IGNORECASE):
            if re.search(r"\b(?:on\s+(?:the\s+)?(?:[\w-]+\s+){0,2}(?:bench|table|desk|counter))\b", str(sp.get("audience_focus") or ""), re.IGNORECASE):
                active_sc_props.add("SCENE_FOCUS_PROP")
        if explicitly_removed_props:
            active_sc_props.discard("SCENE_FOCUS_PROP")
        visible_held_props = {
            str(pr)
            for c_row in chars_pre.values()
            if isinstance(c_row, Mapping) and c_row.get("visible_in_frame")
            for pr in (c_row.get("props_held") or [])
        }
        if (active_sc_props or visible_held_props) and _PROP_ERASURE_RE.search(kf_p):
            m_pe = _PROP_ERASURE_RE.search(kf_p)
            findings.append({
                "finding_id": _stable_finding_id(sid, "PROP_NEGATION_CONTRADICTION"),
                "code": "PROP_NEGATION_CONTRADICTION",
                "severity": "HARD",
                "shot_id": sid,
                "detail": (
                    f"Shot {sid!r} keyframe_prompt uses blanket surface-erasure phrasing ({m_pe.group(0)!r}) while "
                    f"active scene/held props ({sorted(active_sc_props | visible_held_props)}) exist in {sc_id!r}."
                ),
            })

        # Visible-zone occupancy consistency: never show an empty zone/bench/door when a present character occupies it
        view_obj_cur = (
            (sp.get("approved_views") or {}).get(view_id)
            if isinstance(sp, Mapping) and isinstance(sp.get("approved_views"), Mapping)
            else None
        )
        is_insert_or_detail = bool(re.search(r"\b(?:insert|macro|detail|low\s+detail|footwear)\b", framing_cur, re.IGNORECASE))
        explicit_vis_zones = set(
            str(z) for z in (cc_cur.get("visible_zones") or ([] if is_insert_or_detail else (view_obj_cur.get("visible_zones") if isinstance(view_obj_cur, Mapping) else [])) or [])
        )
        is_wide_master_view = (
            not is_insert_or_detail
            and (
                lens_cur <= 40.0
                or (isinstance(view_obj_cur, Mapping) and str(view_obj_cur.get("axis_side") or "").lower() == "master" and lens_cur <= 45.0)
            )
        )
        plate_prompt_cur = str(view_obj_cur.get("plate_prompt") or "") if isinstance(view_obj_cur, Mapping) else ""
        kf_clean_vis = _OFFFRAME_ZONE_NEGATION_RE.sub(" ", kf_p)
        for cid, c_row in chars_pre.items():
            if not isinstance(c_row, Mapping):
                continue
            if bool(c_row.get("present")) and not bool(c_row.get("visible_in_frame")):
                czone = str(c_row.get("zone") or "").strip()
                if not czone:
                    continue
                zone_in_view = czone in explicit_vis_zones
                if not zone_in_view and is_wide_master_view:
                    # Infer landmark noun from zone name (e.g., WEST_BENCH_CANOPY -> bench, VESTIBULE_DOOR_RIGHT -> door/vestibule)
                    z_tokens = [
                        t.lower() for t in re.split(r"[^A-Za-z0-9]+", czone)
                        if t.lower() in ("bench", "door", "vestibule", "counter", "desk", "table", "bed", "chair", "sofa", "gate", "stairs", "stair")
                    ]
                    if z_tokens:
                        in_kf_or_plate = any(
                            re.search(rf"\b{re.escape(zt)}\b", kf_clean_vis, re.IGNORECASE)
                            or re.search(rf"\b{re.escape(zt)}\b", plate_prompt_cur, re.IGNORECASE)
                            for zt in z_tokens
                        )
                        explicitly_cropped = any(
                            re.search(rf"\b{re.escape(zt)}\b[^.\n]{{0,40}}(?:off[- ]frame|cropped|never\s+show)", kf_p, re.IGNORECASE)
                            for zt in z_tokens
                        )
                        if in_kf_or_plate and not explicitly_cropped:
                            zone_in_view = True
                if zone_in_view and not bool(overrides.get("allow_occluded_in_visible_zone")):
                    findings.append({
                        "finding_id": _stable_finding_id(sid, "VISIBLE_ZONE_MISSING_CHARACTER", str(cid)),
                        "code": "VISIBLE_ZONE_MISSING_CHARACTER",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"Shot {sid!r} frames zone {czone!r} in view ({view_id!r}, {lens_cur:.0f}mm) while {cid!r} "
                            "is marked present=true, visible_in_frame=false (empty-bench/vanishing-cast paradox). "
                            "Include the character in frame, move them out before the shot, or tighten framing so their zone is strictly off-frame."
                        ),
                    })
        for cid in set(chars_pre) | set(chars_post):
            if known_chars and cid not in known_chars:
                findings.append({
                    "finding_id": _stable_finding_id(sid, "UNKNOWN_CHARACTER_IN_STATE", str(cid)),
                    "code": "UNKNOWN_CHARACTER_IN_STATE",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": f"Shot {sid!r} declares state for unknown character {cid!r}.",
                })
        for st_label, ch_map in (("state_pre", chars_pre), ("state_post", chars_post)):
            for cid, c_row in ch_map.items():
                if isinstance(c_row, Mapping) and ("present" in c_row) and not bool(c_row.get("present")) and bool(c_row.get("visible_in_frame")):
                    findings.append({
                        "finding_id": _stable_finding_id(sid, "STATE_IMPOSSIBLE_VISIBILITY_WHEN_ABSENT", f"{st_label}_{cid}"),
                        "code": "STATE_IMPOSSIBLE_VISIBILITY_WHEN_ABSENT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"Shot {sid!r} {st_label} sets {cid!r} present=false with visible_in_frame=true.",
                    })

        trans_global = sh.get("transitions") if isinstance(sh.get("transitions"), Mapping) else {}
        entered_global = set(trans_global.get("entering") or [])
        exited_global = set(trans_global.get("exiting") or [])

        # Unconditional Entrance Causality Gate (fires even on first shot of a new scene_id — never bypassed by scene reset!)
        if entered_global:
            ent_mode_g = str(trans_global.get("entrance_mode") or "").strip().lower()
            ent_probe_g = " ".join([str(perf.get("physical_action") or ""), vid_p])
            has_arrival_g = bool(_LOCOMOTION_BRIDGE_RE.search(ent_probe_g))
            frozen_spawn_g = bool(_FROZEN_DOOR_SPAWN_RE.search(ent_probe_g)) and not has_arrival_g
            for cid in sorted(entered_global):
                is_first_ever = cid not in ever_seen_chars
                if is_first_ever:
                    if ent_mode_g not in ("on_camera_arrival", "threshold_approach") or not has_arrival_g or frozen_spawn_g:
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "NARRATIVE_UNMOTIVATED_ENTRANCE", str(cid)),
                            "code": "NARRATIVE_UNMOTIVATED_ENTRANCE",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Brand-new character {cid!r} enters in {sid!r} without an active arrival beat "
                                "(requires transitions.entrance_mode in ['on_camera_arrival','threshold_approach'] AND "
                                "actual door-opening / stepping-in / footsteps approach motion, never frozen doorway teleport)."
                            ),
                        })
                else:
                    if ent_mode_g not in VALID_ENTRANCE_MODES and not has_arrival_g:
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "NARRATIVE_UNMOTIVATED_ENTRANCE", str(cid)),
                            "code": "NARRATIVE_UNMOTIVATED_ENTRANCE",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Character {cid!r} uses transitions.entering in {sid!r} without transitions.entrance_mode "
                                f"({sorted(VALID_ENTRANCE_MODES)}) or visible arrival/threshold motion."
                            ),
                        })

        # Cross-scene location transition & cast continuity gate (NEVER reset blindly at scene boundaries!)
        st_tr_cur = sh.get("scene_transition") if isinstance(sh.get("scene_transition"), Mapping) else {}
        tr_kind_cur = str(st_tr_cur.get("kind") or "").strip().lower()
        wardrobe_changed_g = set(trans_global.get("wardrobe_change") or [])
        if tr_kind_cur == "time_ellipsis_dissolve":
            char_fastener_state.clear()

        # Garment Fastener Continuity Gate: block unmotivated buttoned_closed <-> unbuttoned_open flips across continuous cuts
        if kf_pos and curr_vis_cids and not is_insert_detail_early:
            spans_by_cid: Dict[str, str] = {}
            if len(curr_vis_cids) == 1:
                spans_by_cid[curr_vis_cids[0]] = kf_pos
            else:
                anchors_found: List[Tuple[int, str]] = []
                for vc in curr_vis_cids:
                    cname = char_name_by_id.get(vc) or ""
                    first_tok = cname.split()[0] if cname else ""
                    pat = "|".join(re.escape(x) for x in [cname, first_tok] if x)
                    if pat:
                        m_nm = re.search(rf"\b(?:{pat})\b", kf_pos, re.IGNORECASE)
                        if m_nm:
                            anchors_found.append((m_nm.start(), vc))
                anchors_found.sort(key=lambda t: t[0])
                for a_i, (pos_start, vc) in enumerate(anchors_found):
                    pos_end = anchors_found[a_i + 1][0] if (a_i + 1 < len(anchors_found)) else len(kf_pos)
                    spans_by_cid[vc] = kf_pos[pos_start:pos_end]
            for vc, vc_span in spans_by_cid.items():
                has_open = bool(_FASTENER_OPEN_RE.search(vc_span))
                has_closed = bool(_FASTENER_CLOSED_RE.search(vc_span))
                if has_open != has_closed:
                    cur_fstate = "open" if has_open else "closed"
                    prev_f = char_fastener_state.get(vc)
                    if prev_f is not None and prev_f[0] != cur_fstate and vc not in wardrobe_changed_g:
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "WARDROBE_FASTENER_STATE_CONTRADICTION", f"{vc}_{cur_fstate}"),
                            "code": "WARDROBE_FASTENER_STATE_CONTRADICTION",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Character {vc!r} outer garment flips from {prev_f[0]!r} ({prev_f[1]!r}) to {cur_fstate!r} ({sid!r}) "
                                "without transitions.wardrobe_change or time_ellipsis_dissolve. Keep blazer/coat fastener state uniform across cuts."
                            ),
                        })
                    char_fastener_state[vc] = (cur_fstate, sid)

        if prev_global is not None:
            pg_loc = str(prev_global.get("location") or "")
            pg_sid = str(prev_global.get("shot_id") or "")
            pg_sc = str(prev_global.get("scene_id") or "")
            pg_view = str(prev_global.get("view_id") or "")
            pg_post_chars = (prev_global.get("state_post") or {}).get("characters") if isinstance(prev_global.get("state_post"), Mapping) else {}
            pg_post_chars = pg_post_chars if isinstance(pg_post_chars, Mapping) else {}

            # Continuous same-location solo axial jump-cut guard (never bypassed by arbitrary scene_id split or paper view rename!)
            if pg_loc and loc_id and pg_loc == loc_id and tr_kind_cur != "time_ellipsis_dissolve" and not is_insert_detail_early:
                pg_cc_g = prev_global.get("camera_contract") if isinstance(prev_global.get("camera_contract"), Mapping) else {}
                pg_fr_g = str(pg_cc_g.get("framing") or prev_global.get("framing") or "")
                pg_is_ins = bool(re.search(r"\b(?:insert|macro|detail|low\s+detail|footwear)\b", pg_fr_g, re.IGNORECASE))
                pg_vis_set = {
                    str(c) for c, r in pg_post_chars.items()
                    if isinstance(r, Mapping) and bool(r.get("present", True)) and bool(r.get("visible_in_frame"))
                }
                cur_vis_set = set(curr_vis_cids)
                if not pg_is_ins and len(cur_vis_set) == 1 and cur_vis_set == pg_vis_set:
                    kf_refs_cur = [str(r) for r in (pa.get("keyframe_refs") or []) if str(r).strip()]
                    refs_prev_kf = any(Path(r).name == f"KF_{pg_sid}.png" for r in kf_refs_cur)
                    if (pg_view and pg_view == view_id) or refs_prev_kf:
                        l_pg = float(pg_cc_g.get("lens_mm") or prev_global.get("lens_mm") or 50.0)
                        focal_ratio_g = max(l_pg, lens_cur) / max(1.0, min(l_pg, lens_cur))
                        if focal_ratio_g < 1.75 and not bool(overrides.get("intentional_jump_cut")):
                            findings.append({
                                "finding_id": _stable_finding_id(sid, "STATE_AXIAL_JUMPCUT_SAME_SUBJECT", next(iter(cur_vis_set))),
                                "code": "STATE_AXIAL_JUMPCUT_SAME_SUBJECT",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": (
                                    f"Consecutive solo cut {pg_sid!r}->{sid!r} on {sorted(cur_vis_set)} stays on the same camera axis "
                                    f"({pg_view!r}->{view_id!r}, refs_prev_kf={refs_prev_kf}) at {l_pg:.0f}mm->{lens_cur:.0f}mm "
                                    f"(ratio {focal_ratio_g:.2f}x < 1.75x). Step focal length >=1.75x (e.g. 90mm<->50mm), "
                                    "cut to an opposite/two-shot angle, or set overrides.intentional_jump_cut=true."
                                ),
                            })

            if pg_loc and loc_id and pg_loc != loc_id:
                if tr_kind_cur not in VALID_SCENE_TRANSITION_KINDS:
                    findings.append({
                        "finding_id": _stable_finding_id(sid, "NARRATIVE_LOCATION_TELEPORT", f"{pg_loc}_to_{loc_id}"),
                        "code": "NARRATIVE_LOCATION_TELEPORT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"Cut {pg_sid!r} ({pg_loc!r}) -> {sid!r} ({loc_id!r}) jumps across locations without a valid "
                            f"scene_transition.kind in {sorted(VALID_SCENE_TRANSITION_KINDS)}."
                        ),
                    })
                elif tr_kind_cur in ("door_crossing_match", "spatial_bridge_shot"):
                    pg_perf = prev_global.get("performance_card") if isinstance(prev_global.get("performance_card"), Mapping) else {}
                    pg_pa = prev_global.get("prompt_authored") if isinstance(prev_global.get("prompt_authored"), Mapping) else {}
                    bridge_probe = " ".join([
                        str(pg_perf.get("physical_action") or ""),
                        str(pg_pa.get("video_prompt") or ""),
                        str(perf.get("physical_action") or ""),
                        vid_p,
                    ])
                    if not _LOCOMOTION_BRIDGE_RE.search(bridge_probe):
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "NARRATIVE_LOCATION_TELEPORT", "static_door_cut"),
                            "code": "NARRATIVE_LOCATION_TELEPORT",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Cut {pg_sid!r} -> {sid!r} declares scene_transition.kind={tr_kind_cur!r} across locations "
                                f"({pg_loc!r} -> {loc_id!r}) but NEITHER outgoing nor incoming shot depicts physical "
                                "locomotion, door opening, or threshold crossing."
                            ),
                        })
                elif tr_kind_cur == "time_ellipsis_dissolve":
                    ed_cur = sh.get("editorial_sound") if isinstance(sh.get("editorial_sound"), Mapping) else {}
                    tr_in = str(ed_cur.get("transition_in") or "").strip().lower()
                    if tr_in not in ("dissolve", "fade_in") or not str(st_tr_cur.get("time_gap_note") or "").strip():
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "NARRATIVE_LOCATION_TELEPORT", "missing_dissolve_ellipsis"),
                            "code": "NARRATIVE_LOCATION_TELEPORT",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Shot {sid!r} declares time_ellipsis_dissolve across {pg_loc!r}->{loc_id!r} but must set "
                                "editorial_sound.transition_in ('dissolve'|'fade_in') and a non-empty scene_transition.time_gap_note."
                            ),
                        })

                # Cast continuity across continuous cross-location cuts (exempt explicit time_ellipsis_dissolve!)
                if tr_kind_cur != "time_ellipsis_dissolve":
                    accomp = set(st_tr_cur.get("accompanying_cast") or []) if isinstance(st_tr_cur, Mapping) else set()
                    accomp_why = str(st_tr_cur.get("accompanying_reason") or "").strip() if isinstance(st_tr_cur, Mapping) else ""
                    for cid, c_row in chars_pre.items():
                        if not isinstance(c_row, Mapping) or not bool(c_row.get("visible_in_frame")):
                            continue
                        pg_row = pg_post_chars.get(cid) if isinstance(pg_post_chars.get(cid), Mapping) else {}
                        was_vis = bool(pg_row.get("visible_in_frame"))
                        if not was_vis and cid not in entered_global and not (cid in accomp and accomp_why):
                            findings.append({
                                "finding_id": _stable_finding_id(sid, "NARRATIVE_CAST_TELEPORT_ACROSS_SCENES", str(cid)),
                                "code": "NARRATIVE_CAST_TELEPORT_ACROSS_SCENES",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": (
                                    f"Character {cid!r} was off-frame/absent at the end of {pg_sid!r} ({pg_loc!r}) and "
                                    f"teleported into frame in {sid!r} ({loc_id!r}) without an entrance beat or "
                                    "scene_transition.accompanying_cast + accompanying_reason."
                                ),
                            })
            elif pg_sc != sc_id and tr_kind_cur != "time_ellipsis_dissolve":
                # Same location across scene_id split without time ellipsis: still guard silent presence teleports & exits!
                for cid in sorted(set(pg_post_chars) | set(chars_pre)):
                    p_pres = bool((pg_post_chars.get(cid) or {}).get("present", False)) if isinstance(pg_post_chars.get(cid), Mapping) else False
                    c_pres = bool((chars_pre.get(cid) or {}).get("present", False)) if isinstance(chars_pre.get(cid), Mapping) else False
                    if p_pres != c_pres and cid not in entered_global and cid not in exited_global:
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "STATE_PRESENCE_TELEPORT", cid),
                            "code": "STATE_PRESENCE_TELEPORT",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Character {cid!r} world presence changed ({p_pres} -> {c_pres}) across same-location "
                                f"scene cut {pg_sid!r}->{sid!r} without transitions.entering/exiting or time_ellipsis_dissolve."
                            ),
                        })

            # Unconditional Exit Causality Gate across same-location or continuous cuts (never bypassed by scene_id split!)
            if exited_global and str(sh.get("shot_role") or "").strip().lower() != "closing_atmospheric" and tr_kind_cur != "time_ellipsis_dissolve":
                prev_perf_g = prev_global.get("performance_card") if isinstance(prev_global.get("performance_card"), Mapping) else {}
                prev_pa_g = prev_global.get("prompt_authored") if isinstance(prev_global.get("prompt_authored"), Mapping) else {}
                exit_probe_g = " ".join([str(prev_perf_g.get("physical_action") or ""), str(prev_pa_g.get("video_prompt") or "")])
                exit_mode_g = str(trans_global.get("exit_mode") or "").strip().lower()
                if not _LOCOMOTION_BRIDGE_RE.search(exit_probe_g) and exit_mode_g != "off_frame_tight_crop":
                    findings.append({
                        "finding_id": _stable_finding_id(sid, "NARRATIVE_UNMOTIVATED_EXIT", "_".join(sorted(exited_global))),
                        "code": "NARRATIVE_UNMOTIVATED_EXIT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"Characters {sorted(exited_global)} exit between {pg_sid!r} and {sid!r} without on-camera departure "
                            "motion in the outgoing shot or transitions.exit_mode='off_frame_tight_crop'."
                        ),
                    })

        prev = prev_by_scene.get(sc_id)
        if prev is not None:
            prev_sid = str(prev.get("shot_id") or "")
            prev_post = (prev.get("state_post") or {}).get("characters") if isinstance(prev.get("state_post"), Mapping) else {}
            prev_post = prev_post if isinstance(prev_post, Mapping) else {}
            trans = trans_global
            entered = entered_global
            exited = exited_global
            posture_changed = set(trans.get("posture_change_PreCut") or [])
            zone_crossed = set(trans.get("zone_change_PreCut") or [])
            prop_transfers = set(trans.get("prop_handoff_or_setdown") or [])

            all_cids = set(prev_post) | set(chars_pre)
            for cid in sorted(all_cids):
                p_c = prev_post.get(cid) if isinstance(prev_post.get(cid), Mapping) else {}
                c_c = chars_pre.get(cid) if isinstance(chars_pre.get(cid), Mapping) else {}
                p_pres = bool(p_c.get("present", False))
                c_pres = bool(c_c.get("present", False))
                if p_pres != c_pres and cid not in entered and cid not in exited:
                    # NB: intentional_jump_cut NEVER excuses an undeclared vanished/teleported character!
                    findings.append({
                        "finding_id": _stable_finding_id(sid, "STATE_PRESENCE_TELEPORT", cid),
                        "code": "STATE_PRESENCE_TELEPORT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"Character {cid!r} world presence changed ({p_pres} -> {c_pres}) between {prev_sid!r} "
                            f"state_post and {sid!r} state_pre without transitions.entering/exiting."
                        ),
                    })
                if p_pres and c_pres:
                    p_pos = str(p_c.get("posture") or "").strip().lower()
                    c_pos = str(c_c.get("posture") or "").strip().lower()
                    if p_pos and c_pos and p_pos != c_pos and cid not in posture_changed:
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "STATE_POSTURE_TELEPORT", cid),
                            "code": "STATE_POSTURE_TELEPORT",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": f"Character {cid!r} posture jumped ({p_pos!r} -> {c_pos!r}) across cut {prev_sid!r}->{sid!r}.",
                        })
                    p_zone = str(p_c.get("zone") or "").strip()
                    c_zone = str(c_c.get("zone") or "").strip()
                    if p_zone and c_zone and p_zone != c_zone and cid not in zone_crossed:
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "STATE_ZONE_TELEPORT", cid),
                            "code": "STATE_ZONE_TELEPORT",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": f"Character {cid!r} zone jumped ({p_zone!r} -> {c_zone!r}) across cut {prev_sid!r}->{sid!r}.",
                        })
                    p_props = set(p_c.get("props_held") or [])
                    c_props = set(c_c.get("props_held") or [])
                    if p_props != c_props:
                        diff_props = (p_props ^ c_props) - prop_transfers
                        if diff_props:
                            findings.append({
                                "finding_id": _stable_finding_id(sid, "STATE_PROP_CUSTODY_MISMATCH", cid),
                                "code": "STATE_PROP_CUSTODY_MISMATCH",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": (
                                    f"Character {cid!r} held props changed ({sorted(p_props)} -> {sorted(c_props)}) "
                                    f"across cut {prev_sid!r}->{sid!r} without declared prop_handoff_or_setdown."
                                ),
                            })

            # Screen-side axis check on identical view (catches both solo left<->right teleports and pair flips/collapses)
            prev_vis = {
                cid: str((prev_post.get(cid) or {}).get("screen_side") or "").lower()
                for cid in prev_post
                if isinstance(prev_post.get(cid), Mapping) and (prev_post[cid].get("visible_in_frame"))
            }
            curr_vis = {
                cid: str((chars_pre.get(cid) or {}).get("screen_side") or "").lower()
                for cid in chars_pre
                if isinstance(chars_pre.get(cid), Mapping) and (chars_pre[cid].get("visible_in_frame"))
            }
            shared_vis = sorted(
                c for c in (set(prev_vis) & set(curr_vis))
                if prev_vis[c] in ("left", "right") and curr_vis[c] in ("left", "right")
            )
            prev_view = str(prev.get("view_id") or "")
            if prev_view and prev_view == view_id and shared_vis:
                mot_cross = bool(overrides.get("axis_cross_motivated")) and bool(str(overrides.get("axis_transition_view") or "").strip())
                if not mot_cross:
                    flipped_cids = [
                        c for c in shared_vis
                        if prev_vis[c] != curr_vis[c] and c not in zone_crossed
                        and str((prev_post.get(c) or {}).get("zone") or "") == str((chars_pre.get(c) or {}).get("zone") or "")
                    ]
                    if flipped_cids:
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "STATE_UNMOTIVATED_AXIS_FLIP", "_".join(flipped_cids)),
                            "code": "STATE_UNMOTIVATED_AXIS_FLIP",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Characters {flipped_cids} flipped left/right screen_side on identical view {view_id!r} "
                                f"({prev_sid!r}->{sid!r}) without zone movement or axis_cross_motivated + axis_transition_view."
                            ),
                        })

            # Same-view vanish / multi-person axial jump-cut check
            if prev_view and prev_view == view_id:
                prev_cc = prev.get("camera_contract") if isinstance(prev.get("camera_contract"), Mapping) else {}
                curr_cc = sh.get("camera_contract") if isinstance(sh.get("camera_contract"), Mapping) else {}
                l_prev = float(prev_cc.get("lens_mm") or prev.get("lens_mm") or 50.0)
                l_curr = float(curr_cc.get("lens_mm") or sh.get("lens_mm") or 50.0)
                focal_ratio = max(l_prev, l_curr) / max(1.0, min(l_prev, l_curr))
                prev_in = set(prev_vis.keys())
                curr_in = set(curr_vis.keys())
                if focal_ratio < 1.75:
                    dropped = prev_in - curr_in - exited
                    if dropped and curr_in:
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "STATE_SAME_VIEW_VANISH"),
                            "code": "STATE_SAME_VIEW_VANISH",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Cut {prev_sid!r}->{sid!r} stays on view {view_id!r} at {l_prev:.0f}mm->{l_curr:.0f}mm "
                                f"(ratio {focal_ratio:.2f}x < 1.75x) while dropping {sorted(dropped)} (jump-cut vanish). "
                                "Step in >=1.75x (>=85mm Close-Up), hold two-shot, or cut to another view."
                            ),
                        })
                    elif len(prev_in) >= 2 and prev_in == curr_in and not bool(overrides.get("intentional_jump_cut")):
                        findings.append({
                            "finding_id": _stable_finding_id(sid, "STATE_AXIAL_JUMPCUT_MULTI_SUBJECT"),
                            "code": "STATE_AXIAL_JUMPCUT_MULTI_SUBJECT",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Cut {prev_sid!r}->{sid!r} repeats multi-subject view {view_id!r} with cast {sorted(curr_in)} "
                                f"at {l_prev:.0f}mm->{l_curr:.0f}mm ({focal_ratio:.2f}x < 1.75x) without intentional_jump_cut."
                            ),
                        })

        prev_by_scene[sc_id] = sh
        prev_global = sh
        for cid, c_row in chars_pre.items():
            if isinstance(c_row, Mapping) and (c_row.get("present") or c_row.get("visible_in_frame")):
                ever_seen_chars.add(str(cid))
        for cid, c_row in chars_post.items():
            if isinstance(c_row, Mapping) and (c_row.get("present") or c_row.get("visible_in_frame")):
                ever_seen_chars.add(str(cid))

    # Group repeated scene-level findings so an agent repairs root geography/view once instead of 120 individual shots
    if (bible.get("world_rules") or {}).get(camera.FLAG) is True:
        for shot in shots:
            sid = str(shot.get("shot_id") or "")
            try:
                camera.check_prompts(shot, max_prompt_chars)
                trajectory = resolve_compositional_trajectory_contract(shot)
                if trajectory and trajectory.get("unverified"):
                    raise ValueError(trajectory["reason"])
            except (TypeError, ValueError) as exc:
                findings.append({"finding_id": _stable_finding_id(sid, "CAMERA_DIRECTION_INVALID"),
                                 "code": "CAMERA_DIRECTION_INVALID", "severity": "HARD",
                                 "shot_id": sid, "detail": str(exc)})
        for scene, row in camera.coverage(shots).items():
            if row["review"]:
                sid = str(row["shots"][0])
                findings.append({"finding_id": _stable_finding_id(sid, "CAMERA_COVERAGE_REVIEW"),
                                 "code": "CAMERA_COVERAGE_REVIEW", "severity": "WARN", "shot_id": sid,
                                 "detail": f"{scene}: review {', '.join(row['review'])} before approving frames"})
    by_code_scene: Dict[Tuple[str, str], List[str]] = {}
    shot_scene_map = {str(s.get("shot_id") or ""): str(s.get("scene_id") or "SC01") for s in shots}
    for f in findings:
        sc_k = shot_scene_map.get(str(f.get("shot_id") or ""), str(f.get("shot_id") or ""))
        by_code_scene.setdefault((sc_k, str(f.get("code") or "")), []).append(str(f.get("shot_id") or ""))
    grouped = [
        {"scene_id": sc_k, "code": c_k, "affected_shots": sids}
        for (sc_k, c_k), sids in sorted(by_code_scene.items())
        if len(sids) >= 2
    ]
    hard_count = sum(1 for f in findings if str(f.get("severity") or "HARD") == "HARD")
    return {
        "ok": hard_count == 0,
        "hard_count": hard_count,
        "warn_count": len(findings) - hard_count,
        "findings": findings,
        "grouped_scene_findings": grouped,
    }


def record_and_check_retry_progress(
    project_dir: Path | str,
    validation_result: Mapping[str, Any],
    *,
    max_rounds: int = MAX_AUTHORING_RETRY_ROUNDS,
) -> Dict[str, Any]:
    """Enforce bounded authoring retries: repeated identical finding_id across rounds halts with NO_PROGRESS."""
    pdir = Path(project_dir)
    hist_p = pdir / VALIDATION_HISTORY_FILE
    rounds: List[Dict[str, Any]] = []
    if hist_p.is_file():
        try:
            raw = json.loads(hist_p.read_text(encoding="utf-8"))
            rounds = list(raw.get("rounds") or []) if isinstance(raw, Mapping) else []
        except Exception:
            rounds = []

    cur_ids = sorted({
        str(f.get("finding_id") or "")
        for f in (validation_result.get("findings") or [])
        if str(f.get("severity") or "HARD") == "HARD" and f.get("finding_id")
    })
    prev_ids = set(rounds[-1].get("hard_finding_ids") or []) if rounds else set()
    repeated_ids = sorted(set(cur_ids) & prev_ids)
    round_num = len(rounds) + 1
    no_progress = bool(cur_ids) and (bool(repeated_ids) or round_num > max_rounds)
    status = "PASS" if not cur_ids else ("BLOCKED_NO_PROGRESS" if no_progress else "RETRY_ELIGIBLE")

    rounds.append({
        "round": round_num,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "hard_finding_ids": cur_ids,
        "repeated_finding_ids": repeated_ids,
        "status": status,
    })
    hist_p.write_text(json.dumps({"max_rounds": max_rounds, "rounds": rounds}, indent=2), encoding="utf-8")
    return {
        "round": round_num,
        "status": status,
        "repeated_finding_ids": repeated_ids,
        "action_required": (
            "NONE"
            if not cur_ids
            else ("RESTAGE_SCENE_OR_CUT_SCOPE" if no_progress else "FIX_STRUCTURED_FINDINGS")
        ),
    }


# --------------------------------------------------------------------------- Zero-Mutation Adapter -> shots_manifest.json
def compile_authored_contracts(
    project_dir: Path | str,
    *,
    bible: Optional[Mapping[str, Any]] = None,
    authored_doc: Optional[Mapping[str, Any] | Sequence[Mapping[str, Any]]] = None,
    require_observed_lock: bool = False,
    max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
) -> Dict[str, Any]:
    """Validate and adapt authored contracts into `shots_manifest.json` + `beats.json` with zero silent mutation."""
    pdir = Path(project_dir)
    if bible is None:
        bible = json.loads((pdir / "story_bible.json").read_text(encoding="utf-8"))
    sps = load_scene_packages(bible, pdir)
    meta, authored_shots = load_authored_shots(pdir, authored_doc)

    val = validate_authored_contracts(
        authored_shots,
        bible,
        scene_packages=sps,
        project_dir=pdir,
        max_prompt_chars=max_prompt_chars,
        require_observed_lock=require_observed_lock,
    )
    if not val["ok"]:
        retry_info = record_and_check_retry_progress(pdir, val)
        raise ValueError(
            json.dumps(
                {
                    "error": "MODEL_FIRST_CONTRACT_VALIDATION_FAILED",
                    "retry_control": retry_info,
                    "hard_count": val["hard_count"],
                    "grouped_scene_findings": val["grouped_scene_findings"],
                    "findings": [f for f in val["findings"] if f.get("severity") == "HARD"],
                },
                ensure_ascii=False,
            )
        )

    sp_by_id = {str(s.get("scene_id") or ""): s for s in sps if s.get("scene_id")}
    char_by_id = {str(c.get("id") or ""): c for c in (bible.get("characters") or []) if isinstance(c, Mapping) and c.get("id")}
    loc_by_id = {str(l.get("id") or ""): l for l in (bible.get("locations") or []) if isinstance(l, Mapping) and l.get("id")}

    manifest_shots: List[Dict[str, Any]] = []
    from .preprod import rate_shot

    beats_mirror: List[Dict[str, Any]] = []
    adaptation_entries: List[Dict[str, Any]] = []

    anti_artifact_tail = "No subtitles, no watermarks, no on-screen UI overlays."
    total_trim_s = 0.0

    for idx, sh in enumerate(authored_shots, start=1):
        sid = str(sh.get("shot_id") or f"SHOT_{idx:03d}_CH01")
        beat_id = str(sh.get("beat_id") or f"B{idx:03d}")
        chapter_id = str(sh.get("chapter_id") or "CH01")
        sc_id = str(sh.get("scene_id") or "SC01")
        loc_id = str(sh.get("location") or "")
        view_id = str(sh.get("view_id") or "DEFAULT")
        loc_obj = loc_by_id.get(loc_id, {})
        sp = sp_by_id.get(sc_id, {})
        views = sp.get("approved_views") if isinstance(sp.get("approved_views"), Mapping) else {}
        view_obj = views.get(view_id) if isinstance(views.get(view_id), Mapping) else {}

        cc = sh.get("camera_contract") if isinstance(sh.get("camera_contract"), Mapping) else {}
        perf = sh.get("performance_card") if isinstance(sh.get("performance_card"), Mapping) else {}
        ed = sh.get("editorial_sound") if isinstance(sh.get("editorial_sound"), Mapping) else {}
        pa = sh.get("prompt_authored") if isinstance(sh.get("prompt_authored"), Mapping) else {}
        st_pre = sh.get("state_pre") if isinstance(sh.get("state_pre"), Mapping) else {}
        chars_pre = st_pre.get("characters") if isinstance(st_pre.get("characters"), Mapping) else {}

        in_frame = [
            cid for cid, cinfo in chars_pre.items()
            if isinstance(cinfo, Mapping) and bool(cinfo.get("present", True)) and bool(cinfo.get("visible_in_frame"))
        ]
        present_all = [
            cid for cid, cinfo in chars_pre.items()
            if isinstance(cinfo, Mapping) and bool(cinfo.get("present", cinfo.get("visible_in_frame")))
        ]
        prim_cid = str(sh.get("primary_character_id") or (in_frame[0] if in_frame else (present_all[0] if present_all else "")) or "") or None

        req_dur = float(sh.get("duration_s") if sh.get("duration_s") is not None else 5.0)
        eff_dur = round(req_dur, 2)
        trim_dur = round(float(sh.get("target_trim_duration_s") if sh.get("target_trim_duration_s") is not None else eff_dur), 2)
        total_trim_s += trim_dur

        req_aspect = str(sh.get("aspect_ratio") or "16:9").strip()

        raw_kf_prompt = str(pa.get("keyframe_prompt") or "").strip()
        raw_vid_prompt = str(pa.get("video_prompt") or "").strip()
        requires_signage = bool(sh.get("requires_signage", False))

        eff_kf_prompt = raw_kf_prompt
        eff_vid_prompt = raw_vid_prompt
        plan = camera.direction(sh) if (bible.get("world_rules") or {}).get(camera.FLAG) is True else None
        if plan:
            eff_kf_prompt, eff_vid_prompt = camera.render(plan, raw_kf_prompt, raw_vid_prompt)
        boiler_added = False
        if not requires_signage and "watermark" not in raw_vid_prompt.lower():
            if len(eff_vid_prompt) + 1 + len(anti_artifact_tail) <= max_prompt_chars:
                eff_vid_prompt = f"{eff_vid_prompt} {anti_artifact_tail}"
                boiler_added = True

        # Reference image resolution (preserves exact authored slot order!)
        req_kf_refs: List[str] = []
        if isinstance(pa.get("keyframe_refs"), list):
            req_kf_refs = [str(r) for r in pa["keyframe_refs"] if str(r).strip()]
        else:
            for cid in in_frame:
                anc = str((char_by_id.get(cid) or {}).get("anchor_image") or f"{cid}.png")
                tq = Path("assets/anchors") / f"{Path(anc).stem}__three_quarter.png"
                base_a = Path("assets/anchors") / Path(anc).name
                req_kf_refs.append((tq if (pdir / tq).is_file() else base_a).as_posix())
            plate_rel = str(view_obj.get("plate_ref") or f"assets/setups/{loc_id}__master_plate.png")
            if plate_rel:
                req_kf_refs.append(plate_rel)

        # A change of opening composition needs a new still even when an older
        # KF file exists. A timing-only edit should not invalidate that still.
        ff_rel = str(sh.get("first_frame_rel") or f"assets/setups/KF_{sid}.png")
        if plan:
            suffix = camera.frame_suffix(loc_id, view_id, eff_kf_prompt, req_kf_refs)
            target = Path(ff_rel)
            ff_rel = target.with_stem(target.stem + suffix).as_posix()
        ff_abs = str((pdir / ff_rel).resolve())

        req_vid_extra: List[str] = []
        if isinstance(pa.get("video_extra_refs"), list):
            req_vid_extra = [str((pdir / str(r)).resolve()) for r in pa["video_extra_refs"] if str(r).strip()]
        else:
            for cid in in_frame[1:] if (prim_cid and in_frame and in_frame[0] == prim_cid) else in_frame:
                anc = str((char_by_id.get(cid) or {}).get("anchor_image") or f"{cid}.png")
                req_vid_extra.append(str((pdir / "assets" / "anchors" / Path(anc).name).resolve()))
            plate_rel = str(view_obj.get("plate_ref") or "")
            if plate_rel:
                req_vid_extra.append(str((pdir / plate_rel).resolve()))

        motion_prim = str(cc.get("motion_primitive") or "locked_static").strip().lower()
        is_static = motion_prim in ("locked_static", "static_face_free")
        forbid_faces = bool(cc.get("forbid_faces", motion_prim in ("static_face_free", "vertical_tilt_up_face_free")))
        lead_face_req = False if (forbid_faces or not in_frame) else bool(cc.get("lead_face_required", len(in_frame) == 1 and float(cc.get("lens_mm") or 50) >= 50))

        kf_hash = _sha256_bytes(f"{sid}|{loc_id}|{view_id}|{ff_rel}|{eff_kf_prompt}|{'|'.join(req_kf_refs)}".encode("utf-8"))[:10]
        kf_key = str(sh.get("keyframe_key") or f"{loc_id}__mfc_{view_id.lower()}_{sid.lower()}__{kf_hash}")
        if plan and sh.get("keyframe_key"):
            kf_key += suffix

        spk_id = str(sh.get("speaker_id") or "").strip()
        spk_name = str((char_by_id.get(spk_id) or {}).get("name") or sh.get("speaker") or "").strip() or None
        dlg_text = str(sh.get("dialogue") or "").strip() or None
        narr_text = str(sh.get("narration") or "").strip() or None
        audio_mode = "SILENT_ACTION"
        lip_visibility, listener_id = "none", None
        if dlg_text:
            audio_mode = "NATIVE_DIALOGUE"
            if not spk_id and spk_name:
                matching_ids = [
                    cid for cid, char in char_by_id.items()
                    if spk_name.casefold() in (cid.casefold(), str(char.get("name") or "").strip().casefold())
                ]
                if len(matching_ids) == 1:
                    spk_id = matching_ids[0]
            lip_visibility, listener_id = model_first_dialogue_coverage(
                spk_id, [] if forbid_faces else in_frame, prim_cid, off_lip_reaction=bool(ed.get("off_lip_reaction")),
            )
        elif narr_text:
            audio_mode = "NATIVE_OFFSCREEN_VO"

        screen_positions = {
            cid: str(cinfo.get("screen_side") or "center")
            for cid, cinfo in chars_pre.items()
            if isinstance(cinfo, Mapping) and cinfo.get("visible_in_frame")
        }
        postures = {
            cid: str(cinfo.get("posture") or "standing")
            for cid, cinfo in chars_pre.items()
            if isinstance(cinfo, Mapping) and cinfo.get("present", cinfo.get("visible_in_frame"))
        }

        m_shot: Dict[str, Any] = {
            "shot_id": sid,
            "order": idx,
            "beat_id": beat_id,
            "chapter_id": chapter_id,
            "scene_id": sc_id,
            "location": loc_id,
            "location_name": str(loc_obj.get("name") or loc_id),
            "view_id": view_id,
            "characters_present": in_frame,
            "scene_cast": present_all,
            "primary_character_id": prim_cid,
            "lip_visibility": lip_visibility,
            "dialogue_lip_mode": (
                "sync" if lip_visibility == "on_camera" else "off_lip" if dlg_text or narr_text else "silent"
            ),
            **({"speaker_in_frame": spk_id in in_frame} if dlg_text and spk_id else {}),
            **({"on_camera_listener": listener_id} if listener_id else {}),
            "duration_s": eff_dur,
            "target_trim_duration_s": trim_dur,
            "framing": str(cc.get("framing") or "Medium Shot"),
            "shot_role": str(sh.get("shot_role") or "dramatic_beat"),
            "is_multi_person": len(in_frame) >= 2,
            "is_climax_closeup": bool(sh.get("is_climax_closeup", False)),
            "camera": str(cc.get("camera_summary") or f"{cc.get('lens_mm', 50)}mm {cc.get('framing', 'Medium Shot')} ({motion_prim})"),
            "camera_motion": "static" if is_static else motion_prim,
            "post_camera_motion": "static",
            "allow_camera_motion": not is_static,
            "force_native_camera_motion": not is_static,
            "lock_static_camera": is_static,
            "lens_mm": int(cc.get("lens_mm") or 50),
            "camera_angle": str(cc.get("camera_angle") or cc.get("camera_summary") or "eye-level"),
            "foreground_element": cc.get("foreground_layer"),
            "look_room_grammar": cc.get("look_room"),
            "lighting_mood": str(cc.get("lighting_mood") or "cinematic_natural"),
            "motivated_key_side": str(view_obj.get("key_light_side") or cc.get("key_light_side") or ""),
            "color_mood": str(cc.get("color_mood") or "cinematic_neutral"),
            "transition_in": str(ed.get("transition_in") or ("fade_in" if idx == 1 else "cut")),
            "gaze": str(cc.get("primary_gaze") or "looking screen-right"),
            "speaker": spk_name,
            "speaker_id": spk_id or None,
            "dialogue": dlg_text,
            "narration": narr_text,
            "voiceover_text": narr_text if audio_mode == "NATIVE_OFFSCREEN_VO" else None,
            "audio_mode": audio_mode,
            **({"voice_character_id": spk_id} if spk_id and (dlg_text or narr_text) else {}),
            **({key: sh[key] for key in ("enforce_lipsync_qc", "enforce_speaker_lip_qc") if key in sh}),
            "action_summary": str(perf.get("physical_action") or sh.get("action_summary") or ""),
            "subtext": str(perf.get("subtext_hold") or perf.get("objective") or "") or None,
            "performance_card": dict(perf),
            "camera_contract": dict(cc),
            **({"camera_direction": plan, "kf_context": raw_kf_prompt,
                "opening_state": str(perf.get("opening_pose") or perf.get("physical_action") or sh.get("action_summary") or ""),
                "intentional_camera_motion": {
                "kind": motion_prim, "native_3d": not is_static and motion_prim != "rack_focus"}} if plan else {}),
            "editorial_sound": dict(ed),
            "state_pre": dict(st_pre),
            "state_post": dict(sh.get("state_post") or {}),
            "blocking": {
                "plate": view_id,
                "in_frame": in_frame,
                "present": present_all,
                "screen_positions": screen_positions,
                "postures": postures,
            },
            "keyframe_key": kf_key,
            "anchor_ref": str((char_by_id.get(prim_cid or "") or {}).get("anchor_image") or "") or None,
            "first_frame_path": ff_abs,
            "extra_refs": req_vid_extra,
            "compiled_prompt": eff_vid_prompt,
            "authored_keyframe_prompt": eff_kf_prompt,
            "authored_keyframe_refs": req_kf_refs,
            "lead_face_required": lead_face_req,
            "horizontal_flip": False,
            "music_cue": str(ed.get("music_cue") or "") or None,
            "silence_pocket_s": float(ed.get("silence_pocket_s") or 0.0),
            "sound_bridge_prelap_s": float(ed.get("sound_bridge_prelap_s") or 0.0),
            "j_cut_prelap_s": float(ed.get("j_cut_prelap_s") or 0.0),
            "l_cut_trail_s": float(ed.get("l_cut_trail_s") or 0.0),
            "reaction_hold_s": float(perf.get("pause_after_s") or sh.get("reaction_hold_s") or 0.0),
            "is_scene_turn": bool(sh.get("is_scene_turn", False)),
            "model_first_authored": True,
        }
        if cc.get("preset_ref"):
            m_shot["resolved_camera_craft"] = {
                "version": 3,
                "technique": str(cc["preset_ref"]),
                "view_id": view_id,
                "direction": str(cc.get("direction") or ""),
                "focus_direction": str(cc.get("focus_direction") or ""),
                "allow_native_motion": not is_static,
            }

        if sh.get("addressee"):
            m_shot["addressee"] = sh["addressee"]
        m_shot["generability"] = rate_shot(m_shot, bible)
        manifest_shots.append(m_shot)
        beats_mirror.append({
            "model_first_authored": True,
            "generability": m_shot["generability"],
            **({"addressee": sh["addressee"]} if sh.get("addressee") else {}),
            "beat_id": beat_id,
            "shot_id": sid,
            "chapter_id": chapter_id,
            "scene_id": sc_id,
            "location": loc_id,
            "characters_present": in_frame,
            "framing": m_shot["framing"],
            "camera_angle": m_shot["camera_angle"],
            **({"camera_direction": plan, "intentional_camera_motion": m_shot["intentional_camera_motion"]}
               if plan else {}),
            "opening_state": str(perf.get("opening_pose") or m_shot["action_summary"]),
            "action_summary": m_shot["action_summary"],
            "dialogue": dlg_text,
            "speaker": spk_name,
            "speaker_id": spk_id or None,
            "narration": narr_text,
            "voiceover_text": m_shot["voiceover_text"],
            "audio_mode": audio_mode,
            "scene_turn": m_shot["is_scene_turn"],
            "duration_s": eff_dur,
            "target_trim_duration_s": trim_dur,
            "lead_face_required": lead_face_req,
            "framing_gate": {"action": "NOT_REQUIRED" if not lead_face_req else "SETTLED_AUTHORED", "version": "mfc_v1"},
        })
        adaptation_entries.append({
            "shot_id": sid,
            "semantic_mutations": 0,
            "requested": {
                "duration_s": req_dur,
                "target_trim_duration_s": trim_dur,
                "aspect_ratio": req_aspect,
                "requires_signage": requires_signage,
                "video_prompt_sha256": _sha256_bytes(raw_vid_prompt.encode("utf-8")),
                "keyframe_prompt_sha256": _sha256_bytes(raw_kf_prompt.encode("utf-8")),
                "keyframe_refs": req_kf_refs,
            },
            "effective": {
                "duration_s": eff_dur,
                "target_trim_duration_s": trim_dur,
                "aspect_ratio": "16:9",
                "anti_artifact_boilerplate_appended": boiler_added,
                "horizontal_flip_lock": False,
                "effective_video_prompt_sha256": _sha256_bytes(eff_vid_prompt.encode("utf-8")),
                "effective_keyframe_prompt_sha256": _sha256_bytes(eff_kf_prompt.encode("utf-8")),
                "trajectory_contract": resolve_compositional_trajectory_contract(m_shot),
                **({"camera_direction": plan} if plan else {}),
            },
        })

    manifest_doc = {
        "project_title": str(meta.get("project_title") or bible.get("film_title") or "Model-First Film Project"),
        "project_dir": str(pdir.resolve()),
        "audio_mode": str(meta.get("audio_mode") or "native_drama"),
        "authoring_mode": FLAG,
        "total_shots": len(manifest_shots),
        "target_duration_s": round(total_trim_s, 2),
        "bible_warnings": [f["detail"] for f in val["findings"] if f.get("severity") == "WARN"],
        "coverage_warnings": [],
        "staging_review": [],
        "shots": manifest_shots,
    }
    report_doc = {
        "schema": "contract_adaptation_report_v1",
        **({"camera_coverage": camera.coverage(authored_shots)}
           if (bible.get("world_rules") or {}).get(camera.FLAG) is True else {}),
        "compiled_at": datetime.now(timezone.utc).isoformat(),
        "total_shots": len(manifest_shots),
        "total_semantic_mutations": 0,
        "warnings": [f for f in val["findings"] if f.get("severity") == "WARN"],
        "shots": adaptation_entries,
    }

    (pdir / "shots_manifest.json").write_text(json.dumps(manifest_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    (pdir / "beats.json").write_text(json.dumps({"beats": beats_mirror}, indent=2, ensure_ascii=False), encoding="utf-8")
    (pdir / ADAPTATION_REPORT_FILE).write_text(json.dumps(report_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    record_and_check_retry_progress(pdir, {"findings": []})
    return {
        "ok": True,
        "manifest_path": str(pdir / "shots_manifest.json"),
        "adaptation_report_path": str(pdir / ADAPTATION_REPORT_FILE),
        "total_shots": len(manifest_shots),
        "target_duration_s": round(total_trim_s, 2),
        "warnings": val["warn_count"],
    }


# --------------------------------------------------------------------------- Design-Still Planning Hook for lane_plan
def plan_model_first_plates(
    project_dir: Path,
    bible: Mapping[str, Any],
    setups_dir: Path,
) -> List[Tuple[str, SimpleKeyframePlanItem, Path, str]]:
    """Plan missing custom location/view plates declared in `scene_packages.approved_views`."""
    sps = load_scene_packages(bible, project_dir)
    planned: List[Tuple[str, SimpleKeyframePlanItem, Path, str]] = []
    seen_targets: set = set()
    for sp in sps:
        views = sp.get("approved_views") if isinstance(sp.get("approved_views"), Mapping) else {}
        for vid, vinfo in views.items():
            if not isinstance(vinfo, Mapping):
                continue
            plate_ref = str(vinfo.get("plate_ref") or "").strip()
            plate_prompt = str(vinfo.get("plate_prompt") or "").strip()
            if not plate_ref or not plate_prompt:
                continue
            target = (project_dir / plate_ref).resolve()
            if target in seen_targets or target.is_file():
                seen_targets.add(target)
                continue
            seen_targets.add(target)
            refs: List[Path] = []
            parent_ref = str(vinfo.get("parent_plate_ref") or "").strip()
            if parent_ref and (project_dir / parent_ref).is_file():
                refs.append((project_dir / parent_ref).resolve())
            stem = target.stem
            planned.append((
                "plate",
                SimpleKeyframePlanItem(kf_id=stem, prompt=plate_prompt, reference_images=refs, aspect_ratio="16:9"),
                target,
                stem,
            ))
    return planned


def plan_model_first_scene_keyframes(
    project_dir: Path,
    manifest: Mapping[str, Any],
    setups_dir: Path,
) -> Optional[List[Tuple[str, SimpleKeyframePlanItem, Path, str]]]:
    """Plan missing scene keyframes directly from un-mutated `authored_keyframe_prompt` + `authored_keyframe_refs`."""
    shots = [s for s in (manifest.get("shots") or []) if isinstance(s, Mapping)]
    if not shots or not any(s.get("model_first_authored") for s in shots):
        return None
    planned: List[Tuple[str, SimpleKeyframePlanItem, Path, str]] = []
    seen_targets: set = set()
    used_kf_ids: set = set()
    for sh in shots:
        kfk = str(sh.get("keyframe_key") or "").strip()
        sid = str(sh.get("shot_id") or "").strip()
        if not kfk or not sid:
            continue
        ff_raw = str(sh.get("first_frame_path") or "").strip()
        if sh.get("camera_direction") and not camera.frame_matches(sh):
            raise ValueError(f"{sid}: camera opening changed, recompile before planning stills")
        if ff_raw:
            ff_p = Path(ff_raw)
            target = ff_p.resolve() if ff_p.is_absolute() else (project_dir / ff_p).resolve()
        else:
            target = (setups_dir / f"KF_{sid}.png").resolve()
        if target in seen_targets or target.is_file():
            seen_targets.add(target)
            continue
        seen_targets.add(target)
        design_sid = target.stem
        eff_kfk = kfk if kfk not in used_kf_ids else f"{kfk}__{design_sid.lower()}"
        used_kf_ids.add(eff_kfk)
        prompt = str(sh.get("authored_keyframe_prompt") or "").strip()
        if not prompt:
            continue
        refs: List[Path] = []
        for rel in (sh.get("authored_keyframe_refs") or []):
            cand = (project_dir / str(rel)).resolve()
            if cand.is_file():
                refs.append(cand)
        planned.append((
            "plate",
            SimpleKeyframePlanItem(kf_id=eff_kfk, prompt=prompt, reference_images=refs, aspect_ratio="16:9"),
            target,
            design_sid,
        ))
    return planned


def audit_manifest_contracts(
    manifest: Mapping[str, Any],
    bible: Optional[Mapping[str, Any]],
    *,
    project_dir: Optional[Path | str] = None,
) -> List[Dict[str, Any]]:
    """Preflight hook: verify ScenePackages, Observed-Plate integrity & manifest-vs-authored sync when ON."""
    if not enabled(bible):
        return []
    findings: List[Dict[str, Any]] = []
    sps = load_scene_packages(bible, project_dir)
    if sps:
        findings.extend(audit_scene_packages(sps, project_dir=project_dir, require_observed_lock=False))
    if project_dir is not None:
        auth_p = Path(project_dir) / AUTHORED_SHOTS_FILE
        if auth_p.is_file():
            try:
                _, auth_shots = load_authored_shots(project_dir)
                m_shots = [s for s in (manifest.get("shots") or []) if isinstance(s, Mapping)]
                auth_ids = [str(s.get("shot_id") or "") for s in auth_shots]
                man_ids = [str(s.get("shot_id") or "") for s in m_shots]
                if auth_ids != man_ids:
                    findings.append({
                        "finding_id": _stable_finding_id("MANIFEST", "MANIFEST_OUT_OF_SYNC_WITH_AUTHORED_CONTRACTS"),
                        "code": "MANIFEST_OUT_OF_SYNC_WITH_AUTHORED_CONTRACTS",
                        "severity": "HARD",
                        "shot_id": "MANIFEST",
                        "detail": (
                            f"shots_manifest.json shot sequence ({len(man_ids)} shots) differs from "
                            f"authored_shots.json ({len(auth_ids)} shots); re-run compile-contracts."
                        ),
                    })
                else:
                    for a_sh, m_sh in zip(auth_shots, m_shots):
                        sid = str(a_sh.get("shot_id") or "SHOT")
                        pa = a_sh.get("prompt_authored") if isinstance(a_sh.get("prompt_authored"), Mapping) else {}
                        raw_vp = str(pa.get("video_prompt") or "").strip()
                        man_vp = str(m_sh.get("compiled_prompt") or "").strip()
                        if (bible.get("world_rules") or {}).get(camera.FLAG) is True:
                            plan = camera.direction(a_sh)
                            raw_kf = str(pa.get("keyframe_prompt") or "").strip()
                            expected_kf, raw_vp = camera.render(plan, raw_kf, raw_vp)
                            if (plan != m_sh.get("camera_direction") or not camera.frame_matches(m_sh)
                                    or a_sh.get("camera_contract") != m_sh.get("camera_contract")
                                    or expected_kf != m_sh.get("authored_keyframe_prompt")
                                    or raw_kf != m_sh.get("kf_context")):
                                findings.append({
                                    "finding_id": _stable_finding_id(sid, "CAMERA_DIRECTION_DRIFT"),
                                    "code": "CAMERA_DIRECTION_DRIFT", "severity": "HARD",
                                    "shot_id": sid, "detail": "Recompile camera direction and recheck the opening frame.",
                                })
                        if raw_vp and not man_vp.startswith(raw_vp):
                            findings.append({
                                "finding_id": _stable_finding_id(sid, "MANIFEST_PROMPT_DRIFT_FROM_CONTRACT"),
                                "code": "MANIFEST_PROMPT_DRIFT_FROM_CONTRACT",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": f"Manifest compiled_prompt on {sid!r} drifted from authored_shots.json; re-run compile-contracts.",
                            })
            except Exception as exc:
                findings.append({
                    "finding_id": _stable_finding_id("MANIFEST", "AUTHORED_CONTRACTS_UNREADABLE"),
                    "code": "AUTHORED_CONTRACTS_UNREADABLE",
                    "severity": "HARD",
                    "shot_id": "MANIFEST",
                    "detail": f"Cannot verify authored_shots.json: {type(exc).__name__}: {exc}",
                })
    return findings
