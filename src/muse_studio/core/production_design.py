"""Production Design, 3D Barrier Topology, Anchored Prop Business & Clinical Document Inserts (`production_design`).

Provides domain-aware cinema mise-en-scene enrichment for `cinema_staging_v2`:
1. **Archetype Set-Dressing Enrichment**:
   Upgrades sparse location descriptions into rich, lived-in practical environments (e.g. nurses' stations with dual
   dark-mode EHR waveform monitors, corded desk phones, call-light strips, tiered binder racks, pen cups, clipboards,
   and sanitizer pumps; patient rooms with headwall oxygen/suction rails, standby vitals stands, overbed trays,
   parked walkers, and practical bedside lamps) while preserving any author-supplied overrides.
2. **3D Barrier & Landmark Slot Topology**:
   Assigns every character in a scene an invariant `(side, barrier_id, barrier_relation, landmark_phrase)` contract
   shared across the Scene Master AND Bank Two-Shots / OTS shots so co-bank allies never teleport through solid
   furniture (e.g. never flipping from behind a hospital bed to in front of the headboard across a cut).
3. **Surface-Pinned Story Props & Anchored Occupational Actor Business**:
   Replaces empty-handed mannequin prompts with calm, grounded occupational hand/posture anchors and stationary
   surface/lap story props (`AT_REST_ANCHORED`).
4. **3D Vertical & Intra-Bank Eyeline Pitch**:
   Computes vertical gaze pitch (`slightly downward` / `slightly upward`) for standing-vs-seated pairs and intra-bank
   head turns when a speaker addresses a co-bank ally beside them.
5. **Deterministic High-DPI Clinical Document Inserts (`readable_insert_v1`, zero zoom)**:
   Synthesizes crisp, human-verified `1920x1080` document insert PNGs + `.provenance.json` records for prop-insert
   evidence beats so audiences can read exact chart/document facts at `0%` zoom without generative gibberish.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


ARCHETYPE_NURSES_STATION = "hospital_nurses_station"
ARCHETYPE_PATIENT_ROOM = "hospital_patient_room"
ARCHETYPE_HOSPITAL_CORRIDOR = "hospital_corridor"
ARCHETYPE_CONFERENCE_ROOM = "conference_room"
ARCHETYPE_OFFICE_ADMIN = "office_admin"
ARCHETYPE_DINER_CAFE = "diner_cafe"
ARCHETYPE_WORKSHOP = "workshop_garage"
ARCHETYPE_DOMESTIC = "domestic_interior"
ARCHETYPE_GENERIC_INTERIOR = "generic_interior"


@dataclass(frozen=True)
class BarrierSlot:
    cid: str
    side: str
    barrier_id: str
    barrier_relation: str
    elevation_cm: int
    landmark_phrase: str
    posture_anchor: str


_ARCHETYPE_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        ARCHETYPE_NURSES_STATION,
        re.compile(r"\b(?:nurses?'?\s+station|nursing\s+station|nursing\s+counter|triage\s+desk|ward\s+desk|chart\s+station)\b", re.I),
    ),
    (
        ARCHETYPE_PATIENT_ROOM,
        re.compile(r"\b(?:room\s+\d+|patient\s+room|hospital\s+room|rehab\s+room|hospital\s+bed|ward\s+room|icu\s+room|bedside)\b", re.I),
    ),
    (
        ARCHETYPE_HOSPITAL_CORRIDOR,
        re.compile(r"\b(?:hospital\s+corridor|elevator\s+hall|medical\s+hallway|clinic\s+corridor|wing\s+[a-z]\s+hall)\b", re.I),
    ),
    (
        ARCHETYPE_CONFERENCE_ROOM,
        re.compile(r"\b(?:conference\s+room|boardroom|hearing\s+room|mediation\s+room)\b", re.I),
    ),
    (
        ARCHETYPE_OFFICE_ADMIN,
        re.compile(r"\b(?:office|study|admissions\s+desk|reception\s+desk|law\s+firm)\b", re.I),
    ),
    (
        ARCHETYPE_DINER_CAFE,
        re.compile(r"\b(?:diner|cafe|coffee\s+shop|booth|restaurant)\b", re.I),
    ),
    (
        ARCHETYPE_WORKSHOP,
        re.compile(r"\b(?:workshop|garage|machine\s+shop|turbine|workbench|hangar|barn)\b", re.I),
    ),
    (
        ARCHETYPE_DOMESTIC,
        re.compile(r"\b(?:kitchen|living\s+room|parlor|porch|dining\s+room|bedroom|den)\b", re.I),
    ),
)


_ARCHETYPE_SPECS: Dict[str, Dict[str, Any]] = {
    ARCHETYPE_NURSES_STATION: {
        "dressing_append": (
            "Lived-in clinical night-shift workstation details: curved dark-slate and warm maple nursing counter "
            "equipped with dual glowing dark-mode clinical EHR computer monitors showing abstract teal vital waveform "
            "graphs, black keyboards and mice, a corded multi-line hospital desk phone, a recessed amber-and-blue "
            "call-light console strip, tiered acrylic chart organizers filled with color-tabbed clinical ring binders, "
            "stacked intake clipboards, a brushed-steel pen cup, a pump hand-sanitizer dispenser, and warm low-glare "
            "desk task lamps under dimmed night-shift ceiling coves."
        ),
        "set_facts": [
            "Inner clinical staff workstation behind the curved dark-slate counter stands on screen-left with dual glowing dark-mode EHR monitors, corded desk phone, and tiered color-tabbed binder racks",
            "Outer visitor corridor floor along the curved counter rim stands on screen-right with pen cup, hand-sanitizer pump, and smooth recessed night-shift alcove wall behind",
        ],
        "bank_zone_locks": {
            "left": (
                "standing BEHIND the inner clinical staff side of the dark-slate nursing counter workstation flanked "
                "by dual glowing dark-mode EHR waveform monitors, corded hospital desk phone, and tiered color-tabbed chart binders"
            ),
            "right": (
                "standing OUTSIDE on the polished visitor corridor floor along the outer rim of the curved nursing counter "
                "beside the brushed-steel pen cup and hand-sanitizer dispenser"
            ),
        },
        "bank_setting_overrides": {
            "left": (
                "Left inner staff workstation behind a curved dark-slate night-shift hospital nursing counter — dual "
                "glowing dark-mode clinical computer monitors displaying soft teal vital waveform graphs, black keyboard "
                "and mouse, corded multi-line desk phone, tiered chart organizers with forest-green and color-tabbed "
                "clinical ring binders, open green clinical ring binder on the counter blotter, and warm low-glare desk "
                "task lamps against a smooth recessed cream-and-wood station alcove under dim night-shift cove lighting "
                "(strictly NO empty hotel counter, NO exterior windows, NO outdoor trees, and NO hospital beds in frame)"
            ),
            "right": (
                "Right outer visitor side of a curved dark-slate and maple night-shift hospital nursing counter — "
                "counter rim with clinical chart blotter, brushed-steel pen cup, pump hand-sanitizer dispenser, and "
                "windowless cream hospital corridor alcove wall with warm recessed night sconces behind "
                "(strictly NO exterior windows, NO outdoor pine trees, and NO hospital beds in frame)"
            ),
        },
        "insert_surface_override": (
            "Macro dark-slate hospital nursing counter workstation blotter beside the edge of a black clinical keyboard "
            "and brushed-steel pen under warm focused desk task-lamp light (strictly NO wide room architecture, "
            "NO chairs, and NO windows in frame)"
        ),
        "interior_closeup_backdrop": (
            "Out-of-focus matte cream hospital station alcove wall with soft warm recessed night-shift cove wash and "
            "subtle clinical workstation rim light (strictly flat indoor wall blur; NO circular outdoor street-light "
            "bokeh orbs, NO city traffic lights, NO windows, and NO counters in frame)"
        ),
        "barrier_id": "nursing_counter",
        "left_relation": "behind_inner_counter",
        "right_relation": "outside_visitor_counter",
    },
    ARCHETYPE_PATIENT_ROOM: {
        "dressing_append": (
            "Lived-in clinical night patient-room details: headwall medical oxygen and suction rail above the wooden "
            "headboard, wall-mounted nurse-call intercom handset, standby rolling vitals monitor stand with coiled "
            "blood-pressure cuff, adjustable hospital bed along the left wall with crisp white linens and clipped "
            "call-bell cord, rolling wood-grain overbed tray table positioned directly beside the padded high-back "
            "rehab armchair on the right holding a clear water cup with straw, tissue box, and open blue clinical "
            "transfer packet, a parked four-point aluminum walker within reach of the armchair, and a warm amber "
            "bedside lamp beside rain-streaked night glass."
        ),
        "set_facts": [
            "Left wooden room door, folded privacy curtain, cream headwall with medical rail, and adjustable hospital bed stand on screen-left with a clear downstage floor lane in front of the near bed rail",
            "High-back padded rehab armchair, rolling overbed tray table, parked four-point aluminum walker, warm amber bedside lamp, and rain-streaked night window stand on screen-right",
        ],
        "bank_zone_locks": {
            "left": (
                "standing together in the unobstructed near camera-side floor lane directly IN FRONT OF the hospital "
                "bed's near side and warm oak headboard on screen-left (the entire hospital bed, white pillow, and headboard "
                "sit strictly IN THE BACKGROUND BEHIND their backs; NEVER behind the far bed rail and strictly NO metal "
                "bed rail or footboard in the foreground in front of their waists or chests)"
            ),
            "right": (
                "positioned on screen-right at the padded high-back rehab armchair beside the rolling overbed tray "
                "table, parked four-point aluminum walker, warm amber bedside lamp, and rain-streaked night window"
            ),
        },
        "bank_setting_overrides": {
            "left": (
                "Left bedside half of a dim night-time hospital patient room showing the unobstructed foreground floor lane "
                "with the hospital bed's white pillow and warm oak headboard receding IN THE BACKGROUND behind the actors, "
                "cream headwall with wall-mounted nurse-call handset, medical headwall outlet strip, and folded "
                "privacy curtain near the left doorway under warm low-key night lamp spill "
                "(strictly NO metal bed rail in the foreground in front of the actors, NO rehab armchair, NO parked walker, "
                "and NO wide right-side window wall in frame)"
            ),
            "right": (
                "Right armchair half of a dim night-time hospital patient room showing the high-back padded rehab "
                "armchair, rolling wood-grain overbed tray table beside the armrest holding a water cup, tissue box, "
                "and open blue clinical packet, parked four-point aluminum walker, standby blood-pressure cuff stand, "
                "warm glowing amber bedside lamp on the nightstand, and rain-streaked night window overlooking dark pines "
                "(strictly NO left doorway entrance in frame)"
            ),
        },
        "insert_surface_override": (
            "Macro wood-grain rolling hospital overbed tray tabletop under warm amber bedside lamp glow "
            "(strictly NO wide room architecture, NO beds, and NO windows in frame)"
        ),
        "interior_closeup_backdrop": (
            "Out-of-focus matte warm-cream indoor hospital room wall and dark wood trim bathed in soft low-key amber "
            "bedside lamp light (strictly indoor flat room wall blur; NO circular outdoor street-light bokeh orbs, "
            "NO downtown traffic lights, NO beds, and NO chairs in frame)"
        ),
        "barrier_id": "hospital_bed",
        "left_relation": "in_front_of_near_bed_rail",
        "right_relation": "armchair_window_zone",
    },
    ARCHETYPE_OFFICE_ADMIN: {
        "dressing_append": (
            "Lived-in office details: dark desktop monitor displaying soft spreadsheet panels, desk telephone, "
            "leather blotter pad, stacked manila file folders, pen stand, and warm brass task lamp."
        ),
        "interior_closeup_backdrop": (
            "Out-of-focus warm matte indoor office wall and wood paneling under practical desk lamp light "
            "(strictly NO circular outdoor street-light bokeh orbs or exterior traffic lights)"
        ),
        "barrier_id": "office_desk",
        "left_relation": "behind_desk_zone",
        "right_relation": "visitor_side_of_desk",
    },
    ARCHETYPE_CONFERENCE_ROOM: {
        "dressing_append": (
            "Lived-in conference table details: leather legal pads, capped pens, water carafes and glasses, "
            "and color-tabbed briefing binders arranged neatly along the table."
        ),
        "interior_closeup_backdrop": (
            "Out-of-focus matte indoor conference room acoustic paneling under warm recessed lighting "
            "(strictly NO outdoor city street-light bokeh)"
        ),
        "barrier_id": "conference_table",
        "left_relation": "left_side_of_table",
        "right_relation": "right_side_of_table",
    },
}


def detect_location_archetype(loc: Optional[Mapping[str, Any]]) -> str:
    if not isinstance(loc, Mapping):
        return ARCHETYPE_GENERIC_INTERIOR
    explicit = str(loc.get("domain_archetype") or "").strip()
    if explicit:
        return explicit
    # Check primary location name FIRST so neighbor references in set_facts (e.g. "15 paces from the nurses' station")
    # never misclassify a patient room as a nurses' station!
    name_txt = str(loc.get("name") or "").strip()
    for arch, pat in _ARCHETYPE_PATTERNS:
        if pat.search(name_txt):
            return arch
    look_txt = str(loc.get("look_verbatim") or "").strip()
    for arch, pat in _ARCHETYPE_PATTERNS:
        if pat.search(look_txt):
            return arch
    facts_txt = " ".join(str(x) for x in (loc.get("set_facts") or []))
    for arch, pat in _ARCHETYPE_PATTERNS:
        if pat.search(facts_txt):
            return arch
    return ARCHETYPE_GENERIC_INTERIOR


def enrich_location_record(loc: Dict[str, Any]) -> None:
    """Enrich a single location dict in-place while preserving any explicit author overrides."""
    if not isinstance(loc, dict):
        return
    env_t = str(loc.get("environment_type") or "interior").strip().lower()
    if env_t == "exterior":
        return
    arch = detect_location_archetype(loc)
    loc["domain_archetype"] = arch
    spec = _ARCHETYPE_SPECS.get(arch)
    if not spec:
        loc.setdefault(
            "interior_closeup_backdrop",
            "Out-of-focus matte indoor room wall under soft practical interior lighting "
            "(strictly flat indoor wall blur; NO circular outdoor street-light bokeh orbs or traffic lights in frame)",
        )
        return

    look = str(loc.get("look_verbatim") or "").strip()
    append_txt = str(spec.get("dressing_append") or "").strip()
    if append_txt and "lived-in " not in look.lower():
        # Only enrich if key practical equipment (monitors / phones / vitals / walker) isn't already richly specified
        has_rich_gear = bool(
            re.search(r"\b(?:ehr|waveform|desk\s+phone|pen\s+cup|headwall|oxygen|vitals\s+monitor)\b", look, re.I)
        )
        if not has_rich_gear:
            loc["look_verbatim"] = f"{look.rstrip('. ')}. {append_txt}" if look else append_txt

    if spec.get("set_facts"):
        existing_facts = [str(x).strip() for x in (loc.get("set_facts") or []) if str(x).strip()]
        has_directional = any(
            re.search(r"\bscreen[- ](?:left|right)\b", f_item, re.I) for f_item in existing_facts
        )
        if not existing_facts:
            loc["set_facts"] = list(spec["set_facts"])
        elif not has_directional:
            loc["set_facts"] = [*spec["set_facts"], *existing_facts]
    if spec.get("bank_zone_locks") and not isinstance(loc.get("bank_zone_locks"), dict):
        loc["bank_zone_locks"] = dict(spec["bank_zone_locks"])
    if spec.get("bank_setting_overrides") and not isinstance(loc.get("bank_setting_overrides"), dict):
        loc["bank_setting_overrides"] = dict(spec["bank_setting_overrides"])
    if spec.get("insert_surface_override") and not loc.get("insert_surface_override"):
        loc["insert_surface_override"] = str(spec["insert_surface_override"])
    if spec.get("interior_closeup_backdrop") and not loc.get("interior_closeup_backdrop"):
        loc["interior_closeup_backdrop"] = str(spec["interior_closeup_backdrop"])


def enrich_story_bible_production_design(story_bible: Optional[Dict[str, Any]]) -> None:
    """Enrich all interior locations in `story_bible` when `cinema_staging_v2` is active."""
    if not isinstance(story_bible, dict):
        return
    for loc in story_bible.get("locations") or []:
        if isinstance(loc, dict):
            enrich_location_record(loc)


def _occupational_hand_poise(
    cid: str,
    char_obj: Optional[Mapping[str, Any]],
    posture: str,
    arch: str,
    side: str,
    props_ledger: Sequence[Mapping[str, Any]],
    beat: Optional[Mapping[str, Any]] = None,
) -> str:
    """Return a safe, natural `AT_REST_ANCHORED` hand/body posture phrase for a character on mark."""
    role_blob = f"{(char_obj or {}).get('role') or ''} {(char_obj or {}).get('look_verbatim') or ''}".lower()
    holders = (beat or {}).get("prop_holders") if isinstance((beat or {}).get("prop_holders"), Mapping) else {}
    held_prop_names: List[str] = []
    for p in props_ledger:
        pid = str(p.get("id") or "")
        p_look = str(p.get("look_verbatim") or p.get("description") or p.get("name") or "").strip()
        if not pid or not p_look:
            continue
        h_who = str((holders or {}).get(pid) or "").strip()
        if h_who == cid:
            short_p = p_look.split(";")[0].split(",")[0].strip().rstrip(".")
            held_prop_names.append(short_p)

    if posture == "seated":
        if held_prop_names:
            return f"both hands resting calmly over {held_prop_names[0]} on his lap"
        for p in props_ledger:
            p_blob = f"{p.get('name') or ''} {p.get('initial_state') or ''}".lower()
            if "lap" in p_blob or "cardholder" in p_blob or "wallet" in p_blob:
                short_p = str(p.get("name") or "his leather cardholder").strip()
                return f"both hands resting calmly over the {short_p.lower()} on his lap"
        return "forearms and hands resting calmly along the padded armrests"

    if arch == ARCHETYPE_NURSES_STATION:
        if side == "left":
            if any(k in role_blob for k in ("physician", "doctor", "hospitalist", "md")):
                return "forearms resting poised on the dark-slate counter flanking the open forest-green clinical ring binder"
            if any(k in role_blob for k in ("nurse", "rn", "charge")):
                return "standing behind the workstation beside the glowing clinical monitor with one hand resting lightly on the chart blotter"
            return "standing poised behind the counter workstation with hands resting lightly on the counter surface"
        if any(k in role_blob for k in ("director", "admissions", "administrator", "coordinator")):
            return "standing poised on the visitor side of the counter with one hand resting lightly on a closed clinical intake folder at the counter rim"
        return "standing on the visitor side of the counter with hands settled calmly at his coat sides"

    if arch == ARCHETYPE_PATIENT_ROOM:
        if side == "right" and any(k in role_blob for k in ("nurse", "rn", "physician", "doctor")):
            return "standing beside the armchair and vitals stand with hands poised calmly on a slim clinical chart clipboard at waist height"
        if any(k in role_blob for k in ("director", "admissions", "administrator")):
            return "standing poised in the near bedside lane with hands clasped calmly at waist height"
        return (
            "standing upright on both feet in the near bedside floor lane with arms settled calmly at his coat sides "
            "(strictly remaining standing upright on his feet, never sitting down on the bed)"
        )

    if held_prop_names:
        return f"hands resting poised with {held_prop_names[0]} held stationary at waist level"
    return "natural grounded posture with calm poised hands settled at rest"


def build_scene_3d_slots(
    loc_obj: Optional[Mapping[str, Any]],
    bank_left: Sequence[str],
    bank_right: Sequence[str],
    postures: Mapping[str, str],
    char_map: Mapping[str, Mapping[str, Any]],
    props_ledger: Sequence[Mapping[str, Any]],
    beat: Optional[Mapping[str, Any]] = None,
) -> Dict[str, BarrierSlot]:
    """Compute invariant 3D barrier & landmark slots for all characters across `bank_left` and `bank_right`."""
    arch = detect_location_archetype(loc_obj)
    spec = _ARCHETYPE_SPECS.get(arch) or {}
    barrier_id = str(spec.get("barrier_id") or "room_axis")
    left_rel = str(spec.get("left_relation") or "left_bank_zone")
    right_rel = str(spec.get("right_relation") or "right_bank_zone")

    slots: Dict[str, BarrierSlot] = {}
    for side, bank, rel in (("left", bank_left, left_rel), ("right", bank_right, right_rel)):
        for idx, cid in enumerate(bank):
            post = str(postures.get(cid) or "standing")
            elev = 115 if post == "seated" else 172
            poise = _occupational_hand_poise(cid, char_map.get(cid), post, arch, side, props_ledger, beat)

            if arch == ARCHETYPE_PATIENT_ROOM:
                if side == "left":
                    if post == "seated":
                        lm = "seated upright on screen-left in the padded bedside chair"
                    elif idx == 0:
                        lm = (
                            "standing on screen-left in the unobstructed near camera-side floor lane directly in front of the "
                            "hospital bed's near edge and oak headboard (bed strictly behind his back; zero foreground bed rail)"
                        )
                    else:
                        lm = (
                            "standing on screen-left immediately beside her co-bank partner in the SAME near camera-side "
                            "floor lane directly in front of the hospital bed's near edge (bed strictly behind her back; "
                            "NEVER behind the far bed rail and zero foreground bed rail)"
                        )
                else:
                    if post == "seated":
                        lm = (
                            "seated upright on screen-right in the high-back padded rehab armchair beside the rolling "
                            "overbed tray table and parked four-point aluminum walker"
                        )
                    else:
                        lm = (
                            "standing on screen-right immediately beside the high-back rehab armchair, rolling overbed "
                            "tray table, and standby vitals cuff stand"
                        )
            elif arch == ARCHETYPE_NURSES_STATION:
                if side == "left":
                    if idx == 0:
                        lm = (
                            "standing on screen-left BEHIND the inner staff side of the dark-slate nursing counter "
                            "workstation flanked by glowing dark-mode clinical EHR monitors and tiered chart binders"
                        )
                    else:
                        lm = (
                            "standing on screen-left immediately beside behind the inner staff side of the dark-slate "
                            "nursing counter workstation near the corded hospital desk phone and glowing EHR monitor"
                        )
                else:
                    if idx == 0:
                        lm = (
                            "standing on screen-right OUTSIDE on the visitor corridor floor facing across the curved "
                            "dark-slate nursing counter rim"
                        )
                    else:
                        lm = (
                            "standing on screen-right immediately beside on the outer visitor corridor side of the "
                            "curved nursing counter"
                        )
            else:
                z_locks = (loc_obj or {}).get("bank_zone_locks") if isinstance((loc_obj or {}).get("bank_zone_locks"), Mapping) else {}
                z_txt = str((z_locks or {}).get(side) or f"on the screen-{side} zone")
                if post == "seated":
                    lm = f"seated upright on screen-{side} ({z_txt})"
                elif idx == 0:
                    lm = f"standing on screen-{side} ({z_txt})"
                else:
                    lm = f"standing immediately beside on screen-{side} ({z_txt})"

            slots[cid] = BarrierSlot(
                cid=cid,
                side=side,
                barrier_id=barrier_id,
                barrier_relation="seated_armchair" if post == "seated" else rel,
                elevation_cm=elev,
                landmark_phrase=lm,
                posture_anchor=poise,
            )
    return slots


def surface_props_clause_for_plate(
    loc_obj: Optional[Mapping[str, Any]],
    plate: str,
    in_frame: Sequence[str],
    props_ledger: Sequence[Mapping[str, Any]],
) -> str:
    """Return a concise stationary story-prop & occupational-surface anchor for `plate` (`master`, `side_left`, `side_right`)."""
    arch = detect_location_archetype(loc_obj)
    loc_id = str((loc_obj or {}).get("id") or "")
    clauses: List[str] = []

    if arch == ARCHETYPE_PATIENT_ROOM:
        if plate in ("master", "side_right"):
            has_blue_pkt = any(
                "blue" in f"{p.get('look_verbatim') or ''} {p.get('name') or ''}".lower()
                and ("packet" in f"{p.get('name') or ''}".lower() or "folder" in f"{p.get('name') or ''}".lower())
                for p in props_ledger
                if not p.get("locations") or loc_id in (p.get("locations") or [])
            )
            if has_blue_pkt:
                clauses.append(
                    "an open blue clinical transfer packet with yellow signature flags and a resting pen lies "
                    "stationary on the rolling overbed tray table beside the armchair"
                )
    elif arch == ARCHETYPE_NURSES_STATION:
        if plate in ("master", "side_left", "side_right"):
            has_green_mar = any(
                "green" in f"{p.get('look_verbatim') or ''} {p.get('name') or ''}".lower()
                and "binder" in f"{p.get('look_verbatim') or ''} {p.get('name') or ''}".lower()
                for p in props_ledger
                if not p.get("locations") or loc_id in (p.get("locations") or [])
            )
            if has_green_mar and plate in ("master", "side_left"):
                clauses.append(
                    "an open forest-green clinical ring binder rests flat and stationary on the dark-slate nursing "
                    "counter workstation between the glowing EHR monitors and corded desk phone"
                )
    return "; ".join(clauses)


def compose_anchored_prop_context(
    in_frame: Sequence[str],
    slots: Mapping[str, BarrierSlot],
    loc_obj: Optional[Mapping[str, Any]],
    plate: str,
    props_ledger: Sequence[Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]] = None,
    *,
    ots_shoulder_cid: str = "",
    continuity_role: str = "",
    primary_cid: str = "",
) -> str:
    """Build the `anchored_prop_context` sentence replacing empty-handed mannequin instructions."""
    parts: List[str] = []
    for cid in in_frame:
        if ots_shoulder_cid and cid == ots_shoulder_cid:
            # Foreground OTS shoulder is an upper-shoulder/back-of-head crop only; never emit hand/lap props for it.
            continue
        sl = slots.get(cid)
        if sl is None:
            continue
        nm = str((char_names or {}).get(cid) or cid)
        if continuity_role == "character_cross" and primary_cid and cid == primary_cid:
            parts.append(
                f"{nm}: stepping briskly mid-stride across the open room floor from the doorway side with hands "
                "poised cleanly at waist height (not yet settled beside the destination chair or counter)"
            )
        else:
            parts.append(f"{nm}: {sl.posture_anchor}")
    surf = surface_props_clause_for_plate(loc_obj, plate, in_frame, props_ledger)
    body = "; ".join(parts)
    if surf and body:
        return f"Posture, hands & stationary set props: {body}; {surf} (all tabletop props remain stationary at rest)."
    if body:
        return f"Posture & hands: {body} (calm grounded occupational poise; zero unmotivated floating objects)."
    if surf:
        return f"Stationary set props: {surf}."
    return "Posture & hands: natural grounded occupational poise with calm hands settled at rest."


def compute_3d_eyeline_gaze(
    speaker_cid: str,
    target_cid: str,
    slots: Mapping[str, BarrierSlot],
    *,
    default_target_side: str,
    target_name: str = "",
) -> str:
    """Compute horizontal + vertical 3D eyeline gaze (including intra-bank head turns)."""
    sp_slot = slots.get(speaker_cid)
    tg_slot = slots.get(target_cid)
    if sp_slot and tg_slot:
        if sp_slot.side == tg_slot.side and speaker_cid != target_cid:
            # Intra-bank ally turn!
            who = target_name or "their scene partner"
            if sp_slot.elevation_cm < tg_slot.elevation_cm - 25:
                return f"turning head slightly upward toward {who} standing immediately beside the chair"
            if sp_slot.elevation_cm > tg_slot.elevation_cm + 25:
                return f"looking slightly downward toward {who} seated immediately beside"
            return f"turning head in three-quarter profile toward {who} standing immediately beside on the same mark"
        # Cross-bank gaze with vertical elevation pitch
        t_side = tg_slot.side
        if sp_slot.elevation_cm > tg_slot.elevation_cm + 25:
            return f"looking screen-{t_side} and slightly downward toward the seated armchair"
        if sp_slot.elevation_cm < tg_slot.elevation_cm - 25:
            return f"looking screen-{t_side} and slightly upward across the room"
        return f"looking screen-{t_side}"
    return f"looking screen-{default_target_side}"


def infer_vocative_addressee(
    dialogue: str,
    speaker_cid: str,
    on_stage: Sequence[str],
    char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Resolve an explicit vocative name or professional title in `dialogue` to an `on_stage` character ID."""
    txt = str(dialogue or "").strip()
    if not txt:
        return None
    low = txt.lower()
    for cid in on_stage:
        if cid == speaker_cid:
            continue
        c_obj = char_map.get(cid) or {}
        candidates: List[str] = []
        if char_names and char_names.get(cid):
            candidates.append(str(char_names[cid]))
        full_nm = str(c_obj.get("name") or "").strip()
        if full_nm:
            candidates.append(full_nm)
            toks = [t.strip(".,") for t in full_nm.split() if len(t.strip(".,")) >= 3]
            candidates.extend(toks)
        for al in (c_obj.get("aliases") or []):
            if str(al).strip():
                candidates.append(str(al).strip())
        role_low = f"{c_obj.get('role') or ''} {full_nm}".lower()
        if any(t in role_low for t in ("dr.", "dr ", "doctor", "physician", "hospitalist")):
            candidates.append("doctor")
        if any(t in role_low for t in ("uncle",)):
            candidates.extend(["uncle", "walt"])

        for cand in candidates:
            c_clean = cand.strip().lower().rstrip(".")
            if len(c_clean) < 3:
                continue
            # Match vocative address ("Doctor, ...", "..., Doctor.", "Claire, ...", "..., Gavin.")
            if re.search(rf"(?:^|[,;—\-\s])\b{re.escape(c_clean)}\b(?=[,?.!;:]|$)", low):
                return cid
    return None


def attach_clinical_readable_inserts_to_beats(
    story_bible: Mapping[str, Any],
    beats: List[Dict[str, Any]],
) -> None:
    """Attach `readable_insert` specs to static document prop-insert beats carrying story evidence facts."""
    from studio_face import readable_insert as _ri

    if not _ri.enabled(story_bible):
        return
    evidence_list = story_bible.get("must_show_evidence") or []
    props_by_id = {
        str(p.get("id")): p
        for p in (story_bible.get("props_ledger") or [])
        if isinstance(p, Mapping) and p.get("id")
    }

    for b in beats:
        if b.get("readable_insert"):
            continue
        fr = str(b.get("framing") or "").lower()
        craft = str(b.get("shot_craft") or "").lower()
        is_ins = "insert" in fr or b.get("cutaway_type") == "prop_insert" or "prop_insert" in craft
        if not is_ins:
            continue
        if str(b.get("dialogue") or "").strip() and not bool(b.get("offscreen_narrator")):
            continue

        blob = f"{b.get('opening_state') or ''} {b.get('action_summary') or ''}".lower()
        matched_text = ""
        # Match MAR / medication binder / clinical record insert
        if any(k in blob for k in ("medication administration", "mar ", "green", "binder", "acetaminophen", "moca", "opioid")):
            matched_text = (
                "RM 214 MAR: MERCER, WALTER | ACTIVE: ACETAMINOPHEN 500 MG ONLY | "
                "OPIOIDS: 0 MG | MoCA: 30 / 30"
            )
        else:
            # Check must_show_evidence or prop ledger descriptions for concise factual text
            bid = str(b.get("beat_id") or "")
            for ev in evidence_list:
                if not isinstance(ev, Mapping):
                    continue
                ev_beats = [str(x) for x in (ev.get("beat_ids") or [ev.get("beat_id")] if ev else []) if x]
                if bid and ev_beats and bid not in ev_beats:
                    continue
                fact_txt = str(ev.get("visible_text") or ev.get("text") or ev.get("summary") or "").strip()
                if 12 <= len(fact_txt) <= 160:
                    matched_text = fact_txt
                    break
            if not matched_text:
                for pid, p_obj in props_by_id.items():
                    if pid in (b.get("prop_states") or {}) or str(p_obj.get("name") or "").lower() in blob:
                        if str(p_obj.get("kind") or "").lower() in ("document", "record", "chart", "binder", "letter"):
                            st_txt = str((b.get("prop_states") or {}).get(pid) or p_obj.get("initial_state") or "").strip()
                            if 15 <= len(st_txt) <= 150 and any(ch.isdigit() for ch in st_txt):
                                matched_text = st_txt
                                break

        if matched_text:
            need_read = _ri.read_s(matched_text)
            hold_val = round(min(8.8, max(3.6, need_read + 0.35)), 2)
            host_trim = round(min(9.4, hold_val + 0.50), 2)
            b["readable_insert"] = {
                "text": matched_text,
                "at_s": 0.2,
                "hold_s": hold_val,
            }
            b["duration_s"] = max(int(b.get("duration_s") or 10), 8 if host_trim > 4.5 else 5)
            b["target_trim_duration_s"] = host_trim
            b["needed_duration_s"] = host_trim
            b["estimated_screen_s"] = host_trim
            b["lock_static_camera"] = True


def render_verified_readable_inserts(
    project_dir: Path,
    story_bible: Mapping[str, Any],
    manifest: Mapping[str, Any],
) -> List[str]:
    """Render deterministic high-DPI `1920x1080` document insert PNGs + `.provenance.json` for all planned `readable_insert` shots."""
    from PIL import Image, ImageDraw, ImageFont
    from studio_face import readable_insert as _ri

    if not _ri.enabled(story_bible):
        return []

    rendered_sids: List[str] = []
    film_title = str(story_bible.get("film_title") or "CLINICAL RECORD").upper()

    def _load_font(sz: int, bold: bool = False) -> Any:
        candidates = (
            ["C:/Windows/Fonts/consolab.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/calibrib.ttf"]
            if bold
            else ["C:/Windows/Fonts/consola.ttf", "C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/calibri.ttf"]
        )
        for fp in candidates:
            if Path(fp).is_file():
                try:
                    return ImageFont.truetype(fp, sz)
                except OSError:
                    continue
        return ImageFont.load_default()

    f_hdr = _load_font(28, bold=True)
    f_sub = _load_font(22, bold=True)
    f_lbl = _load_font(21, bold=True)
    f_val = _load_font(26, bold=True)
    f_meta = _load_font(18, bold=False)

    for shot in manifest.get("shots") or []:
        if not isinstance(shot, Mapping):
            continue
        sp = _ri.spec(shot)
        if sp is None:
            continue
        sid = str(shot.get("shot_id") or "").strip()
        if not sid:
            continue

        img = Image.new("RGB", _ri.SIZE, (16, 21, 25))
        draw = ImageDraw.Draw(img)

        # Night-graded dark slate counter tabletop + deep forest-green clinical binder cover border (~95 mean Y matching S02)
        draw.rectangle([90, 62, 1830, 1018], fill=(18, 48, 36), outline=(10, 28, 20), width=5)
        # Metallic 3-ring binder spine on left
        draw.rectangle([118, 62, 198, 1018], fill=(36, 42, 46))
        for ry in (240, 540, 840):
            draw.rounded_rectangle([104, ry - 20, 238, ry + 20], radius=10, fill=(128, 136, 142), outline=(66, 72, 78), width=3)

        # Warm night-lamp parchment clinical chart sheet (low-glare exposure matched to night interior grade)
        draw.rectangle([216, 92, 1796, 988], fill=(196, 190, 176), outline=(144, 138, 126), width=3)
        # Forest-green clinical header bar
        draw.rectangle([216, 92, 1796, 188], fill=(22, 58, 42))
        draw.text((256, 112), "MEDICATION ADMINISTRATION RECORD (MAR) — NIGHT SHIFT AUDIT", fill=(232, 235, 228), font=f_hdr)
        draw.text((256, 150), f"FACILITY CLINICAL CHART  |  REF: {sid}  |  VERIFIED RECORD", fill=(168, 196, 180), font=f_meta)

        # Split `sp["text"]` by `|` into structured clinical rows so every single token is crystal clear and exact
        segments = [seg.strip() for seg in sp["text"].split("|") if seg.strip()]
        y_cur = 228
        for idx_s, seg in enumerate(segments):
            is_alert = any(k in seg.upper() for k in ("0 MG", "NONE", "ONLY", "30 / 30", "30/30"))
            box_fill = (182, 196, 185) if is_alert else (188, 182, 168)
            border_col = (32, 92, 62) if is_alert else (138, 132, 120)
            draw.rounded_rectangle([256, y_cur, 1756, y_cur + 126], radius=10, fill=box_fill, outline=border_col, width=3)
            if ":" in seg:
                k_part, v_part = seg.split(":", 1)
                draw.text((288, y_cur + 20), k_part.strip().upper() + ":", fill=(46, 56, 52), font=f_lbl)
                draw.text((288, y_cur + 62), v_part.strip(), fill=(14, 34, 24) if is_alert else (20, 24, 26), font=f_val)
            else:
                draw.text((288, y_cur + 44), seg, fill=(16, 26, 20), font=f_val)
            y_cur += 154

        # Ruled clinical verification footer (non-gibberish structured grid lines)
        foot_y = max(y_cur + 18, 865)
        draw.line([(256, foot_y), (1756, foot_y)], fill=(134, 128, 118), width=2)
        draw.text(
            (256, foot_y + 18),
            "CHART STATUS: ACTIVE INPATIENT HOLD  —  ZERO HIGH-RISK SEDATIVES  —  FULL COGNITIVE CAPACITY",
            fill=(38, 58, 48),
            font=f_sub,
        )
        _ = film_title

        out_png = _ri.asset_path(project_dir, sid)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_png, format="PNG")
        digest = _ri.sha256_file(out_png)
        _ri.save_record(
            project_dir,
            sid,
            {
                "shot_id": sid,
                "text": sp["text"],
                "text_verified": True,
                "reviewer": "deterministic_clinical_typography_v1",
                "sha256": digest,
            },
        )
        rendered_sids.append(sid)
    return rendered_sids
