"""Pure onboarding-state and thread-load helpers for Muse chat pages.

No Playwright import: operates purely on page body text.
"""

from typing import Optional, Tuple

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

_BATCH_PREFIX = "afp muse batch request"
_MAX_ANSWER_LEN = 40


def normalize_quotes(text: Optional[str]) -> str:
    """Map typographic/fullwidth apostrophes to ASCII `'` and lowercase."""
    return (text or "").translate(_QUOTE_TRANS).lower()


def _find_last_marker(norm_text: str) -> Tuple[int, Optional[str]]:
    """Return `(index, marker)` for the last occurrence of any onboarding marker."""
    best_idx = -1
    best_marker: Optional[str] = None
    for marker in ONBOARDING_MARKERS:
        idx = norm_text.rfind(marker)
        if idx > best_idx:
            best_idx = idx
            best_marker = marker
    return best_idx, best_marker


def onboarding_variant(body_text: Optional[str]) -> Optional[str]:
    """Return `'name'` or `'call_me'` for the last onboarding marker, or None."""
    norm = normalize_quotes(body_text)
    _, marker = _find_last_marker(norm)
    return _MARKER_VARIANTS.get(marker) if marker is not None else None


def onboarding_state(body_text: Optional[str]) -> str:
    """Classify onboarding state from page body text: `'none'`, `'pending'`, or `'answered'`.

    Finds the last onboarding marker, then inspects user turns after it. Each user
    turn starts after a line equal to `'you:'` (after stripping whitespace); its first
    non-empty line is checked. Returns `'answered'` iff some user turn after the last
    marker has a first line of 1-40 characters that does not start with
    `'afp muse batch request'`.
    """
    norm = normalize_quotes(body_text)
    idx, marker = _find_last_marker(norm)
    if marker is None:
        return "none"

    after = norm[idx + len(marker):]
    lines = after.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].strip() == "you:":
            j = i + 1
            while j < n and not lines[j].strip():
                j += 1
            if j < n:
                first_line = lines[j].strip()
                if first_line == "you:":
                    i = j
                    continue
                if 1 <= len(first_line) <= _MAX_ANSWER_LEN and not first_line.startswith(_BATCH_PREFIX):
                    return "answered"
                i = j + 1
                continue
            break
        i += 1
    return "pending"


def thread_loaded(body_text: Optional[str], min_chars: int = 200) -> bool:
    """True when the chat thread body has loaded enough text or markers to attach safely."""
    text = body_text or ""
    if len(text.strip()) >= min_chars:
        return True
    norm = normalize_quotes(text)
    if any(marker in norm for marker in ONBOARDING_MARKERS):
        return True
    return any(line.strip() == "you:" for line in norm.splitlines())
