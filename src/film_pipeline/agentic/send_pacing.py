"""Send pacing (WP SO4): the one place that reads pacing flags and resolves a provider/account scoped cooldown.

Three independent flags. Cooldown and upload poll default OFF (any of ``1/true/yes/on`` turns one on); the re-probe
flag defaults ON and is switched off by ``0/false/no/off``. Flag OFF = the old behaviour exactly.

* ``AFP_PACING_COOLDOWN_V1``: the broker uses a per provider/account cooldown at settle instead of the one global
  ``AFP_LEASE_COOLDOWN_S`` value, and a lane runner worker that waits also watches the machine-wide halt.
* ``AFP_PACING_UPLOAD_POLL_V1``: the headless Muse client ends the post-upload wait when the composer shows the
  attachment (the blind sleep stays as the cap). Read locally there (that package does not import ``film_pipeline``).
* ``AFP_PACING_REPROBE_V1``: the lane runner re-probes several accounts at once (``LaneRunner.reprobe_many``).
  DEFAULT ON since WP slice2 fixes (slice 2: 22 s parallel vs 121 s serial, same verdicts); ``=0/false/no/off`` is the
  off switch (the serial loop, exactly as before).

The profile is shaped like the R3 provider capability profile (RULE_SCOPE_AUDIT section 3) so R3 can absorb it: a dict
keyed by ``provider`` or ``provider:account_id`` with per-key fields. Only ``cooldown_s`` exists today. Source:
``AFP_PACING_PROFILE`` = inline JSON object, or the path of a JSON file (a value that does not start with ``{``).

Only providers in ``PACED_PROVIDERS`` are scoped. Flow keeps its own cooldown (``flow_pool_runner.do_submit``) and the
broker's global value; a profile key for any other provider is ignored. The value is a fixed number: no randomisation
and nothing that varies a send's timing to look like a person (Owner rule: no anti-bot-detection work).
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Mapping

COOLDOWN_FLAG = "AFP_PACING_COOLDOWN_V1"
UPLOAD_POLL_FLAG = "AFP_PACING_UPLOAD_POLL_V1"
REPROBE_FLAG = "AFP_PACING_REPROBE_V1"
PROFILE_ENV = "AFP_PACING_PROFILE"
PACED_PROVIDERS = frozenset({"muse"})
_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")

Profile = dict[str, dict[str, float]]


def flag(name: str, env: Mapping[str, str] | None = None) -> bool:
    return str((os.environ if env is None else env).get(name, "")).strip().lower() in _TRUE


def cooldown_enabled(env: Mapping[str, str] | None = None) -> bool:
    return flag(COOLDOWN_FLAG, env)


def upload_poll_enabled(env: Mapping[str, str] | None = None) -> bool:
    return flag(UPLOAD_POLL_FLAG, env)


def reprobe_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Default ON: only an explicit ``0/false/no/off`` switches the parallel re-probe off."""
    return str((os.environ if env is None else env).get(REPROBE_FLAG, "")).strip().lower() not in _FALSE


def reprobe_parallel(explicit: Any = None, plan_env: Mapping[str, Any] | None = None,
                     env: Mapping[str, str] | None = None) -> bool:
    """The one resolution of "re-probe the accounts in parallel" for a plan, used by ``load_plan`` and the autopilot.
    A plan's explicit ``reprobe_parallel`` (true / false) wins; otherwise the flag is read from the environment the lane
    runner really runs with: the process env overlaid by the plan's ``env`` (as ``LaneRunner.env`` does)."""
    if explicit is True or explicit is False:
        return explicit
    merged = dict(os.environ if env is None else env)
    merged.update({str(k): str(v) for k, v in (plan_env or {}).items()})
    return reprobe_enabled(merged)


def parse_profile(raw: Any) -> tuple[Profile | None, str]:
    """(profile, '') or (None, why). One invalid entry rejects the whole profile (fail slow: today's cooldown)."""
    if raw is None or raw == "" or raw == {}:
        return None, ""
    if isinstance(raw, (str, bytes)):
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        text = text.strip()
        try:
            if not text.startswith("{"):
                text = Path(text).read_text(encoding="utf-8")
            raw = json.loads(text)
        except (OSError, ValueError, RecursionError, MemoryError) as exc:
            return None, f"profile unreadable: {type(exc).__name__}"
    if not isinstance(raw, dict):
        return None, "profile is not an object"
    out: Profile = {}
    for key, fields in raw.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(fields, dict):
            return None, f"profile entry {key!r} is not an object"
        provider = key.split(":", 1)[0].strip().lower()
        if not provider:
            return None, f"profile key {key!r} has no provider"
        entry: dict[str, float] = {}
        if "cooldown_s" in fields:
            v = fields["cooldown_s"]
            try:
                num = None if isinstance(v, bool) or not isinstance(v, (int, float)) else float(v)
            except OverflowError:   # an int too large for a float
                num = None
            if num is None or not math.isfinite(num) or num < 0:
                return None, f"profile {key!r}: cooldown_s must be a finite number >= 0"
            entry["cooldown_s"] = num
        rest = key.split(":", 1)[1].strip() if ":" in key else ""
        if ":" in key and not rest:   # 'muse:' would silently become a provider-wide override
            return None, f"profile key {key!r} has an empty account id"
        out[f"{provider}:{rest}" if rest else provider] = entry
    return out or None, ""


def load_profile(env: Mapping[str, str] | None = None) -> Profile | None:
    """The scoped profile, or None when the cooldown flag is off, no profile is set or it is invalid."""
    e = os.environ if env is None else env
    if not cooldown_enabled(e):
        return None
    try:
        profile, _why = parse_profile(e.get(PROFILE_ENV, ""))
    except Exception:   # never let a bad profile stop a Broker from being built: fall back to today's value
        return None
    return profile


def resolve_cooldown_s(provider: str, account_id: str, default: float, profile: Profile | None) -> float:
    """The cooldown for one account: ``provider:account`` entry, then ``provider`` entry, else ``default``. Providers
    outside ``PACED_PROVIDERS`` always get ``default``."""
    prov = (provider or "").strip().lower()
    if not profile or prov not in PACED_PROVIDERS:
        return float(default)
    for key in (f"{prov}:{account_id}", prov):
        entry = profile.get(key)
        if entry is not None and "cooldown_s" in entry:
            return float(entry["cooldown_s"])
    return float(default)
