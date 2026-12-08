"""Readable insert route (``world_rules.readable_insert_v1``, JSON ``true`` only, default OFF).

A letter, sign or document the story needs the audience to READ is not asked of a video model (it invents or drops the
text, see ``docs/production/MUSE_STAGING_PROMPT_PROBE.md``). It is planned as a full-frame insert still, drawn once
(Codex image_gen, ``tools/readable_insert.py``), and cut in by the assembler over its host shot: a slow Ken Burns
push-in inside the host's kept window, the host's sound running under it. The asset is a PNG; no video provider is
involved, so the route is provider-neutral.

Planned field on a beat and on its compiled shot::

    "readable_insert": {"text": "<what the page says, in the source's words>", "hold_s": 5.0, "at_s": 0.4}

Carrier contract (RULE_SCOPE_AUDIT section 3.4):

* planned: ``planned_text(shot, host_dur_s)`` is what the preprod ``plan_only`` audit credits (the window must be long
  enough to read the text);
* kept: the assembler writes ``insert_log`` into ``master_lock.json`` for an insert it really overlaid (the asset exists
  and its provenance says a reviewer read the drawn text); only that entry counts after assembly. Prompt wording and
  the manifest field never count after a master exists;
* the insert prompt (``insert_prompt``) is built here, outside the keyframe builder, so it never carries the KF
  builder's "no text" suffix.

Neutral module (no ``film_pipeline`` / ``muse_studio`` imports). The insert text is never a subtitle: nothing here
touches SRT or the burned-in card.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

FLAG = "readable_insert_v1"
FIELD = "readable_insert"
TEXT_MAX = 400            # one letter / sign: a longer text cannot be read full frame
READ_CPS = 18.0           # a page is read slower than a one-line card (25 cps); never less than READ_MIN_S
READ_MIN_S = 2.0
HOLD_MIN_S, HOLD_MAX_S = 1.5, 10.0     # the probe held a letter readable for 10 s
HOST_MAX_S = 10.0         # the longest take: a page that cannot be read inside it never shows
EPS_S = 1e-6              # 2.3 - 0.3 is 1.9999999999999998
AT_DEFAULT_S = 0.4
TAIL_S = 0.15             # the insert never reaches the last frame of its host (same margin as the card)
FADE_S = 0.2
ZOOM_END = 1.06           # slow push-in: 6 % over the window
ASSET_DIR = ("assets", "inserts")
PROVENANCE_SUFFIX = ".provenance.json"    # one record per shot: two approvals never rewrite one shared file
SIZE = (1920, 1080)
FPS = 24


def enabled(bible: Any) -> bool:
    """``world_rules.readable_insert_v1`` is JSON ``true`` (anything else, including a truthy string, is OFF)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def read_s(text: str) -> float:
    """Seconds a full-frame page of ``text`` needs to be read."""
    return max(READ_MIN_S, len(" ".join(str(text or "").split())) / READ_CPS)


def normalise(value: Any) -> Dict[str, Any]:
    """Validated ``{"text", "hold_s", "at_s"}``; raises ``ValueError`` (a patch error message) when it is not usable."""
    if not isinstance(value, Mapping) or set(value) - {"text", "hold_s", "at_s"}:
        raise ValueError("readable_insert must be an object with only text / hold_s / at_s")
    text = " ".join(value["text"].split()) if isinstance(value.get("text"), str) else ""
    if not text or len(text) > TEXT_MAX:
        raise ValueError(f"readable_insert.text must be 1..{TEXT_MAX} characters")
    out: Dict[str, Any] = {"text": text}
    for key, lo, hi, default in (("hold_s", HOLD_MIN_S, HOLD_MAX_S, None), ("at_s", 0.0, 30.0, AT_DEFAULT_S)):
        v = value.get(key, default)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= float(v) <= hi:
            raise ValueError(f"readable_insert.{key} must be a number between {lo} and {hi}")
        out[key] = round(float(v), 3)
    out.setdefault("hold_s", round(max(HOLD_MIN_S, min(HOLD_MAX_S, read_s(text) + 1.0)), 3))
    return out


def spec(shot: Any) -> Optional[Dict[str, Any]]:
    """The normalised insert of ``shot`` (a compiled shot or a beat); None when it has none or the value is invalid."""
    raw = shot.get(FIELD) if isinstance(shot, Mapping) else None
    if raw is None:
        return None
    try:
        return normalise(raw)
    except ValueError:
        return None


def window(sp: Mapping[str, Any], host_dur_s: float) -> Optional[Tuple[float, float]]:
    """``(t0, t1)`` of the insert inside a host clip of ``host_dur_s`` seconds, or None when nothing is shown."""
    t0 = float(sp.get("at_s", AT_DEFAULT_S))
    t1 = min(t0 + float(sp["hold_s"]), float(host_dur_s) - TAIL_S)
    return (t0, t1) if t1 - t0 >= 2 * FADE_S else None


def shown_s(sp: Mapping[str, Any], host_dur_s: float) -> float:
    w = window(sp, host_dur_s)
    return (w[1] - w[0]) if w else 0.0


def planned_text(shot: Mapping[str, Any], host_dur_s: Any) -> Optional[str]:
    """The text the ``plan_only`` audit credits: the insert is valid and its window on the host's planned duration is
    long enough to read it. None otherwise (the fact then stays MISSING_CARRIER)."""
    sp = spec(shot)
    if sp is None or isinstance(host_dur_s, bool) or not isinstance(host_dur_s, (int, float)):
        return None
    return sp["text"] if shown_s(sp, float(host_dur_s)) >= read_s(sp["text"]) - EPS_S else None


# ------------------------------------------------------------------------------------------------ the asset
def asset_path(project: Path, shot_id: str) -> Path:
    return Path(project).joinpath(*ASSET_DIR, f"{shot_id}.png")


def provenance_path(project: Path, shot_id: str) -> Path:
    return asset_path(project, shot_id).with_name(f"{shot_id}{PROVENANCE_SUFFIX}")


def load_record(project: Path, shot_id: str) -> Optional[Dict[str, Any]]:
    try:
        rec = json.loads(provenance_path(project, shot_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def save_record(project: Path, shot_id: str, rec: Mapping[str, Any]) -> None:
    path = provenance_path(project, shot_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(dict(rec), indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def _reviewed(project: Path, shot_id: str, sp: Mapping[str, Any], digest: str) -> bool:
    """The shot's record says a reviewer read the drawn text, the text equals the plan and the recorded sha256 equals
    ``digest`` (the bytes actually in hand)."""
    prov = load_record(project, shot_id)
    return (prov is not None and prov.get("text_verified") is True
            and " ".join(str(prov.get("text") or "").split()) == sp["text"] and prov.get("sha256") == digest)


def verified_asset(project: Path, shot_id: str, sp: Mapping[str, Any]) -> Optional[Path]:
    """The insert PNG when it exists and a reviewer read the drawn text and it equals the planned text (no OCR in the
    stack: Codex can misspell "$24,800", so an unreviewed drawing is never credited). The recorded sha256 must match
    the file, so a replaced PNG is no longer the reviewed one."""
    png = asset_path(project, shot_id)
    if not png.is_file():
        return None
    try:
        return png if _reviewed(project, shot_id, sp, sha256_file(png)) else None
    except OSError:
        return None


def verified_copy(project: Path, shot_id: str, sp: Mapping[str, Any], dest: Path) -> Optional[str]:
    """Read the PNG once, check THOSE bytes against the review record and write them to ``dest``. Returns their sha256,
    or None. The assembler renders ``dest``, so the bytes in the master are the bytes that were reviewed even if the
    asset is redrawn while the master is being built."""
    png = asset_path(project, shot_id)
    try:
        data = png.read_bytes()
    except OSError:
        return None
    digest = hashlib.sha256(data).hexdigest()
    if not _reviewed(project, shot_id, sp, digest):
        return None
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    Path(dest).write_bytes(data)
    return digest


def insert_prompt(text: str, *, look: str = "") -> str:
    """The Codex image_gen prompt of one insert. It asks FOR the text and carries no "no text" line: it is not built by
    the keyframe composer."""
    return (
        "A single full-frame 16:9 insert shot of a document, filmed straight on, cinematic, shallow natural light, "
        "the page filling most of the frame. "
        + (f"{look.strip()} " if look.strip() else "")
        + "The page carries exactly this text, spelled exactly as written, every character legible, nothing else "
        "added and no other writing anywhere: " + json.dumps(" ".join(str(text).split()), ensure_ascii=False)
        + ". No people, no hands, no watermark, no logo."
    )


def ken_burns_chain(
    png_index: int,
    t0: float,
    t1: float,
    size: Tuple[int, int] = SIZE,
    fps: int = FPS,
    *,
    static_frame: bool = False,
    full_clip: bool = False,
) -> str:
    """ffmpeg filter chains turning input ``png_index`` (a looped still read at ``fps``) into ``[insv]``: the still
    composed at double size (no zoompan jitter), a slow push-in over the window (or zero zoom when ``static_frame`` is
    True), faded in and out (or full-clip cut-to-cut when ``static_frame`` and ``full_clip`` are True), shifted to start at ``t0``."""
    w, h = size
    if static_frame and full_clip:
        return (
            f"[{png_index}:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
            f"setsar=1,fps={fps},format=rgba,setpts=PTS+{t0:.3f}/TB[insv]"
        )
    n = max(1, int(round((t1 - t0) * fps)))
    z_end = 1.0 if static_frame else ZOOM_END
    safe_w, safe_h = (int(w * 2 / z_end) // 2) * 2 - 4, (int(h * 2 / z_end) // 2) * 2 - 4
    return (
        f"[{png_index}:v]split[insa][insb];"
        f"[insa]scale={w // 8}:{h // 8}:force_original_aspect_ratio=increase,crop={w // 8}:{h // 8},boxblur=6:2,"
        f"scale={w * 2}:{h * 2},eq=brightness=-0.15[insbg];"
        f"[insb]scale={safe_w}:{safe_h}:force_original_aspect_ratio=decrease:force_divisible_by=2[insfg];"
        f"[insbg][insfg]overlay=(W-w)/2:(H-h)/2,setsar=1,"
        f"zoompan=z='1+{z_end - 1:.3f}*on/{n}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={fps},"
        f"format=rgba,fade=in:st=0:d={FADE_S}:alpha=1,fade=out:st={max(0.0, t1 - t0 - FADE_S):.2f}:d={FADE_S}:alpha=1,"
        f"setpts=PTS+{t0:.3f}/TB[insv]"
    )
