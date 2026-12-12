"""Story-fact carrier audit (2026-11-26 pipeline review finding 1).

An adaptation can drop the facts the story runs on: AP1 shot S502 has the source line "30 days, pay $24,800 or the
farm goes to public auction" as ``narration`` only, compiled to ``SILENT_ACTION`` with no voice-over and no card, so the
film never says the deadline, the sum or the stake. Narration text and sidecar subtitles are not carriers: only what
the audience hears or reads inside the picture counts.

* Facts are extracted from each shot's source text (``narration``) and from every source SRT cue; an SRT fact that a
  shot's narration already states (same kind and value / stem / name) is not repeated, the others get ``shot_id`` None: money, durations / deadlines, other numbers, stake words (auction, debt,
  bet ...) and proper names of people or places who are not on screen in that shot.
* Carriers are, per shot: spoken ``dialogue`` (spoken audio modes), ``voiceover_text`` when the shot is ``HYBRID_VO``
  (the only mode the master mixes a voice-over for) and ``scene_card_overlay`` (the only on-picture text the master
  burns in; ``insert_text`` / ``super_text`` / ``title_card`` / ``on_screen_text`` are neither rendered nor counted).
* A fact is CARRIED when any carrier of the film states it (same value and unit for numbers, same stem for stake
  words, same name word for names) and the report names the carrier shot; otherwise MISSING_CARRIER. A shot can waive
  a fact on purpose with ``story_fact_waivers: {"<fact text>": "<reason>"}`` (WAIVED, reason kept).

Read-only and advisory: it reports, it never blocks or edits a manifest.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Iterable

from studio_face import readable_insert as _ri

STORY_FACT_AUDIT_VERSION = "2026-11-27.1"

SPOKEN_MODES = {"NATIVE_DIALOGUE", "DIALOGUE", "LIPSYNC", "HYBRID_VO"}
VO_MODES = {"HYBRID_VO"}
TEXT_FIELDS = ("scene_card_overlay",)  # only overlay actually burned into the master by MasterAssembler
SCENE_CARD_MIN_CLIP_S = 0.6            # MasterAssembler scales scene_card_overlay down to 0.6s clips
CARD_READ_CPS = 25.0                   # a fact card must stay up for len(text) / 25 s (fast reading) ...
CARD_READ_MIN_S = 1.0                  # ... and never less than 1 s


def card_read_s(text: str) -> float:
    """Seconds a burned-in card needs to be read."""
    return max(CARD_READ_MIN_S, len(" ".join(str(text or "").split())) / CARD_READ_CPS)


def card_window_s(clip_dur: float) -> float:
    """Seconds MasterAssembler shows a scene_card_overlay on a clip of ``clip_dur`` s (same t0 / t1 rule)."""
    d = float(clip_dur)
    return max(0.0, min(2.85, d - 0.15) - min(0.25, max(0.05, d * 0.15)))

_UNITS = {
    "dollar": "money", "dollars": "money", "buck": "money", "bucks": "money", "grand": "money",
    "day": "day", "days": "day", "week": "week", "weeks": "week", "month": "month", "months": "month",
    "year": "year", "years": "year", "hour": "hour", "hours": "hour", "minute": "minute", "minutes": "minute",
    "mile": "mile", "miles": "mile", "acre": "acre", "acres": "acre", "generation": "generation",
    "generations": "generation", "percent": "percent", "%": "percent",
}
_TIME_UNITS = {"day", "week", "month", "year", "hour", "minute"}
_SMALL = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
_TENS = {w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_SCALES = {"hundred": 100, "thousand": 1000, "grand": 1000, "k": 1000, "million": 1_000_000}
_NUM_WORDS = set(_SMALL) | set(_TENS) | {"hundred", "thousand", "million"}

# stake words: prefix stems; a fact is carried when a carrier word starts with the same stem
STAKE_STEMS = ("auction", "foreclos", "evict", "deadline", "notice", "debt", "owe", "mortgage", "loan", "lien",
               "bankrupt", "repossess", "bet", "wager", "prize", "lawsuit", "court", "verdict", "ransom", "sue",
               "demolit", "unclaimed", "midnight", "forfeit", "condemn", "surrender")
_STAKE_EXACT = {"bet", "bets", "owe", "owes", "owed", "sue", "sued", "court"}   # short stems: whole-word only
_SHORT_STEMS = ("bet", "owe", "sue", "court")
_NOTICE_KINDS = {"final", "last", "eviction", "foreclosure", "legal", "official", "tax", "county", "bank", "court"}
HIGH_KINDS = ("MONEY", "DEADLINE", "STAKE")

_NOT_NAMES = {"i", "i'm", "i'll", "i've", "i'd", "ok", "okay", "god", "lord", "mr", "mrs", "ms", "dr", "uncle", "aunt",
              "mom", "dad", "mama", "papa", "sir", "ma'am", "pastor", "judge", "coach", "officer", "the", "a", "an",
              "and", "but", "or", "so", "then", "he", "she", "it", "we", "they", "you", "his", "her", "their", "our",
              "my", "your", "this", "that", "every", "one", "no", "yes", "fight", "night", "meanwhile", "dog", "open",
              "well", "but", "if", "what", "when", "where", "why", "how", "still", "something", "three"}


# ------------------------------------------------------------------------------------------------ extraction
def _words_value(words: list[str]) -> float | None:
    total, cur, seen = 0.0, 0.0, False
    for w in words:
        if w in ("a", "and"):
            continue
        if w in _SMALL:
            cur += _SMALL[w]
        elif w in _TENS:
            cur += _TENS[w]
        elif w in _SCALES:
            cur = (cur or 1) * _SCALES[w]
            if _SCALES[w] >= 1000:
                total, cur = total + cur, 0.0
        else:
            return None
        seen = True
    return total + cur if seen else None


_TOKEN = re.compile(r"\$?\d[\d,]*(?:\.\d+)?%?|[A-Za-z][A-Za-z'\-]*|[.!?;:]")


def _tokens(text: str) -> list[str]:
    out: list[str] = []
    for t in _TOKEN.findall(text or ""):
        out.extend(p for p in t.split("-") if p) if "-" in t and not t[0].isdigit() else out.append(t)
    return out


def numbers(text: str) -> list[dict[str, Any]]:
    """Number facts of ``text``: ``{"text", "value", "unit"}``; unit is ``money``, a time / measure unit or None."""
    toks = _tokens(text)
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(toks):
        t, low = toks[i], toks[i].lower()
        value, j, money, pct = None, i, False, False
        if t[0] == "$" or t[0].isdigit():
            raw = t.lstrip("$")
            pct = raw.endswith("%")
            try:
                value = float(raw.rstrip("%").replace(",", ""))
            except ValueError:
                value = None
            money, j = t.startswith("$"), i + 1
        elif low in _NUM_WORDS or (low == "a" and i + 1 < len(toks) and toks[i + 1].lower() in _SCALES):
            k = i
            while k < len(toks) and (toks[k].lower() in _NUM_WORDS | {"a", "and"} | set(_SCALES)):
                k += 1
            while k > i and toks[k - 1].lower() in ("a", "and"):
                k -= 1
            word_slice = [w.lower() for w in toks[i:k]]
            value, j = _words_value(word_slice), k
            if "grand" in word_slice:
                money = True
            if value == 1 and not money and not (j < len(toks) and toks[j].lower() in _UNITS):
                value = None            # "the one who", "one of the students": a pronoun, not a fact
        if value is None:
            i += 1
            continue
        unit = "percent" if pct else ("money" if money else None)
        while j < len(toks) and toks[j].lower() in _SCALES:
            value *= _SCALES[toks[j].lower()]
            if toks[j].lower() == "grand":
                unit = "money"
            j += 1
        if j < len(toks) and toks[j].lower() in _UNITS:
            unit = unit or _UNITS[toks[j].lower()]
            j += 1
        out.append({"text": " ".join(toks[i:j]), "value": value, "unit": unit})
        i = j
    return out


def stakes(text: str) -> list[dict[str, Any]]:
    out, seen = [], set()
    words = re.findall(r"[a-z]+", (text or "").lower())
    for i, w in enumerate(words):
        for stem in STAKE_STEMS:
            hit = (w in _STAKE_EXACT and w.startswith(stem)) if stem in _SHORT_STEMS else w.startswith(stem)
            if stem == "notice" and hit:     # "didn't notice" is a verb: only a notice that is served counts
                hit = i > 0 and words[i - 1] in _NOTICE_KINDS
            if hit and stem not in seen:
                seen.add(stem)
                out.append({"text": w, "stem": stem})
    return out


def names(text: str, skip: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Proper-name phrases: runs of capitalised words that are not sentence-initial (a sentence-initial word counts
    when it continues into another capitalised word). ``skip``: lower-case name words of characters on screen."""
    skip = {s.lower() for s in skip}
    toks = _tokens(text)
    out, i = [], 0
    while i < len(toks):
        initial = i == 0 or toks[i - 1] in ".!?;:"
        if toks[i][0].isupper() and toks[i].lower().strip("'s") not in _NOT_NAMES:
            k = i
            while k < len(toks) and toks[k][0].isupper() and toks[k] not in ".!?;:":
                k += 1
            # possessive in any case: an all-caps caption "BRYCE'S" is the name Bryce (key "bryce", not "bryce's")
            run = [w[:-2] if w.lower().endswith(("'s", "’s")) else w for w in toks[i:k]]
            run = [w for w in run if w.lower() not in _NOT_NAMES]
            if run and (not initial or k - i > 1) and not any(w.lower() in skip for w in run):
                out.append({"text": " ".join(run), "key": run[0].lower()})
            i = max(k, i + 1)
        else:
            i += 1
    return out


def _char_words(chars: list[dict[str, Any]], ids: Iterable[str]) -> set[str]:
    by = {str(c.get("id")): c for c in chars if isinstance(c, dict)}
    words: set[str] = set()
    for cid in ids:
        c = by.get(str(cid)) or {}
        words |= set(re.findall(r"[a-z]+", str(c.get("name") or "").lower()))
        words |= set(re.findall(r"[a-z]+", " ".join(str(a) for a in c.get("aliases") or []).lower()))
    return words - _NOT_NAMES


def extract_facts(text: str, *, on_screen_words: Iterable[str] = ()) -> list[dict[str, Any]]:
    facts = []
    for n in numbers(text):
        kind = "MONEY" if n["unit"] == "money" else ("DEADLINE" if n["unit"] in _TIME_UNITS else "NUMBER")
        facts.append({"kind": kind, **n})
    facts += [{"kind": "STAKE", **s} for s in stakes(text)]
    facts += [{"kind": "NAME", **n} for n in names(text, on_screen_words)]
    return facts


# ------------------------------------------------------------------------------------------------ carriers
def shot_carriers(
    shot: dict[str, Any],
    *,
    rendered_card_texts: dict[str, str] | None = None,
    trimmed_durations: dict[str, float] | None = None,
    rendered_shot_ids: set[str] | None = None,
    planned_inserts: bool = False,
    rendered_insert_texts: dict[str, str] | None = None,
    trimmed_spoken_texts: dict[str, str] | None = None,
) -> list[tuple[str, str]]:
    """``[(field, text)]`` the audience hears or reads in this shot. ``rendered_shot_ids`` (the master lock's
    shot_timeline): a shot that is not in the master carries nothing.
    ``planned_inserts`` / ``rendered_insert_texts`` (``world_rules.readable_insert_v1``, default off): the readable
    insert carrier. Before a master exists a valid ``readable_insert`` whose window can be read counts (planned); once
    the lock is read only its ``insert_log`` counts (kept).
    ``trimmed_spoken_texts`` (G17): when word-level ASR timestamps exist alongside a trim window, only words that
    actually survive inside `[trim_in_s, trim_out_s]` are credited as spoken dialogue carriers."""
    sid = str(shot.get("shot_id") or "")
    if rendered_shot_ids is not None and sid not in rendered_shot_ids:
        return []
    mode = str(shot.get("audio_mode") or "").upper()
    out = []
    if shot.get("dialogue") and mode in SPOKEN_MODES:
        spoken_txt = (
            trimmed_spoken_texts[sid]
            if (trimmed_spoken_texts is not None and sid in trimmed_spoken_texts)
            else str(shot["dialogue"])
        )
        if spoken_txt.strip():
            out.append(("dialogue", spoken_txt))
    if shot.get("voiceover_text") and mode in VO_MODES:
        out.append(("voiceover_text", str(shot["voiceover_text"])))
    if rendered_card_texts is not None:
        locked_txt = rendered_card_texts.get(sid, "")
        if locked_txt.strip():
            out.append(("scene_card_overlay", locked_txt))
        kept_insert = (rendered_insert_texts or {}).get(sid, "")
        if kept_insert.strip():
            out.append((_ri.FIELD, kept_insert))
        return out
    raw_dur = (
        trimmed_durations[sid]
        if (trimmed_durations and sid in trimmed_durations)
        else (
            shot.get("target_trim_duration_s")
            if shot.get("target_trim_duration_s") is not None
            else shot.get("duration_s")
        )
    )
    card_visible = False
    if raw_dur is not None and not isinstance(raw_dur, bool):
        try:
            card_visible = float(raw_dur) >= SCENE_CARD_MIN_CLIP_S
        except (TypeError, ValueError):
            card_visible = False
    if card_visible:
        out += [(f, str(shot[f])) for f in TEXT_FIELDS if isinstance(shot.get(f), str) and shot[f].strip()]
    if planned_inserts:
        # the shorter of the planned duration and an (older) QC trim: a stale longer trim never widens the window
        plan_dur = shot.get("target_trim_duration_s") if shot.get("target_trim_duration_s") is not None             else shot.get("duration_s")
        durs = [float(d) for d in (plan_dur, (trimmed_durations or {}).get(sid))
                if isinstance(d, (int, float)) and not isinstance(d, bool)]
        has_plan = isinstance(plan_dur, (int, float)) and not isinstance(plan_dur, bool)   # a trim alone: no credit
        planned = _ri.planned_text(shot, min(durs)) if has_plan else None
        if planned:
            out.append((_ri.FIELD, planned))
    return out


def _waiver_matches(fact: dict[str, Any], key: str) -> bool:
    k_str = " ".join(str(key or "").split()).strip()
    f_str = " ".join(str(fact.get("text") or "").split()).strip()
    if not k_str or not f_str:
        return False
    if k_str.lower() == f_str.lower():
        return True
    if fact["kind"] in ("MONEY", "DEADLINE", "NUMBER"):
        k_nums = numbers(k_str)
        return (
            len(k_nums) == 1
            and abs(k_nums[0]["value"] - fact["value"]) < 1e-6
            and (fact["unit"] is None or k_nums[0]["unit"] == fact["unit"])
        )
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(k_str.lower())}(?![a-z0-9])", f_str.lower()))


def _carries(fact: dict[str, Any], text: str) -> bool:
    kind = fact["kind"]
    if kind in ("MONEY", "DEADLINE", "NUMBER"):
        return any(abs(n["value"] - fact["value"]) < 1e-6
                   and (fact["unit"] is None or n["unit"] == fact["unit"])   # "30 dollars" is not "30 cows"
                   for n in numbers(text))
    if kind == "STAKE":
        return any(s["stem"] == fact["stem"] for s in stakes(text))
    return fact["key"] in re.findall(r"[a-z]+", text.lower())


# ------------------------------------------------------------------------------------------------ audit
def _parse_srt_ts(ts: str) -> float | None:
    m = re.match(r"^\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*$", ts or "")
    if not m:
        return None
    h, mn, s, ms = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4).ljust(3, "0"))
    return h * 3600.0 + mn * 60.0 + s + ms / 1000.0


def _srt_cues(srt_path: Path, *, span_s: tuple[float, float] | None = None) -> list[tuple[int, str]]:
    blocks = re.split(r"\r?\n\s*\r?\n", Path(srt_path).read_text(encoding="utf-8-sig"))
    parsed: list[tuple[int, str, float | None, float | None]] = []
    for b in blocks:
        lines = [ln.strip() for ln in b.strip().splitlines()]
        if len(lines) >= 3 and "-->" in lines[1]:
            parts = lines[1].split("-->", 1)
            text = " ".join(lines[2:])
            text = re.sub(r"^[A-Z][\w .'\-]{0,40}:\s+", "", text)        # "Speaker Name: line"
            parsed.append((int(lines[0]) if lines[0].isdigit() else len(parsed) + 1, text,
                           _parse_srt_ts(parts[0]), _parse_srt_ts(parts[1])))
    cues = []
    for i, (idx, text, t0, t1) in enumerate(parsed):
        # a cue break inside a number ("She owed $24" / "thousand.") would yield a wrong fact ($24): carry the
        # next cue's leading scale word back onto this cue so the fact reads as the line says it ($24 thousand)
        nxt = parsed[i + 1][1].split() if i + 1 < len(parsed) else []
        if nxt and re.search(r"\d\s*$", text) and re.sub(r"[^a-z]", "", nxt[0].lower()) in _SCALES:
            text = f"{text} {re.sub(r'[^A-Za-z]', '', nxt[0])}"
        if span_s is not None and t0 is not None and t1 is not None \
                and (t1 < span_s[0] - 0.5 or t0 > span_s[1] + 0.5):
            continue
        cues.append((idx, text))
    return cues


def _fact_key(f: dict[str, Any]) -> tuple:
    if f["kind"] in ("MONEY", "DEADLINE", "NUMBER"):
        return (f["kind"], round(float(f["value"]), 6), f["unit"])
    return (f["kind"], f.get("stem") or f.get("key"))


def _fountain_cues(script_path: Path) -> list[tuple[int, str]]:
    """Extract dialogue and action lines from a Fountain or plain screenplay script for non-SRT fact auditing (G17)."""
    raw_lines = Path(script_path).read_text(encoding="utf-8-sig").splitlines()
    cues: list[tuple[int, str]] = []
    in_title_block = True
    for idx, raw in enumerate(raw_lines, start=1):
        s = raw.strip()
        if not s:
            in_title_block = False
            continue
        if in_title_block and re.match(r"^[A-Za-z][A-Za-z0-9 _-]{0,24}:\s*", s):
            continue
        in_title_block = False
        # Skip Fountain scene headings, transitions, parentheticals, and standalone ALL-CAPS character cues
        if re.match(r"^(?:INT\.|EXT\.|INT/EXT\.|EXT/INT\.|I/E\.|EST\.)", s, re.I):
            continue
        if re.match(r"^[A-Z0-9 .'\-()]+TO:\s*$", s):
            continue
        if s.startswith("(") and s.endswith(")"):
            continue
        if re.fullmatch(r"[A-Z][A-Z0-9 .'\-]{1,36}(?:\s*\([^)]+\))?", s) and not any(ch in s for ch in "$0123456789"):
            continue
        cues.append((idx, s))
    return cues


def resolve_non_srt_source(project: Path, bible: dict[str, Any]) -> tuple[str, Path | None, list[tuple[int, str]] | None]:
    """Fallback source resolver when no SRT exists: Fountain/screenplay file or explicit bible.story_facts (G17)."""
    project = Path(project)
    candidates: list[Path] = []
    raw_script = str(bible.get("source_script_path") or "").strip() if isinstance(bible, dict) else ""
    if raw_script:
        candidates.append(Path(raw_script))
    candidates.extend([
        project / "source_original.fountain",
        project / "preprod" / "source_script.fountain",
        project / "preprod" / "source.fountain",
    ])
    for cand in candidates:
        if cand.is_file():
            return "fountain", cand, _fountain_cues(cand)
    raw_facts = bible.get("story_facts") if isinstance(bible, dict) else None
    if isinstance(raw_facts, list) and raw_facts:
        cues: list[tuple[int, str]] = []
        for i, item in enumerate(raw_facts, start=1):
            txt = item.get("text") if isinstance(item, dict) else str(item or "")
            if isinstance(txt, str) and txt.strip():
                cues.append((i, txt.strip()))
        if cues:
            return "story_facts", None, cues
    return "none", None, None


def audit(
    shots: list[dict[str, Any]],
    chars: list[dict[str, Any]] | None = None,
    srt_cues: list[tuple[int, str]] | None = None,
    *,
    rendered_card_texts: dict[str, str] | None = None,
    trimmed_durations: dict[str, float] | None = None,
    rendered_shot_ids: set[str] | None = None,
    planned_inserts: bool = False,
    rendered_insert_texts: dict[str, str] | None = None,
    trimmed_spoken_texts: dict[str, str] | None = None,
) -> dict[str, Any]:
    chars = chars or []
    carriers = [
        (s.get("shot_id"), f, t)
        for s in shots
        for f, t in shot_carriers(s, rendered_card_texts=rendered_card_texts, trimmed_durations=trimmed_durations,
                                  rendered_shot_ids=rendered_shot_ids, planned_inserts=planned_inserts,
                                  rendered_insert_texts=rendered_insert_texts,
                                  trimmed_spoken_texts=trimmed_spoken_texts)
    ]
    facts: list[dict[str, Any]] = []
    sources = [(s.get("shot_id"), str(s.get("narration") or ""), s) for s in shots if s.get("narration")]
    sources += [(None, text, {"_cue": idx}) for idx, text in srt_cues or []]
    seen: set[tuple] = set()     # SRT facts are deduped against narration facts by fact, not by cue word overlap
    for sid, text, shot in sources:
        waivers = shot.get("story_fact_waivers") if isinstance(shot.get("story_fact_waivers"), dict) else {}
        on_screen = _char_words(chars, shot.get("characters_present") or [])
        for f in extract_facts(text, on_screen_words=on_screen):
            key = _fact_key(f)
            if "_cue" in shot and key in seen:
                continue
            seen.add(key)
            hits = [{"shot_id": c_sid, "field": field} for c_sid, field, t in carriers if _carries(f, t)]
            waived = next((r for k, r in waivers.items() if _waiver_matches(f, k)), None)
            status = "CARRIED" if hits else ("WAIVED" if waived else "MISSING_CARRIER")
            row = {"shot_id": sid, **({"srt_cue": shot["_cue"]} if "_cue" in shot else {}), **f, "status": status,
                   "severity": "HIGH" if f["kind"] in HIGH_KINDS else "MEDIUM",
                   # the readability gate judges every carrier once an insert is among them (never just the first five)
                   "carriers": hits if any(h["field"] == _ri.FIELD for h in hits) else hits[:5]}
            if status == "WAIVED":
                row["waiver"] = waived
            facts.append(row)
    missing = [f for f in facts if f["status"] == "MISSING_CARRIER"]
    by_shot: dict[str, list[str]] = {}
    for f in missing:
        by_shot.setdefault(str(f["shot_id"]), []).append(f"{f['kind']}:{f['text']}")
    return {"version": STORY_FACT_AUDIT_VERSION, "advisory": True, "facts": facts, "facts_total": len(facts),
            "missing_total": len(missing),
            "missing_high": sum(f["severity"] == "HIGH" for f in missing),
            "missing_by_shot": by_shot}


def resolve_source_srt(project: Path, srt_path: Path | None = None) -> tuple[Path | None, bool]:
    """Return ``(srt_path, use_span)`` without reading the SRT file."""
    project = Path(project)
    if srt_path is not None:
        return Path(srt_path), False
    bible_p = project / "story_bible.json"
    try:
        bible = json.loads(bible_p.read_text(encoding="utf-8")) if bible_p.is_file() else {}
    except (OSError, ValueError):
        bible = {}
    raw_src = str(bible.get("source_srt_path") or "").strip() if isinstance(bible, dict) else ""
    if raw_src:
        return Path(raw_src), True
    found = sorted((project / "final").glob("*.srt")) if (project / "final").is_dir() else []
    non_adapted = [p for p in found if not p.name.endswith("_adapted.srt")]
    return (non_adapted or found or [None])[0], False


def protected_srt_paths(project: Path, srt_path: Path | None = None) -> list[Path]:
    """Every SRT path that ``tools/story_fact_audit.py --out`` must refuse to overwrite (explicit ``--srt``,
    ``story_bible.source_srt_path``, and ``final/*.srt``)."""
    project = Path(project)
    found: list[Path] = []
    if srt_path is not None:
        found.append(Path(srt_path))
    def_srt, _ = resolve_source_srt(project, None)
    if def_srt is not None:
        found.append(Path(def_srt))
    if (project / "final").is_dir():
        found.extend(sorted((project / "final").glob("*.srt")))
    return found


def parse_insert_log(lock_doc: Any) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Strict read of a lock's ``insert_log`` (readable_insert_v1): ``({shot_id: entry}, None)`` or ``({}, reason)``.
    Every entry must be complete and inside its own clip (0 <= t0 < t1 <= clip_dur_s, a sha256 of the asset) AND inside
    that shot's row of the lock's ``shot_timeline`` (what was delivered); one bad entry rejects the whole log, so no
    partial credit survives a lock error."""
    log = lock_doc.get("insert_log", []) if isinstance(lock_doc, dict) else None
    if not isinstance(log, list):
        return {}, "an invalid insert_log"
    out: dict[str, dict[str, Any]] = {}

    def num(v: Any) -> float | None:
        # the range test first excludes NaN, infinities and integers too large for float()
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and -1e9 < v < 1e9 else None

    rows = lock_doc.get("shot_timeline")
    delivered: dict[str, float] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(row.get("shot_id"), str) and num(row.get("duration_s")) is not None:
            delivered[row["shot_id"].strip()] = float(row["duration_s"])

    for x in log:
        if not isinstance(x, dict):
            return {}, "a non-object insert_log entry"
        sid, txt = x.get("shot_id"), x.get("text")
        t0, t1, cd = num(x.get("t0_s")), num(x.get("t1_s")), num(x.get("clip_dur_s"))
        sha = x.get("asset_sha256")
        if (not isinstance(sid, str) or not sid.strip() or not isinstance(txt, str) or not txt.strip()
                or t0 is None or t1 is None or cd is None or not 0 <= t0 < t1 <= cd + 1e-3
                or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha)
                or sid.strip() in out):
            return {}, "a malformed insert_log entry"
        if sid.strip() not in delivered or t1 > delivered[sid.strip()] + 0.05:      # one frame of probe rounding
            return {}, "an insert_log entry outside its shot in shot_timeline"
        out[sid.strip()] = x
    return out, None


def _resolve_lock_cards(project: Path, master_path: Path | None = None,
                        inserts_out: dict[str, dict[str, Any]] | None = None) -> tuple[dict[str, str] | None, str | None]:
    """Return ``(rendered_cards_or_None, lock_error_or_None)``. ``inserts_out`` (readable_insert_v1 only): filled with
    the lock's validated ``insert_log`` entries (shot id -> entry); a malformed log is a lock error, nothing is credited.
    When no master lock exists in the project and ``master_path`` is None, returns ``(None, None)`` (pre-assembly).
    When a lock exists (or ``master_path`` was supplied) and is unreadable/invalid/ambiguous, returns ``({}, err)`` so
    manifest cards are never falsely credited against an unverified master."""
    if master_path is not None:
        mp = Path(master_path)
        if not mp.is_file():
            return {}, f"FileNotFoundError: master {mp} not found"
        lock_p = mp.parent / "master_lock.json"
        if not lock_p.is_file():
            return {}, f"FileNotFoundError: no master_lock.json next to {mp}"
        locks = [lock_p]
    else:
        mp = None
        found = sorted(p for p in project.rglob("master_lock.json") if p.is_file()) if project.is_dir() else []
        if not found:
            if inserts_out is not None and any((project / "MASTER_OUTPUT").glob("*.mp4")):
                return {}, "FileNotFoundError: a master mp4 exists but there is no master_lock.json"
            return None, None
        if len(found) == 1:
            locks = found
            home = project / "MASTER_OUTPUT"
            if inserts_out is not None and any(home.glob("*.mp4")) and found[0].parent != home:
                return {}, "FileNotFoundError: a master mp4 in MASTER_OUTPUT has no master_lock.json next to it"
        else:
            rels = [str(p.relative_to(project)) for p in found]
            return {}, f"AmbiguousMasterLock: multiple master_lock.json files in project ({rels}); pass --master"

    target_lock = locks[0]
    try:
        lock_doc = json.loads(target_lock.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{type(exc).__name__}: unreadable {target_lock}: {exc}"[:200]
    if not isinstance(lock_doc, dict) or not isinstance(lock_doc.get("super_log"), list):
        return {}, f"ValueError: {target_lock} has no valid super_log list"
    if mp is not None:
        raw_name = lock_doc.get("master_mp4")
        if not isinstance(raw_name, str) or not raw_name or raw_name != mp.name:
            return {}, f"ValueError: {target_lock} locks {raw_name!r}, not {mp.name!r}"
        try:
            st = mp.stat()
        except OSError as exc:
            return {}, f"{type(exc).__name__}: cannot stat {mp}: {exc}"[:200]
        if st.st_size <= 0:
            return {}, f"ValueError: {mp.name} is empty (0 bytes)"
        sb = lock_doc.get("size_bytes")
        if "size_bytes" not in lock_doc or not isinstance(sb, int) or isinstance(sb, bool) or sb != st.st_size:
            return {}, f"ValueError: {mp.name} size_bytes invalid or differs from {target_lock}"
        sh = lock_doc.get("sha256")
        if not isinstance(sh, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sh):
            return {}, f"ValueError: {target_lock} has invalid sha256 for {mp.name}"
        import hashlib
        h = hashlib.sha256()
        try:
            with open(mp, "rb") as fh:
                for blk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(blk)
        except OSError as exc:
            return {}, f"{type(exc).__name__}: cannot read {mp}: {exc}"[:200]
        if h.hexdigest().lower() != sh.lower():
            return {}, f"ValueError: {mp.name} sha256 differs from {target_lock}"
    cards: dict[str, str] = {}
    for x in lock_doc["super_log"]:
        if not isinstance(x, dict):
            return {}, f"ValueError: {target_lock} super_log contains a non-object entry"
        kind = x.get("kind")
        sid_val = x.get("shot_id")
        if kind not in ("tag", "card") or not isinstance(sid_val, str) or not sid_val.strip():
            return {}, f"ValueError: {target_lock} has a malformed super_log entry"
        if kind == "card":
            txt_val = x.get("text")
            if not isinstance(txt_val, str) or not txt_val.strip():
                return {}, f"ValueError: {target_lock} has a blank or non-string card text in super_log"
            cards[sid_val.strip()] = txt_val
    if inserts_out is not None:
        entries, why = parse_insert_log(lock_doc)
        if why:
            return {}, f"ValueError: {target_lock} has {why}"
        if entries and mp is None:
            # insert credit needs the very mp4 the lock describes: verify it like an explicit --master
            name = lock_doc.get("master_mp4")
            if not isinstance(name, str) or not name or Path(name).name != name:
                return {}, f"ValueError: {target_lock} names no master mp4 for its insert_log"
            return _resolve_lock_cards(project, target_lock.parent / name, inserts_out=inserts_out)
        inserts_out.update(entries)
    return cards, None


def _lock_shot_ids(master_path: Path) -> set[str]:
    """Shot ids in the verified master's ``shot_timeline`` (empty set when missing/empty -> credits zero planned shots, M06)."""
    try:
        doc = json.loads((Path(master_path).parent / "master_lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    tl = doc.get("shot_timeline") if isinstance(doc, dict) else None
    if not isinstance(tl, list) or not tl:
        return set()
    return {str(t["shot_id"]) for t in tl if isinstance(t, dict) and t.get("shot_id")}


def audit_project(project: Path, srt_path: Path | None = None, master_path: Path | None = None, *,
                  plan_only: bool = False) -> dict[str, Any]:
    """``plan_only`` (preprod review): audit the compiled plan, never a master lock left by an earlier build."""
    project = Path(project)
    manifest = json.loads((project / "shots_manifest.json").read_text(encoding="utf-8"))
    shots = [s for s in (manifest.get("shots") if isinstance(manifest, dict) else manifest) or [] if isinstance(s, dict)]
    bible_p = project / "story_bible.json"
    bible = json.loads(bible_p.read_text(encoding="utf-8")) if bible_p.is_file() else {}
    chars = bible.get("characters") or [] if isinstance(bible, dict) else []
    starts = [float(s["source_start_s"]) for s in shots if isinstance(s.get("source_start_s"), (int, float))]
    ends = [float(s["source_end_s"]) for s in shots if isinstance(s.get("source_end_s"), (int, float))]
    # the film's source lines before condense (preprod/segments_full.json) widen the span, so a line condense dropped
    # before the first or after the last kept shot is still audited
    seg_p = project / "preprod" / "segments_full.json"
    if seg_p.is_file():
        try:
            segs = json.loads(seg_p.read_text(encoding="utf-8"))
            for sg in segs if isinstance(segs, list) else []:
                if isinstance(sg, dict) and isinstance(sg.get("start_s"), (int, float))                         and isinstance(sg.get("end_s"), (int, float)):
                    starts.append(float(sg["start_s"]))
                    ends.append(float(sg["end_s"]))
        except (OSError, ValueError):
            pass
    excerpt_span = (min(starts), max(ends)) if (starts and ends and max(ends) > min(starts)) else None
    srt_path, use_span = resolve_source_srt(project, srt_path)
    insert_on = _ri.enabled(bible)   # readable_insert_v1 (default OFF): the insert carrier is read only when ON
    kept_entries: dict[str, dict[str, Any]] | None = {} if insert_on else None
    rendered_cards, lock_error = ((None, None) if plan_only
                                  else _resolve_lock_cards(project, master_path, inserts_out=kept_entries))
    kept_inserts = {k: str(v["text"]) for k, v in kept_entries.items()} if kept_entries is not None else None
    trimmed_durs: dict[str, float] = {}
    trimmed_spoken_texts: dict[str, str] = {}
    trimmed_out_shots: list[str] = []
    asr_unverified_shots: list[str] = []
    # Map master_lock shot_timeline durations AND locked source trim windows (R3-C04 / R7-C03)
    master_tl_durs: dict[str, float] = {}
    master_tl_trims: dict[str, tuple[float, float]] = {}
    master_tl_bad_trims: set[str] = set()
    if master_path is not None and not lock_error:
        try:
            _ml_doc = json.loads((Path(master_path).parent / "master_lock.json").read_text(encoding="utf-8"))
            for _row in (_ml_doc.get("shot_timeline") or []) if isinstance(_ml_doc, dict) else []:
                if isinstance(_row, dict) and _row.get("shot_id"):
                    _rsid = str(_row["shot_id"])
                    _d = _row.get("duration_s")
                    if isinstance(_d, (int, float)) and not isinstance(_d, bool) and math.isfinite(float(_d)) and float(_d) > 0:
                        master_tl_durs[_rsid] = float(_d)
                    elif (
                        isinstance(_row.get("start_s"), (int, float))
                        and isinstance(_row.get("end_s"), (int, float))
                        and not isinstance(_row.get("start_s"), bool)
                        and not isinstance(_row.get("end_s"), bool)
                        and math.isfinite(float(_row["start_s"]))
                        and math.isfinite(float(_row["end_s"]))
                        and float(_row["end_s"]) > float(_row["start_s"])
                    ):
                        master_tl_durs[_rsid] = float(_row["end_s"]) - float(_row["start_s"])
                    if "trim_in_s" in _row or "trim_out_s" in _row:
                        _rt0, _rt1 = _row.get("trim_in_s"), _row.get("trim_out_s")
                        if (
                            isinstance(_rt0, (int, float)) and not isinstance(_rt0, bool)
                            and isinstance(_rt1, (int, float)) and not isinstance(_rt1, bool)
                            and math.isfinite(float(_rt0)) and math.isfinite(float(_rt1))
                            and float(_rt0) >= 0.0 and float(_rt1) > float(_rt0)
                        ):
                            master_tl_trims[_rsid] = (float(_rt0), float(_rt1))
                        else:
                            master_tl_bad_trims.add(_rsid)
        except (OSError, ValueError):
            pass
    shots_by_id: dict[str, dict[str, Any]] = {
        str(_sh.get("shot_id")): _sh for _sh in shots if isinstance(_sh, dict) and _sh.get("shot_id")
    }
    from . import edl_lock as _edl_sfa
    qc_p = project / "qc_audit_report.json"
    if qc_p.is_file():
        try:
            qc_doc = json.loads(qc_p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            qc_doc = None
        if isinstance(qc_doc, dict) and isinstance(qc_doc.get("per_shot_qc"), dict):
            for sid, rec in qc_doc["per_shot_qc"].items():
                if not isinstance(rec, dict):
                    continue
                sid_s = str(sid)
                metrics = rec.get("metrics") if isinstance(rec.get("metrics"), dict) else {}
                # R4-C04 / R7-C03: bind master-level ASR strictly to locked master_lock.json source trim window when present;
                # otherwise fall back to shared edl_lock.resolve_shot_trim().
                t0_w, t1_w, trim_malformed = _edl_sfa.resolve_shot_trim(
                    shots_by_id.get(sid_s), rec, master_dur=master_tl_durs.get(sid_s)
                )
                if sid_s in master_tl_bad_trims:
                    trim_malformed = True
                    t0_w, t1_w = None, None
                elif sid_s in master_tl_trims and not trim_malformed:
                    t0_w, t1_w = master_tl_trims[sid_s]
                if t0_w is not None and t1_w is not None and t1_w > t0_w:
                    trimmed_durs[sid_s] = t1_w - t0_w
                # G17 / P0-06 / R3-C04: fail-closed per shot on malformed trim, dialogue_qc missing/non-dict words, or empty ASR!
                dlg_qc = metrics.get("dialogue_qc") if isinstance(metrics.get("dialogue_qc"), dict) else None
                has_asr_field = (
                    ("dialogue_qc" in metrics)
                    or ("asr_words" in metrics)
                    or ("asr_words" in rec)
                )
                if trim_malformed and has_asr_field:
                    trimmed_spoken_texts[sid_s] = ""
                    asr_unverified_shots.append(sid_s)
                    continue
                if has_asr_field:
                    raw_words = (
                        dlg_qc.get("words") if (dlg_qc is not None and "words" in dlg_qc)
                        else (metrics.get("asr_words") if "asr_words" in metrics else rec.get("asr_words"))
                    )
                    if not isinstance(raw_words, list) or len(raw_words) == 0:
                        trimmed_spoken_texts[sid_s] = ""
                        asr_unverified_shots.append(sid_s)
                    else:
                        kept_words: list[str] = []
                        total_timed = 0
                        for w in raw_words:
                            if not isinstance(w, dict):
                                continue
                            wtxt = str(w.get("word") or w.get("text") or "").strip()
                            ws, we = w.get("start"), w.get("end")
                            if (
                                not wtxt
                                or isinstance(ws, bool)
                                or isinstance(we, bool)
                                or not isinstance(ws, (int, float))
                                or not isinstance(we, (int, float))
                            ):
                                continue
                            total_timed += 1
                            if t0_w is not None and t1_w is not None:
                                wsf, wef = float(ws), float(we)
                                wdur = max(0.0, wef - wsf)
                                ov = min(wef, t1_w) - max(wsf, t0_w)
                                min_ov = min(wdur, max(0.12, 0.50 * wdur)) if wdur > 0.0 else 0.0
                                if ov > 0.0 and ov + 1e-6 >= min_ov:
                                    kept_words.append(wtxt)
                            else:
                                # No trim window AND no target/master duration bound: cannot prove timing -> unverified
                                asr_unverified_shots.append(sid_s)
                                kept_words = []
                                break
                        if total_timed > 0 and sid_s not in asr_unverified_shots:
                            trimmed_spoken_texts[sid_s] = " ".join(kept_words)
                            if len(kept_words) < total_timed:
                                trimmed_out_shots.append(sid_s)
                        else:
                            trimmed_spoken_texts[sid_s] = ""
                            if sid_s not in asr_unverified_shots:
                                asr_unverified_shots.append(sid_s)
    cues, srt_error = None, None
    source_kind = "srt" if srt_path else "none"
    source_script: Path | None = None
    if srt_path:
        try:
            cues = _srt_cues(srt_path, span_s=excerpt_span if use_span else None)
        except (OSError, UnicodeDecodeError, ValueError) as e:   # reported, the shot audit still runs
            srt_error = f"{type(e).__name__}: {e}"[:200]
    else:
        try:
            source_kind, source_script, cues = resolve_non_srt_source(project, bible if isinstance(bible, dict) else {})
        except (OSError, UnicodeDecodeError, ValueError) as e:
            srt_error = f"{type(e).__name__}: {e}"[:200]
        if source_kind == "none" and not srt_error:
            srt_error = "FileNotFoundError: no source_srt_path in story_bible.json and no final/*.srt found"
        elif source_kind == "fountain" and not cues and not srt_error:
            srt_error = f"EmptySourceScript: {source_script} has no dialogue or action lines to audit"
    rendered_ids = _lock_shot_ids(Path(master_path)) if (master_path is not None and not lock_error) else None
    timeline_error = (
        "MissingMasterTimeline: master_lock.json has missing or empty shot_timeline"
        if (master_path is not None and not lock_error and not rendered_ids)
        else None
    )
    # R4-C05: on a master-level audit, rendered SPOKEN_MODES dialogue shots MUST have real timed ASR words
    # (never credit planned manifest dialogue when ASR evidence is completely absent from QC!).
    if not plan_only and master_path is not None and not lock_error and rendered_ids:
        for _sh in shots:
            _sid = str(_sh.get("shot_id") or "")
            _mode = str(_sh.get("audio_mode") or "").upper()
            if _sid in rendered_ids and _mode in SPOKEN_MODES and str(_sh.get("dialogue") or "").strip():
                if _sid not in trimmed_spoken_texts:
                    trimmed_spoken_texts[_sid] = ""
                    if _sid not in asr_unverified_shots:
                        asr_unverified_shots.append(_sid)
    res = audit(shots, chars, cues, rendered_card_texts=rendered_cards, trimmed_durations=trimmed_durs or None,
                rendered_shot_ids=rendered_ids, planned_inserts=insert_on,
                rendered_insert_texts=kept_inserts if insert_on else None,
                trimmed_spoken_texts=trimmed_spoken_texts or None)
    res["source_srt"] = str(srt_path) if srt_path else None
    res["source_kind"] = source_kind
    if source_script is not None:
        res["source_script"] = str(source_script)
    if trimmed_out_shots:
        res["trimmed_out_shots"] = sorted(trimmed_out_shots)
    if asr_unverified_shots:
        res["asr_unverified_shots"] = sorted(asr_unverified_shots)
    if use_span and excerpt_span is not None:
        res["source_span_s"] = [round(excerpt_span[0], 3), round(excerpt_span[1], 3)]
    if srt_error:
        res["srt_error"] = srt_error
    if lock_error:
        res["lock_error"] = lock_error
    if timeline_error:
        res["timeline_error"] = timeline_error
    if res["missing_high"] > 0 or lock_error or timeline_error:
        res["verification_status"] = "FAIL"
    elif srt_error or asr_unverified_shots:
        res["verification_status"] = "PARTIAL"
    else:
        res["verification_status"] = "PASS"
    return res
