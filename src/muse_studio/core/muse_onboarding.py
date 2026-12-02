"""Pure onboarding-state and thread-load helpers for Muse chat pages.

No Playwright import: operates purely on page body text.
"""

from typing import List, Optional, Tuple

_QUOTE_TRANS = str.maketrans({
    "\u2019": "'",  # right single quotation mark
    "\u2018": "'",  # left single quotation mark
    "\u02bc": "'",  # modifier letter apostrophe
    "\uff07": "'",  # fullwidth apostrophe
})

ONBOARDING_MARKERS: Tuple[str, ...] = (
    "what's your name",
    "what would you like to call me",
)

_MARKER_VARIANTS = {
    ONBOARDING_MARKERS[0]: "name",
    ONBOARDING_MARKERS[1]: "call_me",
}

_BATCH_PREFIX = "afp "  # every AFP relay header (video, keyframe, ...) starts with "AFP "
_MAX_ANSWER_LEN = 40


def normalize_quotes(text: Optional[str]) -> str:
    """Map typographic/fullwidth apostrophes to ASCII `'` and lowercase."""
    return (text or "").translate(_QUOTE_TRANS).lower()


def _first_marker_positions(norm_text: str) -> List[Tuple[int, str]]:
    """`(index, marker)` of the FIRST occurrence of each onboarding marker present, in thread order.

    Muse asks each question once; a later occurrence can be the user quoting it, which must not reset an earlier
    answer (Codex review 4105a973 #5)."""
    found = []
    for marker in ONBOARDING_MARKERS:
        idx = norm_text.find(marker)
        if idx >= 0:
            found.append((idx, marker))
    return sorted(found)


_USER_TURN_PREFIX = "user message:"   # ship1 D52: some renders label user turns inline ("User message: Director")


def _user_turn_first_lines(lines: List[str]) -> List[str]:
    """First non-empty line of every user turn. Muse renders a user turn either as a line "you:" followed by the
    message, or as "user message: <text>" (text on the same line, or on the next non-empty line)."""
    out: List[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i].strip()
        inline = None
        if line == "you:":
            inline = ""
        elif line.startswith(_USER_TURN_PREFIX):
            inline = line[len(_USER_TURN_PREFIX):].strip()
        if inline is None:
            i += 1
            continue
        if inline:
            out.append(inline)
            i += 1
            continue
        j = i + 1
        while j < n and not lines[j].strip():
            j += 1
        if j >= n:
            break
        nxt = lines[j].strip()
        if nxt == "you:" or nxt.startswith(_USER_TURN_PREFIX):
            i = j   # an empty turn: the next line starts another turn
            continue
        out.append(nxt)
        i = j + 1
    return out


def _answered_after(norm_text: str, start: int) -> bool:
    """True iff a user turn after `start` has a first line of 1-40 chars that is not an AFP relay header and does not
    quote an onboarding question."""
    for first_line in _user_turn_first_lines(norm_text[start:].splitlines()):
        if (1 <= len(first_line) <= _MAX_ANSWER_LEN and not first_line.startswith(_BATCH_PREFIX)
                and not any(m in first_line for m in ONBOARDING_MARKERS)):  # a quoted question is no answer
            return True
    return False


def _first_unanswered(norm_text: str) -> Optional[str]:
    for idx, marker in _first_marker_positions(norm_text):
        if not _answered_after(norm_text, idx + len(marker)):
            return marker
    return None


def onboarding_variant(body_text: Optional[str]) -> Optional[str]:
    """`'name'` or `'call_me'` for the earliest unanswered onboarding question; else the last one asked; else None."""
    norm = normalize_quotes(body_text)
    marker = _first_unanswered(norm)
    if marker is None:
        found = _first_marker_positions(norm)
        marker = found[-1][1] if found else None
    return _MARKER_VARIANTS.get(marker) if marker is not None else None


def onboarding_state(body_text: Optional[str]) -> str:
    """`'none'` (no onboarding question), `'pending'` (some question has no answer) or `'answered'`.

    A question counts as answered when a user turn after its first occurrence (a line `you:`, then the message) has a
    first line of 1-40 chars that does not start with `'afp '` (every AFP relay header, video or keyframe, does:
    Codex review 4105a973 #1). Relay messages sent while the question was open do not answer it (ship1 D33).
    """
    norm = normalize_quotes(body_text)
    if not _first_marker_positions(norm):
        return "none"
    return "pending" if _first_unanswered(norm) is not None else "answered"


def thread_loaded(body_text: Optional[str], min_chars: int = 200) -> bool:
    """True when the chat thread body has loaded enough text or markers to attach safely."""
    text = body_text or ""
    if len(text.strip()) >= min_chars:
        return True
    norm = normalize_quotes(text)
    if any(marker in norm for marker in ONBOARDING_MARKERS):
        return True
    return any(line.strip() == "you:" or line.strip().startswith(_USER_TURN_PREFIX) for line in norm.splitlines())
