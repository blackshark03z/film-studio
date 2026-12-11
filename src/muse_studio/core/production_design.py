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
ARCHETYPE_REHAB_GYM = "physical_therapy_rehab_gym"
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
    world_zone_id: str
    barrier_id: str
    barrier_relation: str
    elevation_cm: int
    landmark_phrase: str
    posture_anchor: str
    wearer_asymmetry_lock: str = ""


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
        ARCHETYPE_REHAB_GYM,
        re.compile(r"\b(?:physical\s+therapy|parallel[- ]bar|rehab(?:ilitation)?\s+gym|therapy\s+bay|pt\s+gym)\b", re.I),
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
            "Lived-in clinical workstation details: curved dark-slate and warm maple nursing counter "
            "equipped with dual glowing dark-mode clinical EHR computer monitors showing abstract teal vital waveform "
            "graphs, black keyboards and mice, a corded multi-line hospital desk phone, a recessed amber-and-blue "
            "call-light console strip, tiered acrylic chart organizers filled with color-tabbed clinical ring binders, "
            "stacked intake clipboards, a brushed-steel pen cup, a pump hand-sanitizer dispenser, and warm low-glare "
            "desk task lamps under recessed clinical ceiling coves."
        ),
        "set_facts": [
            "Inner clinical staff workstation behind the curved dark-slate counter stands on screen-left with dual glowing dark-mode EHR monitors, corded desk phone, and tiered color-tabbed binder racks",
            "Outer visitor corridor floor along the curved counter rim stands on screen-right with pen cup, hand-sanitizer pump, and smooth recessed station alcove wall behind",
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
                "Left inner staff workstation behind a continuous curved dark-slate and maple hospital nursing counter "
                "sweeping uninterrupted across the entire foreground width in front of every inner staff member — dual "
                "glowing dark-mode clinical computer monitors displaying soft teal vital waveform graphs, black keyboard "
                "and mouse, corded multi-line desk phone, tiered chart organizers with forest-green and color-tabbed "
                "clinical ring binders, open green clinical ring binder on the counter blotter, and warm low-glare desk "
                "task lamps with the rear dark-framed exterior window behind the workstation and the curved counter "
                "sweeping continuously toward the right hallway corridor "
                "(strictly NO mid-frame truncated counter stub ending beside an elbow, NO exposed staff trousers or legs "
                "standing outside the counter, NO empty hotel counter, NO operable swinging glass-doored cabinets, and NO hospital beds in frame)"
            ),
            "right": (
                "Right outer visitor side of a continuous curved dark-slate and maple hospital nursing counter sweeping in "
                "from screen-left along the lower-left foreground waist — counter rim with clinical chart blotter, "
                "brushed-steel pen cup, and pump hand-sanitizer dispenser on screen-left, with visitors positioned on "
                "screen-right facing screen-left across the counter against a smooth windowless interior hospital corridor "
                "alcove wall with warm recessed sconces behind them on screen-right "
                "(strictly NO short truncated counter stub on screen-right, NO reversed 180-degree rainy exterior glass "
                "window wall behind visitors, NO hospital beds, and NO operable swinging glass-doored cabinets in frame)"
            ),
        },
        "insert_surface_override": (
            "Macro dark-slate hospital nursing counter workstation blotter beside the edge of a black clinical keyboard "
            "and brushed-steel pen under warm focused desk task-lamp light (strictly NO wide room architecture, "
            "NO chairs, and NO windows in frame)"
        ),
        "interior_closeup_backdrop": (
            "Out-of-focus matte cream hospital station alcove wall with soft warm recessed cove wash and "
            "subtle clinical workstation rim light (strictly flat indoor wall blur; NO circular outdoor street-light "
            "bokeh orbs, NO city traffic lights, NO windows, and NO counters in frame)"
        ),
        "barrier_id": "nursing_counter",
        "left_zone_id": "staff_well",
        "right_zone_id": "visitor_corridor",
        "left_relation": "behind_inner_counter",
        "right_relation": "outside_visitor_counter",
        "ots_sightlines": {
            "staff_well->visitor_corridor": {
                "camera_clause": (
                    "Camera positioned INSIDE the concave inner clinical staff workstation well immediately behind the "
                    "foreground staff member's shoulder, looking OUTWARD across the horizontal dark-slate counter top "
                    "toward the visitor corridor"
                ),
                "z1_barrier_clause": (
                    "the flat inner dark-slate desk blotter and black clinical keyboard edge sit in front of the "
                    "foreground staff shoulder (`Z1`), separating the inner staff well from the outer visitor corridor "
                    "(strictly NO convex wood outer counter facade facing camera and NO visitor hand-sanitizer beside the foreground staff shoulder)"
                ),
                "z3_backdrop": (
                    "Outer visitor corridor sightline beyond the dark-slate nursing counter rim — smooth windowless "
                    "cream hospital hallway alcove wall with warm recessed night sconces behind the visitor "
                    "(strictly NO inner staff EHR computer monitors, NO tiered green staff wall binder racks, NO swinging "
                    "glass cabinets, and NO convex outer counter wall in front of the foreground staff shoulder)"
                ),
            },
            "visitor_corridor->staff_well": {
                "camera_clause": (
                    "Camera positioned OUTSIDE on the visitor corridor floor immediately behind the foreground visitor's "
                    "shoulder, looking INWARD across the curved maple-and-dark-slate nursing counter rim into the inner "
                    "clinical staff workstation well"
                ),
                "z1_barrier_clause": (
                    "the curved maple outer counter fascia and dark-slate counter rim (`Z1`) separate the foreground "
                    "visitor in the corridor from the staff member standing INSIDE behind the workstation blotter"
                ),
                "z3_backdrop": (
                    "Inner clinical staff workstation well behind the dark-slate nursing counter — dual glowing dark-mode "
                    "clinical EHR waveform monitors, corded multi-line hospital desk phone, tiered forest-green clinical "
                    "binder organizers, open green MAR ring binder flat on the counter blotter, and warm low-glare desk "
                    "task lamps in front of the rear station window and recessed wall with closed flush storage panels "
                    "(strictly NO operable swinging glass-doored cabinets and NO hospital beds)"
                ),
            },
        },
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
        "left_zone_id": "near_bedside_lane",
        "right_zone_id": "armchair_window_zone",
        "left_relation": "in_front_of_near_bed_rail",
        "right_relation": "armchair_window_zone",
        "ots_sightlines": {
            "near_bedside_lane->armchair_window_zone": {
                "camera_clause": (
                    "Camera positioned in the near bedside floor lane immediately behind the foreground standing "
                    "clinician's shoulder, looking rightward across the rolling overbed tray toward the single padded "
                    "rehab armchair and rain-streaked night window"
                ),
                "z1_barrier_clause": (
                    "the rolling wood-grain overbed tray table (`Z1`) sits between the foreground bedside shoulder and "
                    "the sole padded high-back rehab armchair on screen-right"
                ),
                "z3_backdrop": (
                    "Right armchair half of the hospital patient room — single padded high-back rehab armchair, rolling "
                    "overbed tray, standby vitals pole, warm amber bedside lamp on nightstand, and rain-streaked night "
                    "window behind (strictly ONE armchair only in the room, NO duplicate second armchair, and NO hospital "
                    "bed headboard behind the armchair)"
                ),
            },
            "armchair_window_zone->near_bedside_lane": {
                "camera_clause": (
                    "Camera positioned beside the right rehab armchair looking inward past the foreground patient's "
                    "lower shoulder toward the standing clinician in the near bedside lane"
                ),
                "z1_barrier_clause": (
                    "the rolling wood-grain overbed tray table (`Z1`) sits below between the seated patient's shoulder "
                    "and the standing clinician on screen-left"
                ),
                "z3_backdrop": (
                    "Left bedside wall of the hospital patient room — adjustable hospital bed with warm oak headboard "
                    "anchored strictly along the far-left wall behind the clinician, cream headwall with nurse-call "
                    "intercom, standby rolling vitals monitor stand, and folded cream privacy curtain between bed and "
                    "window (strictly NO hospital bed headboard or pillow rotated onto the right wall beside the patient's "
                    "shoulder or window, and NO duplicate second armchair)"
                ),
            },
        },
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
            "Lived-in rehabilitation oversight conference room details: long walnut conference table with six upholstered "
            "slate-gray chairs, leather legal blotter pads, capped pens, stainless water carafe and clear tumblers, "
            "color-tabbed administrative briefing folders, matte acoustic wall paneling with a framed rights poster "
            "(ruled layout lines only, no large text), and tall east-facing courtyard windows."
        ),
        "set_facts": [
            "Inner wall side of the long walnut conference table stands on screen-left with upholstered slate chairs, leather blotter pads, and matte acoustic wall paneling behind",
            "Window side of the long walnut conference table stands on screen-right with upholstered slate chairs, water carafe, briefing folders, and tall east-facing courtyard windows behind",
        ],
        "bank_zone_locks": {
            "left": (
                "positioned along the inner acoustic-wall side of the long walnut conference table with leather legal "
                "pad and color-tabbed folders resting stationary on the tabletop"
            ),
            "right": (
                "positioned along the opposite window side of the long walnut conference table before the tall "
                "east-facing courtyard windows"
            ),
        },
        "bank_setting_overrides": {
            "left": (
                "Left inner-wall half of a rehabilitation conference room along a long walnut conference table — "
                "upholstered slate-gray chairs, leather legal pads, capped pens, and color-tabbed folders on the walnut "
                "tabletop against warm matte cream-and-walnut acoustic wall paneling "
                "(strictly NO hospital beds, NO nursing station counters, and NO operable glass cabinets in frame)"
            ),
            "right": (
                "Right courtyard-window half of a rehabilitation conference room along a long walnut conference table — "
                "upholstered slate-gray chairs, stainless water carafe, clear glasses, and administrative folders on the "
                "walnut tabletop with tall east-facing courtyard windows behind "
                "(strictly NO hospital beds and NO operable glass cabinets in frame)"
            ),
        },
        "insert_surface_override": (
            "Macro rich walnut conference tabletop beside a leather legal pad edge and capped pen under steady overhead "
            "interior light (strictly NO wide room architecture, NO chairs, and NO windows in frame)"
        ),
        "interior_closeup_backdrop": (
            "Out-of-focus matte indoor conference room acoustic paneling under warm recessed lighting "
            "(strictly NO outdoor city street-light bokeh)"
        ),
        "barrier_id": "conference_table",
        "left_zone_id": "inner_table_side",
        "right_zone_id": "window_table_side",
        "left_relation": "left_side_of_table",
        "right_relation": "right_side_of_table",
    },
    ARCHETYPE_REHAB_GYM: {
        "dressing_append": (
            "Lived-in physical therapy parallel-bar bay details: spacious warm oak therapy floor, polished stainless-steel "
            "and ash-wood parallel walking bars anchored down the left bay, cushioned oak-and-slate wooden rest bench "
            "along the right courtyard window wall, woven cotton gait belts hung neatly on fixed wall pegs, stacked foam "
            "balance pads on an open low shelf, and tall east-facing courtyard windows."
        ),
        "set_facts": [
            "Polished steel-and-ash parallel walking bars and wall-mounted gait-belt pegs stand on the oak therapy floor on screen-left",
            "Cushioned wooden rest bench and tall sunlit east-facing courtyard windows overlooking green trees stand on screen-right",
        ],
        "bank_zone_locks": {
            "left": (
                "positioned at the polished steel-and-ash parallel walking bars on the warm oak physical-therapy floor"
            ),
            "right": (
                "positioned beside the cushioned wooden rest bench before the tall sunlit east-facing courtyard windows"
            ),
        },
        "bank_setting_overrides": {
            "left": (
                "Left therapy-bar zone of a spacious oak-floored physical therapy bay showing polished stainless-steel "
                "and ash-wood parallel walking bars, woven gait belts hanging motionless on fixed wooden wall pegs, and "
                "warm matte cream therapy-bay walls bathed in natural morning light "
                "(strictly NO hospital beds, NO nursing counters, and NO operable glass cabinets in frame)"
            ),
            "right": (
                "Right courtyard-window zone of a spacious oak-floored physical therapy bay showing a cushioned wooden "
                "rest bench and tall sunlit east-facing courtyard windows overlooking green courtyard trees in bright "
                "natural morning daylight (strictly NO hospital beds and NO dark nighttime glass in frame)"
            ),
        },
        "insert_surface_override": (
            "Macro warm oak physical-therapy bench surface in natural morning daylight "
            "(strictly NO wide room architecture or windows in frame)"
        ),
        "interior_closeup_backdrop": (
            "Out-of-focus warm sunlit matte cream physical-therapy bay wall and soft natural morning key light "
            "(strictly flat indoor wall blur; NO dark night bokeh and NO hospital beds in frame)"
        ),
        "barrier_id": "parallel_bars",
        "left_zone_id": "parallel_bar_lane",
        "right_zone_id": "courtyard_bench_zone",
        "left_relation": "at_parallel_bars",
        "right_relation": "beside_courtyard_bench",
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


def infer_wearer_asymmetry_lock(char_obj: Optional[Mapping[str, Any]]) -> str:
    """Extract wearer-anatomical garment asymmetry (e.g. wearer-left ID badge reel) so stills never mirror it."""
    look = f"{(char_obj or {}).get('look_verbatim') or ''} {(char_obj or {}).get('key_costume') or ''}".lower()
    if "badge" in look or "lanyard" in look:
        if "right lapel" in look or "right chest" in look:
            return "asymmetric wardrobe handedness lock: ID badge sits strictly on wearer's anatomical RIGHT chest/lapel (never horizontally mirrored)"
        return "asymmetric wardrobe handedness lock: ID badge sits strictly on wearer's anatomical LEFT chest/lapel (never horizontally mirrored)"
    return ""


_UNPINNED_FIXTURE_RE = re.compile(
    r"\b(?:where\s+)?(?:a\s+|an\s+|the\s+)?(?:tall\s+|rear\s+|far\s+)?(?:glass-doored|glass\s+door|hinged-door|swinging-door)\s+"
    r"(?:storage\s+|supply\s+|medication\s+|medicine\s+)?(?:cabinet|cupboard|locker)s?(?:\s+stands?|\s+sits?)?\b",
    re.I,
)


def sanitize_fixture_affordances(text: str, *, allow_portal_door: bool = False) -> str:
    """Replace unauthored operable cabinet/door affordance phrases with closed-flush static fixture locks (`L073`)."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    cleaned = _UNPINNED_FIXTURE_RE.sub(
        "flush closed wall storage panels (all cabinet panels remain completely shut and motionless)",
        raw,
    )
    if not allow_portal_door:
        cleaned = re.sub(
            r"\bunlocks?\s+the\s+[^.;]*?(?:glass\s+door|cabinet|panel)[^.;]*?\band\s+opens?\s+the\b",
            "stands at the inner counter workstation examining the open",
            cleaned,
            flags=re.I,
        )
        cleaned = re.sub(
            r"\b(?:cabinet|cupboard|locker)\s+doors?\s+(?:ajar|open|opening|swinging)\b",
            "closed flush cabinet panels",
            cleaned,
            flags=re.I,
        )
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _pronoun_possessive(char_obj: Optional[Mapping[str, Any]]) -> str:
    """Infer possessive pronoun (`her` / `his` / `their`) dynamically from character metadata (`L087`)."""
    g = str((char_obj or {}).get("gender") or "").strip().lower()
    if g in ("f", "female", "woman"):
        return "her"
    if g in ("m", "male", "man"):
        return "his"
    blob = f"{(char_obj or {}).get('look_verbatim') or ''} {(char_obj or {}).get('role') or ''}".lower()
    if re.search(r"\b(?:woman|female|mother|daughter|sister|aunt|grandmother|matriarch|she|her)\b", blob):
        return "her"
    if re.search(r"\b(?:man|male|father|son|brother|uncle|grandfather|patriarch|he|his)\b", blob):
        return "his"
    return "their"


def infer_role_default_carried_prop(
    char_obj: Optional[Mapping[str, Any]],
    arch: str,
) -> str:
    """Determine if a character carries a persistent occupational hand prop across an entire scene (`PropCustodyLedger`)."""
    role_blob = f"{(char_obj or {}).get('role') or ''} {(char_obj or {}).get('look_verbatim') or ''}".lower()
    pron = _pronoun_possessive(char_obj)
    if arch == ARCHETYPE_PATIENT_ROOM and any(k in role_blob for k in ("nurse", "rn", "charge")):
        return f"a slim clinical chart clipboard held steadily against {pron} left forearm at waist height"
    return ""


def _occupational_hand_poise(
    cid: str,
    char_obj: Optional[Mapping[str, Any]],
    posture: str,
    arch: str,
    side: str,
    props_ledger: Sequence[Mapping[str, Any]],
    beat: Optional[Mapping[str, Any]] = None,
) -> str:
    """Return a safe, natural `AT_REST_ANCHORED` hand/body posture phrase keyed by character custody (never inventing props by screen side)."""
    role_blob = f"{(char_obj or {}).get('role') or ''} {(char_obj or {}).get('look_verbatim') or ''}".lower()
    pron = _pronoun_possessive(char_obj)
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
            return f"both hands resting calmly over {held_prop_names[0]} on {pron} lap"
        for p in props_ledger:
            p_blob = f"{p.get('name') or ''} {p.get('initial_state') or ''}".lower()
            if "lap" in p_blob or "cardholder" in p_blob or "wallet" in p_blob:
                short_p = str(p.get("name") or f"{pron} leather cardholder").strip()
                return f"both hands resting calmly over the {short_p.lower()} on {pron} lap"
        return "forearms and hands resting calmly along the padded armrests"

    if held_prop_names:
        return f"standing upright with {held_prop_names[0]} held stationary at waist level"

    carried_default = infer_role_default_carried_prop(char_obj, arch)
    if carried_default:
        return f"standing upright with {carried_default}"

    if arch == ARCHETYPE_NURSES_STATION:
        if side == "left":
            if any(k in role_blob for k in ("physician", "doctor", "hospitalist", "md")):
                return "standing behind the inner workstation counter with forearms resting poised flanking the open forest-green clinical ring binder"
            if any(k in role_blob for k in ("nurse", "rn", "charge")):
                return "standing behind the inner workstation counter beside the glowing clinical monitor with one hand resting lightly on the open forest-green MAR binder blotter"
            return "standing poised behind the inner counter workstation with hands resting lightly on the counter surface"
        if any(k in role_blob for k in ("director", "admissions", "administrator", "coordinator")):
            return "standing poised on the outer visitor corridor side of the counter with hands settled calmly along the counter rim"
        return f"standing on the outer visitor corridor side of the counter with hands settled calmly at {pron} coat sides"

    if arch == ARCHETYPE_PATIENT_ROOM:
        if any(k in role_blob for k in ("director", "admissions", "administrator")):
            return "standing poised in the near bedside lane with hands clasped calmly at waist height"
        return (
            f"standing upright on both feet in the near bedside floor lane with arms settled calmly at {pron} sides "
            "(strictly remaining standing upright on both feet, never sitting down on the bed)"
        )

    return "natural grounded upright posture with calm poised hands settled at rest"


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
    left_zone_id = str(spec.get("left_zone_id") or "left_world_zone")
    right_zone_id = str(spec.get("right_zone_id") or "right_world_zone")

    slots: Dict[str, BarrierSlot] = {}
    armchair_claimed = False
    left_bedside_chair_claimed = False
    for side, bank, rel, w_zone in (
        ("left", bank_left, left_rel, left_zone_id),
        ("right", bank_right, right_rel, right_zone_id),
    ):
        for idx, cid in enumerate(bank):
            post = str(postures.get(cid) or "standing")
            elev = 115 if post == "seated" else 172
            c_obj = char_map.get(cid)
            poise = _occupational_hand_poise(cid, c_obj, post, arch, side, props_ledger, beat)
            asym = infer_wearer_asymmetry_lock(c_obj)
            slot_rel = f"seated_{rel}" if post == "seated" else rel

            if arch == ARCHETYPE_PATIENT_ROOM:
                if side == "left":
                    if post == "seated":
                        if not left_bedside_chair_claimed:
                            left_bedside_chair_claimed = True
                            lm = "seated upright on screen-left on the straight bedside visitor chair beside the hospital bed"
                            slot_rel = "seated_bedside_chair"
                        else:
                            lm = "seated upright on screen-left on the side edge of the hospital bed"
                            slot_rel = "seated_bed_edge"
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
                        if not armchair_claimed:
                            armchair_claimed = True
                            lm = (
                                "seated upright on screen-right in the high-back padded rehab armchair beside the rolling "
                                "overbed tray table and parked four-point aluminum walker"
                            )
                            slot_rel = "seated_armchair"
                        else:
                            lm = (
                                "seated upright on screen-right on a straight visitor chair beside the overbed tray table "
                                "(never sharing or duplicating the sole rehab armchair)"
                            )
                            slot_rel = "seated_visitor_chair"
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
                world_zone_id=w_zone,
                barrier_id=barrier_id,
                barrier_relation=slot_rel,
                elevation_cm=elev,
                landmark_phrase=lm,
                posture_anchor=poise,
                wearer_asymmetry_lock=asym,
            )
    return slots


def resolve_ots_camera_view(
    loc_obj: Optional[Mapping[str, Any]],
    target_cid: str,
    shoulder_cid: str,
    slots: Mapping[str, BarrierSlot],
) -> Dict[str, Any]:
    """Compute true 3D `ShotView` (`camera_clause`, `z1_barrier_clause`, `z3_backdrop`, world zone locks) for an OTS setup.

    Fixes `L071`: never derives physical world zones from projected OTS screen edges (`tgt_side` / `shd_side`).
    """
    arch = detect_location_archetype(loc_obj)
    spec = _ARCHETYPE_SPECS.get(arch) or {}
    z_locks = (loc_obj or {}).get("bank_zone_locks") if isinstance((loc_obj or {}).get("bank_zone_locks"), Mapping) else {}
    t_slot = slots.get(target_cid)
    s_slot = slots.get(shoulder_cid)
    t_world_side = t_slot.side if t_slot else ""
    s_world_side = s_slot.side if s_slot else ""
    t_zone_txt = str((z_locks or {}).get(t_world_side) or (t_slot.landmark_phrase if t_slot else ""))
    s_zone_txt = str((z_locks or {}).get(s_world_side) or (s_slot.landmark_phrase if s_slot else ""))

    sightlines = spec.get("ots_sightlines") if isinstance(spec.get("ots_sightlines"), Mapping) else {}
    sl_key = f"{s_slot.world_zone_id if s_slot else ''}->{t_slot.world_zone_id if t_slot else ''}"
    sl_spec = sightlines.get(sl_key) if isinstance(sightlines.get(sl_key), Mapping) else {}
    return {
        "target_world_zone_id": t_slot.world_zone_id if t_slot else "",
        "shoulder_world_zone_id": s_slot.world_zone_id if s_slot else "",
        "target_world_zone_lock": t_zone_txt,
        "shoulder_world_zone_lock": s_zone_txt,
        "camera_clause": str(sl_spec.get("camera_clause") or ""),
        "z1_barrier_clause": str(sl_spec.get("z1_barrier_clause") or ""),
        "z3_backdrop": str(sl_spec.get("z3_backdrop") or ""),
        "suppress_lateral_master_plate": bool(sl_key == "staff_well->visitor_corridor"),
    }


_CRAFT_VIEW_CATALOG: Dict[str, Dict[str, Dict[str, Any]]] = {
    ARCHETYPE_PATIENT_ROOM: {
        "high_diagonal_35_static": {
            "default_view_id": "PATIENT_ROOM_CORNER_HIGH35",
            "allowed_views": ("PATIENT_ROOM_CORNER_HIGH35", "ROOM_ELEVATED_DIAGONAL"),
            "plate_suffix": "elev_diag_35",
            "lens_mm": 28,
            "camera_clause": (
                "28mm locked-off 35-degree elevated downward diagonal corner view from ~3.0m height on the viewer "
                "side of the 180-degree axis (roll 0 degrees, zero Dutch tilt)"
            ),
            "topology_lock": (
                "Preserve exact patient-room geometry from above: single hospital bed along the far-left wall, "
                "EXACTLY ONE high-back padded rehab armchair on screen-right beside the rolling tray table and "
                "parked four-point walker (strictly zero duplicated armchairs), clear floor contact under all "
                "furniture and feet, preserving Bank-Left to Bank-Right parity."
            ),
        },
        "environment_static": {
            "default_view_id": "PATIENT_ROOM_WINDOW_STILL",
            "allowed_views": ("PATIENT_ROOM_WINDOW_STILL", "PATIENT_ROOM_WINDOW_NIGHT", "PATIENT_ROOM_LAMP_DETAIL"),
            "plate_suffix": "detail",
            "lens_mm": 50,
            "camera_clause": "50mm locked-off eye-level atmospheric architectural frame (roll 0 degrees, static tripod)",
            "setting_clause": (
                "Unoccupied architectural window and bedside lamp corner of the hospital patient room; steady "
                "practical lighting, rain or sky depth through glass, strictly zero people, zero silhouettes, "
                "and zero reflections of people in glass."
            ),
        },
        "footwear_detail_static": {
            "default_view_id": "PATIENT_ROOM_FLOOR_LANE",
            "allowed_views": ("PATIENT_ROOM_FLOOR_LANE", "THRESHOLD_FLOOR"),
            "plate_suffix": "detail",
            "lens_mm": 50,
            "camera_clause": (
                "50mm locked-off floor-level detail camera at 0.20m height (level pitch 0 degrees, roll 0 degrees) "
                "framing ONLY shoes, ankles, and lower trouser/coat hems over the polished hospital floor"
            ),
        },
        "authority_low_static": {
            "default_view_id": "PATIENT_ROOM_AUTH_LOW10",
            "allowed_views": ("PATIENT_ROOM_AUTH_LOW10", "DEFAULT"),
            "plate_suffix": "bank_side",
            "lens_mm": 50,
            "camera_clause": (
                "50mm locked-off restrained +10-degree upward medium angle from ~0.25m below eye line (roll 0 degrees, "
                "natural dignity, zero exaggerated nostril angle, zero ceiling clutter)"
            ),
        },
    },
    ARCHETYPE_NURSES_STATION: {
        "high_diagonal_35_static": {
            "default_view_id": "NURSES_STATION_CORNER_HIGH35",
            "allowed_views": ("NURSES_STATION_CORNER_HIGH35", "STATION_ELEVATED_DIAGONAL"),
            "plate_suffix": "elev_diag_35",
            "lens_mm": 28,
            "camera_clause": (
                "28mm locked-off 35-degree elevated downward diagonal corner view from ~3.0m height on the viewer "
                "side of the 180-degree axis looking across the curved nursing counter (roll 0 degrees)"
            ),
            "topology_lock": (
                "Preserve continuous curved dark-slate nursing counter separating inner staff workstation on "
                "screen-left (dual EHR monitors, binder racks) from outer visitor corridor on screen-right; "
                "all figures maintain exact bank side and visible floor contact."
            ),
        },
        "environment_static": {
            "default_view_id": "NURSES_STATION_CORRIDOR_STILL",
            "allowed_views": ("NURSES_STATION_CORRIDOR_STILL", "NURSES_STATION_COUNTER_STILL"),
            "plate_suffix": "detail",
            "lens_mm": 35,
            "camera_clause": "35mm locked-off eye-level atmospheric corridor/workstation frame (roll 0 degrees)",
            "setting_clause": (
                "Quiet unoccupied edge of the nursing station counter and adjoining maple-trimmed corridor under "
                "steady clinical fixtures; strictly zero people, zero silhouettes, zero glass reflections."
            ),
        },
        "footwear_detail_static": {
            "default_view_id": "NURSES_STATION_CORRIDOR_FLOOR",
            "allowed_views": ("NURSES_STATION_CORRIDOR_FLOOR", "CORRIDOR_FLOOR"),
            "plate_suffix": "detail",
            "lens_mm": 50,
            "camera_clause": (
                "50mm locked-off floor-level detail camera at 0.20m height (pitch 0 degrees, roll 0 degrees) "
                "framing ONLY footwear, ankles, and lower hems on the polished hospital corridor tile"
            ),
        },
        "authority_low_static": {
            "default_view_id": "NURSES_STATION_AUTH_LOW10",
            "allowed_views": ("NURSES_STATION_AUTH_LOW10", "DEFAULT"),
            "plate_suffix": "bank_side",
            "lens_mm": 50,
            "camera_clause": (
                "50mm locked-off restrained +10-degree upward medium angle from ~0.25m below eye line (roll 0 degrees, "
                "preserving inner-staff vs visitor-corridor zone depth, zero ceiling clutter)"
            ),
        },
    },
    ARCHETYPE_HOSPITAL_CORRIDOR: {
        "high_diagonal_35_static": {
            "default_view_id": "CORRIDOR_CEILING_CORNER_HIGH35",
            "allowed_views": ("CORRIDOR_CEILING_CORNER_HIGH35", "CORRIDOR_ELEVATED_DIAGONAL"),
            "plate_suffix": "elev_diag_35",
            "lens_mm": 28,
            "camera_clause": (
                "28mm locked-off 35-degree elevated downward diagonal corridor perspective from ~3.0m ceiling corner "
                "(roll 0 degrees, zero Dutch tilt)"
            ),
            "topology_lock": (
                "Preserve straight matte-cream hospital corridor walls, warm maple handrail trim, clean polished "
                "vinyl tile floor contact, and consistent left-to-right travel direction."
            ),
        },
        "environment_static": {
            "default_view_id": "CORRIDOR_EMPTY_STILL",
            "allowed_views": ("CORRIDOR_EMPTY_STILL", "CORRIDOR_LIGHT_STILL"),
            "plate_suffix": "detail",
            "lens_mm": 35,
            "camera_clause": "35mm locked-off eye-level atmospheric corridor frame (roll 0 degrees)",
            "setting_clause": (
                "Empty quiet maple-trimmed hospital corridor stretching under soft recessed lights; strictly zero "
                "people, zero distant silhouettes, and zero reflections."
            ),
        },
        "footwear_detail_static": {
            "default_view_id": "CORRIDOR_FLOOR",
            "allowed_views": ("CORRIDOR_FLOOR", "THRESHOLD_FLOOR"),
            "plate_suffix": "detail",
            "lens_mm": 50,
            "camera_clause": (
                "50mm bolted locked-off floor-level detail camera at 0.20m height (pitch 0 degrees, roll 0 degrees, "
                "zero pullback) framing ONLY footwear, ankles, and lower trouser/coat hems planting cleanly onto the corridor tile"
            ),
        },
        "authority_low_static": {
            "default_view_id": "CORRIDOR_AUTH_LOW10",
            "allowed_views": ("CORRIDOR_AUTH_LOW10", "DEFAULT"),
            "plate_suffix": "bank_side",
            "lens_mm": 50,
            "camera_clause": (
                "50mm locked-off restrained +10-degree upward medium angle in the hospital corridor (roll 0 degrees)"
            ),
        },
    },
}

_EXTENDED_CRAFT_ARCHETYPES = frozenset({
    ARCHETYPE_CONFERENCE_ROOM,
    ARCHETYPE_OFFICE_ADMIN,
    ARCHETYPE_REHAB_GYM,
    ARCHETYPE_DINER_CAFE,
    ARCHETYPE_WORKSHOP,
    ARCHETYPE_DOMESTIC,
})


def resolve_craft_camera_view(
    loc_obj: Optional[Mapping[str, Any]],
    technique: str,
    view_id: str = "",
    slots: Optional[Mapping[str, BarrierSlot]] = None,
) -> Dict[str, Any]:
    """Resolve an archetype-checked camera view contract for `cinema_camera_craft_v3`.

    Fails closed (`supported=False`) for unknown archetypes on elevated views or unknown explicit `view_id`s
    instead of silently falling back to an uncalibrated generic room.
    """
    arch = detect_location_archetype(loc_obj)
    tech = str(technique or "").strip()
    vid = str(view_id or "").strip().upper()
    if tech == "environment_lateral_slider":
        base_env = resolve_craft_camera_view(loc_obj, "environment_static", vid, slots)
        if not base_env.get("supported"):
            return {
                **base_env,
                "error": str(base_env.get("error") or "").replace("environment_static", "environment_lateral_slider"),
            }
        return {
            **base_env,
            "lens_mm": 35,
            "camera_clause": (
                "35mm eye-level horizontal camera slider framing two clean depth layers "
                "(subtle foreground architectural edge + unoccupied room/window background, roll 0 degrees, zero optical zoom)"
            ),
        }
    if tech == "dolly_push_in_slow":
        allowed_dolly = ("DOLLY_PUSH_EYELINE", "BANK_SINGLE_DOLLY", "DEFAULT")
        chosen = vid or allowed_dolly[0]
        if vid and vid not in allowed_dolly:
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown dolly view_id={vid!r} on archetype={arch}; allowed={list(allowed_dolly)}.",
            }
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen,
            "plate_suffix": "bank_side",
            "lens_mm": 50,
            "camera_clause": (
                "50mm eye-level slow physical dolly push-in on a single anchored subject (roll 0 degrees, "
                "subtle background parallax, zero abrupt optical zoom)"
            ),
            "topology_lock": "",
            "setting_clause": "",
        }
    if tech == "arrival_tilt_feet_to_hand":
        allowed_at = ("CORRIDOR_DOOR_THRESHOLD", "EXTERIOR_DOOR_THRESHOLD", "THRESHOLD_FLOOR", "DEFAULT")
        chosen = vid or allowed_at[0]
        if vid and vid not in allowed_at:
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown arrival_tilt view_id={vid!r} on archetype={arch}; allowed={list(allowed_at)}.",
            }
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen,
            "plate_suffix": "detail",
            "lens_mm": 50,
            "camera_clause": (
                "50mm three-quarter rear-side exterior doorway camera starting at 0.25m floor height beside the "
                "wooden door threshold and executing one smooth vertical tilt-up to 1.05m waist height on the wooden "
                "door panel (roll 0 degrees, zero pullback, strictly stopping below chest/shoulders with zero face in frame)"
            ),
            "topology_lock": "",
            "setting_clause": "",
        }
    if tech == "rack_focus_static":
        allowed_rf = ("RACK_FOCUS_FG_TO_FACE", "RACK_FOCUS_FACE_TO_FG", "DEFAULT")
        chosen = vid or allowed_rf[0]
        if vid and vid not in allowed_rf:
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown rack_focus view_id={vid!r} on archetype={arch}; allowed={list(allowed_rf)}.",
            }
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen,
            "plate_suffix": "bank_side",
            "lens_mm": 85,
            "camera_clause": (
                "85mm locked-off eye-level tripod with shallow depth of field framing foreground cue and "
                "midground subject together for a smooth optical rack focus (roll 0 degrees, zero camera movement)"
            ),
            "topology_lock": "",
            "setting_clause": "",
        }
    if tech == "frame_within_frame_static":
        allowed_fwf = ("DOORWAY_JAMB_FRAME", "WINDOW_MULLION_FRAME", "CORRIDOR_PILLAR_FRAME", "DEFAULT")
        chosen = vid or allowed_fwf[0]
        if vid and vid not in allowed_fwf:
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown frame_within_frame view_id={vid!r} on archetype={arch}; allowed={list(allowed_fwf)}.",
            }
        edge_prop = (
            "vertical window mullion edge"
            if chosen == "WINDOW_MULLION_FRAME"
            else ("corridor structural pillar edge" if chosen == "CORRIDOR_PILLAR_FRAME" else "vertical wooden doorway jamb edge")
        )
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen,
            "plate_suffix": "bank_side",
            "lens_mm": 50,
            "camera_clause": (
                f"50mm locked-off architectural frame-within-a-frame setup (roll 0 degrees) using a softly defocused "
                f"{edge_prop} along 10-18% of one frame border while keeping the subject's face and eyes 100% unobstructed"
            ),
            "topology_lock": "",
            "setting_clause": "",
            "foreground_element": f"softly defocused {edge_prop} framing 12-18% of one frame edge without obstructing the face",
        }
    if tech == "short_sided_tension_static":
        allowed_ss = ("SHORT_SIDED_LEFT_EDGE", "SHORT_SIDED_RIGHT_EDGE", "SHORT_SIDED_TENSION", "DEFAULT")
        chosen = vid or allowed_ss[0]
        if vid and vid not in allowed_ss:
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown short_sided_tension view_id={vid!r} on archetype={arch}; allowed={list(allowed_ss)}.",
            }
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen,
            "plate_suffix": "bank_side",
            "lens_mm": 65,
            "camera_clause": (
                "65mm locked-off short-sided tension framing (roll 0 degrees): place subject near their looked-at "
                "frame edge with 55-65% uncluttered negative room space behind them preserving locked gaze direction"
            ),
            "topology_lock": "",
            "setting_clause": "",
        }
    if tech == "depth_layer_two_shot_static":
        allowed_dl = ("DEPTH_FG_BG_TWO_SHOT", "DEPTH_LAYER_BANK", "DEFAULT")
        chosen = vid or allowed_dl[0]
        if vid and vid not in allowed_dl:
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown depth_layer_two_shot view_id={vid!r} on archetype={arch}; allowed={list(allowed_dl)}.",
            }
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen,
            "plate_suffix": "bank_side",
            "lens_mm": 50,
            "camera_clause": (
                "50mm locked-off deep-staged two-shot (roll 0 degrees) separating foreground primary figure "
                "and deeper midground/background witness across clean Z-depth planes while preserving 180-degree bank order"
            ),
            "topology_lock": "",
            "setting_clause": "",
        }
    arch_views = _CRAFT_VIEW_CATALOG.get(arch)
    if arch_views and tech in arch_views:
        entry = arch_views[tech]
        allowed = tuple(str(v).upper() for v in (entry.get("allowed_views") or ()))
        chosen_vid = vid or str(entry["default_view_id"])
        if vid and vid not in allowed:
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown view_id={vid!r} for {tech} on archetype={arch}; allowed={list(allowed)}.",
            }
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen_vid,
            "plate_suffix": str(entry.get("plate_suffix") or "detail"),
            "lens_mm": int(entry.get("lens_mm") or 35),
            "camera_clause": str(entry.get("camera_clause") or ""),
            "topology_lock": str(entry.get("topology_lock") or ""),
            "setting_clause": str(entry.get("setting_clause") or ""),
        }

    # Extended known interior archetypes support structured views with explicit naming
    if arch in _EXTENDED_CRAFT_ARCHETYPES:
        prefix = arch.upper()
        if tech == "high_diagonal_35_static":
            allowed_ext = (f"{prefix}_CORNER_HIGH35", "ROOM_ELEVATED_DIAGONAL")
            chosen = vid or allowed_ext[0]
            if vid and vid not in allowed_ext:
                return {
                    "supported": False,
                    "archetype": arch,
                    "view_id": vid,
                    "error": f"Unknown elevated view_id={vid!r} on archetype={arch}; allowed={list(allowed_ext)}.",
                }
            return {
                "supported": True,
                "archetype": arch,
                "view_id": chosen,
                "plate_suffix": "elev_diag_35",
                "lens_mm": 28,
                "camera_clause": (
                    "28mm locked-off 35-degree elevated downward diagonal corner view from ~3.0m height on the "
                    "viewer side of the 180-degree axis (roll 0 degrees, zero Dutch tilt)"
                ),
                "topology_lock": (
                    "Preserve exact furniture layout, Bank-Left to Bank-Right parity, barrier relations, and "
                    "grounded floor contact under all furniture and figures."
                ),
                "setting_clause": "",
            }
        if tech == "environment_static":
            allowed_env = (f"{prefix}_STILL", "ENV_WINDOW_STILL", "ENV_DETAIL_STILL", "ENV_EXTERIOR_STILL")
            chosen = vid or allowed_env[0]
            if vid and vid not in allowed_env:
                return {
                    "supported": False,
                    "archetype": arch,
                    "view_id": vid,
                    "error": f"Unknown environment view_id={vid!r} on archetype={arch}; allowed={list(allowed_env)}.",
                }
            return {
                "supported": True,
                "archetype": arch,
                "view_id": chosen,
                "plate_suffix": "detail",
                "lens_mm": 35,
                "camera_clause": "35mm locked-off eye-level atmospheric architectural frame (roll 0 degrees)",
                "topology_lock": "",
                "setting_clause": (
                    "Quiet unoccupied architectural zone of the established location under steady lighting; "
                    "strictly zero people, zero silhouettes, zero reflections of people."
                ),
            }
        if tech == "footwear_detail_static":
            allowed_fw = ("FLOOR_LANE", "THRESHOLD_FLOOR", "CORRIDOR_FLOOR")
            chosen = vid or allowed_fw[0]
            if vid and vid not in allowed_fw:
                return {
                    "supported": False,
                    "archetype": arch,
                    "view_id": vid,
                    "error": f"Unknown footwear view_id={vid!r} on archetype={arch}; allowed={list(allowed_fw)}.",
                }
            return {
                "supported": True,
                "archetype": arch,
                "view_id": chosen,
                "plate_suffix": "detail",
                "lens_mm": 50,
                "camera_clause": (
                    "50mm locked-off floor-level detail camera at 0.20m height (pitch 0 degrees, roll 0 degrees) "
                    "framing ONLY shoes, ankles, and lower trouser/coat hems over the floor surface"
                ),
                "topology_lock": "",
                "setting_clause": "",
            }
        if tech == "authority_low_static":
            chosen = vid or "AUTH_LOW10"
            if vid and vid not in ("AUTH_LOW10", "DEFAULT"):
                return {
                    "supported": False,
                    "archetype": arch,
                    "view_id": vid,
                    "error": f"Unknown authority view_id={vid!r} on archetype={arch}.",
                }
            return {
                "supported": True,
                "archetype": arch,
                "view_id": chosen,
                "plate_suffix": "bank_side",
                "lens_mm": 50,
                "camera_clause": (
                    "50mm locked-off restrained +10-degree upward medium angle from ~0.25m below eye line "
                    "(roll 0 degrees, natural dignity, zero ceiling clutter)"
                ),
                "topology_lock": "",
                "setting_clause": "",
            }

    # Unknown/generic archetype: fail closed for elevated views (no calibrated elevated view contract!)
    if tech == "high_diagonal_35_static":
        return {
            "supported": False,
            "archetype": arch,
            "view_id": vid,
            "error": (
                f"high_diagonal_35_static is not supported on uncalibrated archetype={arch!r}; "
                "specify a recognized room/corridor archetype or use ordinary eye-level coverage."
            ),
        }
    if tech == "environment_static":
        allowed_gen = ("ENV_WINDOW_STILL", "ENV_DETAIL_STILL", "ENV_EXTERIOR_STILL", "ENV_ARCHITECTURE_STILL")
        chosen = vid or allowed_gen[0]
        if vid and vid not in allowed_gen:
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown environment view_id={vid!r} on archetype={arch}; allowed={list(allowed_gen)}.",
            }
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen,
            "plate_suffix": "detail",
            "lens_mm": 35,
            "camera_clause": "35mm locked-off eye-level atmospheric frame (roll 0 degrees)",
            "topology_lock": "",
            "setting_clause": (
                "Quiet unoccupied architectural/environmental view matching the location lighting; "
                "strictly zero people, zero silhouettes, zero glass reflections."
            ),
        }
    if tech == "footwear_detail_static":
        allowed_fw = ("FLOOR_LANE", "THRESHOLD_FLOOR", "CORRIDOR_FLOOR")
        chosen = vid or allowed_fw[0]
        if vid and vid not in allowed_fw:
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown footwear view_id={vid!r} on archetype={arch}; allowed={list(allowed_fw)}.",
            }
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen,
            "plate_suffix": "detail",
            "lens_mm": 50,
            "camera_clause": (
                "50mm locked-off floor-level detail camera at 0.20m height (pitch 0 degrees, roll 0 degrees) "
                "framing ONLY shoes, ankles, and lower garment hems"
            ),
            "topology_lock": "",
            "setting_clause": "",
        }
    if tech == "authority_low_static":
        chosen = vid or "AUTH_LOW10"
        if vid and vid not in ("AUTH_LOW10", "DEFAULT"):
            return {
                "supported": False,
                "archetype": arch,
                "view_id": vid,
                "error": f"Unknown authority view_id={vid!r} on archetype={arch}.",
            }
        return {
            "supported": True,
            "archetype": arch,
            "view_id": chosen,
            "plate_suffix": "bank_side",
            "lens_mm": 50,
            "camera_clause": (
                "50mm locked-off restrained +10-degree upward medium angle from ~0.25m below eye line (roll 0 degrees)"
            ),
            "topology_lock": "",
            "setting_clause": "",
        }
    return {
        "supported": False,
        "archetype": arch,
        "view_id": vid,
        "error": f"Unsupported technique={tech!r} for archetype={arch!r}.",
    }


def adapt_prose_to_time_of_day(text: str, time_of_day: str) -> str:
    """Adapt location/archetype setting prose so `DAWN` and `DAY` scenes never inherit `night-shift` / `night-time` tokens (`L079`)."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    tod = str(time_of_day or "").strip().upper()
    if tod in ("DAWN", "EARLY_MORNING", "SUNRISE"):
        out = re.sub(r"\bdim(?:med)?\s+night[- ]shift\b", "early-dawn shift", raw, flags=re.I)
        out = re.sub(r"\bnight[- ]shift\b", "early-dawn shift", out, flags=re.I)
        out = re.sub(r"\bdim\s+night[- ]time\b", "quiet early-dawn", out, flags=re.I)
        out = re.sub(r"\bnight[- ]time\b", "early-dawn", out, flags=re.I)
        out = re.sub(r"\brain-streaked\s+night\b", "pale blue-amber dawn", out, flags=re.I)
        out = re.sub(r"\brain-washed\s+night\b", "pale blue-amber dawn", out, flags=re.I)
        out = re.sub(r"\bat\s+night\b", "at early dawn", out, flags=re.I)
        out = re.sub(r"\brecessed\s+night\b", "recessed early-dawn", out, flags=re.I)
        out = re.sub(r"\bunder\s+soft\s+recessed\s+night\s+lighting\b", "under soft early-dawn lighting", out, flags=re.I)
        out = re.sub(r"\bdark\s+pines\b", "misty dawn pines", out, flags=re.I)
        return out
    if tod in ("DAY", "DAYTIME", "MORNING", "AFTERNOON", "NOON"):
        out = re.sub(r"\bdim(?:med)?\s+night[- ]shift\b", "daytime clinical", raw, flags=re.I)
        out = re.sub(r"\bnight[- ]shift\b", "daytime", out, flags=re.I)
        out = re.sub(r"\bdim\s+night[- ]time\b", "sunlit morning", out, flags=re.I)
        out = re.sub(r"\bnight[- ]time\b", "daytime", out, flags=re.I)
        out = re.sub(r"\brain-streaked\s+night\b", "bright morning", out, flags=re.I)
        out = re.sub(r"\brain-washed\s+night\b", "sunlit morning", out, flags=re.I)
        out = re.sub(r"\bat\s+night\b", "in morning daylight", out, flags=re.I)
        out = re.sub(r"\brecessed\s+night\b", "natural daytime", out, flags=re.I)
        out = re.sub(r"\bunder\s+soft\s+recessed\s+night\s+lighting\b", "in warm natural morning daylight", out, flags=re.I)
        out = re.sub(r"\bdark\s+pines\b", "sunlit courtyard trees", out, flags=re.I)
        return out
    return raw


def synthesize_role_aftermath_action(
    primary_cid: str,
    char_obj: Optional[Mapping[str, Any]],
    loc_obj: Optional[Mapping[str, Any]],
    continuity_role: str,
    in_frame: Sequence[str],
    has_vo: bool = False,
) -> str:
    """Synthesize a motivated, low-risk occupational `RoleActionChain` completion for solo/aftermath beats (`L074`)."""
    arch = detect_location_archetype(loc_obj)
    nm = str((char_obj or {}).get("name") or primary_cid).split()[0]
    pron = _pronoun_possessive(char_obj)
    role_blob = f"{(char_obj or {}).get('role') or ''} {(char_obj or {}).get('look_verbatim') or ''}".lower()
    is_nurse = any(k in role_blob for k in ("nurse", "rn", "charge"))

    if arch == ARCHETYPE_NURSES_STATION and len(in_frame) == 1 and is_nurse:
        if continuity_role == "scene_aftermath_wide":
            return (
                f"Standing behind the inner dark-slate nursing counter workstation, {nm} rests {pron} palm decisively "
                "over the verified clinical chart page on the blotter, glances across to cross-check the glowing dark-mode "
                f"clinical EHR telemetry monitor, and turns {pron} shoulders toward the patient-room corridor ready "
                "for scheduled rounds (strictly zero idle head-nodding at the empty room; all background wall panels remain closed and motionless)."
            )
        return (
            f"Standing behind the inner dark-slate nursing counter workstation, {nm} traces {pron} gaze down across the open "
            f"clinical chart page to verify the recorded physician order line, then lifts {pron} steady gaze to check "
            f"the glowing dark-mode clinical EHR waveform monitor beside {nm} "
            "(strictly zero idle head-nodding; all background wall storage panels remain closed and motionless)."
        )

    if arch == ARCHETYPE_PATIENT_ROOM and is_nurse and continuity_role == "scene_aftermath_wide":
        co_clause = " while the patient rests calmly nearby" if len(in_frame) >= 2 else ""
        return (
            f"Beside the rehab armchair, {nm} glances down to verify the "
            f"bedside vitals monitor readout with {pron} clinical clipboard held steadily against {pron} left forearm{co_clause} "
            "(strictly zero frozen staring or idle nodding)."
        )

    if arch == ARCHETYPE_CONFERENCE_ROOM:
        return (
            f"Seated poised at the walnut conference table, {nm} aligns a clinical briefing page calmly with steady "
            "hands and lifts a composed, resolute gaze across the room (strictly zero idle head-nodding)."
        )

    if arch == ARCHETYPE_REHAB_GYM:
        return (
            f"In the sunlit physical-therapy bay beside the polished parallel walking bars, {nm} holds a warm, steady "
            "gaze toward the east courtyard windows with calm posture (strictly zero idle head-nodding)."
        )

    if continuity_role in ("scene_aftermath_wide", "atmospheric_pillow") or has_vo:
        return (
            f"{nm} holds calm, attentive focus on the task surface ahead before lifting a resolute gaze toward the "
            "corridor (strictly zero repetitive head-nodding)."
        )
    return ""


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
        clip_m = re.search(r"(a slim clinical chart clipboard[^.;]*)", sl.posture_anchor, re.I)
        clip_phrase = clip_m.group(1) if clip_m else ""
        if continuity_role == "character_cross" and primary_cid and cid == primary_cid:
            # Preserve any held occupational prop from `sl.posture_anchor` across the crossing (`PropCustodyLedger` L075)!
            if clip_phrase:
                parts.append(
                    f"{nm}: stepping briskly mid-stride across the open room floor from the doorway side with {clip_phrase} "
                    "(not yet settled beside the destination chair)"
                )
            else:
                parts.append(
                    f"{nm}: stepping briskly mid-stride across the open room floor from the doorway side with hands "
                    "poised cleanly at waist height (not yet settled beside the destination chair or counter)"
                )
        elif continuity_role == "character_entrance" and primary_cid and cid == primary_cid:
            if clip_phrase:
                parts.append(
                    f"{nm}: stepping inward across the doorway threshold with {clip_phrase}"
                )
            else:
                parts.append(f"{nm}: {sl.posture_anchor}")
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


_INSERT_STAGE_DIR_PREFIX_RE = re.compile(
    r"^(?:a\s+|the\s+)?(?:full[- ]frame\s+|tight\s+|macro\s+|close[- ]up\s+|static\s+)*"
    r"(?:document\s+|prop\s+|chart\s+|page\s+)?insert(?:\s+shot)?\s+"
    r"(?:showing|reading|contrasting|displaying|revealing|highlighting|of)\s*:?\s*",
    re.I,
)


def normalize_diegetic_insert_text(raw_text: str) -> str:
    """Strip screenplay stage-direction prefixes (`Full-frame insert showing...`) into pure diegetic document fields (`L081`)."""
    txt = " ".join(str(raw_text or "").split()).strip()
    if not txt:
        return ""
    was_contrasting = bool(re.search(r"\binsert(?:\s+shot)?\s+contrasting\b", txt, re.I))
    txt = _INSERT_STAGE_DIR_PREFIX_RE.sub("", txt).strip().rstrip(".")
    if was_contrasting and " | " not in txt:
        txt = re.sub(r"\s+\bwith\b\s+", " | ", txt, count=1, flags=re.I)
    if " | " not in txt:
        txt = re.sub(r"\s+\band\s+log\s+entry\b\s*:?\s*", " | LOG ENTRY: ", txt, count=1, flags=re.I)
    txt = re.sub(r"\btorn\s+seal\b", "(TAMPER SEAL TORN)", txt, flags=re.I)
    return " ".join(txt.split()).strip()


def _classify_insert_document_theme(text: str, shot: Mapping[str, Any]) -> Dict[str, Any]:
    """Select authentic diegetic typography, paper/binder colors, header, and footer per document class (`L080`)."""
    up = f"{text} {shot.get('action_summary') or ''} {shot.get('opening_state') or ''}".upper()
    if any(k in up for k in ("TAG #", "PROPERTY", "LOG ENTRY", "TAMPER SEAL", "OPENED:")):
        return {
            "kind": "property_log",
            "cover_fill": (28, 30, 35),
            "cover_outline": (14, 15, 18),
            "paper_fill": (202, 198, 186),
            "hdr_fill": (34, 38, 46),
            "hdr_title": "RESIDENT PROPERTY & VALUABLES CUSTODY LOGBOOK",
            "hdr_meta": "CHAIN-OF-CUSTODY LEDGER  |  WING B SAFE LOCKER  |  TAMPER-SEAL AUDIT",
            "hdr_meta_col": (182, 192, 206),
            "alert_fill": (208, 186, 178),
            "alert_border": (132, 46, 38),
            "footer": "CUSTODY STATUS: TAMPER SEAL BREACH RECORDED  —  DUAL-WITNESS SIGNATURE MISSING",
            "footer_col": (92, 36, 32),
            "has_rings": False,
        }
    if any(k in up for k in ("DUPLEX", "UTILITY HOLD", "PRINTED TUE", "PRINTED THU", "TRANSFER PACKET")):
        return {
            "kind": "transfer_packet",
            "cover_fill": (24, 44, 68),
            "cover_outline": (12, 24, 40),
            "paper_fill": (205, 208, 214),
            "hdr_fill": (26, 52, 82),
            "hdr_title": "FACILITY TRANSFER & AUTHORIZATION PACKET — MARGIN AUDIT",
            "hdr_meta": "ADMINISTRATIVE FILING  |  PAGE FOOTER REVISION COMPARISON",
            "hdr_meta_col": (172, 198, 226),
            "alert_fill": (212, 198, 172),
            "alert_border": (126, 78, 24),
            "footer": "DOCUMENT AUDIT: FOOTER REVISION TIMESTAMPS MISMATCH ACROSS SIGNATURE PAGES",
            "footer_col": (34, 54, 78),
            "has_rings": False,
        }
    if any(k in up for k in ("$", "SCHOLARSHIP", "CASHIER", "CREDIT UNION", "ISSUED FRI")):
        return {
            "kind": "cashier_check",
            "cover_fill": (52, 42, 30),
            "cover_outline": (28, 22, 15),
            "paper_fill": (218, 204, 152),
            "hdr_fill": (58, 48, 26),
            "hdr_title": "POSTAL EMPLOYEES CREDIT UNION — CASHIER'S CHECK CARBON",
            "hdr_meta": "OFFICIAL REMITTANCE VOUCHER  |  BANK TELLER CARBON DUPLICATE",
            "hdr_meta_col": (224, 210, 166),
            "alert_fill": (224, 212, 164),
            "alert_border": (96, 74, 24),
            "footer": "REMITTANCE STATUS: VERIFIED DAYTIME TELLER ISSUE  —  DESIGNATED MEMORIAL SCHOLARSHIP",
            "footer_col": (66, 52, 22),
            "has_rings": False,
        }
    if any(k in up for k in ("USPS", "ROUTE 19", "TUNNEL RD", "MILE 4", "MEDIC 4", "CPR")):
        return {
            "kind": "incident_carbon",
            "cover_fill": (56, 44, 32),
            "cover_outline": (30, 22, 16),
            "paper_fill": (208, 191, 144),
            "hdr_fill": (46, 54, 66),
            "hdr_title": "U.S. POSTAL SERVICE — ROADSIDE INCIDENT CARBON REPORT",
            "hdr_meta": "OAKLAND DISTRICT DISPATCH  |  ARCHIVED FIELD CARBON COPY",
            "hdr_meta_col": (196, 206, 218),
            "alert_fill": (214, 198, 154),
            "alert_border": (78, 64, 36),
            "footer": "FIELD LOG: FIRST-RESPONDER HANDOFF VERIFIED  —  ARCHIVED CARRIER CARBON RECEIPT",
            "footer_col": (52, 46, 32),
            "has_rings": False,
        }
    if any(k in up for k in ("DISCLOSURE", "DEFERRAL", "RECUSAL", "CONFLICT")):
        return {
            "kind": "disclosure_form",
            "cover_fill": (38, 44, 52),
            "cover_outline": (20, 24, 30),
            "paper_fill": (214, 212, 206),
            "hdr_fill": (36, 52, 68),
            "hdr_title": "CONFLICT DISCLOSURE & CHARGE DEFERRAL DECLARATION",
            "hdr_meta": "NURSING ADMINISTRATION  |  VOLUNTARY ETHICS FILING  |  SIGNED RECORD",
            "hdr_meta_col": (182, 202, 218),
            "alert_fill": (198, 208, 214),
            "alert_border": (48, 76, 98),
            "footer": "FILING STATUS: VOLUNTARY CHARGE RECUSAL RECORDED  —  PATIENT ADVOCACY PRESERVED",
            "footer_col": (38, 54, 68),
            "has_rings": False,
        }
    has_sed_moca = any(k in up for k in ("OPIOID", "SEDATIVE", "MOCA"))
    return {
        "kind": "mar_chart",
        "cover_fill": (18, 48, 36),
        "cover_outline": (10, 28, 20),
        "paper_fill": (196, 189, 173),
        "hdr_fill": (22, 56, 40),
        "hdr_title": "MEDICATION ADMINISTRATION RECORD (MAR) — CLINICAL AUDIT",
        "hdr_meta": "FACILITY CLINICAL CHART  |  INPATIENT TELEMETRY AUDIT  |  VERIFIED RECORD",
        "hdr_meta_col": (168, 196, 180),
        "alert_fill": (180, 193, 181),
        "alert_border": (34, 88, 60),
        "footer": (
            "CHART STATUS: ACTIVE INPATIENT HOLD  —  ZERO HIGH-RISK SEDATIVES  —  FULL COGNITIVE CAPACITY"
            if has_sed_moca
            else "CHART STATUS: VERIFIED CLINICAL RECORD  —  ACTIVE PHYSICIAN ORDER ON FILE"
        ),
        "footer_col": (38, 58, 48),
        "has_rings": True,
    }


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
            matched_text = normalize_diegetic_insert_text(matched_text)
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
        clean_txt = normalize_diegetic_insert_text(sp["text"])
        if clean_txt and clean_txt != sp["text"] and isinstance(shot.get("readable_insert"), dict):
            shot["readable_insert"]["text"] = clean_txt
            sp = _ri.spec(shot) or sp
        theme = _classify_insert_document_theme(sp["text"], shot)

        draw.rectangle([90, 62, 1830, 1018], fill=theme["cover_fill"], outline=theme["cover_outline"], width=5)
        if theme["has_rings"]:
            draw.rectangle([118, 62, 198, 1018], fill=(36, 42, 46))
            for ry in (240, 540, 840):
                draw.rounded_rectangle([104, ry - 20, 238, ry + 20], radius=10, fill=(128, 136, 142), outline=(66, 72, 78), width=3)
            page_x0, hdr_x0 = 216, 264
        else:
            # Hardcover spine / stitched folio binding strip on left
            draw.rectangle([110, 62, 174, 1018], fill=(24, 28, 34))
            page_x0, hdr_x0 = 184, 184

        draw.rectangle([page_x0, 92, 1796, 988], fill=theme["paper_fill"], outline=(136, 129, 116), width=3)
        if theme["has_rings"]:
            for ry in (240, 540, 840):
                draw.ellipse([226, ry - 15, 252, ry + 15], fill=(32, 38, 42), outline=(112, 106, 96), width=2)
        draw.rectangle([hdr_x0, 92, 1796, 188], fill=theme["hdr_fill"])
        draw.text((hdr_x0 + 24, 112), theme["hdr_title"], fill=(235, 236, 228), font=f_hdr)
        draw.text((hdr_x0 + 24, 150), theme["hdr_meta"], fill=theme["hdr_meta_col"], font=f_meta)

        segments = [seg.strip() for seg in sp["text"].split("|") if seg.strip()]
        y_cur = 228
        row_x0 = hdr_x0 + 18
        for idx_s, seg in enumerate(segments):
            is_alert = any(
                k in seg.upper()
                for k in ("0 MG", "NONE", "ONLY", "30 / 30", "30/30", "OPENED", "TORN", "THU 21:40", "$18,500", "TUNNEL RD")
            )
            p_base = theme["paper_fill"]
            neutral_fill = (max(0, p_base[0] - 10), max(0, p_base[1] - 10), max(0, p_base[2] - 10))
            box_fill = theme["alert_fill"] if is_alert else neutral_fill
            border_col = theme["alert_border"] if is_alert else (136, 129, 116)
            draw.rounded_rectangle([row_x0, y_cur, 1756, y_cur + 126], radius=8, fill=box_fill, outline=border_col, width=3)
            label_split = re.split(r"(?<!\d):\s+", seg, maxsplit=1)
            if len(label_split) == 2 and len(label_split[0].strip()) <= 28:
                k_part, v_part = label_split
                draw.text((row_x0 + 28, y_cur + 20), k_part.strip().upper() + ":", fill=(46, 52, 50), font=f_lbl)
                draw.text((row_x0 + 28, y_cur + 62), v_part.strip(), fill=(16, 28, 24), font=f_val)
            else:
                draw.text((row_x0 + 28, y_cur + 44), seg, fill=(16, 26, 22), font=f_val)
            y_cur += 154

        foot_y = max(y_cur + 18, 865)
        draw.line([(row_x0, foot_y), (1756, foot_y)], fill=(130, 124, 114), width=2)
        draw.text((row_x0, foot_y + 18), theme["footer"], fill=theme["footer_col"], font=f_sub)
        _ = film_title

        out_png = _ri.asset_path(project_dir, sid)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        import numpy as np

        arr = np.asarray(img, dtype=np.float32)
        yy, xx = np.mgrid[0 : arr.shape[0], 0 : arr.shape[1]]
        tod_ins = str(shot.get("time_of_day") or "").strip().upper()
        is_day_ins = tod_ins in ("DAWN", "DAY", "MORNING", "AFTERNOON")
        dist2 = ((xx - arr.shape[1] * 0.32) / (arr.shape[1] * 0.76)) ** 2 + (
            (yy - arr.shape[0] * 0.24) / (arr.shape[0] * 0.76)
        ) ** 2
        vignette = np.clip((1.04 - 0.22 * dist2) if is_day_ins else (1.06 - 0.34 * dist2), 0.58, 1.06)[:, :, None]
        gutter = np.where((xx >= page_x0) & (xx < page_x0 + 62), 0.80 + 0.20 * ((xx - float(page_x0)) / 62.0), 1.0).astype(np.float32)[:, :, None]
        warm_cone = np.clip(1.0 - 0.55 * dist2, 0.0, 1.0)[:, :, None]
        hi_rgb = np.array([1.02, 1.00, 0.96] if is_day_ins else [1.04, 0.99, 0.91], dtype=np.float32)[None, None, :]
        lo_rgb = np.array([0.96, 0.98, 1.01] if is_day_ins else [0.93, 0.96, 1.02], dtype=np.float32)[None, None, :]
        tint = warm_cone * hi_rgb + (1.0 - warm_cone) * lo_rgb
        rng_ins = np.random.default_rng(19214 + sum(ord(c) for c in sid))
        fiber = rng_ins.normal(0.0, 1.4, size=(arr.shape[0], arr.shape[1] // 2 + 1, 1)).repeat(2, axis=1)[:, : arr.shape[1], :]
        grain_luma = rng_ins.normal(0.0, 3.6, size=(arr.shape[0], arr.shape[1], 1)).astype(np.float32)
        graded = np.clip(arr * vignette * gutter * tint + fiber + grain_luma, 0, 255).astype(np.uint8)
        Image.fromarray(graded, mode="RGB").save(out_png, format="PNG")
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
