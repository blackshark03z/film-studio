"""
Screenplay & Story Bible Compiler (Khâu 1 -> Khâu 3)
Biên dịch Story Bible + Beats (hoặc SRT) thành `shots_manifest.json` và `shots_manifest.csv` chuẩn 5-Aspect:
- Khóa duy nhất anchor từng nhân vật (cấm 2 vai dùng chung 1 ảnh mỏ neo).
- Bảo toàn 100% mô tả nhân vật (`look_verbatim`), bối cảnh (`loc_desc` + `set_facts`), và trạng thái đạo cụ (`props_ledger`).
- Hỗ trợ 2 chế độ âm lời: `native_drama` (mặc định: 100% Live-Action, chuyển beat dẫn chuyện thành cảnh hành động gọn 3.0-3.8s + thẻ địa điểm) và `hybrid_narrated` (sinh VO qua Edge-TTS cho beat dẫn chuyện).
- Bảo toàn trục 180° và khóa giải phẫu bàn tay (loại bỏ hành động ngón tay rủi ro).
"""

import csv
import hashlib
import json
import math
import unicodedata
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from studio_face.characters import anchor_reference_path, extras_last, is_extra   # neutral package (import boundary)
from studio_face import readable_insert as _readable_insert

try:
    from . import dialogue_budget as _budget
    from .staging import plan_staging
    from .film_ledger_lock import film_ledger_lock
    from . import kf_staging
    from . import gap_g1 as _g1
    from . import causal_state as _causal
    from . import location_graph as _lgraph
    from . import persona as _persona
    from . import ambience_lint as _ambience
    from . import keyframe_bindings as _kfb
    from .design_check import WaveInFlightError, outstanding_wave_conflicts, resolve_paths
except ImportError:
    from core import dialogue_budget as _budget
    from core.staging import plan_staging
    from core.film_ledger_lock import film_ledger_lock
    from core import kf_staging
    from core import gap_g1 as _g1
    from core import causal_state as _causal
    from core import location_graph as _lgraph
    from core import persona as _persona
    from core import ambience_lint as _ambience
    from core import keyframe_bindings as _kfb
    from core.design_check import WaveInFlightError, outstanding_wave_conflicts, resolve_paths


class StoryBibleError(ValueError):
    pass


class ReferenceFileNameError(ValueError):
    """A reference image has a non-ASCII file name (Muse answers HTTP 400 to such an upload)."""


# Prompt styles. "default" is arm A of the prompt-skill trial and must never change; "sixpart" is arm B (opt-in).
PROMPT_STYLE_DEFAULT = "default"
PROMPT_STYLE_SIXPART = "sixpart"
PROMPT_STYLES = (PROMPT_STYLE_DEFAULT, PROMPT_STYLE_SIXPART)
SIXPART_LABELS = ("Characters", "Scene", "Timeline", "Camera", "Sound", "Restrictions")
# The trial plan names no length limit. Guard rails measured on the golden fixture (default prompts are 1.3-2.0k
# characters): the six-part prompt may add its reference-scope, identity-lock and failure-negative lines, no more.
SIXPART_MAX_EXTRA_CHARS = 700
SIXPART_MAX_CHARS = 2800


class ScreenplayCompiler:
    """Biên dịch kịch bản chuẩn hóa điện ảnh 5-Aspect Taxonomy cho Muse."""

    HAZARDOUS_FINGER_REPLACEMENTS = (
        (r"\btap(?:s|ping)?\s+(?:the\s+|on\s+)?screen\b", "holds the smartphone steadily in palm"),
        (r"\btype(?:s|ing)?\s+(?:on\s+)?(?:the\s+)?keyboard\b", "rests hands steadily at the console"),
        (r"\bflick(?:s|ing)?\s+fingers?\b", "gestures calmly with open palm"),
        (r"\bintertwined\s+fingers\b", "hands resting naturally side by side"),
    )

    HAND_KEYWORDS = (
        "hand", "finger", "phone", "smartphone", "cellphone", "telephone", "badge", "clipboard", "tablet", "lever",
        "throttle", "hold", "grip", "snatch", "intercom", "touch", "pocket",
    )
    # Opening states that keep the hands hidden must not turn on the "both hands visible" guard.
    HANDS_HIDDEN_RE = re.compile(
        r"\bhands?\b[^.]*\b(hidden|out of (?:frame|view|sight)|not visible|tucked|"
        r"in (?:his|her|their) pockets|behind (?:his|her|their) back)\b"
        r"|\b(hides|hidden|tucks|tucked)\b[^.]*\bhands?\b",
        re.I,
    )
    HAND_GUARD = "Both hands clearly visible with five distinct fingers each, no extra fingers, no fused digits."
    _CARRY_CLUTCH_RE = re.compile(
        r"\b(?:hug(?:s|ged|ging)?|clutch(?:es|ed|ing)?|carr(?:y|ies|ied|ying)|cradl(?:es?|ed|ing)|"
        r"clasp(?:s|ed|ing)?|grasps?|grasped|grasping|wraps?\s+arms|arms\s+(?:crossed|folded|around))\b",
        re.I,
    )
    CARRY_PROP_GUARD = (
        "Arms and hands maintain steady continuous hold on carried items and layered garments "
        "from start to finish, with zero abrupt arm drops or vanishing props."
    )

    LEGACY_PROP_SYNONYMS = {
        "badge": ("badge", "credential", "card"),
        "intercom": ("intercom", "pa", "handset"),
        "phone": ("phone", "smartphone", "cellphone", "call"),
        "throttle": ("throttle", "thrust", "takeoff"),
    }

    PROP_STOPWORDS = {
        "prop", "props", "the", "and", "for", "with", "from", "into",
        "that", "this", "his", "her", "its", "item",
        # Generic material/color/institutional adjectives that cause cross-prop contamination on macro inserts
        "county", "municipal", "official", "brass", "steel", "metal", "plastic",
        "paper", "wooden", "wood", "oak", "dark", "pale", "black", "green",
        "yellow", "pink", "blue", "red", "white", "grey", "gray", "open",
        "closed", "plain", "worn", "old", "new", "small", "large", "antique",
        "tarnished", "scratched", "intake", "office", "clerk", "desk", "field",
        "house", "sealed", "numbered", "flat", "wet", "damp", "copy", "duplicate",
    }

    MUST_SHOW_STOPWORDS = {
        "the", "and", "for", "with", "from", "into", "that", "this",
        "his", "her", "its", "shot", "scene", "show", "cảnh", "chi",
        "tiết", "của", "trong", "trên",
    }

    DEFAULT_AMBIENT_BY_LOC = {
        "LOC_JETBRIDGE_B14": "quiet enclosed airport jetbridge corridor ventilation hum",
        "LOC_AIRCRAFT_GALLEY": "quiet commercial airplane cabin ventilation hum",
        "LOC_COCKPIT_737": "subtle Boeing 737 cockpit avionics cooling fan hum",
        "LOC_GATE_CONCOURSE": "distant muted airport terminal concourse ambient murmur",
    }

    @staticmethod
    def _sha256_file(path: Path) -> Optional[str]:
        if not path.exists() or not path.is_file():
            return None
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
        return h.hexdigest()

    # wording_lint_v1 (default OFF): phrases the video model renders as blood-like blotches (AP1 S518, S511-S514)
    TEARS_WORDING = "eyes glistening with tears, skin clean and unmarked"
    _BLOOD_LOOK_RE = re.compile(
        r"\b(?:(?:red|blood[- ]?red|bloodshot)(?:[- ](?:rimmed|veined|streaked))?\s+eyes"
        r"|eyes\s+(?:(?:are|were|turn(?:s|ed)?|go(?:es)?|went)\s+)?(?:red|bloodshot|blood[- ]?red)(?:[- ](?:rimmed|veined))?)\b",
        re.IGNORECASE,
    )

    @classmethod
    def lint_wording(cls, text: str) -> str:
        """Rewrites "red eyes" style wording to the tears phrase (wording_lint_v1)."""
        return cls._BLOOD_LOOK_RE.sub(cls.TEARS_WORDING, text or "")

    @classmethod
    def sanitize_hand_action(cls, text: str) -> str:
        out = text or ""
        for pat, repl in cls.HAZARDOUS_FINGER_REPLACEMENTS:
            out = re.sub(pat, repl, out, flags=re.IGNORECASE)
        return out

    # Planning rate for native dialogue (shared word budget, see dialogue_budget.py).
    SPEECH_WORDS_PER_S = _budget.SPEECH_WORDS_PER_S
    SENTENCE_PAUSE_S = _budget.SENTENCE_PAUSE_S
    SPEECH_START_S = _budget.SPEECH_START_S
    SPEECH_TAIL_S = _budget.SPEECH_TAIL_S

    _QUOTE_CHARS = "\"\u201c\u201d"
    _SPEECH_VERB_RE = re.compile(r"\b(?:said|says|say|asked|asks|ask|replied|replies|whispered|whispers|shouted|shouts|"
                                 r"called|calls|added|adds|muttered|mutters|told|tells|answered|answers|cried|cries|"
                                 r"continued|continues|went on|murmured|murmurs|snapped|snaps|yelled|yells)\b", re.I)

    @classmethod
    def speech_only(cls, dialogue: str) -> str:
        """dialogue_speech_only_v1 (ship1 D63): the words a character SAYS in a beat's dialogue field. A field copied
        from prose keeps its quote marks and attribution (`"I know what I made you promise," she said, "and I know
        why.`): the model then speaks "she said" and the line check scores that take 0 % WER while the correct take
        fails. With quote marks present, only the quoted parts are kept (a quote left open at either end of the field
        runs to that end: a line split across shots); with none, the field is returned as is."""
        text = str(dialogue or "").strip()
        marks = [i for i, ch in enumerate(text) if ch in cls._QUOTE_CHARS]
        if not marks:
            return text
        parts: List[str] = []
        first = text[marks[0]]
        # ship2 S2-D2: one straight quote that OPENS a line split over cues after a prose lead-in ending in "," or
        # ":" ('Then, "Your daddy kept this land with his back.'): the line is everything after the mark.
        if (len(marks) == 1 and first == '"' and text[:marks[0]].rstrip().endswith((",", ":"))
                and text[marks[0] + 1:marks[0] + 2].isalpha()):
            return re.sub(r"\s+", " ", text[marks[0] + 1:]).strip()
        # a field that starts inside a quote (closing mark first: "...that.\"" or an odd count opening at the end)
        opens_inside = first == "\u201d" or (first == '"' and len(marks) % 2 == 1 and text[:marks[0]].strip() != ""
                                                 and not text.startswith('"'))
        bounds = ([0] if opens_inside else []) + [m + 1 if k % 2 == (1 if opens_inside else 0) else m
                                                    for k, m in enumerate(marks)]
        if len(bounds) % 2 == 1:
            bounds.append(len(text))
        # D71: one quote closing the field after a prose lead-in ending in "," or ":" ("Then, \"...\"",
        # "He sat ... and asked, \"...\"") is the line; the lead-in is narration of any length.
        if (not opens_inside and len(marks) == 2 and not text[marks[1] + 1:].strip(" .!?")
                and text[:marks[0]].rstrip().endswith((",", ":"))):
            return re.sub(r"\s+", " ", text[marks[0] + 1:marks[1]]).strip()
        outside =[text[e:s] for e, s in zip([0] + bounds[1::2], bounds[0::2] + [len(text)])]
        for gap in outside:   # text outside the quotes must be an attribution ("she said,"), else keep the field
            words = re.findall(r"[A-Za-z']+", gap)
            if words and (len(words) > 6 or not cls._SPEECH_VERB_RE.search(gap)):
                return text
        for s, e in zip(bounds[0::2], bounds[1::2]):
            seg = text[s:e].strip()
            if seg:
                parts.append(seg)
        out = " ".join(parts)
        out = re.sub(r"\s+", " ", out).strip()
        return re.sub(r",\s*$", ".", out) if out else ""

    _REPEAT_WORD_RE = re.compile(r"\b([^\W\d_][\w']*)(\s+)\1(?![\w'])", re.I)

    @classmethod
    def collapse_repeated_words(cls, text: str) -> Tuple[str, List[str]]:
        """dialogue_speech_only_v1 (ship2 D66): an exact immediately repeated word in a spoken line ("And if if this
        farm boy") is a source-script typo, collapsed to one (first spelling kept). Tokens must be equal ignoring case
        and separated by whitespace only: "no, no" stays. Returns (text, ["if if", ...] one entry per collapse)."""
        changes: List[str] = []

        def _one(m: "re.Match[str]") -> str:
            changes.append(f"{m.group(1)} {m.group(1)}".lower())
            return m.group(1)

        out = text
        while True:
            new = cls._REPEAT_WORD_RE.sub(_one, out)
            if new == out:
                return out, changes
            out = new

    @classmethod
    def estimate_dialogue_timing(cls, dialogue: str, clip_s: float = 10.0) -> Dict[str, Any]:
        """Estimate spoken length so the prompt window and the fit check follow the actual line."""
        words = 0
        # NFC + straight apostrophes, so curly apostrophes and decomposed (NFD) accents time like their plain forms.
        text = unicodedata.normalize("NFC", dialogue or "").replace("\u2019", "'").replace("\u2018", "'")
        # Unicode letters (plus any leftover combining marks), so accented words count as one word each.
        letter = r"(?:[^\W_]|[\u0300-\u036f])"
        for token in re.findall(rf"\d+(?:[.,]\d+)*|{letter}+(?:'{letter}+)*", text):
            digits = re.sub(r"\D", "", token)
            # A number like 1128 or 1,128 is read as several words ("eleven twenty-eight").
            is_number = bool(re.fullmatch(r"\d+(?:[.,]\d+)*", token))
            words += max(1, math.ceil(len(digits) / 2)) if is_number else 1
        # Terminal punctuation followed by space or end, so the "." in "1.5" is not a sentence pause.
        sentences = len([s for s in re.split(r"[.!?]+(?=\s|$)", text) if s.strip()])
        est = round(words / cls.SPEECH_WORDS_PER_S + cls.SENTENCE_PAUSE_S * max(0, sentences - 1), 2)
        capacity = round(clip_s - cls.SPEECH_START_S - cls.SPEECH_TAIL_S, 2)
        end = round(min(cls.SPEECH_START_S + est, clip_s - cls.SPEECH_TAIL_S), 1)
        return {
            "spoken_words": words,
            "est_speech_s": est,
            "capacity_s": capacity,
            "speech_window_s": [cls.SPEECH_START_S, end],
            "status": "OVER_CAPACITY" if est > capacity else "FITS",
        }

    # A line this short in a window this long invites padding or repeating ("The bet. The bet.", P1 S07).
    SHORT_LINE_MAX_WORDS = 3
    SHORT_LINE_WINDOW_S = 8.0
    # shot_grammar_v1: used window of a dialogue shot that fits with room to spare (floor, and the longest line shortened)
    DIALOGUE_FIT_MIN_S = 4.0
    DIALOGUE_FIT_MAX_S = 8.0

    # Silent / action clip lengths. Muse renders every shot natively at 10 s (Owner 2026-11-25); a 5 s request is a
    # 10 s render cut down by the Muse agent, so every shot REQUESTS 10 s and we choose the used window by trim.
    # Short uses (inserts, reactions, cutaways, close-ups, a beat with `duration_s: 5`, and every silent beat while
    # `long_shots` is off) keep a 2.5-4.5 s trim (default 3.5) taken from the 10 s take; `long_shots`
    # (world_rules.long_shots in the story bible, or the compile_shots argument) only switches the other silent beats to
    # the long 8 s trim (7-9 s window). A beat can set `duration_s` (5 = short use, 10 = long use) and
    # `target_trim_duration_s`.
    SHOT_DURATIONS_S = (5.0, 10.0)
    REQUEST_DURATION_S = 10.0         # clip length requested from Muse for every shot of a request_10s project
    # `world_rules.muse_request_10s` (story bible) or the compile_shots argument. Written True into the bible of a NEW
    # project (preprod / ingestor); a project without the key keeps the legacy 5 s request, so its shots keep their
    # duration, prompt and render fingerprint and its approved takes are never re-queued.
    REQUEST_10S_KEY = "muse_request_10s"
    BEAT_TRIM_MIN_S = 2.5
    BEAT_TRIM_MAX_S = 9.5
    BEAT_TRIM_TAIL_S = 0.5            # trim must be <= duration_s - 0.5
    SHORT_SILENT_TRIM_S = 3.5
    SHORT_USE_CLIP_S = 5.0            # authored short use: trim bound is this clip length - 0.5 (4.5 s)
    LONG_SILENT_DURATION_S = 10.0
    LONG_SILENT_TRIM_S = 8.0
    LONG_TRIM_OVERRIDE_MIN_S = 6.5    # long_shots default: a beat trim below this is a legacy 2-5 s trim, not an override

    # A dialogue beat of an opt-in project may carry business BEFORE the line (`pre_action` + `pre_action_s`, written by
    # beat_merge v2): speech then starts at SPEECH_START_S + pre_action_s and the business fills the pre-speech window.
    PRE_ACTION_MAX_S = 6.0

    @classmethod
    def pre_action_plan(cls, beat: Dict[str, Any], request_10s: bool) -> Tuple[float, str]:
        """(pre_action_s, pre_action text) of a dialogue beat, (0.0, "") when absent, not opt-in or invalid."""
        if not request_10s or not beat.get("dialogue"):
            return 0.0, ""
        secs, text = beat.get("pre_action_s"), beat.get("pre_action")
        if (isinstance(secs, bool) or not isinstance(secs, (int, float)) or not 0 < float(secs) <= cls.PRE_ACTION_MAX_S
                or not isinstance(text, str) or not text.strip()):
            return 0.0, ""
        return float(secs), " ".join(text.split())

    @classmethod
    def request_10s_for_project(cls, project_dir: Path) -> bool:
        """`world_rules.muse_request_10s` to write into a bible that is being (re)generated for `project_dir`: True for a
        new project, the existing bible's own value when one is already there (a re-run never flips a project that
        already has approved stills or takes onto the 10 s request)."""
        try:
            old = json.loads((Path(project_dir) / "story_bible.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        return bool(((old or {}).get("world_rules") or {}).get(cls.REQUEST_10S_KEY)) if isinstance(old, dict) else False

    # `world_rules.director_pass`: run the director pass (fills + framing rebalance) before the first compile. Written True
    # into the bible of a NEW project at the same places as REQUEST_10S_KEY; a project without the key keeps no pass.
    DIRECTOR_PASS_KEY = "director_pass"

    @classmethod
    def director_pass_for_project(cls, project_dir: Path) -> bool:
        """`world_rules.director_pass` to write into a bible being (re)generated for `project_dir`: True for a new
        project, the existing bible's own value (missing key = False) otherwise."""
        try:
            old = json.loads((Path(project_dir) / "story_bible.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        return bool(((old or {}).get("world_rules") or {}).get(cls.DIRECTOR_PASS_KEY)) if isinstance(old, dict) else False

    @staticmethod
    def _is_valid_shot_duration(dur: Any, *, allow_flow_durations: bool = False) -> bool:
        if isinstance(dur, bool) or not isinstance(dur, (int, float)):
            return False
        dur_f = float(dur)
        if dur_f in ScreenplayCompiler.SHOT_DURATIONS_S:
            return True
        return bool(allow_flow_durations and dur_f.is_integer() and 3 <= int(dur_f) <= 15)

    @classmethod
    def beat_duration_issues(cls, beat: Dict[str, Any], *, allow_flow_durations: Optional[bool] = None) -> List[str]:
        """Bounds of the beat-level `duration_s` / `target_trim_duration_s` (empty list = fine or absent)."""
        use_flow = bool(allow_flow_durations) if allow_flow_durations is not None else bool(beat.get("flow_model_hint"))
        issues: List[str] = []
        dur = beat.get("duration_s")
        trim = beat.get("target_trim_duration_s")
        dur_f: Optional[float] = None
        if dur is not None:
            if not cls._is_valid_shot_duration(dur, allow_flow_durations=use_flow):
                issues.append(
                    f"duration_s {dur!r} must be an integer in 3..15"
                    if use_flow
                    else f"duration_s {dur!r} must be 5 or 10"
                )
            else:
                dur_f = float(dur)
        if trim is not None:
            is_micro = bool(
                beat.get("decomposed_from")
                or beat.get("micro_cut_v1")
                or beat.get("still_prop_insert_v1")
                or str(beat.get("continuity_role") or "") in (
                    "reverse_reaction_cut",
                    "character_entrance",
                    "character_cross",
                    "character_exit",
                )
            )
            min_trim = 0.8 if is_micro else cls.BEAT_TRIM_MIN_S
            max_trim = max(cls.BEAT_TRIM_MAX_S, dur_f) if (use_flow and dur_f is not None and dur_f > 10.0) else cls.BEAT_TRIM_MAX_S
            if isinstance(trim, bool) or not isinstance(trim, (int, float)) or not (
                min_trim <= float(trim) <= max_trim
            ):
                issues.append(
                    f"target_trim_duration_s {trim!r} must be a number in "
                    f"[{min_trim:g}, {max_trim:g}]"
                )
            elif dur_f is not None and (not use_flow or dur_f <= 10.0) and float(trim) > dur_f - cls.BEAT_TRIM_TAIL_S:
                issues.append(
                    f"target_trim_duration_s {trim!r} must be <= duration_s - {cls.BEAT_TRIM_TAIL_S:g} ({dur_f:g})"
                )
            elif use_flow and dur_f is not None and float(trim) > dur_f:
                issues.append(f"target_trim_duration_s {trim!r} must be <= duration_s ({dur_f:g})")
        return issues

    @classmethod
    def silent_clip_plan(cls, beat: Dict[str, Any], long_shots: bool, short_only: bool,
                         request_10s: bool = False) -> Tuple[float, float]:
        """(requested clip duration, trim) of a silent/action beat (see `_silent_clip_plan`)."""
        duration, trim, _short_use = cls._silent_clip_plan(beat, long_shots, short_only, request_10s)
        return duration, trim

    @classmethod
    def _legacy_silent_clip_plan(cls, beat: Dict[str, Any], long_shots: bool, short_only: bool,
                                 flow_duration_plan: bool = False) -> Tuple[float, float, bool]:
        """Legacy plan (project without `muse_request_10s`): the requested clip is the used length, 5 s or 10 s.

        Duration: valid beat `duration_s` > `long_shots` default (10 s) > 5 s; `short_only` is always 5 s.
        Trim: valid beat override (legacy 0 < trim <= 5 for a 5 s clip; for a 10 s clip 2.5-9.5 and <= duration - 0.5,
        and, when 10 s only came from the `long_shots` default, >= 6.5), else 3.5 for a 5 s clip and 8.0 for a 10 s clip."""
        dur_raw = beat.get("duration_s")
        flow_mode = flow_duration_plan or bool(beat.get("flow_model_hint"))
        explicit_dur = float(dur_raw) if cls._is_valid_shot_duration(dur_raw, allow_flow_durations=flow_mode) else None
        try:
            trim_raw = float(beat["target_trim_duration_s"]) if beat.get("target_trim_duration_s") is not None else None
        except (TypeError, ValueError):
            trim_raw = None
        if flow_mode and explicit_dur is not None:
            duration = explicit_dur
        elif short_only:
            duration = 5.0
        elif explicit_dur is not None:
            duration = explicit_dur
        elif long_shots:
            duration = cls.LONG_SILENT_DURATION_S
        else:
            duration = 5.0
        if duration <= 5.0:
            limit = duration - cls.BEAT_TRIM_TAIL_S if explicit_dur is not None else duration
            trim = trim_raw if trim_raw is not None and 0.0 < trim_raw <= limit else min(cls.SHORT_SILENT_TRIM_S, duration)
        else:
            is_punct = str(beat.get("continuity_role") or "") in (
                "reverse_reaction_cut",
                "character_entrance",
                "character_cross",
                "character_exit",
            )
            lo = 0.8 if is_punct else (cls.BEAT_TRIM_MIN_S if explicit_dur is not None else cls.LONG_TRIM_OVERRIDE_MIN_S)
            hi_bound = max(cls.BEAT_TRIM_MAX_S, duration) if duration > 10.0 else min(cls.BEAT_TRIM_MAX_S, duration - cls.BEAT_TRIM_TAIL_S)
            ok = trim_raw is not None and lo <= trim_raw <= hi_bound
            trim = trim_raw if ok else min(cls.LONG_SILENT_TRIM_S, max(cls.BEAT_TRIM_MIN_S, duration - cls.BEAT_TRIM_TAIL_S))
        return duration, trim, duration <= 5.0

    # ------------------------------------------------------------------ gap_g3_v1 (F03 chapter charge)
    CHARGE_HIGH_TRIM_S = 6.5   # a high-charge chapter holds a default long silent shot no longer than this
    CHARGE_LOW_TRIM_S = 8.5    # a low-charge chapter lets it breathe at least this long

    @staticmethod
    def charge_default_framing(g3_charge: Mapping[str, Any], chapter_id: Any) -> Optional[str]:
        """Default size of a beat with NO authored framing, by its chapter's charge (None = keep the default)."""
        band = _causal.charge_band((g3_charge.get("charge") or {}).get(str(chapter_id)))
        return {"high": "Medium Close-up", "low": "Medium Wide Shot"}.get(band)

    @classmethod
    def charge_trim(cls, trim: float, duration: float, g3_charge: Mapping[str, Any], chapter_id: Any,
                    beat: Mapping[str, Any]) -> float:
        """Long-use silent trim moved by the chapter's charge. An authored `target_trim_duration_s` always wins."""
        if beat.get("target_trim_duration_s") is not None:
            return trim
        band = _causal.charge_band((g3_charge.get("charge") or {}).get(str(chapter_id)))
        if band == "high":
            return min(trim, cls.CHARGE_HIGH_TRIM_S)
        if band == "low":
            return max(trim, min(cls.CHARGE_LOW_TRIM_S, duration - cls.BEAT_TRIM_TAIL_S))
        return trim

    @classmethod
    def charge_size_warnings(cls, g3_charge: Mapping[str, Any], shots: List[Dict[str, Any]]) -> List[str]:
        """WARN (never blocks): a high-charge chapter with no close / medium-close shot, a low-charge chapter that
        opens on an Extreme Close-up. One line per chapter."""
        out: List[str] = []
        for chapter_id, charge in sorted((g3_charge.get("charge") or {}).items()):
            rows = [s for s in shots if s.get("chapter_id") == chapter_id]
            if not rows:
                continue
            band = _causal.charge_band(charge)
            if band == "high" and not any(kf_staging.framing_tier(s.get("framing")) in ("close", "mcu") for s in rows):
                out.append(f"CHARGE_SIZE_MISMATCH ({chapter_id}): high-charge chapter ({charge:g}) has no close or "
                           "medium close-up shot")
            elif band == "low" and "extreme close" in str(rows[0].get("framing") or "").lower():
                out.append(f"CHARGE_SIZE_MISMATCH ({chapter_id}): low-charge chapter ({charge:g}) opens on an "
                           f"Extreme Close-up ({rows[0].get('shot_id')})")
        return out

    # ------------------------------------------------------------------ gap_g3_v1 (F12 voice pin: provider limit)
    @staticmethod
    def voice_pin_warnings(rows: List[Dict[str, Any]], characters: List[Dict[str, Any]]) -> List[str]:
        """Muse takes no audio / voice reference (request.json `references` are images only), so a character's voice is
        pinned by its `voice_profile` text alone. WARN once per speaking character; never clones a voice.

        `rows` are compiled shots or bare beats. A shot names the voice its prompt used (`voice_character_id`, else
        `primary_character_id`), which covers a speaker the compiler inferred; a beat is resolved by `speaker`."""
        by_id = {str(c.get("id")): c for c in characters if isinstance(c, dict) and c.get("id")}
        by_name = {str(c.get("name") or "").strip().lower(): cid for cid, c in by_id.items() if c.get("name")}
        speakers: List[str] = []
        for r in rows:
            if not (isinstance(r, dict) and r.get("dialogue")):
                continue
            used = str(r.get("voice_character_id") or r.get("primary_character_id") or "")
            sp = str(r.get("speaker") or "").strip()
            cid = used if used in by_id else sp if sp in by_id else by_name.get(sp.lower())
            if cid and cid not in speakers:
                speakers.append(cid)
        out: List[str] = []
        seen: Dict[str, str] = {}
        for cid in speakers:
            prof = str(by_id[cid].get("voice_profile") or "").strip()
            out.append(f"VOICE_PIN_UNSUPPORTED ({cid}): Muse takes no audio reference; the voice is pinned by "
                       "voice_profile text only")
            if not prof:
                out.append(f"VOICE_PROFILE_MISSING ({cid}): speaks but has no voice_profile; the generic default voice "
                           "is used")
                continue
            key = re.sub(r"\s+", " ", prof.lower())
            if key in seen:
                out.append(f"VOICE_PROFILE_SHARED ({seen[key]},{cid}): identical voice_profile; the two voices will "
                           "drift together")
            else:
                seen[key] = cid
        return out

    @classmethod
    def _silent_clip_plan(cls, beat: Dict[str, Any], long_shots: bool, short_only: bool,
                          request_10s: bool = False, flow_duration_plan: bool = False) -> Tuple[float, float, bool]:
        """(clip duration, trim, short_use) of a silent/action beat.

        Without `request_10s` this is the legacy plan (`_legacy_silent_clip_plan`). With it:
        Duration: always 10 s. Short use (`short_only` = staged cutaways, inserts, reactions, close-ups, source actions;
        or a valid beat `duration_s: 5`; or no `long_shots` flag and no authored duration) takes a short trim from the
        10 s take: a valid beat override (legacy 0 < trim <= 5; with an authored `duration_s` <= 4.5), else 3.5.
        Long use (`duration_s: 10` or the `long_shots` default): a beat trim of 2.5-9.5 and <= duration - 0.5 (and, when
        it only comes from the `long_shots` default, >= 6.5 because chunkers emitted a 2-5 s trim on every silent beat),
        else 8.0."""
        flow_mode = flow_duration_plan or bool(beat.get("flow_model_hint"))
        if not request_10s or flow_mode:
            return cls._legacy_silent_clip_plan(beat, long_shots, short_only, flow_duration_plan=flow_mode)
        dur_raw = beat.get("duration_s")
        explicit_dur = (
            float(dur_raw) if isinstance(dur_raw, (int, float)) and not isinstance(dur_raw, bool)
            and float(dur_raw) in cls.SHOT_DURATIONS_S else None
        )
        try:
            trim_raw = float(beat["target_trim_duration_s"]) if beat.get("target_trim_duration_s") is not None else None
        except (TypeError, ValueError):
            trim_raw = None
        duration = cls.REQUEST_DURATION_S
        # `short_only` wins over a (chunker-emitted) duration_s of 10; an explicit duration keeps its trim bound
        # (<= short clip - 0.5), so a clamped 10 s beat gets a trim <= 4.5 or the 3.5 default
        short_use = short_only or explicit_dur == cls.SHORT_USE_CLIP_S or (explicit_dur is None and not long_shots)
        if short_use:
            # legacy beats (no duration_s): any 0 < trim <= 5; an authored duration_s also leaves the 0.5 s tail
            limit = cls.SHORT_USE_CLIP_S - cls.BEAT_TRIM_TAIL_S if explicit_dur is not None else cls.SHORT_USE_CLIP_S
            trim = trim_raw if trim_raw is not None and 0.0 < trim_raw <= limit else cls.SHORT_SILENT_TRIM_S
        else:
            is_punct_s = str(beat.get("continuity_role") or "") in (
                "reverse_reaction_cut",
                "character_entrance",
                "character_cross",
                "character_exit",
            )
            lo = 0.8 if is_punct_s else (cls.BEAT_TRIM_MIN_S if explicit_dur is not None else cls.LONG_TRIM_OVERRIDE_MIN_S)
            ok = trim_raw is not None and lo <= trim_raw <= min(cls.BEAT_TRIM_MAX_S, duration - cls.BEAT_TRIM_TAIL_S)
            trim = trim_raw if ok else cls.LONG_SILENT_TRIM_S
        return duration, trim, short_use

    @classmethod
    def short_line_window_warning(cls, shot: Dict[str, Any]) -> Optional[str]:
        """WARN (never blocks) when a spoken line of <=3 words sits in a >=8 s shot or speech window."""
        timing = shot.get("dialogue_timing") or {}
        words = timing.get("spoken_words")
        if not isinstance(words, int) or not 0 < words <= cls.SHORT_LINE_MAX_WORDS:
            return None
        window = timing.get("speech_window_s") or [0.0, 0.0]
        speech_s = float(window[1]) - float(window[0])
        shot_s = float(shot.get("target_trim_duration_s") or shot.get("duration_s") or 0.0)   # shot_grammar_v1 trims it
        if max(shot_s, speech_s) < cls.SHORT_LINE_WINDOW_S:
            return None
        return (
            f"SHORT_LINE_LONG_WINDOW ({shot.get('shot_id')}): {words}-word line in a {max(shot_s, speech_s):g}s "
            f"shot/speech window; the model tends to pad or repeat it. Give the line a tight timing window "
            f"(e.g. [1-2 s]) or use a shorter shot. No per-beat duration_s override exists yet "
            f"(dialogue shots are fixed at 10 s)."
        )

    @classmethod
    def validate_story_bible(
        cls,
        bible: Dict[str, Any],
        anchors_dir: Optional[Path] = None,
        strict_files: bool = False
    ) -> List[str]:
        """Kiểm tra Story Bible: cấm thiếu look_verbatim và cấm 2 nhân vật dùng chung 1 ảnh anchor."""
        errors: List[str] = []
        chars = bible.get("characters", [])
        if not chars:
            errors.append("EMPTY_CHARACTERS: story_bible.json thiếu danh sách characters.")
            return errors

        seen_anchor_names: Dict[str, str] = {}
        seen_anchor_hashes: Dict[str, str] = {}

        for ch in chars:
            cid = ch.get("id", "UNKNOWN")
            if not ch.get("look_verbatim"):
                errors.append(f"MISSING_LOOK_VERBATIM: Nhân vật {cid} thiếu mô tả look_verbatim.")
            anchor_ref = ch.get("anchor_image")
            if not anchor_ref:
                errors.append(f"MISSING_ANCHOR_REF: Nhân vật {cid} thiếu trường anchor_image.")
                continue

            anchor_key = Path(anchor_ref).name.lower()
            if anchor_key in seen_anchor_names:
                errors.append(
                    f"DUPLICATE_CHARACTER_ANCHOR: {cid} dùng trùng anchor_image '{anchor_ref}' với {seen_anchor_names[anchor_key]}."
                )
            else:
                seen_anchor_names[anchor_key] = cid

            if anchors_dir:
                resolved = anchor_reference_path(anchor_ref, anchors_dir)
                if resolved is None or not resolved.is_file():
                    if strict_files:
                        errors.append(f"MISSING_ANCHOR_FILE: Không tìm thấy ảnh mỏ neo {resolved} cho {cid}.")
                else:
                    fhash = cls._sha256_file(resolved)
                    if fhash:
                        if fhash in seen_anchor_hashes:
                            errors.append(
                                f"DUPLICATE_ANCHOR_HASH: Ảnh của {cid} trùng nội dung byte (SHA-256) với {seen_anchor_hashes[fhash]}."
                            )
                        else:
                            seen_anchor_hashes[fhash] = cid

        for loc in bible.get("locations", []):
            lid = loc.get("id", "UNKNOWN_LOC")
            if not loc.get("look_verbatim"):
                errors.append(f"MISSING_LOC_VERBATIM: Bối cảnh {lid} thiếu look_verbatim.")

        return errors

    @staticmethod
    def _match_character(speaker_name: Optional[str], chars_present: List[str], char_map: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        if speaker_name:
            s_low = speaker_name.strip().lower()
            for cid, c in sorted(char_map.items(), key=lambda kv: is_extra(kv[1])):   # the cast before any crowd
                if s_low in c.get("name", "").lower() or s_low in cid.lower():
                    return c
        if chars_present:
            first_cid = extras_last(chars_present, char_map)[0]
            if first_cid in char_map:
                return char_map[first_cid]
        return next(iter(sorted(char_map.values(), key=is_extra)), {})

    @staticmethod
    def _is_multi_person_shot(framing: str, chars_present: List[str]) -> bool:
        f_low = (framing or "").lower()
        return len(chars_present) >= 2 and any(
            k in f_low for k in ("wide", "two", "over-the-shoulder", "ots", "group", "across", "standoff")
        )

    SOLO_CAST_CLAUSE = "Only this character in frame, same cast and wardrobe as the reference."
    # blocking_v1 (WP-K): replaces a hold-your-position lock when someone in frame walks in or out
    WALK_CAST_CLAUSE = "Anyone not named in the screen direction stays on their screen side."

    # WP-O (blocking_v1 only) ----------------------------------------------------------------------------------
    PROP_AT_REST_RE = re.compile(r"\bno hands?\b", re.I)
    _TWO_SHOT_RE = re.compile(r"\btwo[- ]shot\b", re.I)
    # (provider, model) -> object with ``max_cast_in_frame``; raises KeyError when the route has no entry. Injected by
    # the host (Muse never imports the AFP package in-process); None = no registry, so no cast-cap trim.
    capability_lookup: Optional[Callable[[str, Optional[str]], Any]] = None

    _LIP_MOVE_RE = re.compile(
        r"\b(mouth(?:s|ed|ing)?|lips?|jaws?|whisper\w*|mutter\w*|murmur\w*|mouthing|speaks?|says?|shouts?|yells?)\b", re.I)
    # a mouth / lips held still, and a verb of hearing, do not move the lips
    _LIP_QUIET_RE = re.compile(
        r"\b(?:mouths?|lips?|jaws?)\s+(?:stays?\s+|remains?\s+|is\s+|are\s+)?(?:closed|shut|sealed|pressed|clenched|tight)\b"
        r"|\b(?:closed|shut|sealed)\s+(?:mouths?|lips?)\b", re.I)
    _HEARS_RE = re.compile(r"^\W*(?:hears?|overhears?|listens?)\b", re.I)
    # silent-shot check: a negated or held-still mouth ("no mouth movement", "lips pressed together", "closed-mouth
    # smile") is not authored lip movement, so it must not switch the lip lock to the weaker silent-mouth clause
    _MOUTH_NEGATED_RE = re.compile(
        r"\b(?:no|not|without|never|nor)\s+(?:(?!(?:stop|ceas|quit|fail)\w*)\w+\s+){0,2}(?:mouth(?:s|ing)?|lips?|jaws?)\b"
        r"|\b(?:mouths?|lips?|jaws?)\s+(?:stays?\s+|remains?\s+|is\s+|are\s+|kept\s+|held\s+)?"
        r"(?:closed|shut|sealed|still(?!\s+(?:mov|trembl|quiver|shak|part|open|work|twitch|form|shap|mouth|whisper|speak|talk))"
        r"|motionless|pressed|clenched|tight|together)\b"
        r"|\b(?:closed|shut|sealed)[- ](?:mouths?|lips?)\b|\btight[- ]lipped\b", re.I)

    @classmethod
    def prop_insert_at_rest(cls, cutaway_type: Any, staged: Any, action: Any) -> bool:
        """A director ``prop_insert`` (no staging plan) whose action says "no hands": the prop lies untouched. Both
        prompts then keep the hand out, where the legacy wording hovers a fingertip and lets a hand settle (H21)."""
        return cutaway_type == "prop_insert" and not staged and bool(cls.PROP_AT_REST_RE.search(str(action or "")))

    @classmethod
    def group_framing_label(cls, framing: str, in_frame: Sequence[str]) -> str:
        """3+ people in frame: a "Two-Shot" label becomes the matching "Group Shot" label (prompt text only)."""
        if len(set(in_frame or [])) >= 3 and cls._TWO_SHOT_RE.search(framing or ""):
            return cls._TWO_SHOT_RE.sub(lambda m: "Group Shot" if m.group(0)[0].isupper() else "group shot", framing)
        return framing

    @staticmethod
    def _name_spans(text: str, info: Mapping[str, Any], cid: str) -> List[Tuple[int, str]]:
        """(start, matched word) of every mention of a character: full name, first name or id."""
        names = {str(info.get("name") or "").strip(), str(info.get("name") or "").strip().split(" ")[0], cid}
        out: List[Tuple[int, str]] = []
        for n in sorted((n for n in names if len(n) >= 2), key=len, reverse=True):
            out.extend((m.start(), m.group(0)) for m in re.finditer(rf"(?<!\w){re.escape(n)}(?!\w)", text, re.I))
        return out

    @classmethod
    def action_subject(cls, text: str, chars_present: Sequence[str], char_map: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
        """H26: the cast member an action text names first (its grammatical subject), else None."""
        best: Optional[Tuple[int, int, str]] = None   # (start, -matched length, id): earliest, then the longest name
        for cid in dict.fromkeys(str(c) for c in chars_present or []):
            if cid not in char_map:
                continue
            spans = cls._name_spans(text or "", char_map[cid], cid)
            if spans:
                start, word = min(spans, key=lambda sp: (sp[0], -len(sp[1])))
                if best is None or (start, -len(word)) < best[:2]:
                    best = (start, -len(word), cid)
        return best[2] if best else None

    @classmethod
    def _lips_move(cls, text: str, cid: str, info: Mapping[str, Any], others: Mapping[str, Mapping[str, Any]]) -> bool:
        """True when the action text gives this character's own lips / voice something to do: the words after their
        name, up to the next sentence end or the next named character ("Bryce's lips part", "Kid whispers")."""
        for sentence in re.split(r"[.;!?]", text or ""):
            for start, word in cls._name_spans(sentence, info, cid):
                tail = sentence[start + len(word):]
                cut = min((o[0] for oc, oi in others.items() if oc != cid
                           for o in cls._name_spans(tail, oi, oc)), default=len(tail))
                own = tail[:cut]
                if cls._HEARS_RE.match(own):
                    continue
                if cls._LIP_MOVE_RE.search(cls._LIP_QUIET_RE.sub(" ", own)):
                    return True
        return False

    @classmethod
    def routed_cast_cap(cls, bible: Mapping[str, Any]) -> Optional[int]:
        """The most people the routed (provider, model) draws well in one frame, from the capability registry
        (``ModelCapability.max_cast_in_frame``). ``world_rules.max_cast_in_frame`` (int >= 1) is an explicit cap and wins
        (the registry has no Muse entry; 3 = ``ref_pack.GROUP_STILL_CHARACTERS``, the people a still has identity refs
        for). None = no cap (no trim)."""
        rules = bible.get("world_rules") or {}
        authored = rules.get("max_cast_in_frame")   # explicit cap for a route the registry has no entry for (Muse)
        if isinstance(authored, int) and not isinstance(authored, bool) and authored >= 1:
            return authored
        lookup = cls.capability_lookup
        if lookup is None:
            return None
        try:
            cap = getattr(lookup(str(rules.get("video_provider") or "muse"), rules.get("video_model") or None),
                          "max_cast_in_frame", None)
        except (ImportError, KeyError, ValueError):
            return None
        return cap if isinstance(cap, int) and not isinstance(cap, bool) and cap >= 1 else None

    @staticmethod
    def inframe_group_keyframe(blk: Optional[Mapping[str, Any]], primary_cid: Optional[str], is_multi_person: bool,
                               chars_present: Sequence[str]) -> bool:
        """blocking_v1, non-wide tiers: True when the keyframe must draw every ``in_frame`` person as a group (the video
        prompt names them all): two or more in frame, the primary one of them, and the legacy single / clean-pair
        subject would draw a different cast. Shared by the keyframe subject and the keyframe key (so a still drawn
        before this rule is never reused)."""
        if not blk or blk.get("tier") == "wide":
            return False
        in_frame = list(dict.fromkeys(str(c) for c in blk.get("in_frame") or [] if c))
        if len(in_frame) < 2 or not primary_cid or primary_cid not in in_frame:
            return False
        cast = [str(c) for c in chars_present or []]
        pair_ok = bool(is_multi_person) and len(cast) >= 2 and len(in_frame) == 2 and set(in_frame) == set(cast[:2])
        return not pair_ok

    @classmethod
    def _inframe_cast_clause(
        cls, clause: str, blk: Mapping[str, Any], primary_cid: Optional[str], char_map: Mapping[str, Mapping[str, Any]],
        *, spoken: bool = False, action_text: str = "",
    ) -> str:
        """blocking_v1 only: one in-frame list for the prompt. ``blk["in_frame"]`` decides who is in the picture:
        the solo lock ("Only this character in frame") stays only when the list is exactly the primary character;
        otherwise it is replaced, and every in-frame character other than the primary one is named as listening,
        mouth closed (the model animates every mouth otherwise). The authored mouth action belongs to the primary
        character, so listeners keep their mouths closed, except a listener whose own action moves the lips ("Kid
        whispers"): that person only loses the mouth-closed line. The solo lock is never emitted for a list that
        is empty (an insert: no person clause) or that excludes the primary character (the speaker is off frame):
        then the people in frame are named, mouths closed, and with ``spoken`` the line is heard from off screen."""
        from muse_studio.core.blocking import short_look

        in_frame = list(dict.fromkeys(str(c) for c in blk.get("in_frame") or [] if c))
        if not in_frame:
            return "" if clause == cls.SOLO_CAST_CLAUSE else clause
        primary_in = bool(primary_cid) and primary_cid in in_frame
        others = [c for c in in_frame if c != primary_cid]
        if primary_in and not others:
            return clause
        if clause == cls.SOLO_CAST_CLAUSE:
            clause = "Show only the people in this shot, same cast and wardrobe as the references."
        elif len(in_frame) >= 3 and clause.startswith("Both characters "):
            clause = "All characters " + clause[len("Both characters "):]

        def who(ids: Sequence[str]) -> str:
            labels: List[str] = []
            for cid in ids:
                info = char_map.get(cid) or {}
                name = str(info.get("name") or "").strip() or cid
                if cid == str(blk.get("ots_shoulder_cid") or ""):
                    labels.append(f"{name} (foreground back shoulder seen strictly from behind, face unseen)")
                    continue
                look = short_look(info) if info.get("look_verbatim") else ""
                labels.append(f"{name} ({look})" if look else name)
            return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]

        talkers = [c for c in others if cls._lips_move(action_text, c, char_map.get(c) or {}, char_map)]
        quiet = [c for c in others if c not in talkers]
        if quiet:
            verb, mouth = ("listens", "mouth") if len(quiet) == 1 else ("listen", "mouths")
            clause = f"{clause} {who(quiet)} {verb}, {mouth} closed, no lip movement."
        if talkers:
            clause = f"{clause} Also in frame: {who(talkers)}."
        if spoken and not primary_in and primary_cid:
            pname = str((char_map.get(primary_cid) or {}).get("name") or "").strip() or str(primary_cid)
            clause = f"{clause} The line is spoken by {pname} off screen: the voice is heard from outside the frame."
        return clause

    @staticmethod
    def listener_shot_cast(
        beat: Mapping[str, Any], char_map: Mapping[str, Dict[str, Any]],
    ) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
        """``line_split_v1``: ``(listener, speaker)`` of a dialogue shot built on its on-camera listener
        (``on_camera_listener``, written by the director pass); None for every other beat. The speaker keeps the voice
        and is off screen; it is ``{}`` when the beat's speaker label names no bible character."""
        cid = beat.get("on_camera_listener")
        label = str(beat.get("speaker") or beat.get("speaker_id") or "").strip().lower()
        if not cid and isinstance(beat.get("blocking"), Mapping):
            in_b = [str(c) for c in (beat["blocking"].get("in_frame") or []) if c]
            spk_b = str(beat.get("speaker_id") or "").strip()
            if in_b and spk_b and spk_b in char_map and spk_b not in in_b:
                cand_l = str(beat.get("primary_character_id") or in_b[0])
                if cand_l in in_b and cand_l in char_map:
                    cid = cand_l
        if not beat.get("dialogue") or not label or not isinstance(cid, str) or cid not in char_map:
            return None
        named = [k for k, c in char_map.items() if label in (str(c.get("name") or "").lower(), k.lower())] or [
            k for k, c in char_map.items()
            if re.search(rf"\b{re.escape(label)}\b", f"{c.get('name') or ''} {k}".lower().replace("_", " "))]
        if cid in named:
            return None
        return char_map[cid], (char_map[named[0]] if named else {})

    @classmethod
    def _resolve_beat_addressee(
        cls,
        bible: Mapping[str, Any],
        beat: Mapping[str, Any],
        primary_cid: Optional[str],
        char_map: Mapping[str, Mapping[str, Any]],
        scene_cast: Sequence[str],
        *,
        allow_implicit_speaker: bool = False,
    ) -> Tuple[Optional[str], Optional[str], bool]:
        """Resolve ``(target, authored_side, speaker_matched)`` for a spoken beat under ``addressee_v1``."""
        from muse_studio.core import director_pass as _dpass

        speaker = str(beat.get("speaker") or "").strip().lower()
        spk_id = str(beat.get("speaker_id") or "").strip()
        info = char_map.get(primary_cid or "") or {}
        speaker_matched = bool(
            primary_cid
            and (
                (spk_id and spk_id == primary_cid)
                or (
                    speaker
                    and (speaker in str(info.get("name") or "").lower() or speaker in primary_cid.lower())
                )
                or (
                    allow_implicit_speaker
                    and not speaker
                    and not spk_id
                    and bool(str(beat.get("dialogue") or "").strip())
                )
            )
        )
        if speaker_matched:
            target, authored_side = _dpass.addressee_of(dict(beat), dict(bible), primary_cid, scene_cast)
            return target, authored_side, True
        if _dpass._addressee(dict(beat)):
            target, authored_side = _dpass.addressee_of(dict(beat), dict(bible), None, scene_cast)
            return target, authored_side, False
        return None, None, False

    @classmethod
    def addressee_plan(
        cls, bible: Mapping[str, Any], beat: Mapping[str, Any], primary_cid: Optional[str],
        char_map: Mapping[str, Mapping[str, Any]], *, blk: Optional[Mapping[str, Any]], scene_cast: Sequence[str],
        chars_present: Sequence[str], is_multi: bool, speaker_gaze: str,
    ) -> Dict[str, str]:
        """``addressee_v1``: the gaze texts of one dialogue shot. ``line`` leads the spoken line, ``reverse`` joins the
        in-frame block, ``eyeline`` is the wording of a still that draws both. Empty without an addressee, or when the
        beat's speaker is not the character this shot is built on. Dialogue text and timing are never touched."""
        target, authored_side, speaker_matched = cls._resolve_beat_addressee(
            bible, beat, primary_cid, char_map, scene_cast
        )
        if not speaker_matched or not target:
            return {}
        from muse_studio.core import addressee as _addr

        names = {cid: str(c.get("name") or "").strip() or cid for cid, c in char_map.items()}
        look, back = _addr.eyelines(primary_cid, target, authored_side, (blk or {}).get("marks"), speaker_gaze,
                                    str((char_map.get(target) or {}).get("axis_gaze") or ""))
        in_frame = list(blk.get("in_frame") or []) if blk else list(chars_present if is_multi else [primary_cid])
        speaker_in = primary_cid in in_frame
        out: Dict[str, str] = {}
        line = _addr.gaze_line(primary_cid, target, look if speaker_in else None, names)
        if line:
            out["line"] = line
        reverse = _addr.reverse_gaze_line(primary_cid, target, back, names) if target in in_frame else None
        if reverse:
            out["reverse"] = reverse
            group = bool(blk) and (
                (blk.get("tier") == "wide" and len(set(in_frame)) >= 2)
                or cls.inframe_group_keyframe(blk, primary_cid, is_multi, chars_present))
            if group:
                own = (f"{names[primary_cid]} looks at {names[target]}{f', {look}' if look else ''}. "
                       if speaker_in else "")
                out["eyeline"] = own + reverse
        return out

    # Words that describe a face (or what sits on it) in a `look_verbatim` clause.
    _FACE_TRAIT_RX = re.compile(
        r"\b(face|faces|facial|eyes?|eyebrows?|brows?|eyelids?|lashes|gaze|hair|haired|stubble|beard|bearded|"
        r"moustache|mustache|goatee|sideburns|lips?|mouth|smile|smiling|smirk\w*|grin\w*|jaw\w*|chin|cheeks?|"
        r"cheekbones?|temples?|forehead|nose|teeth|freckles|glasses|spectacles|expression|features)\b",
        re.I,
    )

    @staticmethod
    def _is_face_free_insert(beat: Mapping[str, Any]) -> bool:
        """An insert whose lead face is out of frame by design: `lead_face_required` is false and the beat is an
        insert / body-part shot (framing gate class or insert/macro framing). AP1 S603: the face description and
        "isolating facial emotion" in such a prompt pulled the camera back until the lead's face entered the frame."""
        if beat.get("lead_face_required") is not False:
            return False
        gate = beat.get("framing_gate") if isinstance(beat.get("framing_gate"), Mapping) else {}
        if "INSERT_OR_BODY_PART" in (gate.get("classes") or []):
            return True
        f_low = str(beat.get("framing") or "").lower()
        return any(k in f_low for k in ("insert", "macro"))

    _G3_BODY_RX = re.compile(r"\b(?:hands?|fingers?|palms?|knuckles?|wrists?|forearms?|feet|foot|boots?|shoes?)\b", re.I)
    _G3_FACE_RX = re.compile(
        r"\b(?:face|faces|facial|eyes?|eyelids?|brows?|eyebrows?|cheeks?|chin|jaw|forehead|nose|teeth|expression|"
        r"lips|mouth|smil\w*|frown\w*|tears?|gaze|stares?|looks? at)\b"
        # "profile" is a face only for a person ("stands in profile", "profile close-up"), not for "a key in profile"
        r"|\b(?:stands?|sits?|turns?|walks?|looks?|faces?|kneels?|leans?)\b[^.]{0,20}\bprofile\b"
        r"|\bprofile\s+(?:shot|close-?up|view|medium|two-shot)\b", re.I)
    # a face the text puts out of the picture, or an object's "face" / "mouth", is no visible face
    _G3_NO_FACE_RX = re.compile(
        r"\b(?:no|without)\s+(?:\w+\s+)?(?:faces?|eyes?)\b(?:\s+(?:visible|shown|in (?:frame|view|shot)))?"
        r"|\b(?:faces?|head)\s+(?:(?:is|are|stays?|remains?|kept|held|sits?)\s+)?(?:(?:fully|entirely|well)\s+)?"
        r"(?:out of (?:frame|view|shot|sight)|off[- ]?screen|cropped out|"
        r"(?:not|never)\s+(?:visible|shown|seen|in (?:frame|view|shot)))"
        r"|\b(?:watch|clock|dial|rock|cliff)\s+faces?\b|\bfaces?[- ](?:down|up)\b|\bmouth of (?:the|a|an)\b", re.I)
    _G3_BY_DESIGN_CLASSES = ("PROFILE_SIDE_ON", "BACK_TO_CAMERA", "SILHOUETTE", "LEAD_SECONDARY", "HEAD_DOWN")

    @classmethod
    def _is_face_free_insert_v2(cls, beat: Mapping[str, Any]) -> bool:
        """gap_g3_v1: `_is_face_free_insert`, plus a `lead_face_required: false` insert shot, or a close detail on hands
        / feet, whose framing and action name no face (it carries no "insert" word and no gate class). A face named in
        `opening_state` is in the first frame, so such a beat is never face-free."""
        if beat.get("lead_face_required") is not False:
            return False
        if cls._g3_names_a_face(str(beat.get("opening_state") or "")):
            return False
        if cls._is_face_free_insert(beat):
            return True
        gate = beat.get("framing_gate") if isinstance(beat.get("framing_gate"), Mapping) else {}
        if any(c in cls._G3_BY_DESIGN_CLASSES for c in (gate.get("classes") or [])):
            return False
        framing = str(beat.get("framing") or "")
        action = str(beat.get("action_summary") or "")
        role = str(beat.get("shot_role") or "").strip().lower()
        if cls._g3_names_a_face(f"{framing} {action}"):
            return False
        if role == "insert":
            return True
        return (kf_staging.framing_tier(framing) == "close" or "detail" in framing.lower()) and bool(
            cls._G3_BODY_RX.search(f"{framing} {action}"))

    @classmethod
    def _g3_names_a_face(cls, text: str) -> bool:
        return bool(cls._G3_FACE_RX.search(cls._G3_NO_FACE_RX.sub(" ", text)))

    @classmethod
    def strip_face_traits(cls, look: str) -> str:
        """`look` without its face clauses (face, hair, eyes, beard, glasses...): age, build, skin tone and clothing
        stay, so a hands-only insert keeps the skin tone and sleeves. A leading clause that names the face keeps the
        text before " with "."""
        clauses = [c.strip() for c in re.split(r"[,;]", look or "") if c.strip()]
        kept: List[str] = []
        for n, clause in enumerate(clauses):
            if not cls._FACE_TRAIT_RX.search(clause):
                kept.append(clause)
            elif n == 0:
                head = re.split(r"\s+with\s+", clause, maxsplit=1)[0].strip()
                if head and not cls._FACE_TRAIT_RX.search(head):
                    kept.append(head)
        return ", ".join(kept) if kept else "a realistic adult character"

    @staticmethod
    def _infer_lens_and_depth(framing: str, explicit_lens: Optional[str]) -> Tuple[int, str]:
        """Tự động chọn tiêu cự điện ảnh (Lens Psychology) và chiều sâu trường ảnh theo cỡ cảnh."""
        f_low = (framing or "").lower()
        if explicit_lens and explicit_lens.isdigit():
            mm = int(explicit_lens)
        elif any(k in f_low for k in ("insert", "macro", "extreme close")):
            mm = 100
        elif "close" in f_low:
            mm = 85
        elif any(k in f_low for k in ("over-the-shoulder", "ots", "profile")):
            mm = 50
        elif "wide" in f_low or "establishing" in f_low:
            mm = 24
        else:
            mm = 35

        if mm >= 85:
            dof_note = "shallow depth of field with creamy background bokeh isolating facial emotion"
        elif mm >= 50:
            dof_note = "natural cinematic depth with soft foreground/background separation"
        elif mm <= 28:
            dof_note = "deep architectural focus capturing full spatial geography and parallax"
        else:
            dof_note = "classic 35mm cinema depth balancing subject presence and lived-in environment"
        return mm, dof_note

    @staticmethod
    def _resolve_post_camera_motion(
        beat: Dict[str, Any],
        framing: str,
        is_climax: bool,
        allow_native_motion: bool,
        raw_cam_motion: str,
        shot_idx: int,
        stabilize: bool = False,
    ) -> str:
        """
        Quyết định chuyển động Virtual Camera Rig ở hậu kỳ (`MasterAssembler`) cho các shot khóa máy khi gen,
        giúp xóa bỏ cảm giác khung hình tĩnh chết cứng mà vẫn giữ Lip-Sync tuyệt đối ổn định.
        Khi `stabilize=True` (`world_rules.camera_stabilize_v1`), tắt hoàn toàn `handheld_subtle` và `drift_*`
        để loại bỏ 100% rung lắc bậc thang pixel; chỉ giữ `static` (hoặc `push_in`/`pull_out` subpixel ở cảnh cao trào).
        """
        explicit_post = (beat.get("post_camera_motion") or "").strip().lower()
        if stabilize:
            if allow_native_motion:
                return "static"
            if bool(beat.get("allow_post_zoom")):
                if explicit_post in ("push_in", "push_in_slow", "dolly_in", "zoom_in"):
                    return "push_in"
                if explicit_post in ("pull_out", "pull_out_slow", "dolly_out", "reveal"):
                    return "pull_out"
                if explicit_post in ("pan_right", "drift_right", "slider_right"):
                    return "pan_right"
                if explicit_post in ("pan_left", "drift_left", "slider_left"):
                    return "pan_left"
                if explicit_post in ("tilt_up", "pedestal_up"):
                    return "tilt_up"
                if explicit_post in ("tilt_down", "pedestal_down"):
                    return "tilt_down"
                if explicit_post in ("dolly_pan_right", "dolly_pan_left", "axial_cut_in"):
                    return explicit_post
            return "static"

        if explicit_post:
            return explicit_post

        if allow_native_motion:
            # Đã có chuyển động camera thật từ AI engine -> không chồng thêm zoom/pan số ở hậu kỳ
            return "static"

        mot_low = (raw_cam_motion or "").lower()
        if mot_low not in ("", "static", "locked", "locked-off", "none"):
            if any(k in mot_low for k in ("pull", "out", "back", "reveal")):
                return "pull_out"
            if any(k in mot_low for k in ("pan right", "drift right", "track right", "slider right")):
                return "drift_right"
            if any(k in mot_low for k in ("pan left", "drift left", "track left", "slider left")):
                return "drift_left"
            if any(k in mot_low for k in ("handheld", "breath", "float")):
                return "handheld_subtle"
            return "push_in"

        if is_climax:
            return "push_in"

        f_low = (framing or "").lower()
        if "wide" in f_low or "establishing" in f_low:
            return "drift_right" if shot_idx % 2 == 1 else "drift_left"
        if any(k in f_low for k in ("over-the-shoulder", "ots", "two-shot", "two shot")):
            return "handheld_subtle"
        if "close-up" in f_low and "medium" not in f_low:
            return "push_in" if shot_idx % 2 == 1 else "handheld_subtle"
        if shot_idx % 3 == 0:
            return "drift_right" if (shot_idx // 3) % 2 == 0 else "drift_left"
        return "static"

    @staticmethod
    def _match_window_key(win_key: str, chapter_id: Optional[str], beat_id: Optional[str]) -> Tuple[bool, bool]:
        """Return (beat_matched, chapter_matched) for a state_tracking or chapter-range key."""
        wk = (win_key or "").strip()
        if not wk:
            return False, False

        # An inserted-beat series id ("BA05": letter after the B) names one beat. It is not a beat range, and it is
        # never a chapter range either: read as a chapter range, "BA05" put the kitchen mug state on every CH05 shot.
        if re.match(r"^b[a-z][_\-]?\d+$", wk, flags=re.IGNORECASE):
            return bool(beat_id) and wk.upper() == str(beat_id).strip().upper(), False

        is_beat_key = bool(re.match(r"^(?:beat|b)[_\-\s]*\d+", wk, flags=re.IGNORECASE))
        if beat_id:
            bid = beat_id.strip()
            if wk.upper() == bid.upper():
                return True, False
            if is_beat_key:
                b_m = re.search(r"\d+", bid)
                nums = [int(x) for x in re.findall(r"\d+", wk)]
                if b_m and nums:
                    b_num = int(b_m.group(0))
                    if nums[0] <= b_num <= nums[-1]:
                        return True, False

        if not is_beat_key and chapter_id:
            cid = chapter_id.strip()
            if wk.upper() == cid.upper():
                return False, True
            ch_m = re.search(r"\d+", cid)
            nums = [int(x) for x in re.findall(r"\d+", wk)]
            if ch_m and nums:
                ch_num = int(ch_m.group(0))
                if nums[0] <= ch_num <= nums[-1]:
                    return False, True

        return False, False

    @staticmethod
    def wardrobe_sentence(wardrobe: str) -> str:
        """The chapter wardrobe as a sentence that overrides the base costume.

        `look_verbatim` is one paragraph that still names the base outfit, and the model cannot split it off, so a
        bare "Current scene wardrobe" line left the base clothing (flannel) in 7 of 12 CH06 keyframes (L58)."""
        return f"Current scene wardrobe: {str(wardrobe).strip().rstrip('.')}. This replaces any clothing described above."

    @classmethod
    def _resolve_chapter_wardrobe(
        cls, char_info: Dict[str, Any], chapter_id: str, beat_id: Optional[str] = None
    ) -> Optional[str]:
        """Wardrobe for one character: a beat key ("B09-B14") wins over its chapter key ("CH01")."""
        w_map = char_info.get("wardrobe_by_chapter") or {}
        if not isinstance(w_map, dict) or not w_map:
            return None
        if beat_id:
            for wk, val in w_map.items():
                if val and cls._match_window_key(str(wk), chapter_id=None, beat_id=beat_id)[0]:
                    return str(val).strip()
        if chapter_id in w_map and w_map[chapter_id]:
            return str(w_map[chapter_id]).strip()
        for wk, val in w_map.items():
            if not val:
                continue
            _, ch_matched = cls._match_window_key(str(wk), chapter_id=chapter_id, beat_id=None)
            if ch_matched:
                return str(val).strip()
        return None

    @staticmethod
    def _prop_elsewhere(prop: Mapping[str, Any], location_id: str) -> bool:
        """True when the prop names its locations (``locations``: list of location ids) and this shot is not in one.
        A prop without the key is placeless (legacy behaviour: it follows the text and the windows everywhere)."""
        locs = prop.get("locations")
        if not isinstance(locs, (list, tuple)) or not locs:
            return False
        return str(location_id) not in {str(x) for x in locs}

    _MICRO_PROP_CLAUSES_RE = re.compile(
        r"(?:"
        r",?\s*(?:and\s+|with\s+)?(?:a\s+|an\s+)?(?:faded\s+|tiny\s+|small\s+|fine[- ]print\s+|handwritten\s+|microscopic\s+)?"
        r"(?:pencil\s+|ink\s+)?(?:label|inscription|serial(?:\s+number)?|lettering|engraving|stamp|fine\s+print)"
        r"\s+(?:inside|tucked\s+inside|etched\s+into|printed\s+on|stenciled\s+on|written\s+inside)[^.,;]*"
        r"|\s+stenciled\s+['\"][^'\"]+['\"]"
        r"|\s+inside\s+the\s+f-hole\b[^.,;]*"
        r")",
        re.IGNORECASE,
    )

    @classmethod
    def filter_prop_description_for_scale(
        cls, desc: str, framing: str = "", *, is_insert: bool = False
    ) -> str:
        """Strip microscopic/interior prop text on Wide/Medium shots so I2V models never jump-cut to macro inserts."""
        raw = str(desc or "").strip()
        if not raw or is_insert:
            return raw
        f_low = (framing or "").strip().lower()
        if any(k in f_low for k in ("close-up", "closeup", "extreme close", "ecu", "macro", "insert")):
            return raw
        cleaned = cls._MICRO_PROP_CLAUSES_RE.sub("", raw)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip().rstrip(",")
        if raw.endswith(".") and not cleaned.endswith("."):
            cleaned += "."
        return cleaned

    @staticmethod
    def sanitize_prop_state_for_single_take(
        state_note: str, framing: str = "", *, is_insert: bool = False
    ) -> str:
        """Convert room-crossing underscore tokens into continuous single-frame physical states to prevent jump cuts."""
        raw = str(state_note or "").strip()
        if not raw or is_insert:
            return raw

        def _humanize_tok(m: re.Match[str]) -> str:
            tok = m.group(0)
            if "_" not in tok:
                return tok
            words = tok.replace("_", " ").strip()
            words = re.sub(
                r"\b(?:carried|walked|taken|moved)\s+(?:out|away|toward|into)\b",
                "held steadily",
                words,
                flags=re.IGNORECASE,
            )
            return words

        out = re.sub(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b", _humanize_tok, raw)
        return out

    @classmethod
    def _match_props(
        cls,
        chapter_id: str,
        combined_text: str,
        props_ledger: List[Dict[str, Any]],
        beat_id: Optional[str] = None,
        matched_out: Optional[List[str]] = None,
        location_id: Optional[str] = None,
        match: Optional[Callable[[str, Optional[str], Optional[str]], Tuple[bool, bool]]] = None,
        craft_s2: bool = False,
        *,
        framing: str = "",
        is_insert: bool = False,
        editorial_v5: bool = False,
        bible: Optional[Mapping[str, Any]] = None,
        in_frame_cast: Optional[Sequence[str]] = None,
    ) -> Tuple[str, str]:
        if not props_ledger:
            return "", "default"

        act_low = (combined_text or "").lower()
        notes: List[str] = []
        primary_specific_slug: Optional[str] = None
        fallback_chapter_slug: Optional[str] = None

        for prop in props_ledger:
            raw_id = str(prop.get("id") or "")
            raw_name = str(prop.get("name") or "")
            if location_id and cls._prop_elsewhere(prop, location_id):
                continue   # the prop lives in other places only: its state and description must not enter this shot
            desc = str(prop.get("description") or raw_name or raw_id).strip()

            explicit_kws = [str(k).strip().lower() for k in (prop.get("keywords") or []) if str(k).strip()]
            auto_tokens = [
                tok
                for tok in re.findall(r"[a-z0-9]+", f"{raw_id} {raw_name}".lower())
                if len(tok) >= 3 and tok not in cls.PROP_STOPWORDS and not tok.isdigit()
            ]
            search_terms: List[str] = list(dict.fromkeys(explicit_kws + auto_tokens))
            id_name_low = f"{raw_id} {raw_name}".lower()
            for leg_key, leg_syns in cls.LEGACY_PROP_SYNONYMS.items():
                if leg_key in id_name_low or leg_key in search_terms:
                    for syn in leg_syns:
                        if syn not in search_terms:
                            search_terms.append(syn)

            text_matched = False
            for kw in search_terms:
                if " " in kw:
                    if kw in act_low:
                        text_matched = True
                        break
                elif re.search(rf"\b{re.escape(kw)}(?:es|s)?\b", act_low):
                    text_matched = True
                    break

            beat_state_note = ""
            ch_state_note = ""
            beat_matched = False
            ch_matched = False
            for win_key, val in (prop.get("state_tracking") or {}).items():
                bm, cm = (match or cls._match_window_key)(str(win_key), chapter_id, beat_id)
                if bm and not beat_matched:
                    beat_matched = True
                    beat_state_note = str(val)
                if cm and not ch_matched:
                    ch_matched = True
                    ch_state_note = str(val)

            if is_insert:
                # Macro inserts depict ONLY their own focal prop(s): never pull unrelated props via chapter-wide fallback
                # or incidental background references when the prop's core noun is not named in the insert description.
                ch_matched = False
                if not (text_matched or beat_matched):
                    continue
            elif not (text_matched or beat_matched or ch_matched):
                continue
            state_note = beat_state_note if beat_matched else ch_state_note
            if bible is not None and in_frame_cast is not None:
                from muse_studio.core import still_scope as _still_scope

                if _still_scope.garment_belongs_only_to_absent_cast(
                    bible,
                    {"characters_present": list(in_frame_cast)},
                    prop,
                    state_note,
                ):
                    continue
                if state_note and _still_scope.state_names_absent_cast(bible, list(in_frame_cast), state_note):
                    if not text_matched:
                        continue
                    state_note = ""
            if matched_out is not None and raw_id:
                matched_out.append(raw_id)

            slug_src = re.sub(r"^prop_", "", (raw_id or raw_name).lower())
            slug = re.sub(r"[^a-z0-9]+", "_", slug_src).strip("_") or "default"
            if (text_matched or beat_matched) and primary_specific_slug is None:
                primary_specific_slug = slug
            elif ch_matched and fallback_chapter_slug is None:
                fallback_chapter_slug = slug

            eff_desc = (
                cls.filter_prop_description_for_scale(desc, framing, is_insert=is_insert)
                if editorial_v5
                else desc
            )
            eff_state = (
                cls.sanitize_prop_state_for_single_take(state_note, framing, is_insert=is_insert)
                if (editorial_v5 and state_note)
                else state_note
            )
            if (editorial_v5 or bible is not None) and eff_desc and eff_state:
                from muse_studio.core.cinematic_camera_v2 import sanitize_carried_prop_description as _san_carried_desc

                eff_desc = _san_carried_desc(eff_desc, eff_state)
            if eff_state:
                notes.append(f"Prop continuity ({eff_desc}): {_causal.end_sentence(eff_state, craft_s2)}")
            elif eff_desc:
                notes.append(f"Prop detail: {_causal.end_sentence(eff_desc, craft_s2)}")

        if editorial_v5 and notes and not is_insert:
            notes.append(
                "Single-scale continuity lock: maintain the exact opening camera distance and room background "
                "throughout the take with zero mid-shot jump cut or macro zoom-in."
            )

        prop_tag = primary_specific_slug or fallback_chapter_slug or "default"
        return " ".join(notes), prop_tag

    @classmethod
    def _extract_relevant_props(
        cls,
        chapter_id: str,
        action_text: str,
        props_ledger: List[Dict[str, Any]],
        beat_id: Optional[str] = None,
        dialogue: Optional[str] = None,
        narration: Optional[str] = None,
    ) -> str:
        combined = " ".join(x for x in (action_text, dialogue, narration) if x)
        notes, _ = cls._match_props(chapter_id, combined, props_ledger, beat_id=beat_id)
        return notes

    SIXPART_SCOPE_FACE = (
        "Reference scope: use the reference image only for the face and identity, not for clothing or background; "
        "clothing and setting follow the written descriptions."
    )
    SIXPART_SCOPE_PROP = (
        "Reference scope: use the reference image only for the prop and framing; no face is shown."
    )
    SIXPART_LOCK_FACE = (
        "Identity lock: keep the exact face, hair, skin tone and body proportions of the reference "
        "from the first frame to the last."
    )
    SIXPART_LOCK_PROP = (
        "Identity lock: keep the prop's shape and colour, and any visible hand's skin tone and sleeve, "
        "identical to the reference."
    )
    SIXPART_NEGATIVES = (
        "No face drift, no body-proportion change, no clothing deformation, no finger deformation, "
        "no clipping, no skin smoothing."
    )

    @classmethod
    def _sixpart_prompt(cls, sections: Dict[str, str], faces_visible: bool, no_face: bool = False) -> str:
        """Arm B layout: one labelled line per section, the reference scope and identity lock under Characters."""
        sections = dict(sections)
        scope = cls.SIXPART_SCOPE_FACE if faces_visible else cls.SIXPART_SCOPE_PROP
        lock = cls.SIXPART_LOCK_FACE if faces_visible else cls.SIXPART_LOCK_PROP
        sections["Characters"] = f"{sections['Characters']} {scope} {lock}"
        negatives = cls.SIXPART_NEGATIVES
        if no_face:   # gap_g3_v1: not even a negative names a face
            negatives = negatives.replace("No face drift, no body-proportion", "No body-proportion")
        sections["Restrictions"] = f"{sections['Restrictions']} {negatives}"
        lines = []
        for label in SIXPART_LABELS:
            text = re.sub(r"\s+", " ", sections[label]).strip()
            lines.append(f"{label}: {text}")
        return "\n".join(lines)

    @staticmethod
    def _check_ascii_reference(path: Any, shot_id: str, role: str) -> None:
        """Muse answers HTTP 400 to an upload whose file name has non-ASCII characters; fail at compile instead."""
        name = Path(str(path)).name
        if name and not name.isascii():
            raise ReferenceFileNameError(
                f"{shot_id}: {role} file name {name!r} has non-ASCII characters; "
                "rename the file to ASCII (letters, digits, _ . -) before compiling"
            )

    @classmethod
    def compile_shots(
        cls,
        bible: Dict[str, Any],
        beats: List[Dict[str, Any]],
        audio_mode: str = "native_drama",
        anchors_dir: Optional[Path] = None,
        keyframes_map: Optional[Dict[str, str]] = None,
        strict_bible: bool = True,
        cinematic_cutaways: bool = False,
        prompt_style: str = PROMPT_STYLE_DEFAULT,
        long_shots: Optional[bool] = None,
        request_10s: Optional[bool] = None,
        treatment_dir: Optional[Path] = None,
        keyframe_bindings: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        """
        Biên dịch toàn bộ beats + story_bible thành `shots_manifest`.
        audio_mode: 'native_drama' (mặc định) hoặc 'hybrid_narrated'.
        prompt_style: 'default' (arm A, frozen byte-for-byte) or 'sixpart' (arm B, opt-in labelled layout).
        long_shots: silent/action beats generate 10 s clips with an 8 s trim (7-9 s) instead of 5 s / 3.5 s.
            None reads `world_rules.long_shots` of the story bible (default off: existing projects compile unchanged).
        request_10s: request a 10 s clip for every shot and take the used window by trim (see REQUEST_10S_KEY). None reads
            `world_rules.muse_request_10s` of the story bible (default off: a project without the key keeps its legacy
            durations, prompts and render fingerprints).
        """
        if audio_mode not in ("native_drama", "hybrid_narrated"):
            raise ValueError(f"audio_mode không hợp lệ: {audio_mode}")
        if prompt_style not in PROMPT_STYLES:
            raise ValueError(f"prompt_style không hợp lệ: {prompt_style} (one of {', '.join(PROMPT_STYLES)})")
        sixpart = prompt_style == PROMPT_STYLE_SIXPART
        if long_shots is None:
            long_shots = bool((bible.get("world_rules") or {}).get("long_shots"))
        long_shots = bool(long_shots)
        if request_10s is None:
            request_10s = bool((bible.get("world_rules") or {}).get(cls.REQUEST_10S_KEY))
        request_10s = bool(request_10s)

        bible_errors = cls.validate_story_bible(bible, anchors_dir=anchors_dir, strict_files=False)
        if strict_bible and bible_errors:
            raise StoryBibleError("Story Bible có lỗi nghiêm trọng: " + " | ".join(bible_errors))

        authored_beats = list(beats)  # before staging adds cutaways (their short trims are legitimate)
        beats, staging_review = plan_staging(bible, beats, include_optional=cinematic_cutaways)
        char_map: Dict[str, Dict[str, Any]] = {c["id"]: c for c in bible.get("characters", [])}
        from muse_studio.core import director_treatment as _dt_top
        from muse_studio.core import genre_directing as _gd_top

        if _dt_top.enabled(bible):
            _dt_top.apply_treatment_guidance(beats, bible, project_dir=treatment_dir)
        if _gd_top.enabled(bible):
            _gd_top.apply_genre_directing_pass(
                beats,
                bible,
                char_names={cid: str(c.get("name") or cid) for cid, c in char_map.items()},
            )
        loc_map: Dict[str, Dict[str, Any]] = {loc["id"]: loc for loc in bible.get("locations", [])}
        props_ledger: List[Dict[str, Any]] = bible.get("props_ledger", [])
        visual_style = bible.get("world_rules", {}).get(
            "visual_style",
            "cinematic photorealistic 35mm film, realistic lighting, natural film grain"
        )

        shots: List[Dict[str, Any]] = []
        short_use_shot_ids: set = set()   # silent shots that use a short trim from the 10 s take
        prev_chapter = None
        prev_location = None
        carried_props = kf_staging.CarriedProps(props_ledger, beats)  # D2: props that already left the scene
        blk_states = None
        lg_graph = _lgraph.load(bible)   # location_graph_v1 (default OFF)
        if ((bible.get("world_rules") or {}).get("blocking_v1")) is True:  # blocking_v1 (default OFF): scene marks
            from muse_studio.core import blocking as _blocking
            blk_states = _blocking.resolve(bible, beats, lg_graph)
        # causal_state_v1 (default OFF): state_in / state_out per shot, carried film-wide
        cs_states = _causal.resolve(bible, beats, cls._match_window_key) if _causal.causal_enabled(bible) else None
        # treatment_v1 (default OFF): treatment.md restraint governs post motion, its curve picks the climax
        scope_on = _causal.scope_enabled(bible)   # treatment_scope_v1 (default OFF)
        treatment = _causal.read_treatment(treatment_dir, scope_on) if _causal.treatment_enabled(bible) else {}
        # shot_grammar_v1 (default OFF): the treatment's grammar table sets motion / angle and dialogue shot length
        grammar = _causal.read_grammar(treatment_dir, scope_on) if _causal.grammar_enabled(bible) else {}
        grammar_on = _causal.grammar_enabled(bible)
        # the treatment's global locked-off restraint rule, when treatment_v1 or shot_grammar_v1 applies it
        locked_rule = (treatment if treatment.get("locked_off") else
                       _causal.read_treatment(treatment_dir, scope_on) if grammar.get("locked_off") else {}
                       ).get("locked_rule")
        causal_warnings: List[str] = []
        g3_on = _causal.gap_g3_enabled(bible)   # gap_g3_v1 (default OFF): chapter charge, voice pin warnings, face-free insert text
        g3_charge = _causal.read_charge(treatment_dir) if g3_on else {}
        addressee_on = (bible.get("world_rules") or {}).get("addressee_v1") is True   # default OFF
        from muse_studio.core import framing_gate as _framing_gate
        scene_boundary_on = (bible.get("world_rules") or {}).get("scene_boundary_v1") is True   # default OFF
        readable_insert_on = _readable_insert.enabled(bible)   # readable_insert_v1, default OFF
        persona_on = (bible.get("world_rules") or {}).get("persona_v1") is True   # default OFF
        # shot_design_v1 (WP D1, default OFF): no bible trait / habit lines; one appearance line per face in frame
        sd_on = (bible.get("world_rules") or {}).get("shot_design_v1") is True
        traits_on = persona_on and not sd_on
        craft_s2 = (bible.get("world_rules") or {}).get("craft_s2_v1") is True
        silent_mouth_on = (bible.get("world_rules") or {}).get("silent_mouth_v1") is True   # default OFF
        wording_on = (bible.get("world_rules") or {}).get("wording_lint_v1") is True   # default OFF
        speech_only_on = (bible.get("world_rules") or {}).get("dialogue_speech_only_v1") is True   # default OFF
        cam_stab_on = (bible.get("world_rules") or {}).get("camera_stabilize_v1") is True   # default OFF
        cinema_staging_v2_on = (bible.get("world_rules") or {}).get("cinema_staging_v2") is True   # default OFF
        ambience_on = _ambience.enabled(bible)   # ambience_lint_v1 (default OFF)
        g1_carry = _g1.emotion_carry(bible, beats) if _g1.enabled(bible) else {}   # gap_g1_v1 (default OFF)
        g1_weather = _g1.scene_weather_map(bible, beats) if _g1.enabled(bible) else None
        cast_cap =cls.routed_cast_cap(bible) if blk_states is not None else None
        edge_on = blk_states is not None and _blocking.edge_enabled(bible)   # presence_edge_v1 (default OFF)
        cap_dropped: List[Tuple[str, Dict[str, Any]]] = []
        carry_on = (bible.get("world_rules") or {}).get("model_first_preprod_v1") is True   # default OFF
        if carry_on:
            try:
                from . import preprod_carry as _carry
            except ImportError:  # pragma: no cover - legacy flat import path
                from core import preprod_carry as _carry
        editorial_v5_on = (bible.get("world_rules") or {}).get("editorial_continuity_v5") is True
        live_grammar_on = (bible.get("world_rules") or {}).get("live_action_grammar_v1") is True
        cinema_v2_on = bool(
            (bible.get("world_rules") or {}).get("cinematic_camera_v2") is True
            or (bible.get("world_rules") or {}).get("cinema_v2") is True
        )
        sdh_on = (bible.get("world_rules") or {}).get("sdh_v1") is True   # default OFF
        if sdh_on:
            try:
                from . import sdh_subtitles as _sdh
            except ImportError:  # pragma: no cover - legacy flat import path
                from core import sdh_subtitles as _sdh
        # location_graph_v1 (default OFF): time_of_day per shot, the matching time-variant plate

        for idx, b in enumerate(beats, start=1):
            chapter_id = b.get("chapter_id") or "CH01"
            beat_id = b.get("beat_id")
            shot_id = b.get("shot_id") or f"SHOT_{idx:03d}_{chapter_id}"
            loc_id = b.get("location") or next(iter(loc_map.keys()), "LOC_DEFAULT")
            loc_info = loc_map.get(loc_id, {})
            loc_name = loc_info.get("name", loc_id)
            loc_desc = loc_info.get("look_verbatim", "realistic modern interior")
            if cinema_staging_v2_on and (bible.get("world_rules") or {}).get("blank_sign_v1") is True:
                from muse_studio.core import sequence_continuity as _seq_sc_lbl

                loc_desc = _seq_sc_lbl.scrub_named_set_signage(loc_desc)
            set_facts = loc_info.get("set_facts", [])
            set_facts_str = ("Set layout lock: " + "; ".join(set_facts) + ".") if set_facts else ""

            chars_present = extras_last(b.get("characters_present"), char_map)
            blk_in_b = b.get("blocking") if isinstance(b.get("blocking"), dict) else {}
            has_explicit_blk_in_frame = (
                "in_frame" in blk_in_b and isinstance(blk_in_b.get("in_frame"), list)
            )
            visible_chars = (
                extras_last(blk_in_b["in_frame"], char_map)
                if has_explicit_blk_in_frame
                else list(chars_present)
            )
            frame_chars = visible_chars if has_explicit_blk_in_frame else chars_present
            beat_audio_mode = str(b.get("audio_mode") or "").strip().upper()
            is_offscreen_vo = (beat_audio_mode == "NATIVE_OFFSCREEN_VO") or bool(b.get("offscreen_narrator"))
            is_hybrid_vo_beat = (beat_audio_mode == "HYBRID_VO")
            cinematic_cam_on = bool((bible.get("world_rules") or {}).get("cinematic_camera_v2"))
            flow_dur_on = bool((bible.get("world_rules") or {}).get("flow_duration_plan_v1"))
            editorial_v5_on = bool((bible.get("world_rules") or {}).get("editorial_continuity_v5"))
            from muse_studio.core import genre_directing as _gd

            spatial_cont_on = bool((bible.get("world_rules") or {}).get("spatial_continuity_v1"))
            gd_on = _gd.enabled(bible)
            speaker = b.get("speaker")
            if not speaker and (cinematic_cam_on or spatial_cont_on):
                _sid_fb = str(b.get("speaker_id") or "").strip()
                if _sid_fb and _sid_fb in char_map and _sid_fb.upper() not in ("OFFSCREEN_NARRATOR", "NARRATOR"):
                    speaker = _sid_fb
            stage = b.get("staging_plan") or {}
            state_insert = stage.get("kind") == "state_insert"
            source_action = stage.get("kind") == "source_action"
            listener_reaction = stage.get("kind") == "reaction"
            has_explicit_empty_chars = ("characters_present" in b) and len(frame_chars) == 0 and not stage.get("character_id")
            is_vo_speaker = is_offscreen_vo or has_explicit_empty_chars or (not frame_chars and not b.get("dialogue"))
            on_cam_speaker = None if is_vo_speaker else speaker
            primary_char = char_map[stage["character_id"]] if stage.get("character_id") else cls._match_character(
                on_cam_speaker, frame_chars, char_map
            )
            if blk_states is not None and not stage and not on_cam_speaker and not b.get("dialogue") and len(frame_chars) >= 2:
                # H26 (blocking_v1): a silent unstaged beat follows the actor its action names, not the first listed
                subject_cid = cls.action_subject(b.get("action_summary") or "", frame_chars, char_map)
                if subject_cid:
                    primary_char = char_map[subject_cid]
            listen_cast = cls.listener_shot_cast(b, char_map)   # line_split_v1: the shot draws the listener
            if listen_cast:
                primary_char = listen_cast[0]
            primary_cid = primary_char.get("id") or (frame_chars[0] if frame_chars else "CHAR_DEFAULT")
            blk_explicit_empty = has_explicit_blk_in_frame and len(visible_chars) == 0 and not stage.get("character_id")
            from muse_studio.core import cinema_grammar_v3 as _cg3_sc

            v3_craft_sc = _cg3_sc.enabled(bible)
            rc_sc = _cg3_sc.get_resolved_craft(b) if v3_craft_sc else None
            v3_sc_errs: List[Dict[str, Any]] = list(b.get("camera_craft_errors") or []) if v3_craft_sc else []
            if v3_craft_sc and rc_sc is None and (isinstance(b.get("camera_craft"), Mapping) or _cg3_sc._detect_unsafe_face_blind_reveal(b)):
                rc_sc, fresh_errs = _cg3_sc.validate_and_resolve_craft_request(b, loc_map.get(loc_id))
                if fresh_errs:
                    v3_sc_errs.extend(fresh_errs)
            v3_env_sc = bool(rc_sc and rc_sc.get("technique") in ("environment_static", "environment_lateral_slider"))
            v3_fw_sc = bool(rc_sc and rc_sc.get("technique") == "footwear_detail_static")
            v3_arr_tilt_sc = bool(rc_sc and rc_sc.get("technique") == "arrival_tilt_feet_to_hand")
            v3_face_free_detail_sc = v3_fw_sc or v3_arr_tilt_sc
            v3_hd_sc = bool(rc_sc and rc_sc.get("technique") == "high_diagonal_35_static")
            v3_moving_sc = bool(rc_sc and rc_sc.get("allow_native_motion") is True)
            v3_rack_sc = bool(rc_sc and rc_sc.get("technique") == "rack_focus_static")

            # A beat with nobody present (or empty blocking.in_frame) is an empty setting: no cast, no character reference.
            empty_scene = (not state_insert) and (
                v3_env_sc
                or bool(b.get("empty_scene"))
                or blk_explicit_empty
                or has_explicit_empty_chars
                or (not frame_chars and not on_cam_speaker and not stage.get("character_id"))
            )
            if state_insert or empty_scene:
                primary_char, primary_cid = {}, None
            if empty_scene:
                listen_cast = None
                chars_present = []
                frame_chars = []
            char_desc = "" if (state_insert or empty_scene) else primary_char.get("look_verbatim", "a realistic adult character")
            faceless_craft = str(b.get("shot_craft") or "").strip().lower() in (
                "architectural_establishing",
                "pillow_atmospheric_cutaway",
                "overhead_90_tabletop",
                "macro_prop_insert",
            )
            face_free_insert = (
                (cls._is_face_free_insert_v2(b) if g3_on else cls._is_face_free_insert(b))
                or (faceless_craft and b.get("lead_face_required") is False)
                or bool(rc_sc and rc_sc.get("faces") == "forbidden")
            )
            if face_free_insert and char_desc:
                char_desc = cls.strip_face_traits(char_desc)
            no_face = (g3_on and face_free_insert) or bool(rc_sc and rc_sc.get("faces") == "forbidden")   # gap_g3_v1 & v3 face-free profiles
            gd_clauses = (
                _gd.compile_prompt_clauses(
                    b,
                    bible,
                    no_face=bool(no_face or face_free_insert or state_insert),
                    empty_scene=empty_scene,
                    compact=sixpart,
                )
                if gd_on
                else {}
            )
            lens_guard = "" if no_face else " Nobody looks into the lens."
            wardrobe = "" if (empty_scene or state_insert) else (
                (b.get("wardrobe_override") or "").strip() or cls._resolve_chapter_wardrobe(primary_char, chapter_id, beat_id)
            )
            if wardrobe and char_desc:
                sep = " " if char_desc.rstrip().endswith(".") else ". "
                char_desc = f"{char_desc.rstrip()}{sep}{cls.wardrobe_sentence(wardrobe)}"
            persona_cue = ""
            if (persona_on or craft_s2) and primary_char and not face_free_insert:
                traits = _persona.traits_text(primary_char) if traits_on else ""
                if traits:
                    sep = " " if char_desc.rstrip().endswith(".") else ". "
                    char_desc = f"{char_desc.rstrip()}{sep}{traits}."
                tone_text = f"{b.get('subtext') or ''} {b.get('acting_note') or ''} {b.get('tone') or ''} {b.get('action_summary') or ''}"
                cue = str(b.get("performance") or "").strip()
                if not cue and not listen_cast and not str(stage.get("visible_behavior") or "").strip():
                    cue = _g1.derived_cue(g1_carry, beat_id, primary_cid, primary_char, tone_text,   # Q12 carry
                                          str(b.get("emotion") or "") if craft_s2 else None)
                if cue:   # authored `performance` / `visible_behavior` win; the derived cue only fills a beat with neither
                    persona_cue = f" Performance: {cue.rstrip('.')}."
            gd_perf_added = ""
            if gd_clauses.get("performance_clause") and not empty_scene and not face_free_insert:
                gd_perf_added = f" {gd_clauses['performance_clause']}"
                persona_cue = f"{persona_cue}{gd_perf_added}".rstrip()

            voice_char = listen_cast[1] if listen_cast else primary_char
            voice_prof = voice_char.get("voice_profile", "calm, natural measured English voice")
            # Ưu tiên hướng nhìn DOP dàn dựng riêng theo cảnh (b["gaze"]), fallback về axis_gaze mặc định của nhân vật
            if empty_scene or v3_face_free_detail_sc:
                locked_gaze = ""
            else:
                locked_gaze = b.get("gaze") or primary_char.get("axis_gaze") or "looking screen-right"
            if (
                (cinematic_cam_on or (bible.get("world_rules") or {}).get("spatial_continuity_v1") is True)
                and not empty_scene
                and not v3_face_free_detail_sc
                and str(b.get("look_room_grammar") or "").strip() != "short_sided_tension"
                and str(b.get("continuity_role") or "") not in ("character_entrance", "character_exit", "occupant_turn_reaction")
            ):
                _blk_pre = blk_states[idx - 1] if blk_states is not None else (b.get("blocking") if isinstance(b.get("blocking"), dict) else {})
                _pres_pre = list((_blk_pre or {}).get("present") or b.get("scene_cast") or frame_chars or [])
                if len(_pres_pre) >= 2:
                    _foc_pre = str(b.get("on_camera_listener") or primary_cid or "").strip()
                    _marks_pre = (_blk_pre or {}).get("marks") if isinstance((_blk_pre or {}).get("marks"), dict) else {}
                    _sp_pre = (b.get("blocking") or {}).get("screen_positions") if isinstance(b.get("blocking"), dict) else {}
                    _side_pre = ""
                    if isinstance(_marks_pre, dict) and isinstance(_marks_pre.get(_foc_pre), dict):
                        _side_pre = str(_marks_pre[_foc_pre].get("side") or "").lower()
                    elif isinstance(_sp_pre, dict) and _sp_pre.get(_foc_pre):
                        _side_pre = str(_sp_pre[_foc_pre]).lower().replace("screen-", "")
                    if _side_pre == "left":
                        locked_gaze = "looking screen-right"
                    elif _side_pre == "right":
                        locked_gaze = "looking screen-left"

            framing = b.get("framing") or "Medium Shot"
            if g3_on and not b.get("framing"):   # gap_g3_v1 (F03): an unframed beat takes its chapter's charge
                framing = cls.charge_default_framing(g3_charge, chapter_id) or framing
            is_multi = False if empty_scene else cls._is_multi_person_shot(framing, frame_chars)
            dialogue = b.get("dialogue")
            if speech_only_on and isinstance(dialogue, str) and not is_offscreen_vo:   # dialogue_speech_only_v1 (ship1 D63)
                dialogue = cls.speech_only(dialogue) or None
                if dialogue:
                    dialogue, _rep = cls.collapse_repeated_words(dialogue)
                    for _r in _rep:
                        causal_warnings.append(f"SPEECH_REPEAT_COLLAPSED ({beat_id}): '{_r}' became '{_r.split()[0]}'")
            narration = b.get("narration")
            pre_s, pre_text = cls.pre_action_plan(b, request_10s or editorial_v5_on or flow_dur_on)
            action_raw = b.get("action_summary") or "Character maintains composed presence in the scene."
            if v3_env_sc and rc_sc is not None:
                _has_cast_act_sc = any(
                    any(len(t) >= 3 and re.search(rf"\b{re.escape(t)}\b", str(action_raw), re.I) for t in str(cm.get("name") or "").split()[:1])
                    for cm in char_map.values()
                    if isinstance(cm, Mapping)
                )
                if _has_cast_act_sc or not str(b.get("action_summary") or "").strip():
                    action_raw = str(
                        rc_sc.get("setting_clause")
                        or "Quiet unoccupied architectural frame holding steady ambient lighting with zero people."
                    )
            elif v3_fw_sc and _cg3_sc._FACE_PROSE_FORBIDDEN_RE.search(str(action_raw)):
                action_raw = "One deliberate weight-bearing footstep settles cleanly across the floor surface; shoes and lower hems only."
            elif v3_arr_tilt_sc and _cg3_sc._FACE_ONLY_FORBIDDEN_RE.search(str(action_raw)):
                action_raw = (
                    "Footwear plants cleanly to a halt beside the wooden room door threshold as the camera executes one smooth "
                    "vertical tilt-up to waist height where a flat palm gently pushes the unlatched door panel slightly ajar."
                )
            action_safe = action_raw if source_action else cls.sanitize_hand_action(action_raw)
            if cinema_staging_v2_on and (bible.get("world_rules") or {}).get("blank_sign_v1") is True:
                from muse_studio.core import sequence_continuity as _seq_sc_act

                action_safe = _seq_sc_act.scrub_named_set_signage(action_safe)
            if wording_on and cls._BLOOD_LOOK_RE.search(action_safe):
                action_safe = cls.lint_wording(action_safe)
                causal_warnings.append(f"WORDING_REWRITTEN ({beat_id}): blood-like eye wording became '{cls.TEARS_WORDING}'")
            subtext_note = (b.get("subtext") or b.get("acting_note") or "").strip()
            foreground_elem = (b.get("foreground_element") or "").strip()
            shot_role = (b.get("shot_role") or "").strip() or (
                "establishing" if "wide" in framing.lower() else ("dialogue" if dialogue else "reaction_or_action")
            )
            cutaway_type = b.get("cutaway_type")
            is_prop_insert = cutaway_type == "prop_insert"
            blk = None
            if blk_states is not None:  # blocking_v1: presence, marks, plate and plate-aware set facts of this shot
                blk = _blocking.shot_blocking(
                    blk_states[idx - 1], b, framing=framing, chars_present=chars_present, primary_cid=primary_cid,
                    char_map=char_map, loc=loc_info, empty=empty_scene, cast_cap=cast_cap,
                    presence_edge=edge_on, insert=bool(state_insert or source_action or is_prop_insert or face_free_insert
                                or "insert" in framing.lower()))
                if isinstance((b.get("blocking") or {}).get("barrier_slots"), dict):
                    blk["barrier_slots"] = dict(b["blocking"]["barrier_slots"])
                if v3_hd_sc:
                    blk["plate"] = "elev_diag_35"
                    # Preserve CS2 bank side parity on elevated overview so blocking_v1 cannot collapse opposite banks
                    _b_sp = (b.get("blocking") or {}).get("screen_positions") if isinstance(b.get("blocking"), Mapping) else None
                    if isinstance(_b_sp, Mapping) and isinstance(blk.get("marks"), dict):
                        for _cid_hd, _sp_hd in _b_sp.items():
                            _sd_hd = "left" if "left" in str(_sp_hd).lower() else ("right" if "right" in str(_sp_hd).lower() else "")
                            if _sd_hd and isinstance(blk["marks"].get(_cid_hd), dict):
                                blk["marks"][_cid_hd]["side"] = _sd_hd
                if v3_env_sc and isinstance(blk.get("set_facts"), list):
                    _cast_first_names = [
                        str(c.get("name") or "").split()[0]
                        for c in char_map.values()
                        if isinstance(c, Mapping) and len(str(c.get("name") or "").split()) > 0 and len(str(c.get("name") or "").split()[0]) >= 3
                    ]
                    blk["set_facts"] = [
                        sf for sf in blk["set_facts"]
                        if not any(re.search(rf"\b{re.escape(fn)}\b", str(sf), re.I) for fn in _cast_first_names)
                    ]
                set_facts_str = ("Set layout lock: " + "; ".join(blk["set_facts"]) + ".") if blk["set_facts"] else ""
                if blk.get("cast_dropped"):  # the routed model's cast cap trimmed this wide: name who is out
                    cap_dropped.append((shot_id, blk))
                    chars_present = [c for c in chars_present if c not in blk["cast_dropped"]]
                    is_multi = cls._is_multi_person_shot(framing, chars_present)
            # G09 / WP-O: an at-rest director prop insert ("no hands") MUST keep the hand out even when blocking_v1 is OFF!
            insert_at_rest = cls.prop_insert_at_rest(cutaway_type, stage, action_raw)
            framing_p = cls.group_framing_label(framing, blk["in_frame"]) if blk is not None else framing
            if is_prop_insert and not stage:
                action_safe = action_safe.replace(
                    "A hand moves into frame and gently rests on ",
                    "The hovering hand lowers and the fingertips gently rest on ",
                    1,
                )
            _eff_action_cast = list((blk.get("in_frame") if blk else None) or frame_chars or [])
            if (editorial_v5_on or live_grammar_on or cinema_v2_on) and not source_action and not is_prop_insert:
                from muse_studio.core.action_sanitizers import (
                    has_large_parked_vehicle as _has_veh,
                    sanitize_absent_cast_touch as _san_touch,
                    sanitize_carry_then_load_action as _san_load,
                    sanitize_crowd_onlooker_lead_in as _san_crowd,
                    sanitize_facial_micro_detail_for_wide_scale as _san_face_wide,
                    sanitize_heavy_case_bench_setdown as _san_case_set,
                    sanitize_off_frame_accompaniment as _san_off_acc,
                    sanitize_pedestrian_ghost_vehicle_departure as _san_ghost_veh,
                    sanitize_phantom_tailgate_lean as _san_tailgate,
                    sanitize_semicolon_secondary_clause as _san_semi,
                    sanitize_solo_unnamed_bystanders as _san_byst,
                    sanitize_t0_arrival_action as _san_arr_t0,
                    sanitize_trailing_before_walk_clause as _san_bwalk,
                    sanitize_wide_tabletop_micro_action as _san_wide_paper,
                    sanitize_worn_gear_manipulation as _san_gear,
                )
                _off_cast = list((blk.get("off_frame") if blk else None) or [])
                action_safe = _san_semi(
                    action_safe,
                    off_frame_ids=_off_cast,
                    char_map=char_map,
                    has_exit=bool((blk or {}).get("exit_side")),
                )
                action_safe = _san_wide_paper(
                    action_safe,
                    framing=framing,
                    is_insert=bool(is_prop_insert or state_insert or face_free_insert or "insert" in framing.lower()),
                )
                action_safe = _san_case_set(
                    action_safe,
                    is_insert=bool(is_prop_insert or state_insert or face_free_insert or "insert" in framing.lower()),
                )
                action_safe = _san_face_wide(
                    action_safe,
                    framing=framing,
                    is_insert=bool(is_prop_insert or state_insert or face_free_insert or "insert" in framing.lower()),
                )
                action_safe = _san_gear(action_safe)
                action_safe = _san_load(action_safe)
                action_safe = _san_tailgate(action_safe)
                action_safe = _san_bwalk(action_safe, has_exit=bool((blk or {}).get("exit_side")))
                if _eff_action_cast:
                    action_safe = _san_ghost_veh(action_safe, in_frame_ids=_eff_action_cast, char_map=char_map)
                if _eff_action_cast:
                    action_safe = _san_crowd(action_safe, in_frame_count=len(_eff_action_cast))
                if _eff_action_cast and all(
                    str(ec) in _eff_action_cast for ec in ((blk or {}).get("enter_side") or {})
                ):
                    action_safe = _san_arr_t0(action_safe)
                if _off_cast:
                    action_safe = _san_off_acc(
                        action_safe,
                        off_frame_ids=_off_cast,
                        in_frame_ids=_eff_action_cast,
                        char_map=char_map,
                    )
                action_safe = _san_byst(
                    action_safe,
                    in_frame_ids=_eff_action_cast,
                    has_enter=bool((blk or {}).get("enter_side")),
                )
                action_safe = _san_touch(
                    action_safe,
                    in_frame_ids=_eff_action_cast,
                    char_map=char_map,
                    has_enter=bool((blk or {}).get("enter_side")),
                )
            _is_any_insert_shot = bool(
                is_prop_insert or state_insert or face_free_insert or "insert" in framing.lower()
            )
            action_sanitized_from: Optional[str] = None
            if cinema_staging_v2_on and not _is_any_insert_shot and not bool(b.get("preserve_prop_action")):
                from muse_studio.core import cinema_staging_v2 as _cs2_sc

                _act_before_cs2 = action_safe
                action_safe = _cs2_sc.sanitize_character_shot_prop_physics(action_safe)
                if action_safe != _act_before_cs2:
                    action_sanitized_from = _act_before_cs2
                if pre_text:
                    pre_text = _cs2_sc.sanitize_character_shot_prop_physics(pre_text)
            combined_beat_text = f"{action_safe} {dialogue or ''} {narration or ''}" + (f" {pre_text}" if pre_text else "")
            cs_matched: List[str] = []
            prop_beat_id = _causal.effective_prop_beat_id(b)
            prop_notes, prop_tag = cls._match_props(
                chapter_id=chapter_id,
                combined_text=combined_beat_text,
                props_ledger=props_ledger,
                beat_id=prop_beat_id,
                matched_out=cs_matched,
                location_id=loc_id,
                match=_causal.window_matcher(bible, cls._match_window_key),
                craft_s2=craft_s2,
                framing=framing,
                is_insert=bool(is_prop_insert or state_insert or face_free_insert or "insert" in framing.lower()),
                editorial_v5=editorial_v5_on,
                bible=bible if (editorial_v5_on or live_grammar_on or cinema_v2_on) else None,
                in_frame_cast=(
                    list((blk.get("in_frame") if blk else None) or frame_chars or [])
                    if (editorial_v5_on or live_grammar_on or cinema_v2_on)
                    else None
                ),
            )
            if state_insert or source_action:
                prop_tag = re.sub(r"[^a-z0-9]+", "_", stage["prop_id"].lower()).strip("_")
                prop_notes = f"Prop: {_causal.end_sentence(stage['prop_description'], craft_s2)}"
                if state_insert:
                    prop_notes += f" Established state: {_causal.end_sentence(stage['state'], craft_s2)}"
            elif listener_reaction or v3_env_sc:
                prop_notes, prop_tag = "", "default"
            prop_state_carried = ""
            if not stage and not v3_env_sc:
                carried_here = carried_props.at(
                    b.get("prop_source_beat_id") or beat_id,
                    chapter_id,
                    is_pre_anchor_fill=(not prop_beat_id and not b.get("prop_source_beat_id")),
                )
                if loc_id and carried_here:   # prop `locations`: a prop that lives elsewhere is not carried out of this scene
                    elsewhere = {str(p.get("id") or "") for p in props_ledger or [] if cls._prop_elsewhere(p, loc_id)}
                    carried_here = [c for c in carried_here if c[0] not in elsewhere]
                prop_state_carried = kf_staging.carried_state_text(carried_here)
            _loc_type_u = str(loc_info.get("location_type") or "").strip().upper()
            _loc_blob_amb = f"{loc_info.get('name', '')} {loc_info.get('look_verbatim', '')}".lower()
            _is_ext_loc_any = (
                _loc_type_u == "EXT"
                or bool(re.search(
                    r"\b(?:exterior|ext\.|outdoor|asphalt|streetlamp|sidewalk|service\s+walk|chain-link|fence|curb|alley|courtyard|parking\s+lot|dock|pier|porch|driveway|roadway)\b",
                    _loc_blob_amb,
                ))
            )
            _default_amb = (
                "quiet realistic outdoor ambient tone"
                if _is_ext_loc_any
                else "quiet realistic interior ambient tone"
            )
            ambient = loc_info.get("ambient_sound") or cls.DEFAULT_AMBIENT_BY_LOC.get(
                loc_id, _default_amb
            )

            # Camera / Lens / Lighting / Flashback metadata
            lens_raw = b.get("lens_mm")
            lens_clean = str(lens_raw).strip().lower().replace("mm", "").strip() if lens_raw is not None else None
            resolved_lens_mm, dof_clause = cls._infer_lens_and_depth(framing, lens_clean)
            if state_insert:
                dof_clause = "shallow macro depth of field with the stationary prop in focus"
            elif is_prop_insert:
                dof_clause = ("shallow macro depth of field with the prop in focus" if insert_at_rest
                              else "shallow macro depth of field with the prop and fingers in focus")
            elif face_free_insert:
                dof_clause = dof_clause.replace("isolating facial emotion", "isolating the detail in focus")
            raw_cam_ang = (b.get("camera_angle") or "").strip()
            if cinematic_cam_on and raw_cam_ang.lower() in ("", "eye-level", "eye level", "neutral"):
                raw_cam_ang = ""
            camera_angle = raw_cam_ang or None
            extra_angle_prov = None
            if not camera_angle and cinematic_cam_on:
                camera_angle = (
                    "angled three-quarter medium perspective"
                    if (idx % 2 == 1)
                    else "subtle 12-degree low-angle three-quarter setup"
                )
                extra_angle_prov = {
                    "pass": "screenplay_compiler",
                    "angle": camera_angle,
                    "reason": "motivated_fallback_no_eye_level",
                }
            lighting_mood = (b.get("lighting_mood") or loc_info.get("lighting_mood") or "").strip() or None
            if lg_graph is not None and not (b.get("lighting_mood") or "").strip():
                lighting_mood = _lgraph.lighting_for(bible, b, lg_graph) or lighting_mood  # location_graph_v1
            raw_cam_motion = (b.get("camera_motion") or "static").strip()
            if grammar:   # shot_grammar_v1 (WP-I): the treatment's grammar fills what the beat leaves open
                cam_g = _causal.shot_camera(
                    grammar, b, framing, new_scene=(chapter_id != prev_chapter) or (loc_id != prev_location),
                    eligible=not (cutaway_type or state_insert or source_action or listener_reaction
                                  or kf_staging.is_insert_item(b) or kf_staging.framing_tier(framing) == "close"
                                  or str(b.get("shot_role") or "").strip().lower() in ("insert", "reaction", "cutaway")))
                camera_angle = camera_angle or cam_g.get("angle")
                authored_motion = str(b.get("camera_motion") or "").strip().lower()
                # an authored value wins, "static" included; a director_pass fill's "static" is only its default
                fill_default = authored_motion == "static" and bool((b.get("director_pass") or {}).get("inserted"))
                if cam_g.get("motion") and (not authored_motion or fill_default):
                    raw_cam_motion = cam_g["motion"]
            if grammar.get("locked_off") and raw_cam_motion.lower() not in ("", "static", "locked", "locked-off", "none"):
                # shot_grammar_v1: the locked-off restraint rule wins over every motion, an authored one too
                causal_warnings.append(
                    f"TREATMENT_CAMERA_LOCKED ({beat_id}): beat camera_motion '{raw_cam_motion}' overridden to static "
                    f"by treatment rule '{locked_rule}'")
                raw_cam_motion = "static"
            icm_b = b.get("intentional_camera_motion")
            native_3d_cam = isinstance(icm_b, dict) and icm_b.get("native_3d") is True
            if native_3d_cam and raw_cam_motion.lower() in ("", "static", "locked", "locked-off", "none"):
                raw_cam_motion = str(icm_b.get("kind") or "smooth native 3D camera motion").replace("_", " ")
            is_static_motion = raw_cam_motion.lower() in ("", "static", "locked", "locked-off", "none")
            force_native_cam = bool(b.get("force_native_camera_motion")) or native_3d_cam
            spoken_check = bool(dialogue or (is_offscreen_vo and (b.get("voiceover_text") or narration)))
            allow_camera_motion = (not is_static_motion) and ((not spoken_check) or force_native_cam)

            is_flashback = bool(b.get("is_flashback")) or ("flashback" in (b.get("chapter_title") or "").lower())
            color_mood = b.get("color_mood") or (
                "warm_flashback" if is_flashback else loc_info.get("color_mood", "cinematic_neutral")
            )
            _bid_num_m = re.search(r"(\d+)", str(b.get("beat_id") or ""))
            _is_later_single_beat = (
                len(beats) == 1
                and (
                    int(b.get("shot_index") or b.get("_shot_index") or 1) > 1
                    or (bool(_bid_num_m) and int(_bid_num_m.group(1)) > 1)
                )
            )
            transition_in = b.get("transition_in") or (
                "dissolve" if is_flashback else ("fade_in" if (idx == 1 and not _is_later_single_beat) else "cut")
            )

            lighting_directive = (b.get("lighting_directive") or "").strip() or None
            look_room_grammar = (b.get("look_room_grammar") or "").strip() or None
            if (cinema_staging_v2_on and not v3_moving_sc) or b.get("lock_static_camera") is True:
                raw_cam_motion = "static"
                is_static_motion = True
                allow_camera_motion = False
                force_native_cam = False
            elif v3_moving_sc and rc_sc is not None:
                raw_cam_motion = str(rc_sc.get("motion_prompt") or raw_cam_motion or "controlled camera motion")
                is_static_motion = False
                allow_camera_motion = True
                force_native_cam = True
            elif (
                (editorial_v5_on or live_grammar_on or cinema_v2_on)
                and _eff_action_cast
                and not bool(b.get("force_native_camera_motion"))
            ):
                from muse_studio.core.cinematic_camera_v2 import has_large_parked_vehicle as _has_veh_cam
                if _has_veh_cam(f"{action_raw} {prop_notes}"):
                    raw_cam_motion = "static"
                    is_static_motion = True
                    allow_camera_motion = False

            cinematography_extras: List[str] = [
                f"Shot on {lens_clean or resolved_lens_mm}mm cinema lens, {dof_clause}."
            ]
            if camera_angle:
                cinematography_extras.append(f"Camera angle: {camera_angle}.")
            if look_room_grammar == "short_sided_tension":
                cinematography_extras.append(
                    "Composition: short-sided framing placing subject near the looked-at frame edge with 60%+ negative shadow space behind, torso and shoulders angled 3/4 toward the looked-at edge aligned with head gaze."
                )
            if foreground_elem:
                cinematography_extras.append(f"Foreground depth layer: {foreground_elem.rstrip('.')}.")
            if lighting_mood and lighting_directive and lighting_directive.lower() not in lighting_mood.lower():
                cinematography_extras.append(f"Lighting: {lighting_mood.rstrip('.')}; {lighting_directive.rstrip('.')}.")
            elif lighting_mood:
                cinematography_extras.append(f"Lighting: {lighting_mood.rstrip('.')}.")
            elif lighting_directive:
                cinematography_extras.append(f"Lighting: {lighting_directive.rstrip('.')}.")
            if cinematic_cam_on:
                entry_mot_sc = " ".join(str(b.get("scene_entry_motivate") or "").split())
                exit_mot_sc = " ".join(str(b.get("scene_exit_motivate") or "").split())
                if wording_on:
                    entry_mot_sc = cls.lint_wording(entry_mot_sc) if entry_mot_sc else ""
                    exit_mot_sc = cls.lint_wording(exit_mot_sc) if exit_mot_sc else ""
                if entry_mot_sc and chars_present:
                    cinematography_extras.append(f"Arrival continuity: {entry_mot_sc.rstrip('.')}.")
                link_out_sc = str(b.get("continuity_link_out") or "").strip()
                if link_out_sc.startswith("eyeline_to_"):
                    prop_lbl_sc = link_out_sc[len("eyeline_to_") :].replace("_", " ").strip() or "object"
                    cinematography_extras.append(
                        f"Edit lead-out: near the end of the shot, eyes shift naturally toward the {prop_lbl_sc} off-frame to motivate the next insert cut."
                    )
                elif exit_mot_sc and chars_present:
                    cinematography_extras.append(f"Departure continuity: {exit_mot_sc.rstrip('.')}.")
                elif (link_out_sc.startswith("departure_to_") or link_out_sc == "cast_exit") and chars_present:
                    cinematography_extras.append(
                        "Departure continuity: near the end of the beat, subject shifts posture toward the exit to motivate the scene transition."
                    )
                elif link_out_sc.startswith("bridge_to_") and not spoken_check:
                    cinematography_extras.append(
                        "Scene bridge tail: hold final beat with settled transitional poise before the location cut."
                    )
            if gd_clauses.get("camera_clause"):
                cinematography_extras.append(gd_clauses["camera_clause"])
            cinema_extra_str = " ".join(cinematography_extras)

            # Xác định nhu cầu giải phẫu tay
            opening_state = b.get("opening_state")
            opening_state = " ".join(opening_state.split()) if isinstance(opening_state, str) else ""
            if wording_on:
                opening_state = cls.lint_wording(opening_state)
            if (editorial_v5_on or live_grammar_on or cinema_v2_on) and opening_state:
                from muse_studio.core.cinematic_camera_v2 import reconcile_opening_state_for_carried_prop as _rec_carry
                opening_state = _rec_carry(opening_state, action_safe)
            cs = cs_states[idx - 1] if cs_states is not None else None
            kf_state_in = kf_context = ""
            if cs is not None and not v3_env_sc:  # causal_state_v1: the still gets state_in only, the video prompt the change (never leak props onto empty v3 env)
                cs_relevant = list(dict.fromkeys(cs_matched + [
                    str(k) for fld in ("state_in", "state_out") if isinstance(b.get(fld), dict) for k in b[fld]]))
                char_state = _causal.character_state_enabled(bible)  # WP-E: character attributes + H12 merge
                if char_state:
                    cs_relevant = list(dict.fromkeys(cs_relevant + _causal.character_state_ids(cs, chars_present)))
                if not stage:
                    prop_notes = " ".join(n for n in (
                        _causal.video_state_note(eid, cs, bible, opening_state) for eid in cs_relevant) if n)
                if not (state_insert or source_action):
                    kf_state_in = _causal.keyframe_state_text(cs, cs_relevant, bible, opening_state, char_state)
                    kf_context, kf_warn = _causal.keyframe_context(
                        kf_state_in, action_safe, opening_state, _causal.state_changes(cs))
                    if kf_warn:
                        causal_warnings.append(f"{kf_warn} ({beat_id})")
                for w in cs["warnings"]:
                    causal_warnings.append(
                        f"{w['code']} ({beat_id}): {w['entity']} " + (w.get("message") or (
                            f"carried '{w['carried']}' -> '{w.get('authored') or w.get('reset')}'")))
            if cinema_staging_v2_on and not _is_any_insert_shot:
                from muse_studio.core import cinema_staging_v2 as _cs2_sc

                prop_notes = _cs2_sc.PROP_AT_REST_VIDEO_CLAUSE
                if b.get("canonical_kf_override"):
                    kf_state_in = ""
                    kf_context = ""
            # The authored opening state is held in frame, so a visible hand in it needs the guard too;
            # a "hands hidden" opening must not demand both hands visible.
            opening_hands_hidden = bool(opening_state and cls.HANDS_HIDDEN_RE.search(opening_state))
            opening_for_hands = "" if opening_hands_hidden else opening_state
            combined_for_hands = f"{action_safe} {prop_notes} {opening_for_hands}".lower()
            if pre_text:
                combined_for_hands += f" {pre_text.lower()}"
            # Word-start match: "hands"/"holding" count, a name like "Chandler" does not.
            needs_hand_guard = any(re.search(rf"\b{k}", combined_for_hands) for k in cls.HAND_KEYWORDS)
            if bool(b.get("preserve_prop_action")) and not opening_hands_hidden:
                needs_hand_guard = True
            has_carry_clutch = (editorial_v5_on or live_grammar_on or cinema_v2_on) and bool(
                cls._CARRY_CLUTCH_RE.search(combined_for_hands)
            )
            _pocket_hands_in_opening = bool(
                opening_state and re.search(r"\bhands?\s+(?:inside|in)\s+(?:her|his|their)\s+(?:coat\s+)?pockets?\b", opening_state, re.I)
            )
            _effective_hand_guard = (
                "Visible acting hands show natural anatomy with five distinct fingers each, no extra fingers, no fused digits, "
                "while any pocketed hands remain hidden as in the opening state."
                if (is_multi and _pocket_hands_in_opening)
                else cls.HAND_GUARD
            )
            if needs_hand_guard and has_carry_clutch:
                hand_clause = f"{_effective_hand_guard} {cls.CARRY_PROP_GUARD}"
            elif needs_hand_guard:
                hand_clause = _effective_hand_guard
            elif has_carry_clutch:
                hand_clause = cls.CARRY_PROP_GUARD
            else:
                hand_clause = "Hands stay naturally out of frame or relaxed at sides."
            if opening_hands_hidden and not needs_hand_guard:
                hand_clause = "Hands stay hidden exactly as in the opening state."
            if listener_reaction and not needs_hand_guard:
                hand_clause = "Keep hands out of frame for this reaction."
            # Authored mouth movement ("mouths", "jaw drops") or an open-mouth opening must not be forbidden;
            # appearance words such as "jawline" or "mouthwash" do not count.
            mouth_text = f"{action_safe} {opening_state}"
            if silent_mouth_on:   # silent_mouth_v1: a held / negated mouth is not authored lip movement
                mouth_text = cls._MOUTH_NEGATED_RE.sub(" ", mouth_text)
            mouth_action = bool(re.search(r"\b(mouth(?:s|ed|ing)?|lips?|jaws?)\b", mouth_text, flags=re.I))

            # Xác định khung thời lượng & chế độ âm lời
            is_new_scene = (chapter_id != prev_chapter) or (loc_id != prev_location)
            authored_scene_card = str(b.get("scene_card_overlay") or "").strip()
            scene_card_overlay = authored_scene_card or None
            char_desc_punct = "" if (state_insert or empty_scene or not char_desc) else (
                char_desc if char_desc.endswith(".") else f"{char_desc}."
            )

            dialogue_timing = None
            gaze: Dict[str, str] = {}   # addressee_v1: gaze texts of a dialogue shot
            resolved_addressee: Optional[str] = None
            vo_text_b = str(b.get("voiceover_text") or (narration if is_offscreen_vo else "") or "").strip()
            spoken_line_text = dialogue or (vo_text_b if is_offscreen_vo else None)
            if spoken_line_text:
                shot_duration_s = 10.0
                _dur_raw = b.get("duration_s")
                allow_dlg_flow = flow_dur_on or is_offscreen_vo or bool(b.get("flow_model_hint"))
                if allow_dlg_flow and cls._is_valid_shot_duration(_dur_raw, allow_flow_durations=True):
                    shot_duration_s = float(_dur_raw)
                target_trim_s = None
                _preserve_authored_trim = bool(
                    flow_dur_on
                    or is_offscreen_vo
                    or bool(b.get("flow_model_hint"))
                    or (bible.get("world_rules") or {}).get("model_first_preprod_v1") is True
                )
                if b.get("target_trim_duration_s") is not None and _preserve_authored_trim:
                    try:
                        _tr_v = float(b["target_trim_duration_s"])
                        if _tr_v > 0:
                            target_trim_s = min(shot_duration_s, _tr_v)
                    except (TypeError, ValueError):
                        pass
                speech_start = cls.SPEECH_START_S
                if pre_s:
                    # business before the line: the speech window moves right by the business length and the clip left
                    # for the line shrinks by it (capacity = clip - pre - start - tail)
                    dialogue_timing = cls.estimate_dialogue_timing(spoken_line_text, max(2.0, shot_duration_s - pre_s))
                    speech_start = round(cls.SPEECH_START_S + pre_s, 2)
                    dialogue_timing["speech_window_s"] = [speech_start, round(dialogue_timing["speech_window_s"][1] + pre_s, 1)]
                    dialogue_timing["pre_action_s"] = pre_s
                else:
                    dialogue_timing = cls.estimate_dialogue_timing(spoken_line_text, shot_duration_s)
                speech_end = dialogue_timing["speech_window_s"][1]
                if grammar_on and dialogue_timing["status"] == "FITS" and b.get("target_trim_duration_s") is None:
                    # shot_grammar_v1 (WP-I): the used window follows the line, not a fixed 10 s: speech end + the tail,
                    # rounded up to 0.5 s. The clip is still requested at 10 s; a long line keeps the whole clip.
                    want = math.ceil((speech_end + cls.SPEECH_TAIL_S) * 2) / 2
                    if want <= cls.DIALOGUE_FIT_MAX_S:
                        target_trim_s = max(cls.DIALOGUE_FIT_MIN_S, want)
                lip_vis_b = str(
                    b.get("lip_visibility")
                    or ("offscreen_speaker" if listen_cast else "on_camera")
                ).strip().lower()
                is_ots_listener = (lip_vis_b == "back_of_speaker") and bool(listen_cast)
                is_distant_wide_dlg = (lip_vis_b == "distant_wide")

                if is_offscreen_vo:
                    pre_window = (
                        f"Before narration begins: {pre_text} Any characters visible in frame keep mouths completely closed. "
                        if pre_s
                        else "Calm atmospheric breath in frame; all mouths remain completely closed. "
                    )
                    shot_audio_mode = "NATIVE_OFFSCREEN_VO"
                    voiceover_text = vo_text_b or spoken_line_text
                elif is_distant_wide_dlg:
                    pre_window = (
                        f"[0-{speech_start:g}s] Before the line, no words yet: {pre_text} Grounded room posture across the space. "
                        if pre_s
                        else "[0-0.5s] Elevated spatial two-shot settles naturally across the room before the line. "
                    )
                    shot_audio_mode = "NATIVE_DIALOGUE"
                    voiceover_text = None
                else:
                    _fl = framing.lower()
                    avoid_wide_lip_zoom = (editorial_v5_on or live_grammar_on or cinema_v2_on) and any(
                        k in _fl for k in ("wide", "over-the-shoulder", "over the shoulder", "ots", "two-shot", "two shot")
                    )
                    _dist_word = "wide " if "wide" in _fl else ""
                    lip_cue_pre = (
                        f"holding the exact opening {_dist_word}camera distance"
                        if avoid_wide_lip_zoom
                        else "clear view of lips by the end of this window"
                    )
                    lip_cue_short = (
                        f"holding the exact opening {_dist_word}camera distance"
                        if avoid_wide_lip_zoom
                        else "clear view of lips"
                    )
                    if empty_scene:
                        pre_window = (
                            f"Before the line: {pre_text} "
                            if pre_s
                            else "Calm atmospheric room tone before the line. "
                        )
                    elif pre_s:
                        pre_window = (
                            f"[0-{speech_start:g}s] Before the line, no words yet: {pre_text} Mouth closed, natural breath, "
                            f"{lip_cue_pre}, {locked_gaze}. "
                        )
                    else:
                        pre_window = (
                            f"[0-0.5s] Subtle pre-speech listening reaction and natural breath, {lip_cue_short}, {locked_gaze}. "
                        )
                    shot_audio_mode = "NATIVE_DIALOGUE"
                    voiceover_text = None
                cast_clause = (
                    "Both characters stay in their locked screen sides facing each other across the space."
                    if is_multi
                    else "Only this character in frame, same cast and wardrobe as the reference."
                )
                if blk and blk["cast_clause"]:
                    cast_clause = blk["cast_clause"]
                elif blk and is_multi and (blk.get("exit_side") or blk.get("enter_side")):
                    cast_clause = cls.WALK_CAST_CLAUSE
                if blk:  # blocking_v1: the solo lock only for one person in frame; the others listen, mouth closed
                    cast_clause = cls._inframe_cast_clause(cast_clause, blk, primary_cid, char_map, spoken=True,
                                                       action_text=f"{action_safe} {opening_state}")
                    if not blk.get("edge") and (
                        b.get("shot_craft") == "tight_single_clean_wall_anchor"
                        or (
                            len(blk.get("in_frame") or []) == 1
                            and len(blk.get("off_frame") or []) >= 1
                            and (
                                "clean architectural" in str(blk.get("spatial_anchor") or "").lower()
                                or "clean architectural" in str(b.get("foreground_element") or "").lower()
                            )
                        )
                    ):
                        cast_clause = (
                            f"{cast_clause} Keep the off-screen margin backed cleanly by a solid architectural surface "
                            "with zero stray hair, ear, or shoulder intrusion along frame edges."
                        ).strip()
                _eff_dlg_cast = list((blk.get("in_frame") if blk else None) or frame_chars or [])
                if (
                    (editorial_v5_on or live_grammar_on or cinema_v2_on)
                    and len(_eff_dlg_cast) == 1
                    and not ((blk or {}).get("enter_side"))
                    and not is_ots_listener
                ):
                    cast_clause = f"{cast_clause} No extra people, hands, or arms entering from off-screen edges.".strip()
                if (editorial_v5_on or live_grammar_on or cinema_v2_on) and _eff_dlg_cast:
                    from muse_studio.core.cinematic_camera_v2 import has_worn_head_or_eye_gear as _has_gear
                    if _has_gear(f"{char_desc} {wardrobe or ''} {action_raw}"):
                        cast_clause = (
                            f"{cast_clause} Worn eyewear, face shield, or headgear stays firmly in its opening position "
                            "from start to finish without vanishing or shifting."
                        ).strip()
                _scene_cast_here = (
                    (blk_states[idx - 1].get("present") or [])
                    if blk_states is not None
                    else list(b.get("scene_cast") or [])
                )
                if addressee_on and dialogue and not is_offscreen_vo and not empty_scene:
                    resolved_addressee, _, _ = cls._resolve_beat_addressee(
                        bible,
                        b,
                        voice_char.get("id") if listen_cast else primary_cid,
                        char_map,
                        _scene_cast_here,
                        allow_implicit_speaker=True,
                    )
                if addressee_on and not no_face and not is_offscreen_vo and not empty_scene:
                    gaze = cls.addressee_plan(
                        bible, b, voice_char.get("id") if listen_cast else primary_cid, char_map,
                        blk=blk or ({"in_frame": [primary_cid]} if listen_cast else None),
                        scene_cast=_scene_cast_here,
                        chars_present=chars_present, is_multi=is_multi,
                        speaker_gaze=(voice_char.get("axis_gaze") or "looking screen-right") if listen_cast
                        else locked_gaze)
                    if gaze.get("reverse"):
                        cast_clause = f"{cast_clause} {gaze['reverse']}".strip()
                gaze_lead = f"{gaze['line']} " if gaze.get("line") else ""
                # Ghép mô tả đa nhân vật nếu là Two-Shot/OTS
                if empty_scene:
                    subject_block = f"Subject: The setting itself ({loc_name}), empty of people. {prop_notes}"
                elif is_multi:
                    other_cids = [c for c in frame_chars if c != primary_cid]

                    def _fmt_other_desc(ocid: str) -> str:
                        o_info = char_map.get(ocid, {})
                        o_wardrobe = cls._resolve_chapter_wardrobe(o_info, chapter_id, beat_id) if o_info else None
                        _ots_shd_here = str(b.get("ots_shoulder_cid") or (blk or {}).get("ots_shoulder_cid") or "")
                        if ocid == _ots_shd_here:
                            from muse_studio.core import cinema_staging_v2 as _cs2_dlg_ots

                            return (
                                "foreground back shoulder seen strictly from behind (face and mouth unseen — "
                                f"{_cs2_dlg_ots.extract_ots_back_signature(o_info, o_wardrobe or '')})"
                            )
                        o_desc = str(o_info.get("look_verbatim") or "").strip()
                        if o_desc and o_wardrobe:
                            o_desc = f"{o_desc.rstrip('.')}. {cls.wardrobe_sentence(o_wardrobe)}"
                        o_traits = _persona.traits_text(o_info) if traits_on else ""
                        if o_desc and o_traits:  # persona_v1: the other face in frame carries its traits too
                            o_desc = f"{o_desc.rstrip('.')}. {o_traits}"
                        return o_desc.rstrip(".")

                    other_desc = _fmt_other_desc(other_cids[0]) if other_cids else ""
                    extra_others = ""
                    if len(other_cids) >= 2 and (editorial_v5_on or live_grammar_on or cinema_v2_on or sd_on):
                        parts_more: List[str] = []
                        for ocid in other_cids[1:]:
                            od_i = _fmt_other_desc(ocid)
                            if od_i:
                                oname_i = (char_map.get(ocid) or {}).get("name") or ocid
                                parts_more.append(f"Also in frame, {oname_i}: {od_i}.")
                        if parts_more:
                            extra_others = " " + " ".join(parts_more)
                    subj_prefix = "Subject in frame" if is_offscreen_vo else "Primary speaker"
                    subject_block = (
                        f"{subj_prefix}: {char_desc} ({locked_gaze}).{persona_cue} "
                        + (f"Other character present across the axis: {other_desc}.{extra_others}" if other_desc else extra_others.lstrip())
                    )
                else:
                    subject_block = f"Subject: {char_desc_punct}{persona_cue}"

                dur_dlg_int = int(round(shot_duration_s))
                if allow_camera_motion and v3_moving_sc and rc_sc is not None:
                    dlg_cam_clause = (
                        f"Controlled slow physical dolly rig motion of exactly {dur_dlg_int} seconds, in exactly 16:9 aspect ratio: "
                        "slow, imperceptibly steady physical 50mm dolly push-in creeping forward toward the subject's eyes "
                        "with subtle natural background depth parallax; strictly zero abrupt optical zoom, zero lateral pan, and zero roll."
                    )
                elif v3_rack_sc and rc_sc is not None:
                    rf_dir_d = str(rc_sc.get("focus_direction") or "fg_to_bg")
                    rf_desc_d = (
                        "shifting crisp focus smoothly from the foreground plane onto the subject's eyes"
                        if rf_dir_d == "fg_to_bg"
                        else "shifting crisp focus smoothly from the subject's eyes back onto the foreground plane"
                    )
                    dlg_cam_clause = (
                        f"Locked-off static 85mm cinema tripod shot of exactly {dur_dlg_int} seconds, in exactly 16:9 aspect ratio: "
                        f"the camera chassis does not move, pan, tilt, or zoom; execute one smooth slow optical rack focus {rf_desc_d}."
                    )
                else:
                    dlg_cam_clause = (
                        f"Controlled stabilized camera motion ({raw_cam_motion}) from fluid cinema dolly rig of exactly 10 seconds, "
                        f"in exactly 16:9 aspect ratio: smooth continuous {raw_cam_motion} with zero jitter and zero abrupt zoom."
                        if allow_camera_motion
                        else (
                            "Locked-off static tripod shot of exactly 10 seconds, in exactly 16:9 aspect ratio: "
                            "the camera does not move, pan, tilt or zoom, and framing stays identical from first frame to last."
                        )
                    )
                    if dur_dlg_int != 10:
                        _sec_u = "second" + "s"
                        dlg_cam_clause = dlg_cam_clause.replace("10 " + _sec_u, f"{dur_dlg_int} {_sec_u}")
                subtext_clause = f"; emotional subtext: {subtext_note}" if subtext_note else ""
                if is_offscreen_vo:
                    gaze_lead = ""
                    speech_lead = "Off-screen voiceover by a calm, weathered 55-year-old American male narrator in a steady warm baritone voice says:"
                    tail_text = "Visual action settles quietly with no spoken on-camera dialogue."
                    if empty_scene:
                        cast_clause = (
                            "Keep all people, hands, and arms completely out of frame for the entire take."
                            if (editorial_v5_on or live_grammar_on or cinema_v2_on)
                            else "Keep all people, figures, and silhouettes out of frame."
                        )
                        hand_clause = ""
                elif empty_scene:
                    off_spk_lbl = str(speaker or "a voice").strip()
                    speech_lead = f"From off screen in English ({voice_prof}{subtext_clause}), {off_spk_lbl} says verbatim:"
                    tail_text = "The voice stops cleanly while the empty room holds still."
                    cast_clause = (
                        "Keep all people, hands, and arms completely out of frame for the entire take."
                        if (editorial_v5_on or live_grammar_on or cinema_v2_on)
                        else "Keep all people, figures, and silhouettes out of frame."
                    )
                    hand_clause = ""
                else:
                    speech_lead = f"Speaking directly in English ({voice_prof}{subtext_clause}), the character says verbatim:"
                    tail_text = "Mouth closes cleanly and lingering gaze holds quiet emotional weight."
                # blocking_v1 (WP-O) + Editorial v5: separate clean off-screen listener singles from back-of-shoulder OTS listener shots
                speaker_off = bool(
                    (not is_offscreen_vo)
                    and (not is_ots_listener)
                    and (listen_cast or (blk and primary_cid and primary_cid not in (blk.get("in_frame") or [])))
                )
                if is_ots_listener:
                    listener_nm = str((char_map.get(primary_cid) or {}).get("name") or "").strip() or str(primary_cid)
                    spk_nm = str(voice_char.get("name") or "").strip() or str(speaker or b.get("ots_shoulder_cid") or "the speaker")
                    pre_window = (
                        f"[0-{speech_start:g}s] Before the line, no words yet: {pre_text} {listener_nm} holds steady eye contact with lips closed while {spk_nm}'s back shoulder stays anchored in soft foreground focus. "
                        if pre_s
                        else f"[0-0.5s] Quiet tense beat before the line; {listener_nm} keeps lips resting closed in sharp midground focus past {spk_nm}'s foreground back shoulder. "
                    )
                    speech_lead = (
                        f"From foreground with back of head and shoulder to the camera (face and mouth unseen), "
                        f"{spk_nm} speaks directly in English ({voice_prof}{subtext_clause}) saying verbatim:"
                    )
                    tail_text = f"The voice finishes cleanly while {listener_nm} holds a silent emotional reaction with lips closed."
                    subject_block = (
                        f"Subject (facing camera in sharp midground focus): {char_desc_punct}{persona_cue} "
                        f"Foreground shoulder (seen strictly from behind, face and mouth unseen): {spk_nm}."
                    )
                    off_line = (
                        f" {spk_nm}'s mouth remains turned away from the camera, while {listener_nm} listens and reacts "
                        "silently with lips resting completely closed."
                    )
                elif speaker_off:
                    pname = str((char_map.get(primary_cid) or {}).get("name") or "").strip() or str(primary_cid)
                    heard_by = pname
                    if listen_cast:   # line_split_v1: the voice off screen is the speaker, not the character drawn
                        pname = str(voice_char.get("name") or "").strip() or str(speaker)
                    pre_window = (
                        f"[0-{speech_start:g}s] Before the line, no words yet: {pre_text} Mouths closed, natural breath. "
                        if pre_s else "[0-0.5s] Quiet moment before the line, mouths closed, natural breath. "
                    )
                    speech_lead = (f"In English ({voice_prof}{subtext_clause}), {pname}, off screen, says verbatim:")
                    tail_text = "The voice stops cleanly and the moment holds quiet emotional weight."
                    listener = ""
                    if is_multi:
                        oc = next((c for c in chars_present if c != primary_cid), None)
                        if oc in (blk.get("in_frame") or []) and other_desc:
                            listener = f"In frame: {other_desc.rstrip('.')}. "
                    subject_block = f"{listener}{pname} speaks from off screen and is never shown."
                    off_line = " No one in frame mouths the line. Every visible person in frame keeps lips firmly closed with zero mouth movement."
                    if listen_cast:
                        subject_block = f"Subject: {char_desc_punct}{persona_cue} {subject_block}"
                        off_line += f" {heard_by} listens with lips resting closed."
                elif is_offscreen_vo:
                    off_line = (
                        ". Any characters visible in frame keep their mouths completely closed with zero mouth opening and zero lip movement."
                        if cinema_staging_v2_on
                        else ". Any characters visible in frame keep their mouths completely closed with zero lip movement."
                    )
                else:
                    off_line = ""
                gaze_tag = "" if empty_scene else f", {locked_gaze}"
                acting_line = (
                    ""
                    if (empty_scene or is_offscreen_vo)
                    else "Natural eye blinks, authentic brow micro-expressions, and grounded upper-body presence without exaggerated head bobbing. "
                )
                if no_face and not is_offscreen_vo and not empty_scene:   # gap_g3_v1: the line is heard over the detail; nobody is asked to show lips or eyes
                    speaker_off = True
                    pname = str(voice_char.get("name") or "").strip() or str(speaker or "the speaker")
                    gaze_tag = acting_line = off_line = ""
                    pre_window = (
                        f"[0-{speech_start:g}s] Before the line, no words yet: {pre_text} Quiet natural breath. "
                        if pre_s else "[0-0.5s] Quiet moment before the line. "
                    )
                    speech_lead = f"In English ({voice_prof}{subtext_clause}), {pname}, off screen, says verbatim:"
                    tail_text = "The voice stops cleanly and the moment holds quiet emotional weight."
                    subject_block = f"Subject: {char_desc_punct} Only the detail framed in image 1 is shown."
                    cast_clause = "Show only what image 1 shows, same wardrobe and objects as the reference."

                sound_line = f"{ambient}, no background music."
                if ambience_on:   # ambience_lint_v1: the line is the only voice; the beat's tag sets its perspective
                    from muse_studio.core import director_pass as _dpass

                    cleaned, dropped = _ambience.lint(ambient)
                    if dropped:
                        causal_warnings.append(
                            f"AMBIENCE_VOCAL_REMOVED ({beat_id}): left out of the dialogue shot's ambience: "
                            + "; ".join(f"'{d}'" for d in dropped))
                    note = _ambience.perspective(_dpass._addressee(b), speaker_off, (blk or {}).get("in_frame") or ())
                    sound_line = f"{cleaned}, no background music." + (f" {note}" if note else "")

                prompt = (
                    f"Image 1 is the exact first frame of the shot, {framing_p}{gaze_tag}. "
                    f"Start exactly from image 1. {dlg_cam_clause} "
                    f"Single continuous unedited take, zero scene cuts, zero camera angle changes. "
                    f"Visual style: {visual_style}. {cinema_extra_str} "
                    f"Setting ({loc_name}): {loc_desc}. {set_facts_str} "
                    f"{subject_block} {prop_notes} "
                    f"{pre_window}"
                    f"[{speech_start:g}-{speech_end:g}s] {gaze_lead}{speech_lead} \"{spoken_line_text}\"{off_line} "
                    f"{action_safe} {acting_line}{hand_clause} "
                    f"[{speech_end:g}-{shot_duration_s:g}s] {tail_text} "
                    f"No further words from anyone after the line. "
                    f"Sound design: {sound_line} "
                    f"{cast_clause} "
                    f"No new lettering. No on-screen text, subtitles, watermarks, or logos.{lens_guard}"
                ).strip()
                if cinema_staging_v2_on:
                    _role_dlg = str(b.get("continuity_role") or "")
                    _open_corr_dlg = bool((blk or {}).get("open_plan_corridor"))
                    _plate_dlg = str((blk or {}).get("plate") or "")
                    _b_ov_dlg = (
                        str((loc_info.get("bank_setting_overrides") or {}).get(_plate_dlg.split("_", 1)[1]) or "").strip()
                        if _plate_dlg in ("side_left", "side_right") and isinstance(loc_info.get("bank_setting_overrides"), dict)
                        else ""
                    )
                    from muse_studio.core import production_design as _pd_tod_dlg

                    _tod_dlg = str(b.get("time_of_day") or "").strip().upper()
                    _is_night_dlg = _tod_dlg in ("NIGHT", "LATE_NIGHT", "MIDNIGHT", "EVENING")
                    _night_vid_dlg = (
                        " Nighttime exposure lock: maintain dim warm-and-slate indoor night lighting throughout the entire take; strictly zero daylight and zero bright daytime windows."
                        if _is_night_dlg
                        else ""
                    )
                    _loc_blob_dlg = f"{loc_info.get('name', '')} {loc_info.get('look_verbatim', '')}".lower()
                    _is_ext_loc_dlg = bool(re.search(
                        r"\b(?:exterior|ext\.|outdoor|asphalt|streetlamp|sidewalk|service\s+walk|chain-link|fence|curb|alley|courtyard|parking\s+lot|dock|pier|porch|driveway|roadway)\b",
                        _loc_blob_dlg,
                    ))
                    _custom_set_dlg = ""
                    if _role_dlg in ("character_entrance", "character_exit") and not _is_ext_loc_dlg:
                        _custom_set_dlg = _pd_tod_dlg.adapt_prose_to_time_of_day(
                            "Setting: Windowless interior hospital elevator corridor with smooth cream walls and recessed night fixtures; strictly no wooden bedroom doorframes, no exterior rainy windows, and no beds, armchairs, or station counters in frame."
                            if _open_corr_dlg
                            else "Setting: Wood-trimmed interior doorway threshold opening onto a windowless cream interior hallway corridor at night; strictly no exterior rainy windows, no outdoor trees, and no beds, armchairs, or station counters in frame.",
                            _tod_dlg,
                        )
                    elif _role_dlg == "tight_closeup":
                        _cu_bg_dlg = _pd_tod_dlg.adapt_prose_to_time_of_day(
                            str(loc_info.get("interior_closeup_backdrop") or "").strip() or (
                                "Out-of-focus matte indoor room wall under soft practical interior lighting"
                            ),
                            _tod_dlg,
                        )
                        _custom_set_dlg = (
                            f"Setting: {_cu_bg_dlg.rstrip('.')}; strictly no beds, armchairs, counters, windows, "
                            "outdoor street-light bokeh, or other people in frame."
                        )
                    elif kf_staging.is_insert_item(b):
                        _ins_txt_dlg = f"{b.get('action_summary') or ''} {b.get('opening_state') or ''}".lower()
                        _default_surf_dlg = (
                            "Tight macro wall surface under steady interior lighting"
                            if ("wall clock" in _ins_txt_dlg or "mounted on" in _ins_txt_dlg)
                            else ("Tight macro outdoor concrete ledge surface under steady ambient lighting"
                                  if (_is_ext_loc_any and any(w in _ins_txt_dlg for w in ("ledge", "concrete", "gate", "rail")))
                                  else ("Tight macro shelf surface under steady interior lighting"
                                        if "shelf" in _ins_txt_dlg
                                        else ("Tight macro open metal drawer interior under steady interior lighting"
                                              if "drawer" in _ins_txt_dlg
                                              else ("Tight macro outdoor surface only under steady ambient lighting"
                                                    if _is_ext_loc_any
                                                    else "Tight macro tabletop surface only under steady interior lighting"))))
                        )
                        _surf_dlg = _pd_tod_dlg.adapt_prose_to_time_of_day(
                            str(loc_info.get("insert_surface_override") or "").strip() or _default_surf_dlg,
                            _tod_dlg,
                        )
                        _custom_set_dlg = f"Setting: {_surf_dlg.rstrip('.')} (strictly hold exact macro framing and object scale of image 1; zero camera zoom-out, zero pan, and zero wider room view)."
                    elif _b_ov_dlg:
                        if (bible.get("world_rules") or {}).get("blank_sign_v1") is True:
                            from muse_studio.core import sequence_continuity as _seq_sc_bov

                            _b_ov_dlg = _seq_sc_bov.scrub_named_set_signage(_b_ov_dlg)
                        _b_ov_dlg = _pd_tod_dlg.adapt_prose_to_time_of_day(_b_ov_dlg, _tod_dlg)
                        _custom_set_dlg = (
                            f"Setting: {_b_ov_dlg.rstrip('.')} (hold exact background wall, lighting, and half-room framing of image 1; "
                            f"strictly zero camera pull-back and zero room morph).{_night_vid_dlg}"
                        )
                    if _custom_set_dlg:
                        prompt = prompt.replace(f"Setting ({loc_name}): {loc_desc}. {set_facts_str}", _custom_set_dlg, 1)
                    else:
                        _loc_desc_dlg = _pd_tod_dlg.adapt_prose_to_time_of_day(loc_desc, _tod_dlg)
                        prompt = prompt.replace(f"Setting ({loc_name}): {loc_desc}.", f"Setting: {_loc_desc_dlg}.", 1)
                        prompt = prompt.replace(f"Setting ({loc_name}):", "Setting:", 1)
                        if _night_vid_dlg:
                            prompt = prompt.replace(f"Setting: {_loc_desc_dlg}.", f"Setting: {_loc_desc_dlg}.{_night_vid_dlg}", 1)
                gd_neg_tail = f" {gd_clauses['negative_guard']}" if gd_clauses.get("negative_guard") else ""
                if gd_neg_tail:
                    prompt = f"{prompt}{gd_neg_tail}"
                if sixpart:
                    six_faces = False if empty_scene else (not no_face)
                    six_rest = f"No new lettering. No on-screen text, subtitles, watermarks, or logos.{lens_guard}"
                    if gd_neg_tail:
                        six_rest = f"{six_rest}{gd_neg_tail}"
                    _dlg_scene_str = f"Setting ({loc_name}): {loc_desc}. {set_facts_str} Visual style: {visual_style}."
                    if cinema_staging_v2_on:
                        if _custom_set_dlg:
                            _dlg_scene_str = f"{_custom_set_dlg} Visual style: {visual_style}."
                        else:
                            _dlg_scene_str = _dlg_scene_str.replace(f"Setting ({loc_name}):", "Setting:", 1)
                            if _night_vid_dlg:
                                _dlg_scene_str = _dlg_scene_str.replace(f"Setting: {loc_desc}.", f"Setting: {loc_desc}.{_night_vid_dlg}", 1)
                    six = {
                        "Characters": f"{subject_block} {prop_notes} {cast_clause}",
                        "Scene": _dlg_scene_str,
                        "Timeline": (
                            f"{pre_window}"
                            f"[{speech_start:g}-{speech_end:g}s] {gaze_lead}{speech_lead} \"{spoken_line_text}\"{off_line} "
                            f"{action_safe} {acting_line}{hand_clause} "
                            f"[{speech_end:g}-{shot_duration_s:g}s] {tail_text} "
                            f"No further words from anyone after the line."
                        ),
                        "Camera": (
                            f"Image 1 is the exact first frame of the shot, {framing_p}{gaze_tag}. "
                            f"Start exactly from image 1. {dlg_cam_clause} "
                            f"Single continuous unedited take, zero scene cuts, zero camera angle changes. {cinema_extra_str}"
                        ),
                        "Sound": sound_line,
                        "Restrictions": six_rest,
                    }
            else:
                # Beat không có thoại trực tiếp (chỉ có narration hoặc hành động chuyển cảnh)
                if (is_hybrid_vo_beat or audio_mode == "hybrid_narrated") and (narration or b.get("voiceover_text")):
                    shot_duration_s = 10.0
                    _dur_hvo = b.get("duration_s")
                    if cls._is_valid_shot_duration(
                        _dur_hvo, allow_flow_durations=(flow_dur_on or bool(b.get("flow_model_hint")))
                    ) and (flow_dur_on or bool(b.get("flow_model_hint")) or int(float(_dur_hvo)) != 10):
                        shot_duration_s = float(_dur_hvo)
                    target_trim_s = min(7.5, shot_duration_s - 0.5)
                    if b.get("target_trim_duration_s") is not None and (
                        flow_dur_on
                        or bool(b.get("flow_model_hint"))
                        or (bible.get("world_rules") or {}).get("model_first_preprod_v1") is True
                    ):
                        try:
                            _tr_h = float(b["target_trim_duration_s"])
                            if _tr_h > 0:
                                target_trim_s = min(shot_duration_s, _tr_h)
                        except (TypeError, ValueError):
                            pass
                    shot_audio_mode = "HYBRID_VO"
                    voiceover_text = str(b.get("voiceover_text") or narration or "").strip()
                else:
                    # native_drama: every shot requests a 10 s clip (silent_clip_plan); short uses keep a 3.5 s trim
                    # (2.5-4.5), `long_shots` silent beats an 8 s trim. Staged cutaways, inserts, reactions, close-ups and
                    # source actions are short by design and never take the long trim.
                    shot_duration_s, target_trim_s, short_use = cls._silent_clip_plan(
                        b, long_shots,
                        request_10s=request_10s,
                        flow_duration_plan=flow_dur_on,
                        short_only=bool(
                            cutaway_type or state_insert or source_action or listener_reaction
                            or kf_staging.is_insert_item(b)
                            or str(b.get("shot_role") or "").strip().lower() in ("insert", "reaction", "cutaway")
                            or kf_staging.framing_tier(b.get("framing")) == "close"
                        ),
                    )
                    if short_use:
                        short_use_shot_ids.add(shot_id)
                    if source_action:
                        # the request changes, the used window does not: a source action keeps its legacy 5 s hold
                        target_trim_s = cls.SHORT_USE_CLIP_S if request_10s else shot_duration_s
                    if craft_s2:
                        steps = max(1, len(_causal._ordered_events(str(b.get("action_summary") or ""))))
                        # Two seconds per physical event plus a short read/settle; keep the existing clip bounds.
                        hi = min(cls.BEAT_TRIM_MAX_S, shot_duration_s - cls.BEAT_TRIM_TAIL_S,
                                 cls.SHORT_USE_CLIP_S - cls.BEAT_TRIM_TAIL_S if short_use else cls.BEAT_TRIM_MAX_S)
                        lo = cls.BEAT_TRIM_MIN_S if short_use or b.get("duration_s") in (5, 10) \
                            else cls.LONG_TRIM_OVERRIDE_MIN_S
                        target_trim_s = min(hi, max(lo, 1.5 + 2.0 * steps))
                    # gap_g3_v1 (F03): the chapter's charge is the LAST bias. Order: clip plan -> source-action hold ->
                    # craft_s2 event time -> charge. It may add breath; it never cuts below the craft_s2 event time.
                    if g3_on and not short_use and not source_action:
                        biased = cls.charge_trim(target_trim_s, shot_duration_s, g3_charge, chapter_id, b)
                        target_trim_s = max(biased, target_trim_s) if craft_s2 else biased
                    if (
                        b.get("target_trim_duration_s") is not None
                        and (bible.get("world_rules") or {}).get("model_first_preprod_v1") is True
                        and (not craft_s2 or bool(b.get("readable_insert")))
                        and not g3_on
                    ):
                        try:
                            _tr_s = float(b["target_trim_duration_s"])
                            if _tr_s > 0:
                                target_trim_s = min(shot_duration_s, max(1.5, _tr_s))
                        except (TypeError, ValueError):
                            pass
                    shot_audio_mode = "SILENT_ACTION"
                    voiceover_text = None
                    if authored_scene_card:
                        scene_card_overlay = authored_scene_card
                    elif is_new_scene:
                        scene_card_overlay = f"{loc_name.upper()}"

                cast_clause = (
                    "Keep exact spatial positions of characters in frame as established in Image 1."
                    if is_multi
                    else "Only this character in frame, same cast and wardrobe as the reference."
                )
                if blk and blk["cast_clause"]:
                    cast_clause = blk["cast_clause"]
                elif blk and is_multi and (blk.get("exit_side") or blk.get("enter_side")):
                    cast_clause = cls.WALK_CAST_CLAUSE
                if blk:  # blocking_v1: the solo lock only for one person in frame; the others listen, mouth closed
                    cast_clause = cls._inframe_cast_clause(cast_clause, blk, primary_cid, char_map,
                                                       action_text=f"{action_safe} {opening_state}")
                    if not blk.get("edge") and (
                        b.get("shot_craft") == "tight_single_clean_wall_anchor"
                        or (
                            len(blk.get("in_frame") or []) == 1
                            and len(blk.get("off_frame") or []) >= 1
                            and (
                                "clean architectural" in str(blk.get("spatial_anchor") or "").lower()
                                or "clean architectural" in str(b.get("foreground_element") or "").lower()
                            )
                        )
                    ):
                        cast_clause = (
                            f"{cast_clause} Keep the off-screen margin backed cleanly by a solid architectural surface "
                            "with zero stray hair, ear, or shoulder intrusion along frame edges."
                        ).strip()
                _eff_sil_cast = list((blk.get("in_frame") if blk else None) or frame_chars or [])
                if (
                    (editorial_v5_on or live_grammar_on or cinema_v2_on)
                    and len(_eff_sil_cast) == 1
                    and not ((blk or {}).get("enter_side"))
                ):
                    cast_clause = f"{cast_clause} No extra people, hands, or arms entering from off-screen edges.".strip()
                if (editorial_v5_on or live_grammar_on or cinema_v2_on) and _eff_sil_cast:
                    from muse_studio.core.cinematic_camera_v2 import (
                        has_large_parked_vehicle as _has_veh_sil,
                        has_worn_head_or_eye_gear as _has_gear,
                    )
                    if _has_gear(f"{char_desc} {wardrobe or ''} {action_raw}"):
                        cast_clause = (
                            f"{cast_clause} Worn eyewear, face shield, or headgear stays firmly in its opening position "
                            "from start to finish without vanishing or shifting."
                        ).strip()
                    if _has_veh_sil(f"{action_raw} {prop_notes}"):
                        cast_clause = (
                            f"{cast_clause} Any parked vehicle in frame stays stationary as one single vehicle in its opening position "
                            "with zero duplicate vehicles."
                        ).strip()
                dur_int = int(shot_duration_s)
                if allow_camera_motion and v3_moving_sc and rc_sc is not None:
                    if str(rc_sc.get("technique") or "") == "environment_lateral_slider":
                        sl_dir = str(rc_sc.get("direction") or "right")
                        cam_motion_clause = (
                            f"Controlled horizontal slider camera motion of exactly {dur_int} seconds, "
                            f"the clip must end after {dur_int} seconds, in exactly 16:9 aspect ratio: "
                            f"slow, steady horizontal camera glide moving smoothly {sl_dir} past a subtle foreground architectural edge "
                            "at constant 35mm focal length with natural 3D depth parallax; strictly zero optical zoom, zero vertical drift, "
                            "zero whip-pan, and zero horizon roll."
                        )
                    elif v3_arr_tilt_sc:
                        cam_motion_clause = (
                            f"Controlled single-axis vertical tilt-up camera motion of exactly {dur_int} seconds, "
                            f"the clip must end after {dur_int} seconds, in exactly 16:9 aspect ratio: "
                            "starting locked at 0.25m floor height beside the wooden door threshold as the shoes plant to a stop, "
                            "execute one smooth steady vertical tilt-up to 1.05m waist height where a flat palm gently pushes the "
                            "unlatched wooden door panel slightly ajar (stopping strictly below chest/shoulders so NO face, head, or "
                            "eyes ever enter frame); strictly zero camera pullback, zero zoom, zero lateral pan, and zero horizon roll."
                        )
                    else:
                        cam_motion_clause = (
                            f"Controlled slow physical dolly rig motion of exactly {dur_int} seconds, "
                            f"the clip must end after {dur_int} seconds, in exactly 16:9 aspect ratio: "
                            f"slow, imperceptibly steady physical 50mm dolly push-in creeping forward toward the subject's eyes "
                            "with subtle natural background depth parallax; strictly zero abrupt optical zoom, zero lateral pan, "
                            "zero jitter, and zero horizon roll."
                        )
                elif allow_camera_motion:
                    cam_motion_clause = (
                        f"Controlled stabilized camera motion ({raw_cam_motion}) from fluid tripod rig of exactly {dur_int} seconds, "
                        f"the clip must end after {dur_int} seconds, in exactly 16:9 aspect ratio: "
                        f"smooth continuous {raw_cam_motion} with zero jitter, zero whip-pan, and zero abrupt zoom."
                    )
                elif v3_rack_sc and rc_sc is not None:
                    rf_dir = str(rc_sc.get("focus_direction") or "fg_to_bg")
                    rf_desc = (
                        "shifting crisp focus smoothly from the foreground plane onto the midground subject's eyes"
                        if rf_dir == "fg_to_bg"
                        else "shifting crisp focus smoothly from the subject's eyes back onto the foreground plane"
                    )
                    cam_motion_clause = (
                        f"Locked-off static 85mm cinema tripod shot of exactly {dur_int} seconds, the clip must end after {dur_int} seconds, "
                        f"in exactly 16:9 aspect ratio: the camera chassis does not move, pan, tilt, or zoom; execute one smooth slow optical "
                        f"rack focus {rf_desc} with shallow depth of field."
                    )
                elif v3_fw_sc:
                    cam_motion_clause = (
                        f"Bolted immovable floor-tripod shot of exactly {dur_int} seconds, the clip must end after {dur_int} seconds, "
                        "in exactly 16:9 aspect ratio: the camera is bolted motionless to the floor tile with ZERO pullback, ZERO backward "
                        "dolly, ZERO pan, ZERO tilt, and ZERO zoom; walls, baseboards, and floor lines stay 100% stationary while the "
                        "footwear takes one crisp step and plants into a complete motionless stop."
                    )
                else:
                    cam_motion_clause = (
                        f"Locked-off static tripod shot of exactly {dur_int} seconds, the clip must end after {dur_int} seconds, in exactly 16:9 aspect ratio: "
                        f"the camera does not move, pan, tilt or zoom, and framing stays identical from first frame to last."
                    )

                if state_insert:
                    opening = f"Image 1 is the exact first frame of the shot, {framing_p}, on the stationary prop. "
                    subject = prop_notes
                    timeline = "Hold on this state for the full take. Keep the prop in the same position and orientation. "
                    cast_clause = "Keep all people, hands and faces out of frame."
                elif source_action:
                    opening = f"Image 1 is the exact first frame of the shot, {framing_p}. "
                    subject = f"{prop_notes} Preserve the visible performer and wardrobe from Image 1."
                    timeline = (
                        f"Opening state: {stage['before_state']}. "
                        f"One continuous action: {action_safe.rstrip('.')}."
                        f" Closing state: {stage['after_state']}. "
                        "Any visible hand has five distinct fingers, no fused or extra digits. "
                    )
                    cast_clause = "Keep the prop and the acting hands in frame and all faces out of frame."
                elif is_prop_insert and insert_at_rest:   # WP-O: the prop lies untouched, no hand enters (H21)
                    opening = f"Image 1 is the exact first frame of the shot, {framing_p}, showing only the prop, no hands. "
                    timeline = (
                        f"[0-{dur_int}s] Hold on the prop at rest, exactly as in image 1. {action_safe} "
                        "No hand, finger or person enters the frame and nothing touches the prop. "
                    )
                    subject = f"Subject: The prop alone, at rest and untouched. {prop_notes}"
                    cast_clause = "Keep all people, hands and faces out of frame for the entire take."
                elif is_prop_insert:
                    opening = f"Image 1 is the exact first frame of the shot, {framing_p}, showing only the hand and prop. "
                    timeline = (
                        "[0-0.5s] Keep the hand hovering with a visible air gap above the prop, without touching it. "
                        f"[0.5-1.5s] {action_safe} "
                        f"[1.5-{dur_int}s] The hand settles and the prop stays in the same position. "
                        "The visible hand has five distinct fingers, no fused or extra digits. "
                    )
                    subject = f"Subject: The prop and one hand with the wardrobe sleeve matching Image 1. {prop_notes}"
                    cast_clause = "Keep all faces out of frame for the entire take."
                elif empty_scene:
                    opening = f"Image 1 is the exact first frame of the shot, {framing_p}. "
                    subject = "Subject: the stationary detail shown in image 1." if (cinema_staging_v2_on and "insert" in framing_p.lower()) else f"Subject: the empty setting itself. {prop_notes}"
                    hold = f"Hold the exact opening state of image 1: {opening_state.rstrip('.')}. " if opening_state else ""
                    if cinema_staging_v2_on and "insert" in framing_p.lower():
                        timeline = (
                            "Hold completely still for the full take on the exact stationary open document/prop shown in image 1 "
                            "under steady ambient lighting; zero page turning, zero paper rotation, zero text morphing, and zero hands entering frame. "
                        )
                    else:
                        timeline = f"{hold}{action_safe} "
                    cast_clause = (
                        "Keep all people, hands, and arms completely out of frame for the entire take."
                        if (editorial_v5_on or live_grammar_on or cinema_v2_on)
                        else "Keep all people, figures and silhouettes out of frame for the entire take."
                    )
                else:
                    opening = f"Image 1 is the exact first frame of the shot, {framing_p}, {locked_gaze}. "
                    silence_clause = (
                        "Lips remain completely closed and still throughout; zero speaking, zero mouth opening, and zero lip movement."
                        if (cinema_staging_v2_on and not mouth_action)
                        else (
                            "No words and no speech sound; any mouth movement stays silent."
                            if mouth_action
                            else "Lips remain completely closed, no speaking, no lip movement."
                        )
                    )
                    hold_clause = (
                        f"Hold the exact opening state of image 1: {opening_state.rstrip('.')}."
                        if opening_state
                        else "Hold exact opening posture and gaze, lips completely closed."
                    )
                    _authored_head_motion = bool(
                        re.search(
                            r"\b(?:shakes?\s+(?:her|his|their)\s+head|nods?(?:\s+once|\s+slowly|\s+quietly)?|head[\s-]?shake)\b",
                            action_safe or "",
                            re.IGNORECASE,
                        )
                    )
                    settle_clause = (
                        "Posture settles naturally."
                        if _authored_head_motion
                        else "Posture settles naturally. No head nodding or shaking."
                    )
                    if no_face:   # gap_g3_v1: nothing here asks the camera to find a face
                        settle_clause = "The motion settles naturally."
                        cast_clause = "Show only what image 1 shows, same wardrobe and objects as the reference."
                        opening = f"Image 1 is the exact first frame of the shot, {framing_p}. "
                        silence_clause = "No speech sound."
                        if not opening_state:
                            hold_clause = "Hold the exact opening framing; nothing in frame moves except the action."
                    timeline = (
                        f"[0-0.5s] {hold_clause} "
                        f"[0.5-{dur_int - 0.5:.1f}s] {action_safe} {silence_clause} {hand_clause} "
                        f"[{dur_int - 0.5:.1f}-{dur_int}s] {settle_clause} "
                    )
                    other_line = ""
                    if (persona_on or sd_on or editorial_v5_on or live_grammar_on or cinema_v2_on) and is_multi and not face_free_insert:
                        oids = [
                            c for c in frame_chars
                            if c != primary_cid and (not blk or c in (blk.get("in_frame") or []))
                        ]
                        if not (editorial_v5_on or live_grammar_on or cinema_v2_on):
                            oids = oids[:1]
                        other_parts: List[str] = []
                        for oid in oids:
                            o_info = char_map.get(oid) or {}
                            _ots_shd_sil = str(b.get("ots_shoulder_cid") or (blk or {}).get("ots_shoulder_cid") or "")
                            if oid == _ots_shd_sil:
                                from muse_studio.core import cinema_staging_v2 as _cs2_sil_ots

                                o_w_ots = cls._resolve_chapter_wardrobe(o_info, chapter_id, beat_id) if o_info else ""
                                other_parts.append(
                                    f"Foreground back shoulder (seen strictly from behind, face and mouth unseen): "
                                    f"{_cs2_sil_ots.extract_ots_back_signature(o_info, o_w_ots or '')}."
                                )
                                continue
                            if sd_on or editorial_v5_on or live_grammar_on or cinema_v2_on:
                                extra = str(o_info.get("look_verbatim") or "").strip().rstrip(".")
                                o_wardrobe = cls._resolve_chapter_wardrobe(o_info, chapter_id, beat_id) if o_info else None
                                if extra and o_wardrobe:
                                    extra = f"{extra}. {cls.wardrobe_sentence(o_wardrobe)}".rstrip(".")
                            else:
                                extra = _persona.traits_text(o_info)
                            if extra:
                                other_parts.append(f"Also in frame, {o_info.get('name') or oid}: {extra}.")
                        if other_parts:
                            other_line = " " + " ".join(other_parts)
                    subject = f"Subject: {char_desc_punct}{persona_cue}{other_line} {prop_notes}"

                prompt = (
                    f"{opening}"
                    f"Start exactly from image 1. {cam_motion_clause} "
                    f"Single continuous unedited take, zero scene cuts, zero camera angle changes. "
                    f"Visual style: {visual_style}. {cinema_extra_str} "
                    f"Setting ({loc_name}): {loc_desc}. {set_facts_str} "
                    f"{subject} {timeline}"
                    f"Sound design: {ambient}, no background music, no speech. "
                    f"{cast_clause} "
                    f"No new lettering. No on-screen text, subtitles, watermarks, or logos.{lens_guard}"
                ).strip()
                if cinema_staging_v2_on:
                    _role_sil = str(b.get("continuity_role") or "")
                    _open_corr_sil = bool((blk or {}).get("open_plan_corridor"))
                    _plate_sil = str((blk or {}).get("plate") or "")
                    _b_ov_sil = (
                        str((loc_info.get("bank_setting_overrides") or {}).get(_plate_sil.split("_", 1)[1]) or "").strip()
                        if _plate_sil in ("side_left", "side_right") and isinstance(loc_info.get("bank_setting_overrides"), dict)
                        else ""
                    )
                    from muse_studio.core import production_design as _pd_tod_sil

                    _tod_sil = str(b.get("time_of_day") or "").strip().upper()
                    _is_night_sil = _tod_sil in ("NIGHT", "LATE_NIGHT", "MIDNIGHT", "EVENING")
                    _night_vid_sil = (
                        " Nighttime exposure lock: maintain dim warm-and-slate indoor night lighting throughout the entire take; strictly zero daylight and zero bright daytime windows."
                        if _is_night_sil
                        else ""
                    )
                    _loc_blob_sil = f"{loc_info.get('name', '')} {loc_info.get('look_verbatim', '')}".lower()
                    _is_ext_loc_sil = bool(re.search(
                        r"\b(?:exterior|ext\.|outdoor|asphalt|streetlamp|sidewalk|service\s+walk|chain-link|fence|curb|alley|courtyard|parking\s+lot|dock|pier|porch|driveway|roadway)\b",
                        _loc_blob_sil,
                    ))
                    _custom_set_sil = ""
                    if v3_arr_tilt_sc and not _is_ext_loc_sil:
                        _custom_set_sil = (
                            "Setting: Exterior matte-cream interior hallway corridor outside the closed wooden room door with "
                            "polished floor tile, baseboard trim, and the oak wooden door panel under soft warm recessed night "
                            "hallway lighting; strictly hold exact exterior hallway threshold with zero interior beds, zero armchairs, and zero exterior windows."
                        )
                    elif _role_sil in ("character_entrance", "character_exit") and not _is_ext_loc_sil:
                        _custom_set_sil = _pd_tod_sil.adapt_prose_to_time_of_day(
                            "Setting: Windowless interior hospital elevator corridor with smooth cream walls and recessed night fixtures; strictly no wooden bedroom doorframes, no exterior rainy windows, and no beds, armchairs, or station counters in frame."
                            if _open_corr_sil
                            else "Setting: Wood-trimmed interior doorway threshold opening onto a windowless cream interior hallway corridor at night; strictly no exterior rainy windows, no outdoor trees, and no beds, armchairs, or station counters in frame.",
                            _tod_sil,
                        )
                    elif _role_sil == "tight_closeup":
                        _cu_bg_sil = _pd_tod_sil.adapt_prose_to_time_of_day(
                            str(loc_info.get("interior_closeup_backdrop") or "").strip() or (
                                "Out-of-focus matte indoor room wall under soft practical interior lighting"
                            ),
                            _tod_sil,
                        )
                        _custom_set_sil = (
                            f"Setting: {_cu_bg_sil.rstrip('.')}; strictly no beds, armchairs, counters, windows, "
                            "outdoor street-light bokeh, or other people in frame."
                        )
                    elif kf_staging.is_insert_item(b):
                        _ins_txt_sil = f"{b.get('action_summary') or ''} {b.get('opening_state') or ''}".lower()
                        _default_surf_sil = (
                            "Tight macro wall surface under steady interior lighting"
                            if ("wall clock" in _ins_txt_sil or "mounted on" in _ins_txt_sil)
                            else ("Tight macro outdoor concrete ledge surface under steady ambient lighting"
                                  if (_is_ext_loc_any and any(w in _ins_txt_sil for w in ("ledge", "concrete", "gate", "rail")))
                                  else ("Tight macro shelf surface under steady interior lighting"
                                        if "shelf" in _ins_txt_sil
                                        else ("Tight macro open metal drawer interior under steady interior lighting"
                                              if "drawer" in _ins_txt_sil
                                              else ("Tight macro outdoor surface only under steady ambient lighting"
                                                    if _is_ext_loc_any
                                                    else "Tight macro tabletop surface only under steady interior lighting"))))
                        )
                        _surf_sil = _pd_tod_sil.adapt_prose_to_time_of_day(
                            str(loc_info.get("insert_surface_override") or "").strip() or _default_surf_sil,
                            _tod_sil,
                        )
                        _custom_set_sil = f"Setting: {_surf_sil.rstrip('.')} (strictly hold exact macro framing and object scale of image 1; zero camera zoom-out, zero pan, and zero wider room view)."
                    elif _b_ov_sil:
                        if (bible.get("world_rules") or {}).get("blank_sign_v1") is True:
                            from muse_studio.core import sequence_continuity as _seq_sc_bov_s

                            _b_ov_sil = _seq_sc_bov_s.scrub_named_set_signage(_b_ov_sil)
                        _b_ov_sil = _pd_tod_sil.adapt_prose_to_time_of_day(_b_ov_sil, _tod_sil)
                        _custom_set_sil = (
                            f"Setting: {_b_ov_sil.rstrip('.')} (hold exact background wall, lighting, and half-room framing of image 1; "
                            f"strictly zero camera pull-back and zero room morph).{_night_vid_sil}"
                        )
                    if _custom_set_sil:
                        prompt = prompt.replace(f"Setting ({loc_name}): {loc_desc}. {set_facts_str}", _custom_set_sil, 1)
                    else:
                        _loc_desc_sil = _pd_tod_sil.adapt_prose_to_time_of_day(loc_desc, _tod_sil)
                        prompt = prompt.replace(f"Setting ({loc_name}): {loc_desc}.", f"Setting: {_loc_desc_sil}.", 1)
                        prompt = prompt.replace(f"Setting ({loc_name}):", "Setting:", 1)
                        if _night_vid_sil:
                            prompt = prompt.replace(f"Setting: {_loc_desc_sil}.", f"Setting: {_loc_desc_sil}.{_night_vid_sil}", 1)
                gd_neg_tail = f" {gd_clauses['negative_guard']}" if gd_clauses.get("negative_guard") else ""
                if gd_neg_tail:
                    prompt = f"{prompt}{gd_neg_tail}"
                if sixpart:
                    six_faces = not (state_insert or source_action or is_prop_insert or empty_scene or no_face)
                    six_rest = f"No new lettering. No on-screen text, subtitles, watermarks, or logos.{lens_guard}"
                    if gd_neg_tail:
                        six_rest = f"{six_rest}{gd_neg_tail}"
                    _sil_scene_str = f"Setting ({loc_name}): {loc_desc}. {set_facts_str} Visual style: {visual_style}."
                    if cinema_staging_v2_on:
                        if _custom_set_sil:
                            _sil_scene_str = f"{_custom_set_sil} Visual style: {visual_style}."
                        else:
                            _sil_scene_str = _sil_scene_str.replace(f"Setting ({loc_name}):", "Setting:", 1)
                            if _night_vid_sil:
                                _sil_scene_str = _sil_scene_str.replace(f"Setting: {loc_desc}.", f"Setting: {loc_desc}.{_night_vid_sil}", 1)
                    six = {
                        "Characters": f"{subject} {cast_clause}",
                        "Scene": _sil_scene_str,
                        "Timeline": timeline,
                        "Camera": (
                            f"{opening}Start exactly from image 1. {cam_motion_clause} "
                            f"Single continuous unedited take, zero scene cuts, zero camera angle changes. {cinema_extra_str}"
                        ),
                        "Sound": f"{ambient}, no background music, no speech.",
                        "Restrictions": six_rest,
                    }

            if blk and (blk.get("exit_side") or blk.get("enter_side")):
                # blocking_v1 (WP-K): who leaves / comes in, and by which screen side (travel kept across the cut)
                _t0_in_frame_set = set(str(x) for x in (blk.get("in_frame") or []))
                _use_t0_step = bool(editorial_v5_on or live_grammar_on or cinema_v2_on)
                walk = [
                    (
                        f"{(char_map.get(c) or {}).get('name') or c} steps forward steadily from near screen-{s}."
                        if (_use_t0_step and str(c) in _t0_in_frame_set)
                        else f"{(char_map.get(c) or {}).get('name') or c} enters the frame from screen-{s}."
                    )
                    for c, s in (blk.get("enter_side") or {}).items()
                ]   # in before out, as the beat plays
                walk += [f"{(char_map.get(c) or {}).get('name') or c} exits the frame toward screen-{s}."
                         for c, s in (blk.get("exit_side") or {}).items()]
                direction_text = "Screen direction: " + " ".join(walk)
                at = prompt.rfind("No new lettering.")   # the template's own sentence, never inside the spoken line
                if at >= 0:
                    prompt = f"{prompt[:at]}{direction_text} {prompt[at:]}"
                if sixpart:
                    six["Characters"] = f"{six['Characters']} {direction_text}"

            # Làm sạch khoảng trắng thừa
            prompt = re.sub(r"\s+", " ", prompt)
            if sixpart:
                prompt = cls._sixpart_prompt(six, six_faces, no_face)
                if gd_on and len(prompt) > SIXPART_MAX_CHARS:
                    # Shed optional genre extras in priority order to strictly honor SIXPART_MAX_CHARS (2800).
                    if gd_clauses.get("negative_guard"):
                        six["Restrictions"] = six["Restrictions"].replace(f" {gd_clauses['negative_guard']}", "")
                        prompt = cls._sixpart_prompt(six, six_faces, no_face)
                    if len(prompt) > SIXPART_MAX_CHARS and gd_perf_added:
                        six["Characters"] = six["Characters"].replace(gd_perf_added.strip(), "")
                        prompt = cls._sixpart_prompt(six, six_faces, no_face)
                    if len(prompt) > SIXPART_MAX_CHARS and gd_clauses.get("camera_clause"):
                        six["Camera"] = six["Camera"].replace(gd_clauses["camera_clause"], "").strip()
                        prompt = cls._sixpart_prompt(six, six_faces, no_face)

            # Xác định keyframe key chống va chạm đa nhân vật / phục trang theo hồi / góc đặt máy / flashback
            framing_slug = re.sub(r"[^a-z0-9]+", "_", framing.lower()).strip("_")
            other_cids_for_kf = [] if empty_scene else [c for c in frame_chars if c != primary_cid]
            if is_multi and other_cids_for_kf:
                if len(other_cids_for_kf) >= 2 and (editorial_v5_on or live_grammar_on or cinema_v2_on):
                    cast_slug = "_".join([primary_cid, *other_cids_for_kf])
                else:
                    cast_slug = f"{primary_cid}_{other_cids_for_kf[0]}"
            else:
                cast_slug = primary_cid or "prop_only"
            ctx_parts: List[str] = []
            if wardrobe:
                w_slug = re.sub(r"[^a-z0-9]+", "_", wardrobe.lower()).strip("_")[:18].strip("_")
                if w_slug:
                    ctx_parts.append(f"w_{w_slug}")
            if camera_angle and camera_angle.lower() not in ("eye-level", "eye level", "neutral"):
                norm_ang = " ".join(camera_angle.lower().split())
                raw_slug = re.sub(r"[^a-z0-9]+", "_", norm_ang).strip("_")
                if len(raw_slug) <= 14:
                    a_slug = raw_slug
                else:
                    h6 = hashlib.sha256(norm_ang.encode("utf-8")).hexdigest()[:6]
                    prefix = raw_slug[:14].strip("_")
                    a_slug = f"{prefix}_{h6}" if prefix else h6
                if a_slug:
                    ctx_parts.append(f"ang_{a_slug}")
            if is_flashback:
                ctx_parts.append("fb")
            if shot_role == "insert" or "insert" in framing.lower():
                ctx_parts.append(f"ins{idx:03d}")
            if stage:
                ctx_parts.append(f"st_{stage['fingerprint']}")
            spatial_cont_on = (bible.get("world_rules") or {}).get("spatial_continuity_v1") is True
            if opening_state:
                if spatial_cont_on and b.get("camera_setup_cache_key") and not stage and shot_role != "insert" and "insert" not in framing.lower():
                    ctx_parts.append("csk_" + str(b["camera_setup_cache_key"])[:10])
                else:
                    # os2_ on two-shots: older two-shot stills under os_ were drawn without the opening state.
                    os_tag = "os2_" if is_multi else "os_"
                    ctx_parts.append(os_tag + hashlib.sha256(opening_state.encode("utf-8")).hexdigest()[:8])
            if blk:  # blocking_v1: a still drawn under one blocking/plate never serves another (before ps_, kept last)
                ctx_parts.append(_blocking.fingerprint(blk))
                if cls.inframe_group_keyframe(blk, primary_cid, is_multi, chars_present):
                    ctx_parts.append("ig1")   # WP-A: this still draws every in-frame person, not the legacy subject
                if insert_at_rest:
                    ctx_parts.append("rest1")   # WP-O: the prop lies untouched, the still draws no hand
                if framing_p != framing:
                    ctx_parts.append("gl1")   # WP-O: 3+ people, "Two-Shot" is drawn as a group label
            if cs is not None:  # causal_state_v1: the still is drawn from state_in, not the action (before ps_)
                ctx_parts.append("cs_" + hashlib.sha256(f"{kf_context}|cs1".encode("utf-8")).hexdigest()[:8])
            lg_tod = _lgraph.beat_time_of_day(bible, b, lg_graph) if lg_graph is not None else None
            lg_variant = (_lgraph.plate_variant(bible, {"location": loc_id, "time_of_day": lg_tod}, lg_graph)
                          if lg_tod else None)
            if lg_variant:  # location_graph_v1: a still drawn on one time-variant plate never serves another (before ps_)
                ctx_parts.append("tod_" + lg_variant)
            if gaze.get("eyeline"):  # addressee_v1: a still drawn with other eyelines never serves this shot (before ps_)
                ctx_parts.append("ey_" + hashlib.sha256(gaze["eyeline"].encode("utf-8")).hexdigest()[:8])
            b_lv_tag = str(b.get("lip_visibility") or "").strip().lower()
            if b_lv_tag in ("offscreen_speaker", "back_of_speaker", "distant_wide"):
                ctx_parts.append("lv_" + b_lv_tag[:4])
            if look_room_grammar == "short_sided_tension":
                ctx_parts.append("lr_short")
            if b.get("ots_shoulder_cid"):
                shd_tok = re.sub(r"[^a-z0-9]+", "_", str(b["ots_shoulder_cid"]).lower()).strip("_")[:10]
                if shd_tok:
                    ctx_parts.append("shd_" + shd_tok)
            if prop_state_carried: # D2: a prop gone since an earlier beat must not reuse a keyframe drawn with it
                ctx_parts.append("ps_" + hashlib.sha256(prop_state_carried.encode("utf-8")).hexdigest()[:8])
            ctx_suffix = ("__" + "__".join(ctx_parts)) if ctx_parts else ""
            if cinema_staging_v2_on and b.get("canonical_kf_override") and (not _is_any_insert_shot or v3_env_sc):
                kf_key = str(b["canonical_kf_override"]).strip()
            else:
                kf_key = f"{loc_id}__{framing_slug}__{cast_slug}{ctx_suffix}__{prop_tag}"
                if v3_craft_sc and rc_sc is not None:
                    kf_key = f"{kf_key}__{_cg3_sc.craft_key_fragment(rc_sc).lower()}"
            rekey = None
            if (
                not (cinema_staging_v2_on and b.get("canonical_kf_override"))
                and keyframes_map
                and shot_id not in keyframes_map
                and kf_key not in keyframes_map
            ):
                # D2: the carried prop state moved this shot's key (either way). An approved still under the OTHER key
                # was drawn for a different prop state, so it is not bound (no silent reuse) but it is reported (no
                # silent loss): KEY_PROP_STATE_REKEY.
                base_parts = ctx_parts[:-1] if prop_state_carried else ctx_parts  # ps_ is appended last
                base_suffix = ("__" + "__".join(base_parts)) if base_parts else ""
                head = f"{loc_id}__{framing_slug}__{cast_slug}{base_suffix}"
                ps_rx = re.compile(re.escape(head + "__ps_") + "[0-9a-f]{8}" + re.escape(f"__{prop_tag}"))
                other_keys = ([f"{head}__{prop_tag}"] if prop_state_carried else []) + sorted(
                    k for k in keyframes_map if isinstance(k, str) and k != kf_key and ps_rx.fullmatch(k))
                rekey = {"new_key": kf_key, "candidates": other_keys}  # resolved after the loop (needs every shot's key)

            anchor_file = primary_char.get("anchor_image", "")
            # keyframe_bindings (L71): the sidecar says under which key a shot-id still was drawn. A stale record means the
            # still predates this shot's key: it is not bound (the key path redraws), and the warning stays.
            shot_bind = _kfb.status((keyframe_bindings or {}).get(shot_id), (keyframes_map or {}).get(shot_id), kf_key) \
                if (keyframes_map and shot_id in keyframes_map) else "unknown"
            if keyframes_map and shot_id in keyframes_map and shot_bind != "stale":
                resolved_first_frame = keyframes_map[shot_id]
                if blk and shot_bind != "current" and keyframes_map.get(kf_key) != resolved_first_frame:
                    # the shot-id binding wins (lane contract) but may predate this blocking: say so, never silently
                    blk["warnings"].append("BLOCKING_STILL_PREDATES")
            elif shot_bind == "stale" and kf_key not in keyframes_map and not is_prop_insert:
                if blk:
                    blk["warnings"].append("BLOCKING_STILL_PREDATES")   # unbound: redraw under this key
                if v3_face_free_detail_sc or v3_env_sc:
                    resolved_first_frame = ""
                else:
                    resolved_first_frame = (str(anchors_dir / Path(anchor_file).name) if anchors_dir and anchor_file
                                            else anchor_file)
            elif keyframes_map and kf_key in keyframes_map:
                resolved_first_frame = keyframes_map[kf_key]
            elif is_prop_insert or v3_face_free_detail_sc or v3_env_sc:
                resolved_first_frame = ""
            elif anchors_dir and anchor_file:
                cand = anchors_dir / Path(anchor_file).name
                resolved_first_frame = str(cand)
            else:
                resolved_first_frame = anchor_file

            # Thu thập ảnh tham chiếu phụ (nhân vật thứ 2 trong Two-Shot + Location Plate theo phân vùng)
            extra_refs: List[str] = []
            _ots_shd_ref = str(b.get("ots_shoulder_cid") or (blk or {}).get("ots_shoulder_cid") or "").strip()
            if anchors_dir and is_multi and other_cids_for_kf:
                _ref_cids = (
                    other_cids_for_kf
                    if (editorial_v5_on or live_grammar_on or cinema_v2_on or sd_on)
                    else other_cids_for_kf[:1]
                )
                for _ocid in _ref_cids:
                    if _ots_shd_ref and _ocid == _ots_shd_ref:
                        continue
                    if is_extra(char_map.get(_ocid) or {}):
                        continue
                    sec_anchor = (char_map.get(_ocid) or {}).get("anchor_image")
                    if sec_anchor:
                        sec_p = anchors_dir / Path(sec_anchor).name
                        if sec_p.exists() and str(sec_p) != str(resolved_first_frame) and str(sec_p) not in extra_refs:
                            extra_refs.append(str(sec_p))
            _suppress_ots_plate_v = False
            if _ots_shd_ref and cinema_staging_v2_on:
                from muse_studio.core import production_design as _pd_vid

                if _pd_vid.detect_location_archetype(loc_map.get(loc_id)) == _pd_vid.ARCHETYPE_NURSES_STATION:
                    _suppress_ots_plate_v = True
            if anchors_dir and not _suppress_ots_plate_v and not v3_face_free_detail_sc:
                setups_dir_v = anchors_dir.parent / "setups"
                plate_cand = setups_dir_v / f"{loc_id}__master_plate.png"
                if v3_hd_sc:
                    plate_cand = setups_dir_v / f"{loc_id}__elev_diag_35.png"
                elif lg_variant:  # location_graph_v1: the time-variant plate when drawn, else the master
                    lg_plate = _lgraph.variant_plate_path(setups_dir_v, loc_id, lg_variant)
                    plate_cand = lg_plate if lg_plate.exists() else plate_cand
                elif cinema_staging_v2_on and blk and str(blk.get("plate") or "") == "detail":
                    plate_cand = setups_dir_v / f"{loc_id}__detail_plate.png"
                elif cinema_staging_v2_on and blk and str(blk.get("plate") or "") in ("side_left", "side_right"):
                    from muse_studio.core import plate_gate as _pg_vid
                    from muse_studio.core import sequence_continuity as _seq_vid

                    _b_side_v = str(blk["plate"]).split("_", 1)[1]
                    side_p = (
                        _pg_vid.ensure_bank_side_plate(setups_dir_v, loc_id, _b_side_v)
                        if _seq_vid.enabled(bible)
                        else _pg_vid.ensure_side_plate(setups_dir_v, loc_id, _b_side_v)
                    )
                    if side_p is not None and side_p.exists():
                        plate_cand = side_p
                    elif blk.get("off_frame"):
                        plate_cand = setups_dir_v / "__omit_occupied_master__.png"
                if plate_cand.exists() and str(plate_cand) != str(resolved_first_frame):
                    extra_refs.append(str(plate_cand))
            if v3_face_free_detail_sc or v3_env_sc:
                def _norm_anc_bname(raw_p: Any) -> str:
                    return str(raw_p or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()

                _all_char_ancs = set()
                for c in char_map.values():
                    if not isinstance(c, Mapping):
                        continue
                    _cand_ancs: List[Any] = [c.get("anchor_image")]
                    if isinstance(c.get("view_anchors"), Mapping):
                        _cand_ancs.extend(c["view_anchors"].values())
                    for _av in _cand_ancs:
                        _bn = _norm_anc_bname(_av)
                        if _bn:
                            _all_char_ancs.add(_bn)
                _anc_dir_norm = (str(anchors_dir).replace("\\", "/").rstrip("/") + "/").lower() if anchors_dir else ""

                def _is_char_anc_path(p_str: str) -> bool:
                    p_norm = str(p_str or "").replace("\\", "/").strip().lower()
                    bname = p_norm.rsplit("/", 1)[-1]
                    return bool((bname and bname in _all_char_ancs) or (_anc_dir_norm and p_norm.startswith(_anc_dir_norm)))

                extra_refs = [r for r in extra_refs if not _is_char_anc_path(str(r))]
                if resolved_first_frame and _is_char_anc_path(str(resolved_first_frame)):
                    resolved_first_frame = ""
            if resolved_first_frame:
                cls._check_ascii_reference(resolved_first_frame, shot_id, "first-frame reference")
            for extra_ref in extra_refs:
                cls._check_ascii_reference(extra_ref, shot_id, "extra reference")

            is_climax = (
                "Close-up" in framing or "Extreme Close-up" in framing
            ) and bool(dialogue) and (len(dialogue) >= 40 or dialogue.rstrip().endswith("!"))
            if treatment.get("climax"):  # treatment_v1: the climax is where the treatment's curve puts it
                is_climax = (not craft_s2 or framing in ("Close-up", "Extreme Close-up")) and _causal.in_windows(
                    treatment["climax"], b.get("prop_source_beat_id") or beat_id, chapter_id, cls._match_window_key)

            if g3_on and not treatment.get("climax") and g3_charge.get("peak"):   # gap_g3_v1 (F03): the curve's peak
                is_climax = framing in ("Close-up", "Extreme Close-up") and chapter_id in g3_charge["peak"]
            post_cam_motion = cls._resolve_post_camera_motion(
                beat=b,
                framing=framing,
                is_climax=is_climax,
                allow_native_motion=allow_camera_motion,
                raw_cam_motion=raw_cam_motion,
                shot_idx=idx,
                stabilize=cam_stab_on,
            )
            if locked_rule:  # treatment_v1 / shot_grammar_v1: a locked-off restraint rule allows no post move either
                if post_cam_motion != "static" and (b.get("post_camera_motion") or "").strip():
                    causal_warnings.append(
                        f"{_causal.TREATMENT_POST_LOCKED} ({beat_id}): beat post_camera_motion "
                        f"'{post_cam_motion}' overridden to static by treatment rule '{locked_rule}'")
                post_cam_motion = "static"
            if cinema_staging_v2_on:
                post_cam_motion = "static"

            cam_base = f"Controlled {raw_cam_motion}" if allow_camera_motion else "Locked-off static tripod"
            angle_label = camera_angle or ("angled three-quarter perspective" if cinematic_cam_on else "eye-level")
            lens_label = f", {lens_clean or resolved_lens_mm}mm"
            camera_desc = f"{cam_base}, {angle_label}{lens_label}, 16:9"

            if v3_craft_sc and rc_sc is not None:
                caps_sc = _cg3_sc.effective_window_caps({"resolved_camera_craft": rc_sc, "dialogue": dialogue, "offscreen_narrator": b.get("offscreen_narrator")})
                if caps_sc is not None and target_trim_s is not None:
                    target_trim_s = round(min(float(target_trim_s), caps_sc[0]), 3)
            shots.append({
                "shot_id": shot_id,
                "order": idx,
                "beat_id": beat_id,
                "chapter_id": chapter_id,
                "location": loc_id,
                "location_name": loc_name,
                "characters_present": chars_present,
                "primary_character_id": primary_cid,
                **({"empty_scene": True} if empty_scene else {}),
                **({"addressee": resolved_addressee} if resolved_addressee else {}),
                **({"genre_resolved": str(b["genre_resolved"])} if b.get("genre_resolved") else {}),
                **({"audio_rhythm_hint": str(b["audio_rhythm_hint"])} if b.get("audio_rhythm_hint") else {}),
                **({"action_vector": str(b["action_vector"])} if b.get("action_vector") else {}),
                **({"silence_before_snap": True} if b.get("silence_before_snap") is True else {}),
                **({"voice_character_id": voice_char.get("id") or ""} if listen_cast else {}),   # line_split_v1
                **({"on_camera_listener": str(b["on_camera_listener"])} if b.get("on_camera_listener") else {}),
                **({"lip_visibility": str(b["lip_visibility"])} if b.get("lip_visibility") else {}),
                **({"ots_shoulder_cid": str(b["ots_shoulder_cid"])} if b.get("ots_shoulder_cid") else {}),
                **({"speaker_in_frame": bool(b["speaker_in_frame"])} if "speaker_in_frame" in b else {}),
                **({"speaker_id": str(b["speaker_id"])} if b.get("speaker_id") else {}),
                **({"pre_action_synthetic": True} if b.get("pre_action_synthetic") is True else {}),
                "duration_s": shot_duration_s,
                "target_trim_duration_s": target_trim_s,
                "framing": framing,
                "shot_role": shot_role,
                "is_multi_person": is_multi,
                "is_climax_closeup": is_climax,
                "camera": camera_desc,
                "camera_motion": raw_cam_motion if allow_camera_motion else "static",
                "post_camera_motion": post_cam_motion,
                "allow_camera_motion": allow_camera_motion,
                "lens_mm": int(lens_clean) if (lens_clean and lens_clean.isdigit()) else (lens_raw or resolved_lens_mm),
                "camera_angle": camera_angle,
                "foreground_element": foreground_elem or None,
                "subtext": subtext_note or None,
                "wardrobe_resolved": wardrobe or None,
                "lighting_mood": lighting_mood,
                "is_flashback": is_flashback,
                **({"speed_factor": float(b["speed_factor"])} if b.get("speed_factor") is not None else {}),
                **({"allow_post_zoom": True} if (b.get("allow_post_zoom") is True and not cinema_staging_v2_on) else {}),
                **({"canonical_kf_override": str(b["canonical_kf_override"])} if b.get("canonical_kf_override") else {}),
                **({"voiceover_path": str(b["voiceover_path"])} if b.get("voiceover_path") else {}),
                "color_mood": color_mood,
                "transition_in": transition_in,
                "gaze": locked_gaze,
                "speaker": speaker,
                "dialogue": dialogue,
                "narration": narration,
                "voiceover_text": voiceover_text,
                "audio_mode": shot_audio_mode,
                "scene_card_overlay": scene_card_overlay,
                "action_summary": action_safe,
                "keyframe_key": kf_key,
                "anchor_ref": Path(anchor_file).name if anchor_file else "",
                "first_frame_path": resolved_first_frame,
                "extra_refs": extra_refs,
                "source_start_s": b.get("source_start_s"),
                "source_end_s": b.get("source_end_s"),
                "source_reference": b.get("source_reference"),
                "compiled_prompt": prompt,
            })
            if b.get("voiceover_utt_ids"):
                shots[-1]["voiceover_utt_ids"] = list(b["voiceover_utt_ids"])
            if b.get("offscreen_narrator") is True or is_offscreen_vo:
                shots[-1]["offscreen_narrator"] = True
            if b.get("dialogue_utterances"):
                shots[-1]["dialogue_utterances"] = list(b["dialogue_utterances"])
            if b.get("camera_setup_cache_key"):
                shots[-1]["camera_setup_cache_key"] = str(b["camera_setup_cache_key"])
            if b.get("canonical_setup_slot"):
                shots[-1]["canonical_setup_slot"] = str(b["canonical_setup_slot"])
            if b.get("intentional_camera_motion") is not None:
                shots[-1]["intentional_camera_motion"] = dict(b["intentional_camera_motion"]) if isinstance(b["intentional_camera_motion"], dict) else b["intentional_camera_motion"]
            if "director_angle_locked" in b:
                shots[-1]["director_angle_locked"] = bool(b["director_angle_locked"])
            # A machine waiver must never be mistaken for an authored exemption.
            # The director pass copies machine decisions together with their provenance.
            if "lead_face_required" in b and not _framing_gate.machine_marked(b):
                shots[-1]["lead_face_required"] = b["lead_face_required"]
            if b.get("flow_model_hint"):
                shots[-1]["flow_model_hint"] = str(b["flow_model_hint"])
            if b.get("continuity_role"):
                shots[-1]["continuity_role"] = str(b["continuity_role"])
            if b.get("anchored_prop_context"):
                shots[-1]["anchored_prop_context"] = str(b["anchored_prop_context"])
            if action_sanitized_from:
                shots[-1]["action_sanitized_from"] = action_sanitized_from
            if b.get("shot_craft"):
                shots[-1]["shot_craft"] = str(b["shot_craft"])
            if b.get("camera_craft_v4"):
                shots[-1]["camera_craft_v4"] = str(b["camera_craft_v4"])
            if lighting_directive:
                shots[-1]["lighting_directive"] = lighting_directive
            if look_room_grammar:
                shots[-1]["look_room_grammar"] = look_room_grammar
            if b.get("live_archetype"):
                shots[-1]["live_archetype"] = str(b["live_archetype"])
            if cinema_staging_v2_on or b.get("lock_static_camera") is True:
                shots[-1]["lock_static_camera"] = True
            if cinema_staging_v2_on:
                shots[-1]["subpixel_move"] = "static"
            elif b.get("subpixel_move"):
                shots[-1]["subpixel_move"] = str(b["subpixel_move"])
            if v3_craft_sc:
                if isinstance(b.get("camera_craft"), Mapping):
                    shots[-1]["camera_craft"] = dict(b["camera_craft"])
                if rc_sc is not None:
                    shots[-1]["resolved_camera_craft"] = dict(rc_sc)
                if v3_sc_errs:
                    shots[-1]["camera_craft_errors"] = list(v3_sc_errs)
            for k_kul in (
                "kuleshov_role",
                "continuity_link_in",
                "continuity_link_out",
                "scene_entry_motivate",
                "scene_exit_motivate",
                "music_cue",
            ):
                if b.get(k_kul):
                    shots[-1][k_kul] = str(b[k_kul])
            for k_dt_num in ("silence_pocket_s", "sound_bridge_prelap_s", "reaction_hold_s", "dramatic_intensity"):
                if b.get(k_dt_num) is not None and not isinstance(b.get(k_dt_num), bool):
                    shots[-1][k_dt_num] = float(b[k_dt_num])
            if "is_scene_turn" in b:
                shots[-1]["is_scene_turn"] = bool(b["is_scene_turn"])
            if "scene_turn" in b and isinstance(b["scene_turn"], bool):
                shots[-1]["scene_turn"] = b["scene_turn"]
            for k_p1_str in ("transition_motivation", "scene_transition"):
                if isinstance(b.get(k_p1_str), str) and b[k_p1_str].strip():
                    shots[-1][k_p1_str] = b[k_p1_str].strip()
            for k_p1_caus in (
                "requires_beat_id",
                "requires_shot_id",
                "causal_precondition_beat_id",
                "causal_precondition_shot_id",
                "transition_bridge_for",
            ):
                if b.get(k_p1_caus):
                    shots[-1][k_p1_caus] = b[k_p1_caus]
            if force_native_cam or "force_native_camera_motion" in b:
                shots[-1]["force_native_camera_motion"] = bool(force_native_cam)
            if isinstance(b.get("scene_cast"), list):
                shots[-1]["scene_cast"] = list(b["scene_cast"])
            if isinstance(b.get("scene_events"), list):
                shots[-1]["scene_events"] = list(b["scene_events"])
            if b.get("camera_angle_provenance") or extra_angle_prov:
                prov = list(b.get("camera_angle_provenance") or []) if isinstance(b.get("camera_angle_provenance"), list) else []
                if extra_angle_prov:
                    prov.append(extra_angle_prov)
                shots[-1]["camera_angle_provenance"] = prov
            if sixpart:
                shots[-1]["prompt_style"] = prompt_style
            if cutaway_type:
                shots[-1]["cutaway_type"] = cutaway_type
            if is_prop_insert:
                shots[-1]["prop_continuity"] = prop_notes
            if stage:
                shots[-1]["staging"] = stage
            if dialogue_timing:
                shots[-1]["dialogue_timing"] = dialogue_timing
            transition_out_raw = str(b.get("transition_out") or "").strip()
            if transition_out_raw:
                shots[-1]["transition_out"] = transition_out_raw
            if readable_insert_on:   # readable_insert_v1: the planned insert rides on its host shot (default OFF)
                _ins = _readable_insert.spec(b)
                if _ins:
                    shots[-1][_readable_insert.FIELD] = _ins
            if scene_boundary_on:   # scene_boundary_v1: what the shared scene boundary reads from the beat (default OFF)
                shots[-1]["scene_transition_in"] = str(b.get("transition_in") or "cut")
                shots[-1]["scene_card_overlay_authored"] = authored_scene_card or None
                _b_cont = b.get("continuity") if isinstance(b.get("continuity"), dict) else {}
                if _b_cont.get("time_jump"):
                    shots[-1]["time_jump"] = True
                _b_dp = b.get("director_pass") if isinstance(b.get("director_pass"), dict) else {}
                if _b_dp.get("inserted"):
                    shots[-1]["director_pass"] = {
                        k: _b_dp[k] for k in ("inserted", "class", "anchor_beat_id") if k in _b_dp}
            if str(b.get("scene_id") or "").strip():
                shots[-1]["scene_id"] = str(b["scene_id"]).strip()
            if isinstance(b.get("speaker_id"), str) and b["speaker_id"].strip():
                shots[-1]["speaker_id"] = b["speaker_id"].strip()
            if isinstance(b.get("spoken_line"), str) and b["spoken_line"].strip() and b.get("spoken_line_src"):
                shots[-1]["spoken_line"], shots[-1]["spoken_line_src"] = b["spoken_line"], b["spoken_line_src"]   # WP R2
            if "enforce_speaker_lip_qc" in b and isinstance(b["enforce_speaker_lip_qc"], bool):
                shots[-1]["enforce_speaker_lip_qc"] = b["enforce_speaker_lip_qc"]
            if isinstance(b.get("story_fact_waivers"), dict) and b["story_fact_waivers"]:
                shots[-1]["story_fact_waivers"] = dict(b["story_fact_waivers"])
            if pre_s:
                shots[-1]["pre_action_s"] = pre_s
            if prop_state_carried:
                shots[-1]["prop_state_carried"] = prop_state_carried
            if rekey:
                shots[-1]["key_prop_state_rekey"] = rekey
            if opening_state:
                shots[-1]["opening_state"] = opening_state
            if gaze.get("eyeline"):
                shots[-1]["eyeline"] = gaze["eyeline"]
            if lg_tod:
                shots[-1]["time_of_day"] = lg_tod
            elif cinema_staging_v2_on and str(b.get("time_of_day") or "").strip():
                shots[-1]["time_of_day"] = str(b.get("time_of_day") or "").strip().lower()
            if g1_weather is not None:   # gap_g1_v1: the variant plate draws the weather the video prompts use
                _g1.stamp_weather(shots[-1], bible, b, g1_weather)
            if cs is not None:
                shots[-1]["state_in"] = cs["state_in"]
                shots[-1]["state_out"] = cs["state_out"]
                shots[-1]["state_change"] = cs["changed"]
                shots[-1]["kf_state_in"] = kf_state_in
                shots[-1]["kf_context"] = kf_context
            multi_action = _causal.multi_action_warning(b, _causal.character_state_enabled(bible))  # lint, warning only
            if multi_action:
                causal_warnings.append(multi_action)
            gen = _causal.beat_generability(b, bool(multi_action))  # M3: the beat rating travels with the shot
            if gen is not None:
                shots[-1]["generability"] = gen
            if blk:
                if (cinematic_cam_on or spatial_cont_on or cinema_staging_v2_on) and isinstance(b.get("blocking"), dict):
                    for _bk_extra in (
                        "spatial_anchor",
                        "screen_positions",
                        "z_depth",
                        "postures",
                        "scene_cast",
                        "ots_shoulder_cid",
                        "same_bank_cluster",
                        "bank_side",
                        "enters",
                        "exits",
                    ):
                        if b["blocking"].get(_bk_extra) is not None and _bk_extra not in blk:
                            blk[_bk_extra] = b["blocking"][_bk_extra]
                    if cinema_staging_v2_on and b["blocking"].get("tier") == "wide" and len(b["blocking"].get("in_frame") or []) >= 3:
                        blk["tier"] = "wide"
                        blk["in_frame"] = list(b["blocking"]["in_frame"])
                shots[-1]["blocking"] = blk
                if insert_at_rest:
                    shots[-1]["prop_at_rest"] = True   # WP-O: the still and the video both keep every hand out
                if has_explicit_blk_in_frame:
                    shots[-1]["characters_present"] = list(visible_chars)
                elif blk["tier"] == "wide" and len(blk["in_frame"]) > len(chars_present):
                    # canonical render cast: the KF identity gate allows exactly characters_present
                    shots[-1]["characters_present"] = list(blk["in_frame"])
                elif blk.get("cast_dropped"):   # WP-O: the cap dropped people, the render cast is who stays in frame
                    shots[-1]["characters_present"] = list(blk["in_frame"])
            elif cinematic_cam_on and isinstance(b.get("blocking"), dict):
                shots[-1]["blocking"] = dict(b["blocking"])
                if has_explicit_blk_in_frame:
                    shots[-1]["characters_present"] = list(visible_chars)
            elif has_explicit_blk_in_frame:
                shots[-1]["characters_present"] = list(visible_chars)
            if carry_on:  # WP-MF item 2 (model_first_preprod_v1): must_show roles, exits, prop holder, listener anchor
                shots[-1].update(_carry.shot_fields(bible, b, str(beat_id or ""), shot_id, cs))
            if sdh_on:  # sdh_v1: carry beat phone route without requiring model_first_preprod_v1
                for _pk, _pv in _sdh.beat_phone_fields(b).items():
                    shots[-1].setdefault(_pk, _pv)

            prev_chapter = chapter_id
            prev_location = loc_id

        if keyframes_map:  # D2: a candidate old key still bound by ANY shot of this compile is that shot's, not an orphan
            live_keys = {sh["shot_id"] if sh.get("shot_id") in keyframes_map else sh.get("keyframe_key") for sh in shots}
            for sh in shots:
                rk = sh.pop("key_prop_state_rekey", None)
                if not rk:
                    continue
                for other in rk["candidates"]:
                    if other in keyframes_map and other not in live_keys:
                        sh["key_prop_state_rekey"] = {"old_key": other, "new_key": rk["new_key"],
                                                      "old_still": keyframes_map[other]}
                        break

        coverage_warnings = cls.audit_coverage(shots, bible=bible)
        coverage_warnings.extend(  # blocking_v1 only (no shot carries "blocking" with the flag off)
            f"{w} ({s['shot_id']}): " + {
                "BLOCKING_REVERSE_UNSUPPORTED": "camera_side reverse is not drawn in blocking_v1; the side plate is used.",
                "BLOCKING_STILL_PREDATES": "the still bound by shot id was not drawn under this blocking key; redraw "
                                           "or rebind it to " + str(s.get("keyframe_key")) + ".",
            }.get(w, w)
            for s in shots for w in (s.get("blocking") or {}).get("warnings") or [])
        coverage_warnings.extend(  # WP-O: the routed model's cast cap dropped people from a wide (names the dropped)
            f"CAST_CAP_TRIMMED ({sid}): the routed video model draws at most {b['cast_cap']} people in frame; dropped "
            + ", ".join(str((char_map.get(c) or {}).get("name") or c) for c in b["cast_dropped"])
            + " (they stay off frame on their marks)."
            for sid, b in cap_dropped)
        coverage_warnings.extend(
            f"DIALOGUE_OVER_CAPACITY ({s['shot_id']}): ~{s['dialogue_timing']['est_speech_s']}s estimated speech "
            f"exceeds {s['dialogue_timing']['capacity_s']}s; split the line at a sentence boundary before render."
            for s in shots if (s.get("dialogue_timing") or {}).get("status") == "OVER_CAPACITY"
        )
        coverage_warnings.extend(
            w for w in (cls.short_line_window_warning(s) for s in shots) if w
        )
        coverage_warnings.extend(
            f"STAGING_{row['outcome'].upper()} ({row['source_beat_id']}): {row['reason']}"
            for row in staging_review if row["outcome"] == "invalid"
        )
        coverage_warnings.extend(
            f"BEAT_DURATION_INVALID ({b.get('beat_id') or b.get('shot_id') or i}): {issue}; default used"
            for i, b in enumerate(authored_beats, start=1) if isinstance(b, dict) and (long_shots or "duration_s" in b)
            for issue in cls.beat_duration_issues(
                b, allow_flow_durations=bool((bible.get("world_rules") or {}).get("flow_duration_plan_v1")) or bool(b.get("flow_model_hint"))
            )
        )
        allow_pre_any = (
            request_10s
            or bool((bible.get("world_rules") or {}).get("editorial_continuity_v5"))
            or bool((bible.get("world_rules") or {}).get("flow_duration_plan_v1"))
        )
        coverage_warnings.extend(
            f"PRE_ACTION_IGNORED ({b.get('beat_id') or b.get('shot_id') or i}): pre_action / pre_action_s need a dialogue "
            f"beat in a project that requests 10 s clips, pre_action_s in (0, {cls.PRE_ACTION_MAX_S:g}] and a text; "
            f"the business is not in the prompt"
            for i, b in enumerate(authored_beats, start=1)
            if isinstance(b, dict) and ("pre_action" in b or "pre_action_s" in b)
            and not cls.pre_action_plan(b, allow_pre_any)[1]
        )
        by_shot = {s["shot_id"]: s for s in shots}
        if request_10s:   # QC: the kept window of a short use is cut from a 10 s take (min_duration_for_shot)
            for sid in short_use_shot_ids:
                if sid in by_shot and by_shot[sid].get("audio_mode") == "SILENT_ACTION":
                    by_shot[sid]["short_use"] = True
        coverage_warnings.extend(
            f"BEAT_DURATION_CLAMPED ({b.get('beat_id') or b['shot_id']}): duration_s 10 on an insert, reaction, cutaway "
            f"or close-up beat is a short use of the 10 s clip (trim <= 4.5, else 3.5)"
            for b in authored_beats
            if isinstance(b, dict) and b.get("shot_id") in by_shot and b.get("duration_s") == 10
            and b["shot_id"] in short_use_shot_ids and by_shot[b["shot_id"]].get("audio_mode") == "SILENT_ACTION"
        )
        coverage_warnings.extend(causal_warnings)  # multi-action lint; causal_state_v1 / treatment_v1 notes
        if g3_on:   # gap_g3_v1: charge vs size, voice pin limits (warnings only)
            coverage_warnings.extend(cls.charge_size_warnings(g3_charge, shots))
            coverage_warnings.extend(cls.voice_pin_warnings(shots, bible.get("characters") or []))
        if craft_s2:
            runs, previous = {}, {}
            for beat, shot in zip(beats, shots):
                scene = (beat.get("chapter_id"), beat.get("scene_id") or beat.get("location"))
                close = shot["is_climax_closeup"]
                if close and not previous.get(scene):
                    runs[scene] = runs.get(scene, 0) + 1
                    if runs[scene] == 2:
                        coverage_warnings.append(f"CLIMAX_CLOSE_RUNS ({shot['shot_id']}): WARN multiple climax "
                                                 f"close-up runs in scene {scene[1]}")
                previous[scene] = close
        manifest = {
            "project_title": bible.get("project_title", "AI Film Project"),
            "audio_mode": audio_mode,
            "total_shots": len(shots),
            "target_duration_s": sum(s["duration_s"] for s in shots),
            "bible_warnings": bible_errors,
            "coverage_warnings": coverage_warnings,
            "staging_review": staging_review,
            "shots": shots,
        }
        if sixpart:
            manifest["prompt_style"] = prompt_style
        if long_shots:
            manifest["long_shots"] = True
        if request_10s:
            manifest[cls.REQUEST_10S_KEY] = True
        return manifest

    @classmethod
    def audit_coverage(cls, shots: List[Dict[str, Any]], bible: Optional[Dict[str, Any]] = None) -> List[str]:
        """Kiểm tra độ phủ góc máy theo từng chương, ping-pong hội thoại (D2) & chi tiết bắt buộc must_show (D6)."""
        from muse_studio.core import coverage_auditor as _cov

        return _cov.audit_coverage(
            shots,
            bible=bible,
            match_window_key=cls._match_window_key,
            must_show_stopwords=cls.MUST_SHOW_STOPWORDS,
        )

    @classmethod
    def compile_project_dir(
        cls,
        project_dir: Path,
        story_bible_path: Optional[Path] = None,
        beats_path: Optional[Path] = None,
        audio_mode: str = "native_drama",
        strict_bible: bool = True,
        cinematic_cutaways: bool = False,
        prompt_style: str = PROMPT_STYLE_DEFAULT,
        allow_wave_conflict: bool = False,
        long_shots: Optional[bool] = None,
        request_10s: Optional[bool] = None,
        beats: Optional[List[Dict[str, Any]]] = None,
        director_pass: Optional[bool] = None,
    ) -> Tuple[Path, Path, Dict[str, Any]]:
        """Biên dịch từ thư mục dự án, lưu `shots_manifest.json` và `shots_manifest.csv`.

        `director_pass`: None reads `world_rules.director_pass` (missing = OFF), True/False override it. When on, the
        compile uses the directed beats (`beats.directed.json` when fresh, else the pass runs once; see director_wiring).
        `beats`: an already final beat list (preprod `finish` compiles its directed candidate): used as is, nothing is
        read from the beats files and the pass is never run; the director-pass lead-face copy still follows the flag.

        D6 design lock: raises `WaveInFlightError` (nothing written) when the new manifest would re-fingerprint a slot of
        a lane wave that is still outstanding, unless `allow_wave_conflict`."""
        project_dir = Path(project_dir)
        sb_path = story_bible_path or (project_dir / "story_bible.json")
        canonical_beats = project_dir / "beats.json"
        if beats is None and not beats_path and canonical_beats.is_file():
            beats_path = canonical_beats
        if beats is None and not beats_path:
            candidates = sorted(project_dir.glob("*beats*.json"))
            chosen = None
            for cand in candidates:
                try:
                    parsed = json.loads(cand.read_text(encoding="utf-8"))
                    if (isinstance(parsed, list) and parsed) or (isinstance(parsed, dict) and isinstance(parsed.get("beats"), list) and parsed["beats"]):
                        chosen = cand
                        break
                except Exception:
                    continue
            if not chosen:
                raise FileNotFoundError(f"Không tìm thấy file beats JSON chứa danh sách beats trong {project_dir}")
            beats_path = chosen

        bible = json.loads(Path(sb_path).read_text(encoding="utf-8"))
        try:  # local import: director_wiring imports this module
            from . import director_wiring
        except ImportError:  # pragma: no cover - legacy flat import path
            from core import director_wiring
        dp_on = director_wiring.enabled(bible, director_pass)
        if beats is None:
            raw_beats = json.loads(Path(beats_path).read_text(encoding="utf-8"))
            beats = raw_beats if isinstance(raw_beats, list) else raw_beats.get("beats", [])
            if dp_on:
                beats, _ = director_wiring.resolve(project_dir, bible, beats)
        try:  # local import: shot_design imports take_chaining, which imports this module
            from . import shot_design as _shot_design
        except ImportError:  # pragma: no cover - legacy flat import path
            from core import shot_design as _shot_design
        sd_on = _shot_design.enabled(bible)   # WP D1, default OFF: nothing below runs and the manifest is unchanged
        sd_merge: Dict[str, Any] = {}
        if sd_on:
            beats, sd_merge = _shot_design.merge_beats(project_dir, beats, bible)

        anchors_dir = project_dir / "assets" / "anchors"
        kf_index_path = project_dir / "assets" / "keyframes" / "keyframes_index.json"
        keyframes_map = None
        if kf_index_path.exists():
            keyframes_map = json.loads(kf_index_path.read_text(encoding="utf-8"))

        manifest = cls.compile_shots(
            bible=bible,
            beats=beats,
            audio_mode=audio_mode,
            anchors_dir=anchors_dir if anchors_dir.exists() else None,
            keyframes_map=keyframes_map,
            strict_bible=strict_bible,
            cinematic_cutaways=cinematic_cutaways,
            prompt_style=prompt_style,
            long_shots=long_shots,
            request_10s=request_10s,
            treatment_dir=project_dir,
            keyframe_bindings=_kfb.load(project_dir) or None,
        )
        if dp_on:
            director_wiring.copy_lead_face_flags(manifest["shots"], beats)
        try:  # local import: take_chaining imports this module
            from . import take_chaining
        except ImportError:  # pragma: no cover - legacy flat import path
            from core import take_chaining
        sd_openings: Dict[str, Any] = {}
        # WP SO1 (inrun_handoff_v1 only): an in-run hand-off may patch the manifest while this compile runs; the bytes
        # it started from are compared under the lock below, so a hand-off is never overwritten by an older compile
        handoff_seen: Optional[bytes] = None
        if sd_on and _shot_design.handoff_enabled(bible):
            try:
                handoff_seen = (project_dir / "shots_manifest.json").read_bytes()
            except OSError:
                handoff_seen = b""
        if sd_on:
            sd_openings = _shot_design.apply(project_dir, bible, manifest, sd_merge)
        if take_chaining.enabled(bible):
            take_chaining.annotate(project_dir, bible, beats, manifest)
        if sd_on:
            _shot_design.report(project_dir, bible, manifest, sd_merge, sd_openings)

        json_out = project_dir / "shots_manifest.json"
        csv_out = project_dir / "shots_manifest.csv"
        try:  # D1: keep the ratings `preprod finish` wrote (local import: preprod imports this module)
            from . import preprod as _preprod
        except ImportError:  # pragma: no cover - legacy flat import path
            from core import preprod as _preprod
        _preprod.keep_ratings(project_dir, manifest, bible)
        manifest_text = json.dumps(manifest, indent=2, ensure_ascii=False)
        # the design write: under the film-ledger lock (lane contract §10 #6), innermost, only the write itself
        with film_ledger_lock(project_dir):
            if handoff_seen is not None:
                try:
                    now_bytes = (project_dir / "shots_manifest.json").read_bytes()
                except OSError:
                    now_bytes = b""
                if now_bytes != handoff_seen:
                    raise RuntimeError("MANIFEST_CHANGED: an in-run hand-off (inrun_handoff_v1) wrote the manifest "
                                       "while this compile ran; compile again")
            if not allow_wave_conflict:
                conflicts = outstanding_wave_conflicts(
                    project_dir, {s["shot_id"]: resolve_paths(project_dir, s) for s in manifest["shots"]},
                    complete=True)
                if conflicts:
                    raise WaveInFlightError(conflicts)
            json_out.write_text(manifest_text, encoding="utf-8")

        with open(csv_out, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["shot_id", "chapter_id", "speaker", "audio_mode", "text", "first_frame_path", "prompt"])
            for s in manifest["shots"]:
                writer.writerow([
                    s["shot_id"],
                    s["chapter_id"],
                    s.get("speaker") or "Narration",
                    s["audio_mode"],
                    s.get("dialogue") or s.get("narration") or "",
                    s.get("first_frame_path") or "",
                    s["compiled_prompt"],
                ])

        if ((bible.get("world_rules") or {}).get("blocking_v1")) is True:  # preprod lint, warnings only
            from muse_studio.core import blocking as _blocking
            (project_dir / "blocking_report.json").write_text(
                json.dumps(_blocking.report(bible, beats), indent=1, ensure_ascii=False), encoding="utf-8")

        return json_out, csv_out, manifest
