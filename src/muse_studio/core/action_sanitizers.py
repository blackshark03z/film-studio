"""I2V prompt and action-summary sanitizers preventing mid-shot jump cuts, phantom limbs,
ghost vehicles, worn-gear morphing, and T=0 clone arrivals."""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional, Sequence

def sanitize_t0_arrival_action(action_text: str) -> str:
    """Rewrite off-screen doorway/kitchen entrance verbs into in-place T=0 forward settling.

    When `arrival_eyeline_bridge` already places the arriving character inside `in_frame` at `T=0` (`Image 1`),
    keeping phrases like `"strides out from the kitchen pass-through"` or `"walks in through the doorway"`
    causes I2V generators to spawn a duplicate clone walking out from the back (`SHOT_045_CH02_v197_t1`).
    """
    if not action_text:
        return action_text
    out = re.sub(
        r"\b(?:strides?|walks?|steps?|hurries|comes?|emerges?|pushes?|bursts?|slips?)\s+"
        r"(?:out\s+from|in\s+from|in\s+through|through|from)\s+"
        r"(?:the\s+)?(?:kitchen(?:\s+pass-through|\s+door)?|pass-through|back(?:\s+room|\s+hall)?|"
        r"doorway|storm\s+door|entry(?:\s+door|\s+threshold)?|hallway|foyer|vestibule)"
        r"(?:\s+(?:down|into|across)\s+(?:the\s+)?[A-Za-z0-9_\- ]+?(?=\s+toward\b|[.,;]|$))?",
        "steps forward steadily",
        action_text,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:strides?|walks?|steps?|hurries|comes?|moves?)\s+(?:into|onto)\s+"
        r"((?:the\s+)?(?:open\s+)?(?:[a-z0-9\-]+\s+){0,3}"
        r"(?:doorway|bay|threshold|entry(?:\s+door|\s+threshold)?|archway|pass-through))\b",
        r"stands at \1",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\barrives?\b(\s+[a-z\-]+)?(\s+behind\s+[^.,;]+?)?\s+(?:inside|at|in|by|near)\s+(?:the\s+)?"
        r"(?:doorway|entry(?:\s+door|\s+threshold)?|threshold|pass-through|hallway|foyer)\b",
        lambda m: f"stands{m.group(1) or ' quietly'}{m.group(2) or ''} inside the room",
        out,
        flags=re.I,
    )
    return re.sub(r"\s{2,}", " ", out).strip()


_CROWD_ONLOOKER_LEAD_RE = re.compile(
    r"^(?:Outside|Along|Behind|Beyond|Across)\s+[^,]{3,75},\s*"
    r"(?:a\s+dozen\s+|dozens\s+of\s+|several\s+|every\s+|crowds?\s+of\s+|rows?\s+of\s+)?"
    r"(?:[a-z\-]+\s+){0,2}"
    r"(?:students?|spectators?|onlookers?|bystanders?|teens?|teenagers?|crowd|apprentices?)\s+"
    r"(?:watch(?:es|ing)?|stare[sd]?|look(?:s|ing)?\s+on|gather(?:s|ing)?)\s+as\s+",
    re.I,
)


def sanitize_crowd_onlooker_lead_in(action_text: str, *, in_frame_count: int) -> str:
    """Strip leading crowd-onlooker clauses (`Outside the panes, a dozen trade students watch as ...`)
    on bounded `<=3`-person shots (`SHOT_082_CH04`) so the generator never clones teen cast faces onto background crowds.
    """
    if not action_text or not (1 <= int(in_frame_count) <= 3):
        return action_text
    m = _CROWD_ONLOOKER_LEAD_RE.match(action_text.strip())
    if not m:
        return action_text
    rem = action_text.strip()[m.end() :].strip()
    if not rem:
        return action_text
    return rem[0].upper() + rem[1:]


_WORN_GEAR_NOUN_RE = (
    r"(?:face\s+shield|welding\s+(?:hood|helmet|mask|shield)|safety\s+(?:goggles|glasses|visor)|"
    r"polycarbonate\s+(?:shield|visor)|visor|goggles|eyeglasses|spectacles|hard\s+hat|respirator)"
)
_WORN_GEAR_MANIP_RE = re.compile(
    rf"\b(?:lifts?|flips?\s+(?:up|down|back)|pushes?\s+(?:up|back|down)|pulls?\s+(?:off|up|down)|"
    rf"takes?\s+off|removes?|slides?\s+(?:up|down|off)|raises?|lowers?|doffs?)\s+"
    rf"(?:his|her|their|the|a)\s+(?:[a-z0-9\-]+\s+){{0,3}}{_WORN_GEAR_NOUN_RE}\b",
    re.I,
)
_WORN_GEAR_PRESENT_RE = re.compile(rf"\b{_WORN_GEAR_NOUN_RE}\b", re.I)
_CARRIED_OR_RESTING_GEAR_RE = re.compile(
    rf"\b(?:carr(?:y|ies|ied|ying)|hold(?:s|ing)|held|tuck(?:s|ed|ing)|cradl(?:e|es|ed|ing)|"
    rf"clutch(?:es|ed|ing)|pick(?:s|ed|ing)\s+up|set(?:s|ting)\s+down|"
    rf"rest(?:s|ed|ing)\s+(?:on|beside|atop|against|next\s+to))\b"
    rf"[^.;]{{0,95}}?\b{_WORN_GEAR_NOUN_RE}\b",
    re.I,
)
_CARRIED_PROP_STATE_RE = re.compile(
    r"(?:^|[_\s\-])(?:carr(?:y|ied|ies|ying)|held|holding|in[_\s\-]?hand|under[_\s\-]?arm|tucked)(?:$|[_\s\-])",
    re.I,
)
_RESTING_TAIL_IN_DESC_RE = re.compile(
    r"\s+\b(?:resting|sitting|lying|perched|laid|placed)\s+"
    r"(?:on|beside|atop|against|inside|next\s+to|across|by)\s+[^.;,]+",
    re.I,
)
_SEMICOLON_EXIT_CLAUSE_RE = re.compile(
    r"\b(?:walks?|hurries|strides?|steps?|ducks?|slips?|heads?|turns?\s+and\s+walks?)\b"
    r"[^.;]*?\b(?:back\s+inside|out\s+of\s+(?:the\s+)?(?:room|yard|bay|hall|shop|building)|"
    r"down\s+the\s+hall|away)\b",
    re.I,
)

_CROSS_PERSON_HAND_TOUCH_RE = re.compile(
    r"\b(?:rests?|places?|lays?|sets?|puts?)\s+(?:his|her|their|a)\s+(?:[a-z\-]+\s+){0,3}hands?\b"
    r"[^.;]*?\b(?:on|atop|upon|against|over)\b[^.;]*?\b(?:shoulder|arm|back|elbow|neck)\b"
    r"|\b(?:pats?|clasps?|squeezes?|claps?)\s+(?:[A-Z][A-Za-z\-]+'?s|the\s+[^.;]{1,45}?'s)\s+"
    r"(?:[a-z\-]+\s+){0,3}(?:shoulder|arm|back|elbow)\b",
    re.I,
)


def has_worn_head_or_eye_gear(text: str) -> bool:
    """Return True if wardrobe/look/action mentions worn head/eye PPE prone to I2V morphing.

    Strips carried/held/bench-resting headgear phrases first (`SHOT_139_CH06`: `"Micah carries his scuffed
    matte-black spare auto-darkening welding helmet"`) so carried helmets never trigger a worn-headgear clause.
    """
    if not text:
        return False
    cleaned = _CARRIED_OR_RESTING_GEAR_RE.sub(" ", text)
    return bool(_WORN_GEAR_PRESENT_RE.search(cleaned))


def sanitize_carried_prop_description(desc: str, state_note: str = "") -> str:
    """Strip static surface-resting tails (`resting beside ...`) from prop descriptions when state is carried/held.

    Fixes `SHOT_139_CH06` where `Prop continuity (... welding helmet ... resting beside clean gray leather welding
    gauntlets.): carried_down_aisle_by_micah` caused I2V to spawn extra helmets resting on background benches.
    """
    if not desc or not state_note or not _CARRIED_PROP_STATE_RE.search(state_note):
        return desc
    had_period = desc.rstrip().endswith(".")
    out = _RESTING_TAIL_IN_DESC_RE.sub("", desc).strip()
    if had_period and out and not out.endswith("."):
        out += "."
    return re.sub(r"\s{2,}", " ", out).strip()


_SEMICOLON_MULTI_ACTOR_BODY_RE = re.compile(
    r"^\s*[A-Z][a-zA-Z\-]+(?:\s+[A-Z][a-zA-Z\-]+)?\s+(?:immediately\s+|quickly\s+|suddenly\s+|abruptly\s+|swiftly\s+|quietly\s+)?"
    r"(?:rises?|stands?(?:\s+up)?|steps?|walks?|strides?|crosses|kneels?|rushes|lunges?|turns?|lifts?|braces?)\b",
)


def sanitize_semicolon_secondary_clause(
    action_text: str,
    *,
    off_frame_ids: Sequence[str] = (),
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
    has_exit: bool = False,
) -> str:
    """Strip semicolon-appended secondary clauses driven by `off_frame` cast, exits, or 2nd-actor body surges.

    Fixes `SHOT_070_CH03` (off-frame Colton exit) and `SHOT_135_CH07` (`"Preston steps quietly into the timber
    backstage wing carrying the walnut wooden cello case; Curtis immediately rises, bracing his stiff knee protectively
    in front of Lila."` -> two whole-body actor movements in one shot merged Preston onto Curtis at 5.0s).
    """
    if not action_text or ";" not in action_text:
        return action_text
    head, sep, tail = action_text.partition(";")
    if not sep or not head.strip() or not tail.strip():
        return action_text
    off_names: List[str] = []
    for cid in off_frame_ids or ():
        cobj = (char_map or {}).get(str(cid)) or {}
        raw_nm = str(cobj.get("name") or "").strip()
        if raw_nm:
            off_names.append(raw_nm)
            first_tok = raw_nm.split()[0].strip()
            if len(first_tok) >= 3:
                off_names.append(first_tok)
        slug_nm = re.sub(r"^char_", "", str(cid).strip(), flags=re.I).replace("_", " ").strip()
        if len(slug_nm) >= 3:
            off_names.append(slug_nm)
    drop_tail = False
    for nm in off_names:
        if re.search(rf"\b{re.escape(nm)}\b", tail, flags=re.I):
            drop_tail = True
            break
    if not drop_tail and not has_exit and _SEMICOLON_EXIT_CLAUSE_RE.search(tail):
        drop_tail = True
    if not drop_tail and _SEMICOLON_MULTI_ACTOR_BODY_RE.search(tail):
        head_lead = re.match(r"^\s*([A-Z][a-zA-Z\-]+)\b", head.strip())
        tail_lead = re.match(r"^\s*([A-Z][a-zA-Z\-]+)\b", tail.strip())
        if tail_lead and (not head_lead or head_lead.group(1).lower() != tail_lead.group(1).lower()):
            drop_tail = True
    if not drop_tail:
        return action_text
    out = head.strip()
    term = action_text.rstrip()[-1:] if action_text.rstrip()[-1:] in ".!?" else "."
    if out and out[-1] not in ".!?":
        out += term
    return re.sub(r"\s{2,}", " ", out).strip()


def sanitize_worn_gear_manipulation(action_text: str) -> str:
    """Rewrite mid-shot lifting/flipping/removing of worn face shields, welding hoods, goggles, or glasses.

    In I2V generation from a `T=0` keyframe (`SHOT_090_CH04`), asking a character to lift or remove a clear
    polycarbonate face shield, welding hood, or eyeglasses mid-take causes the gear to vanish or warp across hair.
    """
    if not action_text or not _WORN_GEAR_MANIP_RE.search(action_text):
        return action_text
    out = _WORN_GEAR_MANIP_RE.sub("steadies posture", action_text)
    return re.sub(r"\s{2,}", " ", out).strip()


def sanitize_absent_cast_touch(
    action_text: str,
    *,
    in_frame_ids: Sequence[str],
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
    has_enter: bool = False,
) -> str:
    """Prevent disembodied edge arms on solo shots when prose describes an off-screen character touching the subject.

    Fixes `SHOT_094_CH04` where `in_frame = ['CHAR_MICAH']` (solo frame) while `action_summary` says
    `"Earl lets out one quiet steady breath and rests his weathered hand briefly atop Micah's slate-gray shoulder."`,
    which forced the video model to hallucinate a disembodied arm reaching in from the right frame edge.
    """
    if not action_text or has_enter:
        return action_text
    in_set = [str(c).strip() for c in (in_frame_ids or ()) if str(c).strip()]
    if len(in_set) != 1:
        return action_text

    solo_cid = in_set[0]
    solo_name = "The character"
    in_tokens: set[str] = set()
    absent_tokens: set[str] = set()
    if isinstance(char_map, Mapping):
        s_info = char_map.get(solo_cid) or {}
        raw_sn = str(s_info.get("name") or "").strip()
        if raw_sn:
            solo_name = raw_sn.split()[0]
            for tok in re.findall(r"[A-Za-z]{3,}", raw_sn):
                in_tokens.add(tok.lower())
        for cid, cinfo in char_map.items():
            if str(cid).strip() == solo_cid or not isinstance(cinfo, Mapping):
                continue
            nm = str(cinfo.get("name") or "").strip()
            for tok in re.findall(r"[A-Za-z]{3,}", nm):
                if tok.lower() not in in_tokens:
                    absent_tokens.add(tok.lower())

    _neg_hands_re = re.compile(
        r"\bhands?\s+(?:out\s+of\s+frame|empty|still|at\s+(?:his|her|their)\s+sides?|down|below\s+(?:the\s+)?(?:bottom\s+)?frame|"
        r"in\s+(?:his|her|their)\s+pockets?)\b|\bno\s+hands\b",
        re.I,
    )
    san_text = _neg_hands_re.sub(" ", action_text)
    has_cross_touch = bool(_CROSS_PERSON_HAND_TOUCH_RE.search(san_text))
    if not has_cross_touch and absent_tokens:
        abs_alt = "|".join(re.escape(t) for t in sorted(absent_tokens, key=len, reverse=True))
        in_alt = "|".join(re.escape(t) for t in sorted(in_tokens, key=len, reverse=True)) if in_tokens else ""
        subj_target = rf"(?:him|her|them|{in_alt}'?s|{in_alt})" if in_alt else r"(?:him|her|them)"
        # Match interpersonal physical contact involving an absent character (never triggered by the solo actor's own hands).
        contact_verb = (
            r"(?:hug(?:s|ged|ging)?|embrace[sd]?|touch(?:es|ed|ing)?|pat(?:s|ted|ting)?|grip(?:s|ped|ping)?|"
            r"grab(?:s|bed|bing)?|hold(?:s|ing)?|clutch(?:es|ed|ing)?|stroke[sd]?|caress(?:es|ed)?|"
            r"clasp(?:s|ed|ing)?|squeeze[sd]?|shove[sd]?|pull(?:s|ed|ing)?)"
        )
        absent_does_touch = re.compile(
            rf"\b(?:{abs_alt})\b[^.;]{{0,55}}?\b(?:{contact_verb}|(?:rests?|places?|lays?|puts?)\s+(?:his|her|their|a)\s+(?:[a-z\-]+\s+){{0,2}}(?:hands?|arm|palm|fingers?))\b",
            re.I,
        )
        solo_touches_absent = re.compile(
            rf"\b{contact_verb}\s+(?:(?:{abs_alt})(?:'s)?\b|(?:his|her|their)\s+(?:shoulder|arm|back|hand))\b.*\b(?:{abs_alt})\b"
            rf"|\b{contact_verb}\s+(?:{abs_alt})(?:'s)?\b",
            re.I,
        )
        absent_possessive_body_on_solo = re.compile(
            rf"\b(?:{abs_alt})'s\s+(?:[a-z\-]+\s+){{0,2}}(?:hands?|arm|palm|fingers?)\b[^.;]{{0,35}}?\b(?:on|atop|upon|across|over|around)\b"
            rf"|\b(?:hands?|arm|palm|fingers?)\s+(?:on|atop|upon|across|over|around)\s+{subj_target}\b.*\b(?:{abs_alt})\b",
            re.I,
        )
        if (
            absent_does_touch.search(san_text)
            or solo_touches_absent.search(san_text)
            or absent_possessive_body_on_solo.search(san_text)
        ):
            has_cross_touch = True

    if has_cross_touch:
        return f"{solo_name} holds a steady, grounded posture with quiet composure, shoulders settled and untouched."

    if absent_tokens:
        lead_m = re.match(r"^\s*(?:(?:Dr|Mr|Mrs|Ms|Judge|Coach|Officer)\.?\s+)?([A-Z][A-Za-z\-]{2,})\b", action_text)
        if lead_m and lead_m.group(1).lower() in absent_tokens:
            return f"{solo_name} watches quietly with steady, grounded composure, posture settled and attentive."

    return action_text


_SOLO_TRAILING_BYSTANDER_RE = re.compile(
    r",\s*(?:where|while|as)\s+"
    r"(?:the|a|an|both|other|another|two|several|nearby)\s+"
    r"(?:runner-up|finalists?|mentors?|welders?|judges?|clerks?|customers?|workers?|"
    r"bystanders?|onlookers?|spectators?|students?|musicians?|guests?|patrons?|crowd|audience)\b"
    r"[^.;]*",
    re.I,
)


def sanitize_solo_unnamed_bystanders(
    action_text: str,
    *,
    in_frame_ids: Sequence[str],
    has_enter: bool = False,
) -> str:
    """Strip trailing subordinate clauses introducing unnamed bystanders on solo single-character shots.

    Fixes `SHOT_140_CH06` (`in_frame = ['CHAR_MICAH']`) where `", where the runner-up looks up surprised from his metal rod case"`
    prompted an unanchored second person inside a solo shot (`IDENTITY_DRIFT_IN_TAKE`).
    """
    if not action_text or has_enter:
        return action_text
    in_set = [str(c).strip() for c in (in_frame_ids or ()) if str(c).strip()]
    if len(in_set) != 1:
        return action_text
    if not _SOLO_TRAILING_BYSTANDER_RE.search(action_text):
        return action_text
    out = _SOLO_TRAILING_BYSTANDER_RE.sub("", action_text).strip()
    if out and out[-1] not in ".!?" and action_text.rstrip()[-1:] in ".!?":
        out += action_text.rstrip()[-1]
    return re.sub(r"\s{2,}", " ", out).strip()


_CARRY_ACTION_RE = re.compile(
    r"\b(?:carr(?:y|ies|ied|ying)|cradl(?:es?|ed|ing)|clutch(?:es|ed|ing)?|"
    r"hug(?:s|ged|ging)?|tuck(?:s|ed|ing)?\s+under\s+(?:his|her|their)\s+arm)\b",
    re.I,
)
_OPENING_HANDS_IDLE_RE = re.compile(
    r",\s*hands\s+(?:still\s+and\s+)?(?:out\s+of\s+frame|below\s+the\s+bottom\s+frame|in\s+pockets|at\s+sides)\b",
    re.I,
)


def reconcile_opening_state_for_carried_prop(opening_state: str, action_text: str) -> str:
    """Ensure `opening_state` never hides/empties hands (`hands below the bottom frame` / `hands out of frame`)
    when `action_text` says the subject is carrying, cradling, or clutching an item (`SHOT_139_CH06`).
    """
    if not opening_state or not action_text:
        return opening_state
    if not _CARRY_ACTION_RE.search(action_text):
        return opening_state
    if not _OPENING_HANDS_IDLE_RE.search(opening_state):
        return opening_state
    return _OPENING_HANDS_IDLE_RE.sub(", hands holding the carried item steadily", opening_state)


_HONORIFIC_OPT_RE = (
    r"(?:(?:Judge|Inspector|Professor|Director|Captain|Officer|Doctor|Dr\.?|Coach|Dean|Chief|Mr\.?|Mrs\.?|Ms\.?)\s+)?"
)


def sanitize_off_frame_accompaniment(
    action_text: str,
    *,
    off_frame_ids: Sequence[str],
    in_frame_ids: Sequence[str] = (),
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> str:
    """Strip `beside / alongside / next to <OffFrameCharacter>` phrases when cast_cap puts that character off-frame.

    Fixes `SHOT_006_CH01` where `CHAR_SHARON` was moved to `blocking.off_frame` (`cast_cap=3`), yet `action_summary`
    kept `"strides briskly down the concrete aisle beside Judge Sharon Takahashi"`, causing the video model (lacking
    Sharon's portrait ref) to hallucinate an uncast fourth woman entering from the left frame edge.
    """
    if not action_text or not off_frame_ids or not isinstance(char_map, Mapping):
        return action_text

    in_tokens: set[str] = set()
    for cid in in_frame_ids or ():
        cinfo = char_map.get(str(cid).strip()) or {}
        nm = str(cinfo.get("name") or "").strip()
        for tok in re.findall(r"[A-Za-z]{3,}", nm):
            in_tokens.add(tok.lower())

    name_alts: list[str] = []
    for ocid in off_frame_ids:
        oinfo = char_map.get(str(ocid).strip()) or {}
        raw_nm = str(oinfo.get("name") or "").strip()
        if not raw_nm:
            continue
        name_alts.append(re.escape(raw_nm))
        parts = [p for p in re.findall(r"[A-Za-z\-]{3,}", raw_nm) if p.lower() not in in_tokens]
        for p in parts:
            name_alts.append(re.escape(p))

    if not name_alts:
        return action_text
    # Longest names first so "Sharon Takahashi" matches as one span before "Sharon"
    uniq_alts = sorted(set(name_alts), key=len, reverse=True)
    pat = re.compile(
        rf"\s+\b(?:beside|alongside|next\s+to)\s+{_HONORIFIC_OPT_RE}(?:{'|'.join(uniq_alts)})\b",
        re.I,
    )
    out = pat.sub("", action_text)
    return re.sub(r"\s{2,}", " ", out).strip()


_CARRY_THEN_LOAD_RE = re.compile(
    r"(\b(?:carr(?:y|ies|ying)|hold(?:s|ing)|cradl(?:es?|ing))\b[^.;]{3,95}?)"
    r"\s+and\s+(?:sets?|places?|puts?|loads?|drops?|tucks?|slides?|rests?)\s+(?:it|them)\b[^.;]*",
    re.I,
)
_LARGE_VEHICLE_RE = re.compile(
    r"\b(?:pickup(?:\s+truck|\s+bed|\s+tailgate)?|dump\s+truck|tow\s+truck|work\s+truck|flatbed|"
    r"snowplow|tractor|combine|sedan|suv|station\s+wagon|cargo\s+van|box\s+truck)\b",
    re.I,
)


def sanitize_carry_then_load_action(action_text: str) -> str:
    """Simplify 2-step `carrying <bag> and sets/loads it inside <pickup bed>` prose into one continuous carry beat.

    Fixes `SHOT_148_CH07` where chaining cross-gravel walking + loading into a pickup bed caused the generator to pan
    into a hallucinated duplicate pickup truck while dropping one of the two actors from frame.
    """
    if not action_text or not _CARRY_THEN_LOAD_RE.search(action_text):
        return action_text
    out = _CARRY_THEN_LOAD_RE.sub(r"\1", action_text).strip()
    if out and out[-1] not in ".!?" and action_text.rstrip()[-1:] in ".!?":
        out += action_text.rstrip()[-1]
    return re.sub(r"\s{2,}", " ", out).strip()


def has_large_parked_vehicle(text: str) -> bool:
    """Return True if action/setting mentions a pickup, truck, tractor, or sedan prone to pan-induced duplication."""
    return bool(text and _LARGE_VEHICLE_RE.search(text))


_WIDE_TABLETOP_PAPER_MICRO_RE = re.compile(
    r"\b(?:slides?|aligns?|taps?|unfolds?|places?|lays?|smooths?|pushes?)\s+"
    r"(?:(?:a|an|the|his|her|their|[a-z0-9\-]+)\s+){0,6}"
    r"(?:agreement(?:\s+sheet)?|sheet(?:\s+of\s+paper)?|paper|notice|contract|document|page|form|envelope|folder|lease|"
    r"ledger|binder|notebook|journal|register|receipt|deposit\s+slip|slip)\b"
    r"[^.;]*?\b(?:beside|across|onto|atop|on|over)\s+"
    r"(?:the\s+|his\s+|her\s+|their\s+)?[^.;]*?\b(?:workbench|table|desk|counter|bench)\b"
    r"(?:\s+until\s+[^.;]+)?",
    re.I,
)


_HEAVY_CASE_SETDOWN_RE = re.compile(
    r"\b(?:lowers?|sets?(?:\s+down)?|places?|lays?|heaves?|lifts?)\s+"
    r"((?:the\s+|his\s+|her\s+|their\s+|a\s+|an\s+)(?:[a-z0-9\-]+\s+){0,5}"
    r"(?:cello\s+case|instrument\s+case|guitar\s+case|violin\s+case|tool\s+chest|wooden\s+chest|trunk|suitcase|hard\s+case))\b"
    r"(?:\s+[a-z\-]+)?\s+(?:onto|on|upon|atop|across)\s+"
    r"((?:the\s+|his\s+|her\s+)?(?:[a-z0-9\-]+\s+){0,3}(?:workbench|table|bench|counter|desk))\b[^.;]*",
    re.I,
)


def sanitize_heavy_case_bench_setdown(action_text: str, *, is_insert: bool = False) -> str:
    """Rewrite mid-shot lowering/lifting of bulky cases onto workbenches into steady post-placement stance (`SHOT_073_CH04`).

    When `T=0` `Image 1` already frames the heavy instrument case or chest on the workbench, asking the actor to
    lower or lift it onto the workbench mid-take triggers a ~2x scale jump-cut or duplicate morphed case.
    """
    if not action_text or is_insert or not _HEAVY_CASE_SETDOWN_RE.search(action_text):
        return action_text
    out = _HEAVY_CASE_SETDOWN_RE.sub(r"stands steady beside \1 resting on \2", action_text)
    return re.sub(r"\s{2,}", " ", out).strip()


def sanitize_wide_tabletop_micro_action(
    action_text: str,
    *,
    framing: str = "",
    is_insert: bool = False,
) -> str:
    """Prevent ~3x mid-shot punch-in jump cuts on Wide / Medium-Wide shots (`SHOT_047_CH03_v2_t1`).

    When `framing` is Wide (`Wide Shot`, `Medium Wide Shot`) and `action_summary` asks a full-body subject to
    `"slide a second clean agreement sheet neatly beside the non-renewal notice across the maple workbench"`,
    I2V generators jump-cut ~3x closer mid-clip to depict the millimeter paper alignment. Rewrites tabletop paper
    micro-placement into wide-readable upper-body gesture while preserving Medium / Close-up / Insert beats.
    """
    f_low = (framing or "").lower()
    if not action_text or is_insert or not any(
        k in f_low for k in ("wide", "over-the-shoulder", "ots", "two-shot", "two shot")
    ):
        return action_text
    if not _WIDE_TABLETOP_PAPER_MICRO_RE.search(action_text):
        return action_text
    out = _WIDE_TABLETOP_PAPER_MICRO_RE.sub(
        "gestures calmly toward the surface with steady composure",
        action_text,
    )
    return re.sub(r"\s{2,}", " ", out).strip()


_FACIAL_TEAR_LEAD_RE = re.compile(
    r"\b(?:a\s+single\s+tear|one\s+(?:quiet\s+)?tear|tears?)\s+"
    r"(?:tracks?|rolls?|slips?|slides?|courses?)\s+(?:quietly\s+|slowly\s+|silently\s+)?down\s+"
    r"[^,;]+?(?:cheek|face)\s+as\s+",
    re.I,
)
_EYE_WIPE_MICRO_RE = re.compile(
    r",\s*wiping\s+(?:the\s+corner\s+of\s+)?(?:his|her|their)\s+eyes?\s+with\s+[^,.;]+",
    re.I,
)


def sanitize_facial_micro_detail_for_wide_scale(
    action_text: str,
    *,
    framing: str = "",
    is_insert: bool = False,
) -> str:
    """Prevent 2x-5x mid-shot close-up jump cuts on Wide / Medium-Wide / OTS / Two-Shot setups (`SHOT_111_CH06`, `SHOT_116_CH06`).

    Describing millimeter facial details (`"A single tear tracks quietly down Esther's weathered cheek as she speaks..."`,
    `", wiping the corner of his eye with his cuff"`) on non-close framings forces I2V models to punch in 2x-5x closer
    mid-take. Preserves Close-up / Medium Close-up shots untouched.
    """
    f_low = (framing or "").lower()
    if not action_text or is_insert or "close" in f_low:
        return action_text
    if not any(k in f_low for k in ("wide", "over-the-shoulder", "ots", "two-shot", "two shot")):
        return action_text
    out = _FACIAL_TEAR_LEAD_RE.sub("", action_text).strip()
    if out != action_text.strip() and out:
        out = out[0].upper() + out[1:]
    out = _EYE_WIPE_MICRO_RE.sub(" with bowed head and quiet emotion", out)
    return re.sub(r"\s{2,}", " ", out).strip()


_SELF_DRIVING_VEHICLE_RE = re.compile(
    r"((?:[A-Z][A-Za-z\-]+'?s\s+|the\s+|his\s+|her\s+|their\s+)(?:[a-z\-]+\s+){0,3}"
    r"(?:pickup(?:\s+truck)?|truck|sedan|car|suv|station\s+wagon|van|rig))\s+"
    r"(?:rolls?|drives?|pulls?\s+(?:out|away)|cruises?|heads?|moves?|rumbles?)\s+"
    r"(?:steadily\s+|slowly\s+|quietly\s+|smoothly\s+)?"
    r"(?:out\b|away\b|off\b|toward\b|down\b|along\b|onto\b)",
    re.I,
)


def sanitize_pedestrian_ghost_vehicle_departure(
    action_text: str,
    *,
    in_frame_ids: Sequence[str],
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> str:
    """Prevent driverless 'ghost vehicle' departures when named characters are standing on foot in `in_frame` at `T=0`.

    Fixes `SHOT_160_CH07` (`in_frame = ['CHAR_EARL', 'CHAR_MICAH']`) where `KF` framed Earl and Micah standing on foot
    in the gravel lot while `action_summary` said `"Earl's faded blue pickup rolls steadily toward the pine-lined road"`,
    causing the empty pickup truck to drive away by itself while Earl and Micah stood watching on foot.
    """
    if not action_text or not in_frame_ids:
        return action_text
    in_list = [str(c).strip() for c in in_frame_ids if str(c).strip()]
    if not in_list or not _SELF_DRIVING_VEHICLE_RE.search(action_text):
        return action_text
    # Only rewrite if prose does NOT explicitly place the cast seated inside the cab/interior
    if re.search(r"\b(?:inside\s+the\s+cab|behind\s+the\s+wheel|in\s+the\s+driver'?s\s+seat|through\s+the\s+windshield)\b", action_text, re.I):
        return action_text

    names: list[str] = []
    if isinstance(char_map, Mapping):
        for cid in in_list[:2]:
            nm = str((char_map.get(cid) or {}).get("name") or "").strip()
            if nm:
                names.append(nm.split()[0])
    subj = " and ".join(names) if len(names) == 2 else (names[0] if names else "the characters")
    verb = "walk side by side at an unhurried pace toward" if len(in_list) >= 2 else "walks steadily toward"

    def _repl(m: re.Match[str]) -> str:
        veh = m.group(1).strip()
        return f"{subj} {verb} {veh} parked near"

    out = _SELF_DRIVING_VEHICLE_RE.sub(_repl, action_text, count=1)
    return re.sub(r"\s{2,}", " ", out).strip()


_TRAILING_BEFORE_WALK_RE = re.compile(
    r"\s+before\s+(?:walking|striding|heading|stepping|crossing|turning\s+to\s+walk)\b[^.;]*",
    re.I,
)
_PHANTOM_TAILGATE_LEAN_RE = re.compile(
    r"\bleans?\s+(?:forward\s+|back\s+)?(?:casually\s+|easily\s+|lightly\s+)?(?:off|against|on)\s+"
    r"(?:the\s+|his\s+|her\s+|their\s+)?(?:open\s+)?(?:tailgate(?:\s+rail)?|pickup\s+bed|truck\s+bed)\b",
    re.I,
)


def sanitize_trailing_before_walk_clause(action_text: str, *, has_exit: bool = False) -> str:
    """Strip trailing `before walking beside <Char>` 2nd-stage travel clauses on non-exit shots (`SHOT_128_CH05`).

    Prevents the video model from flipping 180 degrees behind characters' backs into a wall/curtain mid-take.
    """
    if not action_text or has_exit or not _TRAILING_BEFORE_WALK_RE.search(action_text):
        return action_text
    out = _TRAILING_BEFORE_WALK_RE.sub("", action_text).strip()
    if out and out[-1] not in ".!?" and action_text.rstrip()[-1:] in ".!?":
        out += action_text.rstrip()[-1]
    return re.sub(r"\s{2,}", " ", out).strip()


def sanitize_phantom_tailgate_lean(action_text: str) -> str:
    """Rewrite `leans forward casually off the tailgate rail` into grounded stance (`SHOT_154_CH07`).

    Prevents I2V generators from sliding a second phantom pickup tailgate into the foreground edge when the real
    pickup truck is parked in the background.
    """
    if not action_text or not _PHANTOM_TAILGATE_LEAN_RE.search(action_text):
        return action_text
    out = _PHANTOM_TAILGATE_LEAN_RE.sub("stands relaxed with easy posture", action_text)
    return re.sub(r"\s{2,}", " ", out).strip()


