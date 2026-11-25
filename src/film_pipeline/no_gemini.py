"""Hard block on Gemini / agy calls (Owner, 2026-11-25: automated calls from this project get the account banned).

Every Gemini code path calls ``refuse_real_call`` right before it would open a connection. A real network call is
always refused; only a test that has replaced ``urllib.request.urlopen`` with a fake transport gets through, so the
existing fake-transport tests keep covering the parsing code. There is no flag or environment variable that lifts
the block: removing it needs a code change the Owner asked for.
"""
from __future__ import annotations

import urllib.request

_REAL_URLOPEN = urllib.request.urlopen
REASON = "GEMINI_DISABLED: the Owner forbids Gemini/agy calls from this project (OWNER_POLICY, Video provider 5)"


class GeminiDisabled(RuntimeError):
    """Raised instead of any real Gemini call."""


def refuse_real_call(what: str) -> None:
    """Raise unless ``urllib.request.urlopen`` is a test fake (never the real network)."""
    if urllib.request.urlopen is _REAL_URLOPEN:
        raise GeminiDisabled(f"{REASON} ({what})")
