"""Local process interface for an operator-selected, independent visual reviewer."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Mapping, NamedTuple, Sequence
from uuid import uuid4

ENV = "FILMSTUDIO_VISION_RUNNER"
SCHEMA = "filmstudio.vision-review/v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+ -]{0,159}")


class VisionReply(NamedTuple):
    text: str
    provenance: dict[str, str]


def configured() -> bool:
    return ENV in os.environ


def _named(value: object) -> bool:
    return (isinstance(value, str) and value == value.strip() and bool(_ID.fullmatch(value))
            and value.lower() not in {"unknown", "n/a", "none", "default", "unreported"})


def valid_record(record: Mapping[str, object]) -> bool:
    if not ({"reviewer_schema", "request_id"} & record.keys() or record.get("model_source") == "runner_reported"):
        return True  # Existing legacy and injectable review records do not use this protocol.
    request_id = record.get("request_id")
    return (record.get("reviewer_schema") == SCHEMA and record.get("model_source") == "runner_reported"
            and isinstance(request_id, str) and bool(re.fullmatch(r"[0-9a-f]{32}", request_id))
            and _named(record.get("backend")) and _named(record.get("model")))


def review(prompt: str, images: Sequence[Path], *, timeout: int) -> VisionReply | None:
    """Call the configured argv once. Invalid config, receipts and process failures produce no result.

    Configuration belongs to the launching process. Film files and model output never select a command.
    """
    try:
        argv = json.loads(os.environ[ENV])
        if not isinstance(argv, list) or not argv or not all(
            isinstance(arg, str) and arg and "\x00" not in arg for arg in argv
        ):
            return None
        executable = Path(argv[0])
        if not executable.is_absolute() or not executable.is_file():
            return None
        if os.name == "nt" and executable.suffix.lower() not in (".exe", ".com"):
            return None
        paths = [path.resolve(strict=True) for path in images]
        if not paths or not all(path.is_file() for path in paths):
            return None
        request_id = uuid4().hex
        request = {"schema": SCHEMA, "request_id": request_id, "prompt": prompt,
                   "images": [str(path) for path in paths]}
        with tempfile.TemporaryDirectory(prefix="filmstudio-vision-") as cwd:
            proc = subprocess.run(argv, input=json.dumps(request), capture_output=True, text=True,
                                  encoding="utf-8", cwd=cwd, timeout=timeout, check=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        reply = json.loads(proc.stdout)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None
    if not isinstance(reply, dict) or reply.get("schema") != SCHEMA or reply.get("request_id") != request_id:
        return None
    backend, model, output = reply.get("backend"), reply.get("model"), reply.get("output")
    if not (_named(backend) and _named(model)):
        return None
    if not isinstance(output, str) or not output.strip() or len(output) > 100_000:
        return None
    return VisionReply(output, {"backend": backend, "model": model, "request_id": request_id,
                                "model_source": "runner_reported", "reviewer_schema": SCHEMA})
