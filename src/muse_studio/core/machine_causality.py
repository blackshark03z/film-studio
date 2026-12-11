"""Human–Machine Causality, Cross-Artifact Hash Sync & Per-Shot Review Receipt Integrity (`machine_causality_v1`).

Closes the five permanent structural gaps documented in Codex's 2026-12-11 root-cause audit
(`HANDOFF_WORKER_MACHINE_CAUSALITY_20261211.md` / `L-PREVIEW-002`):

1. Human–machine / prop causality validation at shot design, manifest preflight, and effective request preflight:
   - Flags unmotivated machine/vehicle operation (engine idling/running/stalling with no operator at controls and no
     prior established operating state in the scene).
   - Flags opening-vs-action state contradictions (machine already idling in `opening_state` while `action_summary`
     starts it).
   - Flags parked/stationary vehicles lacking explicit wheel/body stationary lock when active engine events or
     camera motion are present.
   - Explicitly permits valid cases to prevent overblocking: prior-scene established running vehicles, script-explicit
     autonomous/automatic systems (HVAC, monitors, sprinklers, elevators), operator-initiated start attempts at the
     controls, and camera movement past a parked stationary vehicle.
2. Cross-artifact version & SHA-256 hash synchronization across beat, compiled manifest shot, first-frame image, and
   effective prompt so post-approval edits immediately invalidate stale manifests and stale review receipts.
3. Per-shot, per-criterion, hash-bound review receipt verification that rejects copy-pasted loop-generated PASS
   receipts, stale image/beat hashes, missing causality checks, and missing media marked PASS.
4. Provider-neutral stationary-object / parked-vehicle metadata contract used by moving-camera homography QC so
   unattended vehicle/object motion is detected independently of valid camera moves without disabling camera motion.

Strictly provider-neutral: contains no provider names or provider-specific clip/duration caps.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

SCHEMA_VERSION = 1

# Non-autonomous operable machines / vehicles that require a human operator or prior established running state
# Note: excludes bare `rig` so camera terminology ("tripod rig", "dolly rig") is never misclassified.
_OPERABLE_MACHINE_RE = re.compile(
    r"\b(?:tractor|pickup(?:\s+truck)?|truck|car|van|sedan|suv|jeep|forklift|motorcycle|motorbike|"
    r"bulldozer|excavator|combine|harvester|mower|lawnmower|chainsaw|generator|lathe|sawmill|"
    r"boat|motorboat|skiff|atv|loader|backhoe|crane|drilling\s+rig|oil\s+rig|engine|motor)\b",
    re.I,
)

# Camera equipment & set-backdrop geography terms that mention machine words without depicting an active machine
_NON_MACHINE_CONTEXT_RE = re.compile(
    r"\b(?:(?:tripod|dolly|camera|cinema|lighting|sound|gimbal|slider|jib|fluid)\s+(?:rig|crane|track|dolly)|"
    r"crane\s+shot|tractor\s+(?:path|trail|track|road|lane|rut|ruts|shed|barn)|"
    r"truck\s+(?:bed|route|stop|path|lane)|car\s+(?:park|port|lot|path|lane)|"
    r"food\s+trucks?|passing\s+(?:cars?|trucks?|traffic)|distant\s+(?:cars?|trucks?|traffic|generator\s+hums?)|"
    r"ambient\s+generator\s+hums?|background\s+(?:cars?|trucks?|traffic|generator))\b",
    re.I,
)

# Shared compiled-prompt boilerplate sections that describe background set layout / audio rather than foreground shot action
_BACKDROP_SECTION_RE = re.compile(
    r"(?:^|\.\s+|\n)(?:Set\s+layout\s+lock|Setting(?:\s*\([^)]*\))?|Master-shot\s+spatial[^:]*|"
    r"Sound\s+design|Audio(?:/SFX)?|Ambient\s+sound|Lighting(?:\s+lock)?)\s*:[^.\n]*(?:\.|$)",
    re.I,
)

# Vehicles specifically subject to wheel/body rolling physics when intended to remain parked
_WHEELED_VEHICLE_RE = re.compile(
    r"\b(?:tractor|pickup(?:\s+truck)?|truck|car|van|sedan|suv|jeep|forklift|motorcycle|motorbike|"
    r"bulldozer|excavator|combine|harvester|mower|lawnmower|atv|loader|backhoe|trailer|wagon)\b",
    re.I,
)

# Legitimate background / autonomous systems that run without an active operator in frame
_AUTONOMOUS_MACHINE_RE = re.compile(
    r"\b(?:hvac|air\s+condition(?:er|ing)|refrigerator|fridge|freezer|ceiling\s+fan|exhaust\s+fan|"
    r"vitals?\s+monitor|heart\s+monitor|bedside\s+monitor|iv\s+pump|infusion\s+pump|"
    r"alarm|siren|traffic\s+light|street\s*light|elevator|escalator|sprinkler|irrigation\s+timer|"
    r"automatic\s+(?:gate|door|feeder|pump|sprinkler|system|machinery)|timer[- ]controlled|"
    r"remote[- ]started|remote\s+start|clock|television|tv\s+screen|radio|furnace|thermostat|"
    r"washer|dryer|dishwasher|microwave|coffee\s+maker|autonomous|self[- ]driving|"
    r"(?:building|facility|shed|distant|background|backup)\s+generator\s+hums?)\b",
    re.I,
)

# Active operating / running / engine-response prose (supports copula + adverbs like "is already running")
_ACTIVE_OPERATION_RE = re.compile(
    r"(?<!\bnot\s)(?<!\bno\s)(?<!\bnever\s)\b("
    r"idles?|idling|running\s+rough(?:ly)?|"
    r"(?:engine|motor|tractor|truck|pickup|car|van|forklift|excavator|combine|harvester|chainsaw|mower|lawnmower|"
    r"atv|loader|backhoe|crane|motorboat|boat|machine|generator)\s+"
    r"(?:(?:is|are|was|were)\s+(?:already\s+|still\s+|loudly\s+|roughly\s+)?)?"
    r"(?:idles?|idling|runs?|running|hums?|humming|coughs?|coughing|sputters?|sputtering|"
    r"chugs?|chugging|stalls?|stalling|dies?|dying|roars?|roaring|revs?|revving|balks?|balking|turns?\s+over)|"
    r"headlights?\s+(?:are\s+|stay\s+|glow(?:ing)?\s+)?on|exhaust\s+(?:smoke|fumes?|puffs?)"
    r")\b",
    re.I,
)

# Subordination markers between machine reaction and operator action ("The engine stalls right after Andre shifts into gear")
_CAUSAL_SUBORDINATION_RE = re.compile(r"\b(?:after|once|when|as\s+soon\s+as|following|upon)\b", re.I)

# Explicit off / silent / dead / unstarted machine prose
_ENGINE_OFF_RE = re.compile(
    r"\b(?:engine\s+(?:is\s+)?off|motor\s+(?:is\s+)?off|headlights?\s+(?:are\s+)?(?:off|dark)|"
    r"exhaust\s+(?:is\s+)?clear|switched\s+off|powered\s+off|dead\s+engine|cold\s+engine|"
    r"non[- ]running|silent\s+(?:tractor|truck|pickup|car|van|machine|engine)|"
    r"unstarted|shut\s+off|turned\s+off)\b",
    re.I,
)

# Human operator physically at controls or executing an explicit initiating action
_OPERATOR_ACTION_RE = re.compile(
    r"\b(?:in\s+the\s+(?:operator(?:'s)?|driver(?:'s)?|tractor)\s+seat|"
    r"seated\s+(?:at|on)\s+the\s+(?:tractor|controls?|wheel|cab|driver(?:'s)?\s+seat)|"
    r"sits?\s+(?:at|in|on)\s+the\s+(?:tractor|controls?|driver(?:'s)?\s+seat|operator(?:'s)?\s+seat|cab)|"
    r"behind\s+the\s+(?:steering\s+)?wheel|at\s+the\s+controls|"
    r"climbs?\s+(?:onto|into)\s+the\s+(?:tractor|cab|truck|pickup|car|seat)|"
    r"turns?\s+the\s+(?:ignition|starter|key)|cranks?\s+the\s+(?:engine|starter|tractor)|"
    r"pulls?\s+the\s+(?:starter|choke|throttle|lever)|presses?\s+the\s+(?:starter|ignition|button|switch|pedal)|"
    r"flips?\s+the\s+(?:switch|ignition)|hits?\s+the\s+(?:starter|ignition)|"
    r"starts?\s+(?:the\s+|a\s+)?(?:balking\s+|old\s+|red\s+)?(?:tractor|engine|truck|pickup|car|van|generator|mower|machine)|"
    r"attempts?\s+to\s+start|tries?\s+to\s+start|failed\s+start(?:ing)?\s+attempt|"
    r"drives?\s+|driving\s+|steers?\s+|steering\s+|operates?\s+|operating\s+|"
    r"revs?\s+the\s+engine|shifts?\s+into\s+gear)\b",
    re.I,
)

# Prose explicitly placing the human AWAY from the machine controls
_HUMAN_SEPARATED_RE = re.compile(
    r"\b(?:on\s+the\s+(?:(?:lower|upper|front|back|wooden|farmhouse|porch)\s+){0,3}steps?|"
    r"on\s+the\s+porch|at\s+the\s+(?:door|doorway|fence|gate|porch)|"
    r"steps?\s+down\s+from\s+the\s+(?:steps?|porch)|across\s+the\s+yard|"
    r"empty\s+(?:driver(?:'s)?\s+|operator(?:'s)?\s+)?seat|empty\s+cab|unoccupied\s+(?:cab|seat|tractor|truck|car)|"
    r"walks?\s+toward\s+the\s+(?:tractor|truck|pickup|car|van|machine)|"
    r"turns?\s+toward\s+the\s+(?:tractor|truck|pickup|car|van|machine))\b",
    re.I,
)

# Prose explicitly indicating intentional vehicle driving/travelling (where wheel motion IS expected)
_INTENDED_TRAVEL_RE = re.compile(
    r"\b(?:drives?\s+(?:up|down|along|past|away|into|out|through)|driving\s+(?:up|down|along|past|away|into|out|through)|"
    r"rolls?\s+(?:past|up|down|into|out|along)|pulls?\s+(?:up|in|into|out|away)|"
    r"backs?\s+(?:out|up|into)|accelerates?|speeds?\s+away|departs?\s+down\s+the\s+(?:road|driveway|lane))\b",
    re.I,
)

# Explicit stationary / wheel-lock phrasing protecting parked vehicles from hallucinated rolling
_WHEEL_LOCK_RE = re.compile(
    r"\b(?:wheels?\s+(?:remain\s+|stay\s+|are\s+|kept\s+)?(?:still|stationary|locked|motionless|fixed|planted|not\s+turning|do\s+not\s+(?:turn|spin|roll|move))|"
    r"(?:tractor|truck|pickup|car|van|vehicle)\s+(?:remains?\s+|stays?\s+|is\s+)?(?:parked|stationary|motionless|immobile|still|does\s+not\s+(?:move|roll|advance))|"
    r"zero\s+(?:wheel\s+rotation|translation|rolling)|brakes?\s+(?:set|locked)|parked\s+(?:still|stationary|immobile)|"
    r"stationary\s+(?:tractor|truck|pickup|car|van|vehicle))\b",
    re.I,
)

# Explicit start action in action_summary (used to detect opening_state=already-idling contradiction)
_ACTION_STARTS_ENGINE_RE = re.compile(
    r"\b(?:starts?\s+(?:the\s+|a\s+)?(?:balking\s+|old\s+|red\s+)?(?:tractor|engine|truck|pickup|car|van|generator|mower|machine)|"
    r"turns?\s+the\s+(?:ignition|starter|key)\s+to\s+start|cranks?\s+the\s+(?:engine|tractor))\b",
    re.I,
)

# Core story fields synced between beat, manifest shot, and review receipt
_SYNC_BEAT_FIELDS: Tuple[str, ...] = (
    "location",
    "opening_state",
    "action_summary",
    "dialogue",
    "narration",
    "voiceover_text",
    "characters_present",
    "primary_character_id",
    "machine_causality",
)


def _norm_ws(txt: Any) -> str:
    return re.sub(r"\s+", " ", str(txt or "")).strip()


def _strip_backdrop_and_non_machine(text: str, *, strip_sections: bool = False) -> str:
    s = _norm_ws(text)
    if not s:
        return ""
    if strip_sections:
        s = _BACKDROP_SECTION_RE.sub(" ", s)
    s = _NON_MACHINE_CONTEXT_RE.sub(" ", s)
    s = _AUTONOMOUS_MACHINE_RE.sub(" ", s)
    return _norm_ws(s)


def _first_sentences(text: str, count: int = 2) -> str:
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", _norm_ws(text)) if p.strip()]
    return " ".join(parts[:count])


def file_sha256(path: Optional[Path | str]) -> Optional[str]:
    """Return hex SHA-256 of an existing file, else None."""
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def text_sha256(text: Any) -> str:
    return hashlib.sha256(_norm_ws(text).encode("utf-8")).hexdigest()


def canonical_story_payload(obj: Mapping[str, Any]) -> Dict[str, Any]:
    """Extract normalized story-truth fields shared between a beat and its compiled manifest shot."""
    out: Dict[str, Any] = {}
    for k in _SYNC_BEAT_FIELDS:
        v = obj.get(k)
        if k == "characters_present":
            out[k] = sorted(str(x).strip() for x in (v or []) if str(x).strip()) if isinstance(v, Sequence) and not isinstance(v, (str, bytes)) else []
        elif k == "machine_causality":
            out[k] = dict(v) if isinstance(v, Mapping) else {}
        else:
            out[k] = _norm_ws(v)
    return out


def canonical_story_sha256(obj: Mapping[str, Any]) -> str:
    payload = canonical_story_payload(obj)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def compute_artifact_bundle_hashes(
    *,
    beat: Optional[Mapping[str, Any]] = None,
    shot: Optional[Mapping[str, Any]] = None,
    first_frame_path: Optional[Path | str] = None,
    effective_prompt: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    """Compute cross-artifact SHA-256 hashes binding beat, manifest shot, first-frame image, and prompt."""
    ff_p = first_frame_path or (shot.get("first_frame_path") if isinstance(shot, Mapping) else None)
    pr_txt = effective_prompt if effective_prompt is not None else (
        (shot.get("compiled_prompt") if isinstance(shot, Mapping) else None) or ""
    )
    return {
        "schema_version": str(SCHEMA_VERSION),
        "beat_sha256": canonical_story_sha256(beat) if isinstance(beat, Mapping) else None,
        "manifest_sha256": canonical_story_sha256(shot) if isinstance(shot, Mapping) else None,
        "first_frame_sha256": file_sha256(ff_p),
        "effective_prompt_sha256": text_sha256(pr_txt) if _norm_ws(pr_txt) else None,
    }


def _declared_causality_mode(shot: Mapping[str, Any]) -> str:
    mc = shot.get("machine_causality")
    if isinstance(mc, Mapping):
        mode = str(mc.get("mode") or "").strip().lower()
        if mode:
            return mode
        if mc.get("autonomous") is True:
            return "autonomous"
        if mc.get("established_running") is True:
            return "established_running"
    if shot.get("autonomous_machine") is True:
        return "autonomous"
    if shot.get("established_running") is True or shot.get("machine_state_carried") == "running":
        return "established_running"
    return ""


def _shot_establishes_running_machine(shot: Mapping[str, Any]) -> bool:
    """True when `shot` validly runs/drives/starts an operable machine (establishing state for later shots)."""
    op = _norm_ws(shot.get("opening_state"))
    act = _norm_ws(shot.get("action_summary"))
    comb = f"{op} {act}"
    if not _OPERABLE_MACHINE_RE.search(comb):
        return False
    if _ENGINE_OFF_RE.search(act) and not _ACTIVE_OPERATION_RE.search(act):
        return False
    if _INTENDED_TRAVEL_RE.search(comb):
        return True
    if _OPERATOR_ACTION_RE.search(comb) and not re.search(r"\b(?:fails?\s+to\s+(?:start|catch)|dies?|stalls?|shuts?\s+off|turns?\s+off)\b", act, re.I):
        return True
    return _declared_causality_mode(shot) == "established_running"


def requires_stationary_object_qc(shot: Mapping[str, Any]) -> bool:
    """True when a moving-camera take should run homography-compensated stationary vehicle/machine motion QC."""
    mc = shot.get("machine_causality")
    if isinstance(mc, Mapping) and mc.get("wheel_lock_required") is True:
        return True
    if shot.get("stationary_objects"):
        return True
    parts = [
        _strip_backdrop_and_non_machine(str(shot.get("opening_state") or "")),
        _strip_backdrop_and_non_machine(str(shot.get("action_summary") or "")),
        _strip_backdrop_and_non_machine(str(shot.get("compiled_prompt") or shot.get("prompt") or ""), strip_sections=True),
    ]
    comb = " ".join(p for p in parts if p)
    if not _WHEELED_VEHICLE_RE.search(comb):
        return False
    if _INTENDED_TRAVEL_RE.search(comb):
        return False
    return True


def audit_shot_machine_causality(
    shot: Mapping[str, Any],
    *,
    prev_shots_in_scene: Sequence[Mapping[str, Any]] = (),
    effective_prompt: str = "",
) -> List[Dict[str, Any]]:
    """Audit one shot (manifest shot or effective provider request) for human–machine causality defects.

    Never claims creative PASS when returning `[]`; returning `[]` only means no deterministic rule tripped.
    """
    findings: List[Dict[str, Any]] = []
    sid = str(shot.get("shot_id") or shot.get("beat_id") or "UNKNOWN")
    opening = _norm_ws(shot.get("opening_state"))
    action = _norm_ws(shot.get("action_summary"))
    compiled = _norm_ws(effective_prompt or shot.get("compiled_prompt") or shot.get("prompt"))

    mode = _declared_causality_mode(shot)
    if mode == "autonomous":
        return findings

    opening_non_auto = _strip_backdrop_and_non_machine(opening, strip_sections=False)
    action_non_auto = _strip_backdrop_and_non_machine(action, strip_sections=False)
    compiled_non_auto = _strip_backdrop_and_non_machine(compiled, strip_sections=True)
    # Prompt-only fallback (e.g. Flow receipt validation where opening_state/action_summary are empty)
    if not opening_non_auto and compiled_non_auto:
        opening_non_auto = _first_sentences(compiled_non_auto, 2)
    if not action_non_auto and compiled_non_auto:
        action_non_auto = compiled_non_auto
    non_auto_text = " ".join(x for x in (opening_non_auto, action_non_auto, compiled_non_auto) if x)

    if not non_auto_text or not _OPERABLE_MACHINE_RE.search(non_auto_text):
        return findings

    prior_running = mode == "established_running" or any(
        _shot_establishes_running_machine(ps) for ps in prev_shots_in_scene
    )

    opening_active = bool(_ACTIVE_OPERATION_RE.search(opening_non_auto)) and not bool(_ENGINE_OFF_RE.search(opening_non_auto))
    any_active = bool(_ACTIVE_OPERATION_RE.search(non_auto_text)) and not (
        bool(_ENGINE_OFF_RE.search(opening_non_auto)) and not bool(_ACTIVE_OPERATION_RE.search(action_non_auto))
    )
    action_starts = bool(_ACTION_STARTS_ENGINE_RE.search(action_non_auto))
    has_operator = bool(_OPERATOR_ACTION_RE.search(non_auto_text))
    human_separated = bool(_HUMAN_SEPARATED_RE.search(non_auto_text))
    intended_travel = bool(_INTENDED_TRAVEL_RE.search(non_auto_text))
    has_wheel_lock = bool(_WHEEL_LOCK_RE.search(non_auto_text))

    # Rule 1C: Contradiction — opening already has machine idling/running while action also starts it
    if opening_active and action_starts:
        findings.append(
            {
                "code": "MACHINE_CONFLICTING_OPENING_VS_ACTION",
                "severity": "HARD",
                "shot_id": sid,
                "detail": (
                    "opening_state already depicts the machine idling/running while action_summary also instructs "
                    "starting it; align opening_state to engine-off before the operator's start attempt."
                ),
            }
        )

    # Rule 1A: Unmotivated / unoperated machine operation (reproduces AQ195_CH01_006 counterexample)
    # Trigger when an operable machine is active/idling/coughing without prior established running state
    # and either no human operator is at controls/initiating OR the human is explicitly separated from controls
    # while opening_state/prompt already shows the machine running.
    unoperated_active = (
        any_active
        and not prior_running
        and not intended_travel
        and (
            (not has_operator)
            or (opening_active and human_separated and not bool(_OPERATOR_ACTION_RE.search(opening_non_auto)))
        )
    )
    if unoperated_active:
        findings.append(
            {
                "code": "MACHINE_UNMOTIVATED_OPERATION",
                "severity": "HARD",
                "shot_id": sid,
                "detail": (
                    "Operable machine/vehicle is active/idling/coughing without a visible human operator at the controls "
                    "or an established running state from an earlier shot in this scene (set engine off until operator acts, "
                    "or mark established_running / autonomous_machine when script-motivated)."
                ),
            }
        )

    # Rule 1D: Operator must act BEFORE machine responds when machine is not already established running
    # Guards against valid English subordination ("The engine stalls right after Andre shifts into gear").
    if (
        not prior_running
        and not intended_travel
        and not opening_active
        and action_non_auto
    ):
        act_m = _ACTIVE_OPERATION_RE.search(action_non_auto)
        op_m = _OPERATOR_ACTION_RE.search(action_non_auto)
        if act_m and op_m and act_m.start() < op_m.start():
            between = action_non_auto[act_m.end() : op_m.start()]
            if not _CAUSAL_SUBORDINATION_RE.search(between):
                findings.append(
                    {
                        "code": "MACHINE_REACTION_BEFORE_OPERATOR",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"action_summary describes machine response ({act_m.group(0)!r}) before the human operator "
                            f"initiates controls ({op_m.group(0)!r}); sequence operator action strictly before machine reaction."
                        ),
                    }
                )

    # Rule 1B: Stationary / parked wheeled vehicle undergoing ACTIVE engine events (without intending to drive
    # or prior established running) requires explicit parked/wheel-lock phrasing to distinguish engine idling from rolling.
    is_wheeled = bool(_WHEELED_VEHICLE_RE.search(non_auto_text))
    needs_wheel_lock = is_wheeled and any_active and not intended_travel and not prior_running
    if needs_wheel_lock and not has_wheel_lock:
        findings.append(
            {
                "code": "MACHINE_PARKED_WHEEL_LOCK_MISSING",
                "severity": "HARD",
                "shot_id": sid,
                "detail": (
                    "Wheeled vehicle/tractor has active engine events without intending to drive, "
                    "yet omits an explicit parked/stationary wheel lock (e.g. 'tractor parked stationary, wheels locked and not turning')."
                ),
            }
        )

    return findings


def audit_machine_causality(
    shots: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Run deterministic human–machine causality audit across a compiled manifest's shot sequence."""
    del bible  # reserved for future story-level vehicle registry lookups
    findings: List[Dict[str, Any]] = []
    by_scene_history: Dict[str, List[Mapping[str, Any]]] = {}
    for sh in shots:
        if not isinstance(sh, Mapping):
            continue
        sc_key = f"{sh.get('chapter_id') or 'CH01'}::{sh.get('scene_id') or sh.get('location') or 'S01'}"
        prev_hist = by_scene_history.get(sc_key, [])
        findings.extend(audit_shot_machine_causality(sh, prev_shots_in_scene=prev_hist))
        by_scene_history.setdefault(sc_key, []).append(sh)
    return findings


def verify_artifact_sync(
    *,
    beats: Sequence[Mapping[str, Any]],
    manifest_shots: Sequence[Mapping[str, Any]],
    approval_receipts: Optional[Mapping[str, Mapping[str, Any]]] = None,
    effective_requests: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Verify version/hash alignment across beats, compiled manifest shots, first frames, prompts, and review receipts.

    Any post-approval edit to a beat or first-frame image invalidates stale approvals and returns `ok=False`.
    """
    beat_by_id: Dict[str, Mapping[str, Any]] = {}
    for b in beats:
        if isinstance(b, Mapping):
            for k in (b.get("shot_id"), b.get("beat_id")):
                if k:
                    beat_by_id[str(k)] = b

    findings: List[Dict[str, Any]] = []
    stale_shots: List[str] = []
    hashes_by_shot: Dict[str, Dict[str, Optional[str]]] = {}

    for sh in manifest_shots:
        if not isinstance(sh, Mapping):
            continue
        sid = str(sh.get("shot_id") or sh.get("beat_id") or "UNKNOWN")
        bid = str(sh.get("beat_id") or "")
        beat = beat_by_id.get(sid) or beat_by_id.get(bid)
        eff_req = (effective_requests or {}).get(sid) if isinstance(effective_requests, Mapping) else None
        eff_prompt = str(eff_req.get("prompt") or "") if isinstance(eff_req, Mapping) else ""
        ff_req = None
        if isinstance(eff_req, Mapping):
            for inp in eff_req.get("inputs") or []:
                if isinstance(inp, Mapping) and str(inp.get("role") or "").upper() in ("EXACT_FIRST_FRAME", "FIRST_FRAME"):
                    ff_req = inp.get("path")
                    break
        cur_hashes = compute_artifact_bundle_hashes(
            beat=beat,
            shot=sh,
            first_frame_path=ff_req or sh.get("first_frame_path"),
            effective_prompt=eff_prompt or str(sh.get("compiled_prompt") or ""),
        )
        hashes_by_shot[sid] = cur_hashes

        # 1) Beat <-> Manifest story-field / stamped-hash drift check
        if isinstance(beat, Mapping):
            stamped_beat_sha = str(sh.get("source_beat_sha256") or "").strip().lower()
            b_pay = canonical_story_payload(beat)
            m_pay = canonical_story_payload(sh)
            diff_fields = [
                f for f in ("location", "opening_state", "action_summary", "dialogue")
                if (f in beat) and b_pay.get(f) != m_pay.get(f)
            ]
            stamped_mismatch = bool(stamped_beat_sha and cur_hashes["beat_sha256"] and stamped_beat_sha != cur_hashes["beat_sha256"])
            if diff_fields or stamped_mismatch:
                stale_shots.append(sid)
                findings.append(
                    {
                        "code": "ARTIFACT_BEAT_MANIFEST_DRIFT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "fields": diff_fields or ["source_beat_sha256"],
                        "detail": (
                            f"Beat and compiled manifest disagree on {diff_fields or ['source_beat_sha256']} "
                            f"(beat_sha256={(cur_hashes['beat_sha256'] or '')[:12]} != "
                            f"manifest_ref={(stamped_beat_sha or cur_hashes['manifest_sha256'] or '')[:12]}); "
                            "recompile before sending."
                        ),
                    }
                )

        # 2) Effective request binding check (source citations never replace input hashes)
        if isinstance(eff_req, Mapping):
            req_ff_sha = ""
            for inp in eff_req.get("inputs") or []:
                if isinstance(inp, Mapping) and str(inp.get("role") or "").upper() in ("EXACT_FIRST_FRAME", "FIRST_FRAME"):
                    req_ff_sha = str(inp.get("sha256") or "").strip().lower()
                    break
            req_beat_sha = str(eff_req.get("beat_sha256") or "").strip().lower()
            req_man_sha = str(eff_req.get("manifest_sha256") or "").strip().lower()
            req_pr_sha = str(eff_req.get("prompt_sha256") or "").strip().lower()
            if not req_beat_sha or not req_man_sha or (cur_hashes["first_frame_sha256"] and not req_ff_sha):
                stale_shots.append(sid)
                findings.append(
                    {
                        "code": "ARTIFACT_UNBOUND_EFFECTIVE_REQUEST",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            "Effective request is missing required beat_sha256 / manifest_sha256 / first_frame sha256 bindings "
                            "(source citations do not substitute for bound artifact hashes)."
                        ),
                    }
                )
            else:
                mismatches = []
                if cur_hashes["beat_sha256"] and req_beat_sha != cur_hashes["beat_sha256"]:
                    mismatches.append("beat_sha256")
                if cur_hashes["manifest_sha256"] and req_man_sha != cur_hashes["manifest_sha256"]:
                    mismatches.append("manifest_sha256")
                if cur_hashes["first_frame_sha256"] and req_ff_sha and req_ff_sha != cur_hashes["first_frame_sha256"]:
                    mismatches.append("first_frame_sha256")
                if cur_hashes["effective_prompt_sha256"] and req_pr_sha and req_pr_sha != cur_hashes["effective_prompt_sha256"]:
                    mismatches.append("prompt_sha256")
                if mismatches:
                    stale_shots.append(sid)
                    findings.append(
                        {
                            "code": "ARTIFACT_EFFECTIVE_REQUEST_STALE",
                            "severity": "HARD",
                            "shot_id": sid,
                            "fields": mismatches,
                            "detail": f"Effective request hash binding is stale on {mismatches}; rebuild and re-approve before sending.",
                        }
                    )

        # 3) Approval receipt staleness check
        rec = (approval_receipts or {}).get(sid) if isinstance(approval_receipts, Mapping) else None
        if isinstance(rec, Mapping):
            rec_status = str(rec.get("status") or rec.get("verdict") or "").upper()
            if "PASS" in rec_status or "APPROV" in rec_status:
                rec_img_sha = str(rec.get("image_sha256") or rec.get("first_frame_sha256") or "").strip().lower()
                rec_beat_sha = str(rec.get("beat_sha256") or "").strip().lower()
                rec_man_sha = str(rec.get("manifest_sha256") or "").strip().lower()
                stale_reasons = []
                if not rec_img_sha:
                    stale_reasons.append("missing image_sha256")
                elif cur_hashes["first_frame_sha256"] and rec_img_sha != cur_hashes["first_frame_sha256"]:
                    stale_reasons.append("image_sha256 changed after approval")
                if not rec_beat_sha:
                    stale_reasons.append("missing beat_sha256")
                elif cur_hashes["beat_sha256"] and rec_beat_sha != cur_hashes["beat_sha256"]:
                    stale_reasons.append("beat_sha256 changed after approval")
                if rec_man_sha and cur_hashes["manifest_sha256"] and rec_man_sha != cur_hashes["manifest_sha256"]:
                    stale_reasons.append("manifest_sha256 changed after approval")
                if stale_reasons:
                    stale_shots.append(sid)
                    findings.append(
                        {
                            "code": "ARTIFACT_STALE_APPROVAL_DRIFT",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": f"Prior approval for {sid} is STALE ({'; '.join(stale_reasons)}); re-review required.",
                        }
                    )

    return {
        "ok": len(findings) == 0,
        "stale_shots": sorted(set(stale_shots)),
        "findings": findings,
        "hashes_by_shot": hashes_by_shot,
        "not_a_creative_pass": True,
    }


def validate_review_receipts(
    receipts: Sequence[Mapping[str, Any]],
    *,
    shots_by_id: Optional[Mapping[str, Mapping[str, Any]]] = None,
    boilerplate_repeat_limit: int = 3,
) -> Dict[str, Any]:
    """Validate per-shot still/take review receipts against boilerplate-loop, hash-drift, missing-criteria, and missing-media errors."""
    findings: List[Dict[str, Any]] = []
    evidence_buckets: Dict[str, List[str]] = {}

    for rec in receipts:
        if not isinstance(rec, Mapping):
            continue
        sid = str(rec.get("shot_id") or "UNKNOWN")
        verdict = str(rec.get("verdict") or rec.get("status") or "").strip().upper()
        is_pass = ("PASS" in verdict or "APPROV" in verdict) and "NOT_RUN" not in verdict and "UNVERIFIED" not in verdict

        # Track verbatim boilerplate evidence strings across distinct shots
        ev_raw = rec.get("evidence")
        ev_str = _norm_ws(json.dumps(ev_raw, sort_keys=True) if isinstance(ev_raw, (dict, list)) else ev_raw)
        if ev_str and len(ev_str) >= 12:
            evidence_buckets.setdefault(ev_str, []).append(sid)

        # Media presence check: missing/unreadable or omitted media MUST NEVER be marked PASS
        media_kind = str(rec.get("kind") or ("take" if (rec.get("clip_path") is not None or rec.get("video_path") is not None) else "still")).lower()
        media_path = (
            (rec.get("clip_path") or rec.get("video_path"))
            if media_kind == "take"
            else (rec.get("image_path") or rec.get("first_frame_path") or rec.get("image"))
        )
        expected_sha = str(
            (rec.get("clip_sha256") or rec.get("sha256"))
            if media_kind == "take"
            else (rec.get("image_sha256") or rec.get("first_frame_sha256") or rec.get("sha256"))
            or ""
        ).strip().lower()
        if is_pass:
            if not media_path:
                findings.append(
                    {
                        "code": "RECEIPT_MISSING_MEDIA_PATH",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"{media_kind} receipt marked {verdict} without image_path/clip_path; on-disk media hash cannot be verified.",
                    }
                )
            else:
                mp = Path(str(media_path))
                if not mp.is_file() or mp.stat().st_size == 0:
                    findings.append(
                        {
                            "code": "RECEIPT_MISSING_MEDIA_MARKED_PASS",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": f"{media_kind} receipt marked {verdict} while local media is missing ({media_path}); must be NOT_RUN/UNVERIFIED.",
                        }
                    )
                else:
                    actual_sha = file_sha256(mp)
                    if not expected_sha:
                        findings.append(
                            {
                                "code": "RECEIPT_MISSING_HASH_BINDING",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": f"Receipt marked {verdict} without image_sha256/clip_sha256/sha256 hash binding.",
                            }
                        )
                    elif actual_sha and expected_sha != actual_sha:
                        findings.append(
                            {
                                "code": "RECEIPT_MEDIA_HASH_MISMATCH",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": f"Receipt hash ({expected_sha[:12]}) does not match current file SHA-256 ({actual_sha[:12]}).",
                            }
                        )

        # Structured per-question causality criteria check on machine/vehicle shots
        sh = (shots_by_id or {}).get(sid) if isinstance(shots_by_id, Mapping) else None
        if isinstance(sh, Mapping):
            shot_text = " ".join(
                filter(
                    None,
                    [
                        _strip_backdrop_and_non_machine(str(sh.get("opening_state") or "")),
                        _strip_backdrop_and_non_machine(str(sh.get("action_summary") or "")),
                        _strip_backdrop_and_non_machine(str(sh.get("compiled_prompt") or ""), strip_sections=True),
                    ],
                )
            )
        else:
            shot_text = _strip_backdrop_and_non_machine(
                " ".join(_norm_ws(rec.get(k)) for k in ("shot_summary", "prompt", "evidence") if rec.get(k)),
                strip_sections=True,
            )
        has_machine = bool(_OPERABLE_MACHINE_RE.search(shot_text))
        criteria = rec.get("criteria") if isinstance(rec.get("criteria"), Mapping) else {}
        if is_pass and has_machine:
            req_keys: Tuple[str, ...] = (
                ("operator_state", "engine_state", "wheel_lock", "causality_ok", "operator_before_machine", "wheel_stationary_ok", "start_end_continuity_ok")
                if media_kind == "take"
                else ("operator_state", "engine_state", "wheel_lock", "causality_ok")
            )
            missing_k = [k for k in req_keys if k not in criteria or criteria.get(k) in (None, "")]
            if media_kind == "take" and not (rec.get("window_s") or rec.get("window_checked") or criteria.get("window_s")):
                missing_k.append("window_s")
            if missing_k:
                findings.append(
                    {
                        "code": "RECEIPT_MISSING_CAUSALITY_CRITERIA",
                        "severity": "HARD",
                        "shot_id": sid,
                        "missing_criteria": missing_k,
                        "detail": f"Machine/vehicle {media_kind} {sid} receipt marked {verdict} without answering required criteria {missing_k}.",
                    }
                )
            else:
                bool_checks = ("causality_ok", "operator_before_machine", "wheel_stationary_ok", "start_end_continuity_ok") if media_kind == "take" else ("causality_ok",)
                failed_bools = [bk for bk in bool_checks if criteria.get(bk) is not True]
                if failed_bools:
                    findings.append(
                        {
                            "code": "RECEIPT_CAUSALITY_CRITERION_FAILED",
                            "severity": "HARD",
                            "shot_id": sid,
                            "failed_criteria": failed_bools,
                            "detail": f"Machine/vehicle {media_kind} {sid} receipt marked {verdict} while {failed_bools} is not True.",
                        }
                    )

    for ev_txt, sids in evidence_buckets.items():
        uniq_sids = sorted(set(sids))
        if len(uniq_sids) >= max(2, int(boilerplate_repeat_limit)):
            findings.append(
                {
                    "code": "RECEIPT_BOILERPLATE_LOOP_DETECTED",
                    "severity": "HARD",
                    "shot_id": ",".join(uniq_sids),
                    "detail": (
                        f"{len(uniq_sids)} distinct shots ({uniq_sids}) share identical verbatim review evidence "
                        f"({ev_txt[:80]!r}); loop-generated receipts do not prove per-shot inspection."
                    ),
                }
            )

    return {
        "ok": len(findings) == 0,
        "checked_count": len(receipts),
        "findings": findings,
        "not_a_creative_pass": True,
    }


def _load_json_list(path: Path, key: str) -> List[Dict[str, Any]]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(doc, list):
        return [x for x in doc if isinstance(x, dict)]
    if isinstance(doc, dict) and isinstance(doc.get(key), list):
        return [x for x in doc[key] if isinstance(x, dict)]
    return []


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for human–machine causality, cross-artifact hash sync, and review-receipt audits."""
    import argparse

    ap = argparse.ArgumentParser(prog="python -m muse_studio.core.machine_causality")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_man = sub.add_parser("audit-manifest", help="Audit shot_manifest.json for human-machine causality defects")
    p_man.add_argument("manifest", type=Path)

    p_sync = sub.add_parser("audit-sync", help="Verify beat/manifest/first-frame/approval-receipt hash sync")
    p_sync.add_argument("--beats", type=Path, required=True)
    p_sync.add_argument("--manifest", type=Path, required=True)
    p_sync.add_argument("--approvals", type=Path, default=None)

    p_rec = sub.add_parser("audit-receipts", help="Verify per-shot still/take review receipts")
    p_rec.add_argument("receipts", type=Path)
    p_rec.add_argument("--manifest", type=Path, default=None)

    args = ap.parse_args(list(argv) if argv is not None else None)
    if args.cmd == "audit-manifest":
        shots = _load_json_list(args.manifest, "shots")
        findings = audit_machine_causality(shots)
        out = {"ok": len(findings) == 0, "checked_shots": len(shots), "findings": findings, "not_a_creative_pass": True}
    elif args.cmd == "audit-sync":
        beats = _load_json_list(args.beats, "beats")
        shots = _load_json_list(args.manifest, "shots")
        approvals = json.loads(args.approvals.read_text(encoding="utf-8")) if args.approvals else None
        out = verify_artifact_sync(beats=beats, manifest_shots=shots, approval_receipts=approvals)
    else:
        recs = _load_json_list(args.receipts, "receipts")
        s_map = None
        if args.manifest:
            s_map = {str(s.get("shot_id")): s for s in _load_json_list(args.manifest, "shots") if s.get("shot_id")}
        out = validate_review_receipts(recs, shots_by_id=s_map)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
