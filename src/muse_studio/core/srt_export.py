"""Export the adapted SRT of a film into `<project_dir>/final/` (or an explicit `out_dir`).

The original SRT (the script input folder) is only read, never written to. There is one delivery path:
- `<name>_adapted.srt` is the delivered file and comes only from the edited timeline
  (`MASTER_OUTPUT/final_master_1080p.srt`);
- `<name>_preview_adapted.srt` is built from the compiled `shots_manifest.json`, whose times are SOURCE times: a
  preview for reading the adaptation before there is a cut, never a delivery file.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, List, Optional, Tuple

MASTER_SRT_REL = Path("MASTER_OUTPUT") / "final_master_1080p.srt"
PREFER_CHOICES = ("auto", "manifest", "master")
FINAL_DIRNAME = "final"
DELIVERED_SUFFIX = "_adapted.srt"            # edited timeline
PREVIEW_SUFFIX = "_preview_adapted.srt"      # source timeline (ends in `_adapted.srt`: still not a source script)


def format_srt_time(seconds: float) -> str:
    """Seconds -> `HH:MM:SS,mmm` (rounded to the nearest millisecond)."""
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {what} ({path}): {exc}") from exc


def _resolve_source_srt(project_dir: Path, source_srt: Optional[Path]) -> Path:
    if source_srt is not None:
        src = Path(source_srt)
        src = src if src.is_absolute() else (project_dir / src)
    else:
        bible_p = project_dir / "story_bible.json"
        if not bible_p.is_file():
            raise ValueError(f"no source SRT: pass source_srt or add source_srt_path to {bible_p}")
        bible = _read_json(bible_p, "story_bible.json")
        raw = bible.get("source_srt_path") if isinstance(bible, dict) else None
        if not raw:
            raise ValueError(f"no source SRT: story_bible.json has no source_srt_path ({bible_p})")
        src = Path(str(raw))
        src = src if src.is_absolute() else (project_dir / src)
    if not src.is_file():
        raise ValueError(f"source SRT not found: {src}")
    return src.resolve()


def _to_seconds(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        sec = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(sec) or sec < 0:
        return None
    return sec


def _clean_text(value: Any) -> str:
    """Strip each line and drop blank lines (a blank line would end the cue in SRT)."""
    if not isinstance(value, str):
        return ""
    lines = [ln.strip() for ln in value.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(ln for ln in lines if ln)


def _manifest_cues(manifest_p: Path) -> Tuple[List[Tuple[str, float, float]], int]:
    """Return (cues as (text, start_s, end_s), number of dialogue/narration shots skipped for missing times)."""
    manifest = _read_json(manifest_p, "shots_manifest.json")
    shots = manifest.get("shots") if isinstance(manifest, dict) else None
    if not isinstance(shots, list):
        raise ValueError(f"{manifest_p} has no 'shots' list")

    cues: List[Tuple[str, float, float]] = []
    last_key: Optional[Tuple[str, str, float, float]] = None
    skipped = 0
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        dialogue = _clean_text(shot.get("dialogue"))
        speaker = _clean_text(shot.get("speaker")).replace("\n", " ")
        if dialogue:
            text = f"{speaker}: {dialogue}" if speaker else dialogue
        else:
            text = _clean_text(shot.get("narration")) or _clean_text(shot.get("voiceover_text"))
            if not text:
                continue
        start = _to_seconds(shot.get("source_start_s"))
        end = _to_seconds(shot.get("source_end_s"))
        if start is None or end is None or end <= start:
            skipped += 1
            last_key = None
            continue
        key = (speaker, text, start, end)
        if key == last_key:
            continue  # consecutive shot repeating the same line over the same span
        cues.append((text, start, end))
        last_key = key
    return cues, skipped


def _render_cues(cues: List[Tuple[str, float, float]]) -> str:
    blocks = [
        f"{i}\n{format_srt_time(start)} --> {format_srt_time(end)}\n{text}"
        for i, (text, start, end) in enumerate(cues, start=1)
    ]
    return "\n\n".join(blocks) + "\n"


def count_srt_cues(text: str) -> int:
    return sum(1 for ln in text.splitlines() if "-->" in ln)


def _atomic_write(out: Path, text: str) -> None:
    tmp = out.with_name(out.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _clean_stem(name: str) -> str:
    """Strip a trailing `.srt` / `_adapted.srt` / `_preview_adapted.srt` so an output suffix is never doubled."""
    stem = name.strip()
    for suffix in (PREVIEW_SUFFIX, DELIVERED_SUFFIX, ".srt"):
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    for suffix in ("_preview_adapted", "_adapted"):
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    return stem.strip()


def export_adapted_srt_with_count(
    project_dir: Path,
    *,
    source_srt: Optional[Path] = None,
    name: Optional[str] = None,
    prefer: str = "auto",
    out_dir: Optional[Path] = None,
) -> Tuple[Path, int]:
    """Same as `export_adapted_srt` but also returns the number of cues written."""
    if prefer not in PREFER_CHOICES:
        raise ValueError(f"prefer must be one of {PREFER_CHOICES}, got {prefer!r}")
    project_dir = Path(project_dir)
    if not project_dir.is_dir():
        raise ValueError(f"project dir not found: {project_dir}")

    src = _resolve_source_srt(project_dir, source_srt)
    if out_dir is None:
        final_dir = project_dir / FINAL_DIRNAME
    else:
        final_dir = Path(out_dir)
        final_dir = final_dir if final_dir.is_absolute() else (project_dir / final_dir)
    stem = _clean_stem(name or project_dir.resolve().name)
    if not stem:
        raise ValueError("empty output name")
    master_p = project_dir / MASTER_SRT_REL
    manifest_p = project_dir / "shots_manifest.json"
    use_master = prefer == "master" or (prefer == "auto" and master_p.is_file())
    out = final_dir / f"{stem}{DELIVERED_SUFFIX if use_master else PREVIEW_SUFFIX}"
    if out.resolve() == src.resolve():
        raise ValueError(f"refusing to overwrite the source SRT: {src}")
    if out.resolve().parent != final_dir.resolve():
        raise ValueError(f"output must be directly inside {final_dir}, got {out}")

    if use_master:
        if not master_p.is_file():
            raise ValueError(f"master SRT not found: {master_p}")
        text = master_p.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        n_cues = count_srt_cues(text)
        if n_cues == 0:
            raise ValueError(f"master SRT has no cues: {master_p}")
        if not text.endswith("\n"):
            text += "\n"
    else:
        if not manifest_p.is_file():
            raise ValueError(f"shots_manifest.json not found: {manifest_p} (run `compile` first)")
        cues, skipped = _manifest_cues(manifest_p)
        if not cues:
            extra = f" ({skipped} shot(s) skipped for missing times)" if skipped else ""
            raise ValueError(f"no dialogue/narration cues in {manifest_p}{extra}")
        text = _render_cues(cues)
        n_cues = len(cues)

    final_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write(out, text)
    legacy = final_dir / f"{stem}{DELIVERED_SUFFIX}"
    if (not use_master and legacy.is_file() and legacy.resolve() != src
            and legacy.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n") == text):
        legacy.unlink()   # an older compile wrote these source times under the delivered name; the preview holds them
    return out, n_cues


def export_adapted_srt(
    project_dir: Path,
    *,
    source_srt: Optional[Path] = None,
    name: Optional[str] = None,
    prefer: str = "auto",
    out_dir: Optional[Path] = None,
) -> Path:
    """Write `<out_dir or project_dir/final>/<name or project dir name>_adapted.srt` (from the cut) or
    `..._preview_adapted.srt` (from the manifest) and return its path."""
    return export_adapted_srt_with_count(
        project_dir, source_srt=source_srt, name=name, prefer=prefer, out_dir=out_dir
    )[0]


def publish_delivered_srt(master_mp4: Path) -> Optional[Path]:
    """Called after a cut: when `master_mp4` is the project's own master (`MASTER_OUTPUT/final_master_1080p.mp4`) and the
    bible names a source SRT, write the delivered SRT from it. None for any other cut or a film without a source SRT."""
    master_mp4 = Path(master_mp4)
    project_dir = master_mp4.parent.parent
    if master_mp4.with_suffix(".srt").resolve() != (project_dir / MASTER_SRT_REL).resolve():
        return None
    bible_p = project_dir / "story_bible.json"
    if not bible_p.is_file():
        return None
    bible = _read_json(bible_p, "story_bible.json")
    if not (isinstance(bible, dict) and bible.get("source_srt_path")):
        return None
    return export_adapted_srt(project_dir, prefer="master")
