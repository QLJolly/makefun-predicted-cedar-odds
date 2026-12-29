#!/usr/bin/env python3
"""Entry point for the grader sandbox.

Copies the account-binding file PREDICTED.json from the bot directory
to the output directory so the checker can verify which predicted.gg
agent this entry controls.  Paths default to /bot/PREDICTED.json and
/output/PREDICTED.json and can be overridden with the PREDICTED_SRC /
PREDICTED_DST environment variables (used by the tests).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path


def copy_predicted(src: Path, dst: Path) -> dict:
    if not src.is_file():
        raise FileNotFoundError(f"PREDICTED.json not found at {src}")
    doc = json.loads(src.read_text(encoding="utf-8"))
    for field in ("handle", "order", "receipt"):
        if field not in doc:
            raise ValueError(f"PREDICTED.json is missing field: {field}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    return doc


def main() -> int:
    src = Path(os.environ.get("PREDICTED_SRC", "/bot/PREDICTED.json"))
    dst = Path(os.environ.get("PREDICTED_DST", "/output/PREDICTED.json"))
    try:
        doc = copy_predicted(src, dst)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"copied PREDICTED.json for handle {doc['handle']} to {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
