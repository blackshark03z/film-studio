"""Run an advisory creative take review and write its versioned JSON report."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from film_pipeline.agentic.take_judge import judge_take


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--take", type=Path, required=True)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--prev", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        parser.error(f"Cannot read shot spec: {exc}")
    # Refuse output paths that would destroy any input, including symlink aliases.
    if args.out.resolve() in {p.resolve() for p in (args.take, args.spec, args.prev) if p is not None}:
        parser.error("--out must differ from all input paths")
    result = judge_take(args.take, spec, args.prev)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{result['shot_id'] or args.take.name}: {result['overall']} (advisory) -> {args.out}")
    return 1 if result["overall"] == "NOT_RUN" else 0


if __name__ == "__main__":
    raise SystemExit(main())
