"""Read-only view of the AFP allocator claim (contract section 11, "One allocator in P1: single mode").

The claim is ``<AFP_STATE_DIR or ~/.afp>/allocator_owner.json`` = ``{"owner": "afp-broker", ...}``. Its only writer is
the AFP broker; this module only ever opens it for reading: one plain read, no lock, nothing created or changed.

  * standalone real send / ``lane open`` (no ``--batch-request``): ``allocator_refusal(simulate)``
      - ``--simulate`` is not a real send and is never refused;
      - file says ``afp-broker``                     -> ``ALLOCATOR_IS_BROKER``;
      - file exists but is unreadable or invalid     -> ``ALLOCATOR_UNKNOWN``;
      - file absent                                  -> ``None`` (standalone runs as today).
  * lane mode (``--batch-request``): ``require_broker_owner()`` raises ``AllocatorRefused`` unless the file exists and
    says ``afp-broker`` (absent or unreadable -> ``ALLOCATOR_UNKNOWN``).

"Valid" in P1 means: a JSON object whose ``owner`` is the string ``afp-broker``. Any other owner value (including the
``muse-standalone`` of the appendix design, which is not part of P1) is invalid and refuses.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, Tuple

try:
    from .send_halt import afp_state_dir
except ImportError:  # dual-import fallback (muse_studio dir on sys.path)
    from core.send_halt import afp_state_dir

CLAIM_FILE = "allocator_owner.json"
OWNER_BROKER = "afp-broker"

ALLOCATOR_IS_BROKER = "ALLOCATOR_IS_BROKER"
ALLOCATOR_UNKNOWN = "ALLOCATOR_UNKNOWN"

# Claim states returned by read_claim().
STATE_ABSENT = "absent"
STATE_BROKER = "broker"
STATE_INVALID = "invalid"


class AllocatorRefused(RuntimeError):
    """Raised by require_broker_owner(); ``code`` is the contract reason."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def claim_path() -> Path:
    return afp_state_dir() / CLAIM_FILE


def read_claim(path: Optional[Path] = None) -> Tuple[str, str]:
    """(state, detail). One read-only open; never creates, writes, locks or touches the file."""
    path = Path(path) if path is not None else claim_path()
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return STATE_ABSENT, f"{path.name} does not exist"
    except NotADirectoryError:  # a parent component is a file: the claim cannot exist, but the state dir is wrong
        return STATE_INVALID, f"{path.name} is not readable: parent is not a directory"
    except OSError as exc:
        return STATE_INVALID, f"{path.name} is not readable: {type(exc).__name__}"
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return STATE_INVALID, f"{path.name} is not valid JSON"
    if not isinstance(doc, dict) or not isinstance(doc.get("owner"), str):
        return STATE_INVALID, f"{path.name} has no string 'owner'"
    if doc["owner"] != OWNER_BROKER:
        return STATE_INVALID, f"{path.name} has an unrecognised owner"
    return STATE_BROKER, f"{path.name} says {OWNER_BROKER}"


def allocator_refusal(simulate: bool) -> Optional[str]:
    """Refusal code for a standalone allocation / real send, or None when it may proceed. Never writes."""
    if simulate:
        return None
    state, _detail = read_claim()
    if state == STATE_BROKER:
        return ALLOCATOR_IS_BROKER
    if state == STATE_INVALID:
        return ALLOCATOR_UNKNOWN
    return None


def require_broker_owner() -> None:
    """Lane mode gate: raises AllocatorRefused unless the claim file exists and says ``afp-broker``."""
    state, detail = read_claim()
    if state == STATE_BROKER:
        return
    raise AllocatorRefused(ALLOCATOR_UNKNOWN, f"lane mode needs the claim to say {OWNER_BROKER}: {detail}")
