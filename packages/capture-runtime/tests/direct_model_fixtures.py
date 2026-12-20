from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any


def approved_source_lock() -> tuple[dict[str, Any], dict[tuple[str, str], bytes]]:
    """Return a test-approved copy of the checked-in v2 model source lock.

    The two required units are kept, and the vertical reader with them: the OCR
    profile is derived from the reader's files. Tests of the speaker unit add their
    own; tests of the optional high-accuracy speech unit add the checked-in one
    with ``with_high_accuracy_speech``.
    """

    lock_path = (
        Path(__file__).resolve().parents[1] / "model-sources" / "release-model-source-lock.json"
    )
    payload: dict[str, Any] = json.loads(lock_path.read_text(encoding="utf-8"))
    payload = deepcopy(payload)
    payload["requirements"] = [
        requirement
        for requirement in payload["requirements"]
        if requirement["requirementId"]
        not in {"speaker-diarization", "speech-recognition-high-accuracy"}
    ]
    payload["approval"] = {
        "approvedAt": "2026-07-30T00:00:00Z",
        "approvedBy": "release-owner",
        "blockers": [],
        "status": "approved",
    }
    speech_fixture = payload["fixtures"][1]
    speech_fixture["expectedDevice"] = "cuda"
    speech_fixture["expectedModel"] = "tea-asr-1.1"
    speech_fixture["preferGpu"] = True
    speech_fixture["expectedNormalizedOutputSha256"] = "a" * 64
    return payload, {}


def with_high_accuracy_speech(payload: dict[str, Any]) -> dict[str, Any]:
    """``payload`` with the checked-in high-accuracy speech unit after speech recognition."""

    lock_path = (
        Path(__file__).resolve().parents[1] / "model-sources" / "release-model-source-lock.json"
    )
    checked_in = json.loads(lock_path.read_text(encoding="utf-8"))
    unit = next(
        item
        for item in checked_in["requirements"]
        if item["requirementId"] == "speech-recognition-high-accuracy"
    )
    payload = deepcopy(payload)
    requirements = payload["requirements"]
    requirements.insert(2, deepcopy(unit))
    return payload


def pending_source_lock() -> dict[str, Any]:
    """Return the one exact pending state permitted for private preflight."""

    payload, _content = approved_source_lock()
    payload["approval"] = {
        "approvedAt": None,
        "approvedBy": None,
        "blockers": [
            "Freeze private speech model/device pair and normalized output digest "
            "from two identical production runs."
        ],
        "status": "blocked",
    }
    speech_fixture = payload["fixtures"][1]
    speech_fixture["expectedDevice"] = None
    speech_fixture["expectedModel"] = None
    speech_fixture["expectedNormalizedOutputSha256"] = None
    return payload
