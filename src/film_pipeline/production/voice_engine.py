"""Opt-in delegation of voice/dialogue synthesis to the external D:\\Voice Studio engine.

Mirrors `post_engine.py`: Voice Studio is only ever invoked as an isolated subprocess
(`uv run --project <dir> voice-studio ...`); nothing from it is imported.
Supports both FilmStudio profiles:
  - drama     : `script.fountain` (+ optional `04_shots.json` + optional `cast.yaml`) ->
                `<out>/audio/<gid>.wav` stems (ready for `animatic.py --audio`),
                `audio_lane.json`, `dialogue_cues.json`, `dialogue.srt`
  - narration : narration `.txt`/`.md`/`.srt` -> `narration_48k.wav`, `narration.srt`,
                `narration_source.json`
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

ENV_VAR = "AFP_VOICE_STUDIO_DIR"
DEFAULT_DIR = Path(r"D:\Voice Studio")
ENGINE_TIMEOUT_S = 900


def resolve_voice_engine_dir(option: str | Path | None = None, env: dict[str, str] | None = None) -> Path | None:
    if option is not None and str(option).strip():
        return Path(option)
    value = (os.environ if env is None else env).get(ENV_VAR, "").strip()
    if value:
        return Path(value)
    return DEFAULT_DIR if DEFAULT_DIR.is_dir() else None


def synthesize_film_voice(
    film_root: Path,
    *,
    profile: str,
    out_dir: Path | None = None,
    script_path: Path | None = None,
    ir_path: Path | None = None,
    cast_path: Path | None = None,
    provider: str | None = None,
    voice: str | None = None,
    language: str = "auto",
    fps: int = 24,
    use_llm: bool = False,
    llm_provider: str | None = None,
    llm_model: str | None = None,
    server_url: str | None = None,
    engine_dir: Path | None = None,
) -> dict[str, Any]:
    """Delegate film voice synthesis to D:\\Voice Studio and return its JSON summary."""
    vs_dir = resolve_voice_engine_dir(engine_dir)
    if vs_dir is None or not vs_dir.is_dir():
        raise ValueError(f"Voice Studio engine not found; set {ENV_VAR} or pass --voice-engine")

    film_root = Path(film_root).resolve()
    target = Path(out_dir).resolve() if out_dir else (film_root / "audio" / "voice_studio")
    target.mkdir(parents=True, exist_ok=True)

    is_drama = profile == "drama"
    preset = "film_drama" if is_drama else "film_narration"
    export_mode = "film-drama" if is_drama else "film-narration"

    cmd = [
        "uv",
        "run",
        "--project",
        str(vs_dir),
        "voice-studio",
        "render",
        "--out-dir",
        str(target),
        "--export-dir",
        str(target),
        "--preset",
        preset,
        "--export",
        export_mode,
        "--episode-id",
        film_root.name,
        "--language",
        language,
        "--fps",
        str(fps),
        "--client",
        "film",
    ]
    if ir_path is not None:
        cmd += ["--ir", str(Path(ir_path).resolve())]
    else:
        if script_path is not None:
            src = Path(script_path).resolve()
        elif is_drama:
            src = film_root / "script.fountain"
        else:
            # Narration films may use narration.md/txt/srt or script.md/txt/fountain
            narration_candidates = (
                "narration.md",
                "narration.txt",
                "narration.srt",
                "02_narration.md",
                "script.md",
                "script.txt",
                "script.fountain",
            )
            src = next((film_root / name for name in narration_candidates if (film_root / name).is_file()), film_root / "narration.md")
        if not src.is_file():
            raise ValueError(f"Voice synthesis script not found: {src}")
        cmd += ["--script", str(src)]

    shots_json = film_root / "04_shots.json"
    if is_drama and shots_json.is_file():
        # Resolve FilmStudio's film.json generation_s (default 8.0s, matching package.py) into shots metadata (#22)
        default_gen_s = 8.0
        film_json = film_root / "film.json"
        if film_json.is_file():
            try:
                fcfg = json.loads(film_json.read_text(encoding="utf-8"))
                if fcfg.get("generation_s"):
                    default_gen_s = float(fcfg["generation_s"])
            except Exception:
                pass
        try:
            sdata = json.loads(shots_json.read_text(encoding="utf-8"))
            shot_default = float(sdata.get("generation_s") or default_gen_s)
            sdata["generation_s"] = shot_default
            cursor_s = 0.0
            for gen in sdata.get("generations", []):
                dur_s = float(gen.get("duration_s") or shot_default)
                gen["duration_s"] = dur_s
                if gen.get("start_s") is None:
                    gen["start_s"] = round(cursor_s, 4)
                cursor_s = float(gen["start_s"]) + dur_s
            resolved_shots = target / "_resolved_shots.json"
            resolved_shots.write_text(json.dumps(sdata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            cmd += ["--shots", str(resolved_shots)]
        except Exception:
            cmd += ["--shots", str(shots_json)]
    if cast_path is not None and Path(cast_path).is_file():
        cmd += ["--cast", str(Path(cast_path).resolve())]
    elif (film_root / "cast.yaml").is_file():
        cmd += ["--cast", str(film_root / "cast.yaml")]
    if provider:
        cmd += ["--provider", provider]
    if voice:
        cmd += ["--voice", voice]
    if use_llm:
        cmd.append("--llm")
    if llm_provider:
        cmd += ["--llm-provider", llm_provider]
    if llm_model:
        cmd += ["--llm-model", llm_model]
    srv = (server_url or os.environ.get("AFP_VOICE_STUDIO_SERVER_URL") or os.environ.get("VOICE_STUDIO_SERVER_URL") or "").strip()
    if srv:
        cmd += ["--use-server", srv]

    try:
        done = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=ENGINE_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"voice engine could not run: {exc}") from exc

    if done.returncode != 0:
        tail = (done.stderr or done.stdout or "").strip()[-500:]
        raise ValueError(f"voice engine exit {done.returncode}: {tail}")

    try:
        return json.loads(done.stdout)
    except ValueError as exc:
        raise ValueError(f"voice engine returned invalid JSON: {exc}") from exc
