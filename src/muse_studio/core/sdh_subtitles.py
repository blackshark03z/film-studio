"""SDH (Subtitles for the Deaf and Hard of Hearing) sidecar builder (``world_rules.sdh_v1``, default OFF).

Builds ``<master>.sdh.srt`` alongside the normal Netflix-spec ``.srt`` without altering
``DeliveryPackager.build_srt_entries`` output:
  * Speaker label ``[ANNA]`` or ``[ANNA, ON PHONE]`` only when the speaker is off screen
    or not the framed face (on-screen single speaker gets no label).
  * Story-relevant sound cues (``[door slams]``, ``[rain]``, etc.) only in dialogue-free gaps.
  * Music cues ``♪`` only where the score starts or stops (never when ``music_mode == "none"``).
  * Enforces ``<= 42`` chars/line, ``<= 2`` lines/cue, ``>= 0.20s`` cue duration, and a
    minimum inter-cue gap (`>= 85ms`, > 2 frames at 24 fps) with zero overlaps.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

FLAG = "sdh_v1"
MIN_CUE_DUR_S = 0.20
MIN_GAP_S = 0.085  # > 2 frames at 24 fps (83.33 ms) even after 1 ms SRT rounding
MIN_NON_DIALOGUE_GAP_S = 0.50
DEFAULT_NON_DIALOGUE_DUR_S = 1.20

_STRONG_CLAUSE_SPLIT_RE = re.compile(
    r"(?:[.;!?]+"
    r"|\b(?:but|yet|however|though|although|except(?:\s+for)?|save\s+for|apart\s+from|other\s+than)\b"
    r"|,\s*(?=(?:only|just)\b))",
    re.IGNORECASE,
)
_FINITE_SOUND_VERB = (
    r"\b(?:falls?|fell|falling|patters?|pattering|sounds?|sounding|blares?|blaring|"
    r"crashes?|crashing|howls?|howling|whistles?|whistling|gusts?|gusting|rushes?|rushing|"
    r"crackles?|crackling|ticks?|ticking|chirps?|chirping|sings?|singing|"
    r"honks?|honking|rumbles?|rumbling|wails?|wailing|rings?|ringing|slams?|slamming|opens?|closes?)\b"
)
# Regular past-tense verb (``creaked``, ``pattered``) that opens a fresh positive clause.
_PAST_CLAUSE_VERB = r"\b[a-z]{3,}ed\b"
_CLAUSE_SOUND_PREDICATE = (
    rf"(?:(?:a|an|the|steady|distant|heavy|soft|loud|faint|low|gentle|quiet)\s+)*"
    rf"[\w-]+(?:\s+(?:is|are|was|were))?\s+(?:{_FINITE_SOUND_VERB}|{_PAST_CLAUSE_VERB})"
)
_SUBORDINATE_BOUNDARY = (
    rf"(?:\b(?:while|when|as|before|after|until)\b"
    rf"|\band\b(?=\s+{_CLAUSE_SOUND_PREDICATE})"
    rf"|:(?=\s*{_CLAUSE_SOUND_PREDICATE}))"
)
_NEGATOR_HEAD = (
    r"\b(?:no|not|never|neither|without|none\s+of|lack\s+of|absence\s+of|"
    r"free\s+(?:of|from)|devoid\s+of|"
    r"(?:is|are|was|were|do|does|did|has|have|had)n['\u2019]t)\b"
)
_NEGATOR_CHECK_RE = re.compile(_NEGATOR_HEAD, re.IGNORECASE)
_SHORT_LIST_ITEM = rf"(?!\s*and\b)(?!\s*[\w-]*\s*{_FINITE_SOUND_VERB})\s*[\w-]+(?:\s+[\w-]+){{0,2}}"
_NEGATED_COMMA_LIST_RE = re.compile(
    rf"(?:{_NEGATOR_HEAD}(?:(?![.;!?,]|{_SUBORDINATE_BOUNDARY}).)+?"
    rf"(?:,{_SHORT_LIST_ITEM})*,\s*(?:or|nor|and\s+no)\b"
    rf"|\b(?:no|without)\s+(?:any\s+)?sounds?\s+of\s+[\w-]+,\s*(?!and\b)[A-Za-z-]+\s+(?:or|nor)\b)"
    rf"(?:(?![.;!?,]|{_SUBORDINATE_BOUNDARY}).)*",
    re.IGNORECASE,
)
_NEGATED_PHRASE_RE = re.compile(
    rf"{_NEGATOR_HEAD}(?:(?![.;!?,]|{_SUBORDINATE_BOUNDARY}).)*",
    re.IGNORECASE,
)
_SOUND_SUBJECT = (
    r"(?:rain(?:ing|fall|storm|drops)?|downpour|drizzl\w*|thunder(?:storm|clap)?|sirens?|alarms?|"
    r"wind|waves?|surf|fire|clock|ticking|crickets?|cicadas?|birds?|horns?|traffic|"
    r"footsteps?|knocking|tapping|clacking|ringing|buzzing|music|sound|noise)"
)
_STOPPED_SOUND_RE = re.compile(
    rf"\b(?:the\s+)?{_SOUND_SUBJECT}\s+(?:has\s+|have\s+|had\s+)?"
    r"(?:stopped|ceased|faded(?:\s+out|\s+away)?|died\s+down|ended)"
    r"(?=\s*(?:$|[.;!?,]|\b(?:and|or|but|yet|while|when|before|after|as|until|"
    r"outside|inside|overhead|completely|abruptly|suddenly|finally)\b"
    # ``nearby`` is an adverb only when it closes the clause; before a noun it is an adjective (transitive).
    r"|\bnearby\b(?=\s*(?:$|[.;!?,]|\b(?:and|or|but|yet|while|when|before|after|as|until)\b))))"
    r"|\b[\w-]+-free\b",
    re.IGNORECASE,
)

_CONTRACT_KV_RE = re.compile(r"(?:^|;)\s*(addressee|listener)\s*=\s*([^;]*)", re.IGNORECASE)
_CONTRACT_ARROW_RE = re.compile(r"^\s*([^;=]*?)\s*->\s*([^;]*)")
_PHONE_TEXT_RE = re.compile(
    r"\b(?:on\s+the\s+phone|over\s+the\s+(?:phone|speakerphone|telephone)|"
    r"through\s+the\s+(?:phone|speakerphone)|by\s+phone|phone\s+call|speakerphone)\b",
    re.IGNORECASE,
)
_PROMPT_PHONE_HEARD_RE = re.compile(
    r"Sound(?:\s+design)?:\s*[^\"\n]*?The voice from outside the frame comes through a phone speaker"
    r"|\[\d+(?:\.\d+)?-\d+(?:\.\d+)?s\]\s+[^.\"\n]+?\bspeaks to [^.\"\n]+? on the phone\.\s+"
    r"(?:In English|Speaking directly in English)",
    re.IGNORECASE,
)

# Story-relevant ambience patterns (generic room tone / HVAC beds are intentionally skipped).
_AMBIENCE_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?=.*\brain\w*\b)(?=.*\bthunder\w*\b)", re.IGNORECASE), "rain and thunder"),
    (re.compile(r"\b(?:rain(?:ing|fall|storm|drops)?|downpour|drizzl\w*)\b", re.IGNORECASE), "rain"),
    (re.compile(r"\bthunder(?:storm|clap)?\b", re.IGNORECASE), "thunder"),
    (re.compile(r"\bsirens?\b", re.IGNORECASE), "siren wailing"),
    (re.compile(r"\balarms?\b", re.IGNORECASE), "alarm blaring"),
    (re.compile(r"\b(?:howling\s+wind|wind\s+(?:howl|whistl|gust|rush)\w*)\b", re.IGNORECASE), "wind howling"),
    (re.compile(r"\b(?:ocean\s+waves|waves\s+crash\w*|surf)\b", re.IGNORECASE), "waves crashing"),
    (re.compile(r"\b(?:fire\s+crackl\w*|crackling\s+fire)\b", re.IGNORECASE), "fire crackling"),
    (re.compile(r"\b(?:clock\s+tick\w*|ticking\s+clock)\b", re.IGNORECASE), "clock ticking"),
    (re.compile(r"\b(?:crickets?|cicadas?)\b", re.IGNORECASE), "crickets chirping"),
    (re.compile(r"\bbirds?\s+(?:chirp|sing)\w*\b", re.IGNORECASE), "birds chirping"),
    (re.compile(r"\b(?:horns?\s+honk\w*|heavy\s+traffic)\b", re.IGNORECASE), "traffic rumbling"),
)

_FOLEY_BASE_LABELS: Dict[str, str] = {
    "badge_snatch": "badge snaps",
    "intercom_beep": "intercom beeps",
    "metal_clink": "metal clinks",
    "footsteps": "footsteps",
    "door_latch": "door latches",
    "paper_rustle": "papers rustle",
    "chair_shift": "chair scrapes",
    "gavel_strike": "gavel bangs",
    "phone_tap": "phone taps",
    "keyboard_type": "keyboard clacking",
    "cup_set": "glass clinks",
    "cloth_movement": "cloth rustles",
}

_SILENT_SCORE_MOODS = frozenset({"", "none", "silence", "silent", "off"})


def enabled(bible: Any) -> bool:
    """``world_rules.sdh_v1`` is JSON ``true`` (default OFF)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def format_srt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    total_ms = int(round(seconds * 1000.0))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def wrap_lines(text: str, max_chars: int = 42) -> List[str]:
    tokens = text.strip().split()
    if not tokens:
        return []
    lines: List[str] = []
    cur = ""
    for tok in tokens:
        while len(tok) > max_chars:
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(tok[:max_chars])
            tok = tok[max_chars:]
        if not cur:
            cur = tok
        elif len(cur) + 1 + len(tok) <= max_chars:
            cur = f"{cur} {tok}"
        else:
            lines.append(cur)
            cur = tok
    if cur:
        lines.append(cur)
    return lines


def _match_char_id(speaker_name: str, char_map: Optional[Mapping[str, Mapping[str, Any]]]) -> str:
    if not speaker_name or not char_map:
        return ""
    low = speaker_name.strip().lower()
    for cid, cinfo in char_map.items():
        if str(cid).strip().lower() == low:
            return str(cid).strip()
        cname = str((cinfo or {}).get("name") or "").strip().lower()
        if cname and (cname == low or cname.split()[0] == low):
            return str(cid).strip()
    return ""


def _strip_negated_sound_text(text: str) -> str:
    """Strip negated clauses and phrases (e.g. ``no sound of rain or thunder``) while keeping positive clauses."""
    raw = str(text or "")
    if not raw.strip():
        return ""
    if not (_NEGATOR_CHECK_RE.search(raw) or _STOPPED_SOUND_RE.search(raw)):
        return raw
    kept_clauses: List[str] = []
    for seg in _STRONG_CLAUSE_SPLIT_RE.split(raw):
        if not seg or not seg.strip():
            continue
        cleaned = _NEGATED_COMMA_LIST_RE.sub(" ", seg)
        cleaned = _NEGATED_PHRASE_RE.sub(" ", cleaned)
        cleaned = _STOPPED_SOUND_RE.sub(" ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,")
        if cleaned:
            kept_clauses.append(cleaned)
    return " ".join(kept_clauses)


def _extract_authored_addressee(item: Mapping[str, Any]) -> str:
    contract = item.get("contract")
    if isinstance(contract, Mapping):
        c_addr = contract.get("addressee")
        if isinstance(c_addr, str) and c_addr.strip():
            return c_addr.strip()
    addr = item.get("addressee")
    if isinstance(addr, str) and addr.strip():
        return addr.strip()
    if isinstance(contract, str) and contract.strip():
        kv = {k.lower(): v.strip() for k, v in _CONTRACT_KV_RE.findall(contract) if v.strip()}
        if kv.get("addressee"):
            return kv["addressee"]
        m = _CONTRACT_ARROW_RE.match(contract)
        if m and m.group(2).strip():
            return m.group(2).strip()
    return ""


def _contract_phone_mode(item: Mapping[str, Any]) -> bool:
    contract = item.get("contract")
    if isinstance(contract, Mapping):
        return bool(re.search(r"\b(?:phone|speakerphone|telephone)\b", str(contract.get("mode") or ""), re.IGNORECASE))
    if isinstance(contract, str) and contract.strip():
        segs = [
            seg for seg in contract.split(";")[1:]
            if not re.match(r"\s*(?:listener|gaze|prop\w*)\b", seg, re.IGNORECASE)
        ]
        if segs:
            return bool(re.search(r"\b(?:phone|speakerphone|telephone)\b", " ".join(segs), re.IGNORECASE))
    return False


def beat_phone_fields(beat: Mapping[str, Any]) -> Dict[str, Any]:
    """Extract minimal phone-route metadata from an authored beat for ``ScreenplayCompiler.compile_shots`` when ``sdh_v1`` is ON."""
    if not isinstance(beat, Mapping):
        return {}
    out: Dict[str, Any] = {}
    addr = _extract_authored_addressee(beat)
    addr_up = addr.upper()
    addr_is_phone = bool(addr_up == "PHONE" or addr_up.startswith("PHONE:") or _PHONE_TEXT_RE.search(addr))
    mode_is_phone = _contract_phone_mode(beat) or beat.get("on_phone") is True or beat.get("phone") is True
    if addr_is_phone:
        out["addressee"] = addr
    if mode_is_phone and not addr_up.startswith("PHONE:"):
        out["phone_route"] = True
    if str(beat.get("speaker_tag") or "").strip().upper() == "ON PHONE":
        out["speaker_tag"] = "ON PHONE"
    return out


def resolve_speaker_label(
    item: Mapping[str, Any],
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> str:
    """Return ``[SPEAKER]`` or ``[SPEAKER, ON PHONE]`` when off screen / not the framed face; ``""`` otherwise."""
    speaker = str(item.get("speaker") or "").strip()
    if not speaker:
        return ""

    addressee = _extract_authored_addressee(item)
    addr_up = addressee.upper()
    explicit_phone = bool(
        item.get("on_phone") is True
        or item.get("phone") is True
        or addr_up == "PHONE"
        or str(item.get("speaker_tag") or "").strip().upper() == "ON PHONE"
    )

    primary_cid = str(item.get("primary_character_id") or "").strip()
    speaker_cid = str(item.get("speaker_id") or "").strip() or _match_char_id(speaker, char_map)
    lip_vis = str(item.get("lip_visibility") or "").strip().lower()
    ots_shd_cid = str(item.get("ots_shoulder_cid") or "").strip()
    on_cam_lst = str(item.get("on_camera_listener") or "").strip()
    # Editorial & Continuity v5 off-lip dialogue coverage:
    # - `offscreen_speaker` (including Dirty OTS listener reaction where only blurred shoulder edge is near frame)
    #   and `distant_wide` (2-person wide/elevated geography where lips cannot identify which person speaks) ALWAYS
    #   emit `[SPEAKER]` even when `speaker_in_frame=True`.
    # - `back_of_speaker` / `ots_shoulder_cid` / `on_camera_listener` emit `[SPEAKER]` whenever `speaker_in_frame` is
    #   not explicitly True (preserving the v5 contract where an explicitly in-frame `back_of_speaker` OTS stays `""`).
    off_lip_unframed = bool(
        lip_vis in ("offscreen_speaker", "distant_wide")
        or (
            item.get("speaker_in_frame") is not True
            and (
                lip_vis == "back_of_speaker"
                or (ots_shd_cid and speaker_cid and ots_shd_cid == speaker_cid)
                or (on_cam_lst and speaker_cid and on_cam_lst != speaker_cid)
            )
        )
    )

    explicitly_framed = False
    # Explicit visibility flags take precedence over heuristic fields unless off-lip coverage hides the speaker's mouth.
    if (
        item.get("speaker_offscreen") is True
        or item.get("offscreen") is True
        or item.get("speaker_in_frame") is False
        or item.get("is_framed_speaker") is False
        or off_lip_unframed
    ):
        unframed = True
    elif (
        item.get("speaker_offscreen") is False
        or item.get("offscreen") is False
        or item.get("speaker_in_frame") is True
        or item.get("is_framed_speaker") is True
    ):
        unframed = False
        explicitly_framed = True
    else:
        unframed = False
        has_voice_cid = "voice_character_id" in item and item.get("voice_character_id") is not None
        voice_cid = str(item.get("voice_character_id") or "").strip()

        framed_char = str(item.get("framed_character") or "").strip()
        if framed_char and framed_char.lower() != speaker.lower():
            unframed = True
        elif has_voice_cid and (not primary_cid or voice_cid != primary_cid):
            # line_split_v1 listener shot: drawn face is primary_character_id, voice is off screen.
            unframed = True
        elif speaker_cid and primary_cid and speaker_cid != primary_cid:
            unframed = True
        elif (
            "characters_present" in item
            and isinstance(item.get("characters_present"), Sequence)
            and not isinstance(item.get("characters_present"), (str, bytes))
            and len(item.get("characters_present")) == 0
            and not primary_cid
        ):
            unframed = True

        blk = item.get("blocking")
        if not unframed and isinstance(blk, Mapping) and "in_frame" in blk:
            in_frame = [str(x).strip() for x in (blk.get("in_frame") or []) if str(x).strip()]
            target_cid = speaker_cid or voice_cid or primary_cid
            if not in_frame or (target_cid and target_cid not in in_frame):
                unframed = True
            elif target_cid and target_cid in in_frame:
                explicitly_framed = True

        role = str(item.get("shot_role") or "").strip().lower()
        cutaway = str(item.get("cutaway_type") or "").strip().lower()
        if not unframed and (
            role in ("insert", "cutaway", "establishing")
            or cutaway in ("prop_insert", "insert", "cutaway")
            or item.get("prop_at_rest") is True
        ):
            unframed = True

        if not unframed and str(item.get("audio_mode") or "").upper() == "HYBRID_VO" and not item.get("dialogue"):
            unframed = True

        if not unframed:
            cp = str(item.get("compiled_prompt") or "")
            if ", off screen, says verbatim:" in cp or "speaks from off screen" in cp:
                unframed = True
            elif primary_cid and (not speaker_cid or speaker_cid == primary_cid):
                explicitly_framed = True

    cp_full = str(item.get("compiled_prompt") or "")
    cp_meta = cp_full
    for dlg_val in (item.get("dialogue"), item.get("text")):
        if isinstance(dlg_val, str) and dlg_val:
            cp_meta = cp_meta.replace(f'"{dlg_val}"', '""')
    cp_meta = re.sub(r'"[^"]*"', '""', cp_meta)
    route_is_phone = bool(
        addr_up == "PHONE"
        or addr_up.startswith("PHONE:")
        or _PHONE_TEXT_RE.search(addressee)
        or item.get("phone_route") is True
        or _contract_phone_mode(item)
        or _PROMPT_PHONE_HEARD_RE.search(cp_meta)
    )

    phone_heard = (explicit_phone and not explicitly_framed) or (unframed and route_is_phone)
    up_name = re.sub(r"\s+", " ", speaker).upper()
    if phone_heard:
        return f"[{up_name}, ON PHONE]"
    if unframed:
        return f"[{up_name}]"
    return ""


def format_foley_label(kind_or_label: str, action_text: str = "") -> str:
    """Map an internal foley class or raw sound description to a bracketed ``[sound]`` SDH cue."""
    raw = str(kind_or_label or "").strip()
    if not raw:
        return ""
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner or not _strip_negated_sound_text(inner):
            return ""
        return f"[{inner}]"

    low_act = _strip_negated_sound_text(action_text or "").lower()
    if raw == "door_latch":
        if re.search(r"\bslam\w*\b", low_act):
            return "[door slams]"
        if re.search(r"\b(?:knock|bang)\w*\b", low_act):
            return "[knocking on door]"
        if re.search(r"\bcreak\w*\b", low_act):
            return "[door creaks]"
        if re.search(r"\bopen\w*\b", low_act):
            return "[door opens]"
        if re.search(r"\b(?:shut|clos)\w*\b", low_act):
            return "[door closes]"
        return "[door latches]"
    if raw == "metal_clink" and re.search(r"\bkeys?\b", low_act):
        return "[keys jingle]"
    if raw == "phone_tap":
        if re.search(r"\b(?:buzz|vibrat)\w*\b", low_act):
            return "[phone buzzes]"
        if re.search(r"\bring\w*\b", low_act):
            return "[phone rings]"
        return "[phone taps]"

    if raw in _FOLEY_BASE_LABELS:
        return f"[{_FOLEY_BASE_LABELS[raw]}]"
    if not _strip_negated_sound_text(raw):
        return ""
    return f"[{raw}]"


def extract_story_ambience_label(ambient_text: str) -> str:
    """Extract a concise bracketed environmental cue (e.g. ``[rain]``) from ``ambient_sound``, or ``""``."""
    cleaned = _strip_negated_sound_text(str(ambient_text or ""))
    if not cleaned:
        return ""
    for pat, label in _AMBIENCE_PATTERNS:
        if pat.search(cleaned):
            return f"[{label}]"
    return ""


def _build_dialogue_cues(
    timeline_shots: Sequence[Mapping[str, Any]],
    *,
    max_line_chars: int = 42,
    max_lines: int = 2,
    include_narration: bool = False,
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> List[Tuple[float, float, str]]:
    """Build timed SDH dialogue cues using speaker labels only when off screen or unframed."""
    raw_cues: List[Tuple[float, float, str]] = []
    for item in timeline_shots:
        raw_text = str(
            item.get("text") or item.get("dialogue") or (item.get("narration") if include_narration else "") or ""
        ).strip()
        if not raw_text:
            continue

        label = resolve_speaker_label(item, char_map=char_map)
        speaker_prefix = f"{label} " if label else ""
        tl_start = float(item.get("timeline_start_s", item.get("start_s", 0.0)))
        seg_dur = max(0.4, float(item.get("seg_dur_s", item.get("duration_s", 3.0))))
        trim_in = float(item.get("trim_in_s", 0.0))
        words = list(item.get("words") or [])
        src_tokens = raw_text.split()

        if words and src_tokens:
            n_w = len(words)
            n_t = len(src_tokens)
            timed_tokens: List[Tuple[str, float, float]] = []
            for ti, tok in enumerate(src_tokens):
                wi_st = min(n_w - 1, int(round(ti * (n_w - 1) / max(1, n_t - 1)))) if n_t > 1 else 0
                wi_en = min(n_w - 1, int(round((ti + 1) * n_w / n_t)) - 1) if n_t > 1 else (n_w - 1)
                wi_en = max(wi_st, wi_en)
                w_st_rel = max(0.0, min(seg_dur, float(words[wi_st].get("start", 0.0)) - trim_in))
                w_en_rel = max(
                    w_st_rel + 0.04,
                    min(seg_dur, float(words[wi_en].get("end", w_st_rel + 0.2)) - trim_in),
                )
                timed_tokens.append((tok, tl_start + w_st_rel, tl_start + w_en_rel))

            groups: List[Tuple[str, float, float]] = []
            cur_toks: List[str] = []
            cur_st = timed_tokens[0][1]
            cur_en = timed_tokens[0][2]
            first_group = True

            for tok, t_st, t_en in timed_tokens:
                pref = speaker_prefix if first_group else ""
                cand_text = pref + (" ".join(cur_toks + [tok]))
                cand_lines = wrap_lines(cand_text, max_chars=max_line_chars)
                pause_gap = (t_st - cur_en) if cur_toks else 0.0
                punct_break = bool(cur_toks and cur_toks[-1].endswith((".", "!", "?", ";")) and pause_gap >= 0.45)

                if cur_toks and (len(cand_lines) > max_lines or punct_break):
                    grp_text = (speaker_prefix if first_group else "") + " ".join(cur_toks)
                    groups.append((grp_text, cur_st, cur_en))
                    first_group = False
                    cur_toks = [tok]
                    cur_st = t_st
                    cur_en = t_en
                else:
                    if not cur_toks:
                        cur_st = t_st
                    cur_toks.append(tok)
                    cur_en = max(cur_en, t_en)

            if cur_toks:
                grp_text = (speaker_prefix if first_group else "") + " ".join(cur_toks)
                groups.append((grp_text, cur_st, cur_en))
        else:
            ut_st = tl_start + 0.15
            ut_en = tl_start + max(0.8, seg_dur - 0.15)
            if ut_en <= ut_st:
                ut_st = tl_start
                ut_en = tl_start + seg_dur

            chunks_text: List[str] = []
            cur_toks = []
            first_group = True
            for tok in src_tokens:
                pref = speaker_prefix if first_group else ""
                cand = pref + " ".join(cur_toks + [tok])
                if cur_toks and len(wrap_lines(cand, max_chars=max_line_chars)) > max_lines:
                    chunks_text.append((speaker_prefix if first_group else "") + " ".join(cur_toks))
                    first_group = False
                    cur_toks = [tok]
                else:
                    cur_toks.append(tok)
            if cur_toks:
                chunks_text.append((speaker_prefix if first_group else "") + " ".join(cur_toks))

            total_chars = max(1, sum(len(c) for c in chunks_text))
            span = max(0.2, ut_en - ut_st)
            cursor = ut_st
            groups = []
            for ci, c_txt in enumerate(chunks_text):
                c_dur = span * (len(c_txt) / total_chars)
                c_end = ut_en if ci == len(chunks_text) - 1 else (cursor + c_dur)
                groups.append((c_txt, cursor, c_end))
                cursor = c_end

        for grp_text, g_st, g_en in groups:
            if wrap_lines(grp_text, max_chars=max_line_chars)[:max_lines]:
                st = max(0.0, float(g_st))
                en = max(st + MIN_CUE_DUR_S, float(g_en))
                raw_cues.append((st, en, grp_text))

    # Normalize dialogue cues to be strictly non-overlapping with >= MIN_GAP_S gap.
    raw_cues.sort(key=lambda c: (c[0], c[1]))
    normalized: List[Tuple[float, float, str]] = []
    for st, en, txt in raw_cues:
        if normalized:
            prev_st, prev_en, prev_txt = normalized[-1]
            if st < prev_en + MIN_GAP_S:
                # Prefer trimming trailing tail of previous cue down to MIN_CUE_DUR_S before shifting current start.
                trimmed_prev_en = max(prev_st + MIN_CUE_DUR_S, st - MIN_GAP_S)
                if trimmed_prev_en < prev_en:
                    normalized[-1] = (prev_st, trimmed_prev_en, prev_txt)
                    prev_en = trimmed_prev_en
                if st < prev_en + MIN_GAP_S:
                    st = prev_en + MIN_GAP_S
                    en = max(st + MIN_CUE_DUR_S, en)
        normalized.append((st, en, txt))
    return normalized


def _free_subintervals(
    win_st: float,
    win_en: float,
    occupied: Sequence[Tuple[float, float]],
    min_gap_s: float,
) -> List[Tuple[float, float]]:
    """Return free intervals inside ``[win_st, win_en]`` maintaining ``min_gap_s`` from every occupied interval."""
    cur_st = max(0.0, float(win_st))
    win_en = float(win_en)
    if win_en <= cur_st:
        return []
    free: List[Tuple[float, float]] = []
    for occ_st, occ_en in sorted(occupied):
        blk_st = occ_st - min_gap_s
        blk_en = occ_en + min_gap_s
        if blk_en <= cur_st:
            continue
        if blk_st >= win_en:
            break
        if blk_st > cur_st:
            free.append((cur_st, min(win_en, blk_st)))
        cur_st = max(cur_st, blk_en)
        if cur_st >= win_en:
            break
    if cur_st < win_en:
        free.append((cur_st, win_en))
    return [(a, b) for a, b in free if b - a >= MIN_NON_DIALOGUE_GAP_S]


def _extract_music_candidates(
    score_segments: Sequence[Union[Tuple[float, float, str], Mapping[str, Any]]],
    music_mode: str,
    timeline_end_s: float,
) -> List[Tuple[float, float, str]]:
    """Emit ``♪`` candidate windows ONLY where the score starts or stops."""
    mode = str(music_mode or "none").strip().lower()
    if mode in ("", "none", "off"):
        return []

    if mode == "bgm_file":
        # Continuous BGM file loops across the entire master regardless of per-shot mood / silence entries.
        if timeline_end_s < MIN_NON_DIALOGUE_GAP_S:
            return []
        return [(0.0, min(timeline_end_s, 2.0), "♪ [music starts]")]

    parsed: List[Tuple[float, float, str]] = []
    for seg in score_segments:
        if isinstance(seg, Mapping):
            st = float(seg.get("start_s", 0.0))
            if "end_s" in seg:
                en = float(seg["end_s"])
            else:
                en = st + float(seg.get("duration_s", seg.get("dur_s", 0.0)))
            mood = str(seg.get("mood") or "").strip().lower()
        else:
            st, dur, mood_raw = seg
            st = float(st)
            en = st + float(dur)
            mood = str(mood_raw or "").strip().lower()
        if en > st:
            parsed.append((st, en, mood))

    if not parsed:
        return []
    parsed.sort(key=lambda x: (x[0], x[1]))
    total_end = max(timeline_end_s, max(en for _, en, _ in parsed))

    # Merge contiguous active (non-silence) score segments so internal mood changes never emit ♪.
    active_spans: List[Tuple[float, float]] = []
    has_silent_segment = False
    for st, en, mood in parsed:
        if mood in _SILENT_SCORE_MOODS:
            has_silent_segment = True
            continue
        if active_spans and st <= active_spans[-1][1] + 0.15:
            active_spans[-1] = (active_spans[-1][0], max(active_spans[-1][1], en))
        else:
            active_spans.append((st, en))

    cands: List[Tuple[float, float, str]] = []
    for idx, (sp_st, sp_en) in enumerate(active_spans):
        start_win_en = min(sp_en, sp_st + 2.0)
        if start_win_en - sp_st >= MIN_NON_DIALOGUE_GAP_S:
            cands.append((sp_st, start_win_en, "♪ [music starts]"))

        # Emit stop cue only when the score actually stops before the film ends (or enters a silent span).
        next_sp_st = active_spans[idx + 1][0] if idx + 1 < len(active_spans) else total_end
        stops_before_end = (sp_en < total_end - 0.35) or (has_silent_segment and sp_en < next_sp_st - 0.25)
        if stops_before_end:
            stop_win_st = max(sp_st, sp_en - 0.10)
            stop_win_en = min(next_sp_st, sp_en + 1.80)
            if stop_win_en - stop_win_st >= MIN_NON_DIALOGUE_GAP_S:
                cands.append((stop_win_st, stop_win_en, "♪ [music stops]"))
    return cands


def build_sdh_entries(
    timeline_shots: Sequence[Mapping[str, Any]],
    *,
    max_line_chars: int = 42,
    max_lines: int = 2,
    include_narration: bool = False,
    min_gap_s: float = MIN_GAP_S,
    sound_cues: Optional[Sequence[Any]] = None,
    ambience_segments: Sequence[Tuple[float, float, str]] = (),
    location_ambience: Optional[Mapping[str, str]] = None,
    score_segments: Sequence[Union[Tuple[float, float, str], Mapping[str, Any]]] = (),
    music_mode: str = "none",
    total_duration_s: Optional[float] = None,
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
    detect_shot_foley: bool = True,
) -> List[str]:
    """Build Netflix-spec SDH ``.sdh.srt`` blocks without altering ``DeliveryPackager.build_srt_entries``."""
    try:
        from .cinema_audio_engine import CinemaAudioEngine
    except ImportError:  # pragma: no cover - legacy flat import path
        from core.cinema_audio_engine import CinemaAudioEngine

    dialogue_cues = _build_dialogue_cues(
        timeline_shots,
        max_line_chars=max_line_chars,
        max_lines=max_lines,
        include_narration=include_narration,
        char_map=char_map,
    )

    shot_windows: List[Tuple[float, float, Mapping[str, Any]]] = []
    max_shot_end = 0.0
    for sh in timeline_shots:
        st = float(sh.get("timeline_start_s", sh.get("start_s", 0.0)))
        dur = max(0.0, float(sh.get("seg_dur_s", sh.get("duration_s", 3.0))))
        en = st + dur
        max_shot_end = max(max_shot_end, en)
        shot_windows.append((st, en, sh))

    timeline_end = float(total_duration_s) if total_duration_s is not None else max_shot_end
    if dialogue_cues:
        timeline_end = max(timeline_end, dialogue_cues[-1][1])
    timeline_end = max(timeline_end, 1.0)

    def _action_at(t_s: float) -> str:
        for st, en, sh in shot_windows:
            if st - 0.05 <= t_s <= en + 0.05:
                return str(sh.get("action_summary") or "")
        return ""

    # Occupied intervals begin with all dialogue cues; dialogue always wins over sound/music cues.
    dialogue_intervals: List[Tuple[float, float]] = [(st, en) for st, en, _ in dialogue_cues]
    occupied: List[Tuple[float, float]] = list(dialogue_intervals)
    extra_cues: List[Tuple[float, float, str]] = []

    def _overlaps_dialogue(t_st: float, t_en: float) -> bool:
        for d_st, d_en in dialogue_intervals:
            if t_st < d_en + min_gap_s and t_en > d_st - min_gap_s:
                return True
        return False

    # 1. Music cues (♪ only where score starts or stops).
    for win_st, win_en, m_label in _extract_music_candidates(score_segments, music_mode, timeline_end):
        free_list = _free_subintervals(win_st, win_en, occupied, min_gap_s)
        if not free_list:
            continue
        f_st, f_en = free_list[0]
        c_en = min(f_en, max(f_st + MIN_NON_DIALOGUE_GAP_S, min(f_st + DEFAULT_NON_DIALOGUE_DUR_S, f_en)))
        occupied.append((f_st, c_en))
        extra_cues.append((f_st, c_en, m_label))

    def _is_negated_foley_kind(kind: str, act_raw: str) -> bool:
        k = str(kind or "").strip()
        if k not in _FOLEY_BASE_LABELS or not act_raw.strip():
            return False
        if k not in CinemaAudioEngine.foley_kinds_for_text(act_raw):
            return False
        return k not in CinemaAudioEngine.foley_kinds_for_text(_strip_negated_sound_text(act_raw))

    # 2. Point & span sound cues from explicit `sound_cues`, shot `sound_cues`, or shot foley.
    point_or_span_sounds: List[Tuple[float, Optional[float], str]] = []
    if sound_cues is not None:
        for ev in sound_cues:
            if isinstance(ev, Mapping):
                st = float(ev.get("start_s", ev.get("time_s", ev.get("t", 0.0))))
                en_opt = float(ev["end_s"]) if "end_s" in ev and ev["end_s"] is not None else None
                raw_k = str(ev.get("label") or ev.get("kind") or ev.get("text") or "")
                act_here = _action_at(st)
                if _is_negated_foley_kind(raw_k, act_here):
                    continue
                lbl = format_foley_label(raw_k, act_here)
                if lbl:
                    point_or_span_sounds.append((st, en_opt, lbl))
            elif isinstance(ev, (tuple, list)):
                if len(ev) == 2:
                    t_ev = float(ev[0])
                    raw_k = str(ev[1])
                    act_here = _action_at(t_ev)
                    if _is_negated_foley_kind(raw_k, act_here):
                        continue
                    lbl = format_foley_label(raw_k, act_here)
                    if lbl:
                        point_or_span_sounds.append((t_ev, None, lbl))
                elif len(ev) >= 3:
                    st, en = float(ev[0]), float(ev[1])
                    raw_k = str(ev[2])
                    act_here = _action_at(st)
                    if _is_negated_foley_kind(raw_k, act_here):
                        continue
                    lbl = format_foley_label(raw_k, act_here)
                    if lbl:
                        point_or_span_sounds.append((st, en, lbl))
    elif detect_shot_foley:
        for st, en, sh in shot_windows:
            act_pos = _strip_negated_sound_text(str(sh.get("action_summary") or ""))
            if act_pos:
                for t_ev, kind in CinemaAudioEngine.detect_foley_events(act_pos, start_s=st, duration_s=max(0.4, en - st)):
                    lbl = format_foley_label(kind, act_pos)
                    if lbl:
                        point_or_span_sounds.append((t_ev, None, lbl))

    for st, en, sh in shot_windows:
        for sc in sh.get("sound_cues") or ():
            if isinstance(sc, str):
                lbl = format_foley_label(sc, str(sh.get("action_summary") or ""))
                if lbl:
                    point_or_span_sounds.append((st, en, lbl))
            elif isinstance(sc, Mapping):
                c_st = float(sc.get("start_s", sc.get("time_s", st)))
                c_en = float(sc["end_s"]) if "end_s" in sc and sc["end_s"] is not None else None
                lbl = format_foley_label(str(sc.get("label") or sc.get("kind") or ""), str(sh.get("action_summary") or ""))
                if lbl:
                    point_or_span_sounds.append((c_st, c_en, lbl))

    for s_st, s_en, lbl in point_or_span_sounds:
        if s_en is None:
            # Point sound event: if spoken dialogue is happening over `s_st`, never emit a sound cue.
            if _overlaps_dialogue(s_st, s_st):
                continue
            win_st = max(0.0, s_st - 0.15)
            win_en = min(timeline_end, max(s_st + 1.40, win_st + MIN_NON_DIALOGUE_GAP_S))
            free_list = _free_subintervals(win_st, win_en, occupied, min_gap_s)
            chosen = next(((a, b) for a, b in free_list if a <= s_st <= b), None)
            if chosen is None and free_list:
                chosen = free_list[0]
            if chosen is None:
                continue
            a, b = chosen
            c_st = max(a, min(s_st, b - MIN_NON_DIALOGUE_GAP_S))
            c_en = min(b, max(c_st + MIN_NON_DIALOGUE_GAP_S, min(c_st + DEFAULT_NON_DIALOGUE_DUR_S, b)))
            occupied.append((c_st, c_en))
            extra_cues.append((c_st, c_en, lbl))
        else:
            free_list = _free_subintervals(s_st, min(timeline_end, s_en), occupied, min_gap_s)
            if not free_list:
                continue
            a, b = free_list[0]
            c_en = min(b, max(a + MIN_NON_DIALOGUE_GAP_S, min(a + DEFAULT_NON_DIALOGUE_DUR_S, b)))
            occupied.append((a, c_en))
            extra_cues.append((a, c_en, lbl))

    # 3. Story-relevant environmental cues (`[rain]`, `[thunder]`, etc.) once per contiguous ambience run, gap-only.
    amb_runs: List[Tuple[float, float, str]] = []
    if ambience_segments and location_ambience:
        for seg_st, seg_dur, loc_id in ambience_segments:
            lbl = extract_story_ambience_label(location_ambience.get(str(loc_id), ""))
            if not lbl or seg_dur <= 0:
                continue
            seg_en = float(seg_st) + float(seg_dur)
            if amb_runs and amb_runs[-1][2] == lbl and float(seg_st) <= amb_runs[-1][1] + 0.25:
                amb_runs[-1] = (amb_runs[-1][0], max(amb_runs[-1][1], seg_en), lbl)
            else:
                amb_runs.append((float(seg_st), seg_en, lbl))
    for st, en, sh in shot_windows:
        shot_amb = str(sh.get("ambient_sound") or "")
        if shot_amb:
            lbl = extract_story_ambience_label(shot_amb)
            if lbl:
                if amb_runs and amb_runs[-1][2] == lbl and st <= amb_runs[-1][1] + 0.25:
                    amb_runs[-1] = (amb_runs[-1][0], max(amb_runs[-1][1], en), lbl)
                else:
                    amb_runs.append((st, en, lbl))

    for r_st, r_en, lbl in amb_runs:
        free_list = _free_subintervals(r_st, min(timeline_end, r_en), occupied, min_gap_s)
        if not free_list:
            continue
        a, b = free_list[0]
        c_en = min(b, max(a + MIN_NON_DIALOGUE_GAP_S, min(a + DEFAULT_NON_DIALOGUE_DUR_S, b)))
        occupied.append((a, c_en))
        extra_cues.append((a, c_en, lbl))

    all_cues = list(dialogue_cues) + extra_cues
    all_cues.sort(key=lambda c: (c[0], c[1]))

    srt_blocks: List[str] = []
    cue_idx = 1
    prev_end = -1.0
    for st, en, txt in all_cues:
        lines = wrap_lines(txt, max_chars=max_line_chars)[:max_lines]
        if not lines:
            continue
        if prev_end >= 0.0 and st < prev_end + min_gap_s:
            st = prev_end + min_gap_s
        en = max(st + MIN_CUE_DUR_S, en)
        st_srt = format_srt_time(st)
        en_srt = format_srt_time(en)
        srt_blocks.append(f"{cue_idx}\n{st_srt} --> {en_srt}\n" + "\n".join(lines) + "\n")
        prev_end = en
        cue_idx += 1

    return srt_blocks
