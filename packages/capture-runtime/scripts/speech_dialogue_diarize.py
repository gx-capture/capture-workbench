"""Diarize each mixed dialogue the way the diarization worker does.

Run it with the diarization environment. It calls the worker's own run
function with the options a capture sends (prefer the GPU, fall back to the
CPU, the runtime's default duration limit), so the device is the one that
environment gives a capture. The worker payloads are written to one JSON file
that the dialogue benchmark reads and checks with the runtime's result parser.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# The runtime's default CAPTURE_MAX_AUDIO_DURATION_MS.
MAX_AUDIO_DURATION_MS = 5_400_000


def diarize_dialogues(audio_dir: Path, model_dir: Path) -> dict[str, Any]:
    with contextlib.redirect_stderr(io.StringIO()):
        from capture_runtime.diarization.infrastructure.speaker_diarization import (
            DIARIZATION_REQUIREMENT_ID,
        )
        from capture_runtime.workers import diarization_main

    index = json.loads((audio_dir / "audio-index.json").read_text(encoding="utf-8-sig"))
    if index.get("kind") != "dialogue":
        raise ValueError("The audio directory does not hold mixed dialogues.")
    results = {}
    for row in index["dialogues"]:
        request = SimpleNamespace(
            payload={
                "requirementId": DIARIZATION_REQUIREMENT_ID,
                "artifactVersion": "benchmark",
                "modelPath": str(model_dir.resolve()),
                "sourcePath": str((audio_dir / row["mix"]).resolve()),
                "mediaType": "audio/wav",
                "options": {
                    "maxDurationMs": MAX_AUDIO_DURATION_MS,
                    "preferGpu": True,
                    "allowCpuFallback": True,
                },
            }
        )
        # The worker reports its stages on stderr; the payload is what the runtime reads.
        with contextlib.redirect_stderr(io.StringIO()):
            results[row["id"]] = diarization_main._run(request, threading.Event())
    return {"manifestSha256": index["manifestSha256"], "dialogues": results}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--audio-dir", required=True, type=Path)
    parser.add_argument("--model-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.exit(1, "The diarization output already exists. Choose a new path.\n")
    report = diarize_dialogues(args.audio_dir, args.model_dir)
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        output.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
