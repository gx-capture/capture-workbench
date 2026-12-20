from __future__ import annotations

import importlib.util
import json
import shutil
import stat
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import ModuleType

import pytest

from tests.direct_model_fixtures import approved_source_lock, with_high_accuracy_speech

MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "model_source_lock.py"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("model_source_lock", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


model_source_lock = _load_module()


def test_approved_production_lock_is_canonical_model_enabled() -> None:
    source = (
        Path(__file__).resolve().parents[2] / "model-sources" / "release-model-source-lock.json"
    )
    lock = model_source_lock.load_source_lock(source, require_approved=False)
    assert lock["approval"]["status"] == "approved"
    assert lock["approval"]["blockers"] == []
    speech = lock["fixtures"][1]
    assert speech["expectedEngine"] == "speech-recognition"
    assert speech["expectedModel"] == "tea-asr-1.1"
    assert speech["expectedDevice"] == "cuda"
    assert len(speech["expectedNormalizedOutputSha256"]) == 64
    assert [item["requirementId"] for item in lock["requirements"]] == [
        "text-recognition",
        "speech-recognition",
        "speech-recognition-high-accuracy",
        "speaker-diarization",
        "vertical-japanese-reader",
    ]
    assert model_source_lock.release_mode(lock) == model_source_lock.MODEL_ENABLED_RELEASE_MODE


def test_production_lock_pins_every_file_the_speaker_worker_needs() -> None:
    from capture_runtime.diarization.infrastructure.speaker_diarization import (
        DIARIZATION_REQUIRED_FILES,
    )

    source = (
        Path(__file__).resolve().parents[2] / "model-sources" / "release-model-source-lock.json"
    )
    lock = model_source_lock.load_source_lock(source, require_approved=False)
    files = {
        item["path"]: item
        for item in model_source_lock.model_delivery(lock, "speaker-diarization")["files"]
    }

    assert {f"model/{name}" for name in DIARIZATION_REQUIRED_FILES} <= set(files)
    assert {item["kind"] for item in files.values()} == {"license", "notice", "source"}
    assert all(item["revision"] in item["url"] for item in files.values())
    assert all(item["spdx"] == "OpenMDW-1.1" for item in files.values())


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: next(
            item
            for item in payload["requirements"][0]["files"]
            if item["path"] == "provenance/text-recognition.json"
        ).update({"sha256": "0" * 64}),
        lambda payload: payload["fixtures"][0].update({"noticeSha256": "0" * 64}),
    ],
    ids=["provenance-sha", "fixture-notice"],
)
def test_source_lock_rejects_first_party_git_blob_drift(mutate) -> None:
    payload, _content = approved_source_lock()
    mutate(payload)

    with pytest.raises(
        model_source_lock.ModelSourceLockError,
        match="first-party Git blob",
    ):
        model_source_lock.validate_source_lock(payload)


def test_windows_autocrlf_checkout_preserves_canonical_source_lock(
    tmp_path: Path,
) -> None:
    git = shutil.which("git")
    assert git is not None
    workspace = Path(__file__).resolve().parents[4]
    attributes_source = workspace / ".gitattributes"
    lock_source = (
        Path(__file__).resolve().parents[2] / "model-sources" / "release-model-source-lock.json"
    )
    repository = tmp_path / "repository"
    attributes_target = repository / ".gitattributes"
    lock_relative = Path("packages/capture-runtime/model-sources/release-model-source-lock.json")
    lock_target = repository / lock_relative

    def run_git(*arguments: str) -> str:
        result = subprocess.run(
            [git, "-C", str(repository), *arguments],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    def remove_readonly(function, path, _error) -> None:
        Path(path).chmod(stat.S_IWRITE)
        function(path)

    repository.mkdir()
    run_git("init")
    run_git("config", "user.email", "checkout-test@example.invalid")
    run_git("config", "user.name", "Canonical Checkout Test")
    run_git("config", "core.autocrlf", "false")
    attributes_target.write_bytes(attributes_source.read_bytes())
    lock_target.parent.mkdir(parents=True)
    lock_target.write_bytes(lock_source.read_bytes())
    run_git("add", ".gitattributes", lock_relative.as_posix())
    run_git("commit", "-m", "test: seed canonical release metadata")

    attributes_target.unlink()
    lock_target.unlink()
    run_git("config", "core.autocrlf", "true")
    run_git("checkout", "--", ".gitattributes")
    run_git("checkout", "--", lock_relative.as_posix())

    checked_out = lock_target.read_bytes()
    assert b"\r" not in checked_out
    assert checked_out == model_source_lock.canonical_json_bytes(json.loads(checked_out))
    assert run_git("check-attr", "eol", "--", lock_relative.as_posix()).endswith(": eol: lf")

    classification = repository / "release-model-mode.json"
    subprocess.run(
        [
            sys.executable,
            str(MODULE_PATH),
            "classify",
            "--lock",
            str(lock_target),
            "--output",
            str(classification),
        ],
        check=True,
    )
    assert json.loads(classification.read_bytes()) == {"releaseMode": "model-enabled"}
    shutil.rmtree(repository, onexc=remove_readonly)


def test_approval_names_the_role_not_an_account() -> None:
    payload, _content = approved_source_lock()
    payload["approval"]["approvedBy"] = "EXAMPLE-PC\\someone"
    with pytest.raises(model_source_lock.ModelSourceLockError, match="must be the role"):
        model_source_lock.validate_source_lock(payload)


def test_nonempty_blocked_source_lock_fails_closed() -> None:
    payload, _content = approved_source_lock()
    payload["approval"] = {
        "approvedAt": None,
        "approvedBy": None,
        "blockers": ["Model sources are not approved."],
        "status": "blocked",
    }
    with pytest.raises(
        model_source_lock.ModelSourceLockError,
        match="only the private speech two-run freeze blocker",
    ):
        model_source_lock.validate_source_lock(payload)


def test_blocked_source_lock_rejects_additional_approval_blockers() -> None:
    payload, _content = approved_source_lock()
    payload["approval"] = {
        "approvedAt": None,
        "approvedBy": None,
        "blockers": [
            model_source_lock.PENDING_SPEECH_FREEZE_BLOCKER,
            "Unrelated approval blocker.",
        ],
        "status": "blocked",
    }
    with pytest.raises(
        model_source_lock.ModelSourceLockError,
        match="only the private speech two-run freeze blocker",
    ):
        model_source_lock.validate_source_lock(payload)


def test_approved_lock_generates_checksum_pinned_manifest_equivalent(
    tmp_path: Path,
) -> None:
    payload, _content = approved_source_lock()
    source = tmp_path / "lock.json"
    source.write_bytes(model_source_lock.canonical_json_bytes(payload))
    lock = model_source_lock.load_source_lock(source)
    delivery = model_source_lock.model_delivery(lock, "speech-recognition")
    assert delivery["entryCount"] == len(delivery["files"])
    assert delivery["extractedBytes"] == sum(item["bytes"] for item in delivery["files"])
    assert len(delivery["manifestSha256"]) == 64
    assert delivery["sourceLockSha256"] == model_source_lock.source_lock_sha256(lock)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda payload: payload["requirements"][0]["files"][1].update(
                {"path": "../escape.bin"}
            ),
            "must not escape",
        ),
        *[
            (
                lambda payload, unsafe_path=unsafe_path: payload["requirements"][0]["files"][
                    1
                ].update({"path": unsafe_path}),
                "Windows-unsafe",
            )
            for unsafe_path in (
                "model/NUL",
                "model/file.",
                "model/file ",
                "model/file:stream",
            )
        ],
        (
            lambda payload: payload["requirements"][0]["files"][1].update(
                {"path": "licenses/license.txt"}
            ),
            "file paths must be sorted and unique",
        ),
        (
            lambda payload: next(
                item
                for item in payload["requirements"][0]["files"]
                if item["path"] == "model/pipeline.json"
            )["derivation"].update({"inputs": ["model/missing.onnx"]}),
            "input is not locked",
        ),
        (
            lambda payload: next(
                item
                for item in payload["requirements"][0]["files"]
                if item["path"] == "model/pipeline.json"
            )["derivation"].update(
                {
                    "inputs": [
                        "model/det/inference.onnx",
                        "model/det/inference.onnx",
                    ]
                }
            ),
            "sorted and unique",
        ),
        (
            lambda payload: payload["requirements"][0].update({"entryPoint": "weights"}),
            "entryPoint",
        ),
        (
            lambda payload: payload["requirements"][0]["files"][0].update(
                {
                    "bytes": 4 * 1024**3 + 1,
                    "path": "model/det/inference.onnx",
                }
            ),
            "exceeds 4 GiB single-file limit",
        ),
        (
            lambda payload: payload["requirements"][0]["files"][1].update(
                {"url": "https://models.example.test/latest/model.bin"}
            ),
            "url must contain its revision",
        ),
        (
            lambda payload: payload["fixtures"][0].update({"expectedDevice": "cpu"}),
            "OCR fixture bytes/text/provenance",
        ),
        (
            lambda payload: payload["fixtures"][1].update({"expectedDevice": "dml"}),
            "model/device pair",
        ),
        (
            lambda payload: payload["fixtures"][1].update({"preferGpu": "true"}),
            "private speech GPU preference is invalid",
        ),
        (
            lambda payload: payload["fixtures"][1].update(
                {"expectedNormalizedOutputSha256": "pending"}
            ),
            "64 lowercase hexadecimal",
        ),
        (
            lambda payload: payload["fixtures"][0].update({"licenseBytes": 1024 * 1024 + 1}),
            "license bytes drifted",
        ),
        (
            lambda payload: payload["fixtures"][0].update(
                {"url": "https://fixtures.example.test/latest/ocr.png"}
            ),
            "Text recognition raw URL",
        ),
        (
            lambda payload: payload["fixtures"][0].update(
                {
                    "licenseUrl": "https://fixtures.example.test/main/license.txt",
                    "revision": "main",
                    "url": "https://fixtures.example.test/main/ocr.png",
                }
            ),
            "must bind the text recognition source commit",
        ),
        (
            lambda payload: payload["fixtures"][1].update({"id": payload["fixtures"][0]["id"]}),
            "private speech fixture identity",
        ),
        (
            lambda payload: payload.pop("requirements"),
            "fields must be",
        ),
        (
            lambda payload: payload.update({"requirements": None}),
            "requirements must be a list",
        ),
        (
            lambda payload: payload.update({"requirements": payload["requirements"][:1]}),
            "requirements must be ordered",
        ),
    ],
)
def test_source_lock_rejects_unsafe_or_incomplete_entries(
    mutate,
    message: str,
) -> None:
    payload, _content = approved_source_lock()
    candidate = deepcopy(payload)
    mutate(candidate)
    with pytest.raises(model_source_lock.ModelSourceLockError, match=message):
        model_source_lock.validate_source_lock(candidate)


def test_source_lock_requires_canonical_json(tmp_path: Path) -> None:
    payload, _content = approved_source_lock()
    source = tmp_path / "lock.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(model_source_lock.ModelSourceLockError, match="canonical"):
        model_source_lock.load_source_lock(source)


def test_source_lock_rejects_requirement_aggregate_above_eight_gib() -> None:
    payload, _content = approved_source_lock()
    candidate = deepcopy(payload)
    model = next(
        item
        for item in candidate["requirements"][1]["files"]
        if item["path"] == "model/aligner/model.safetensors"
    )
    model["bytes"] = model_source_lock.MAX_SINGLE_FILE_BYTES
    fallback = next(
        item
        for item in candidate["requirements"][1]["files"]
        if item["path"] == "model/fallback/model.safetensors"
    )
    fallback["bytes"] = model_source_lock.MAX_SINGLE_FILE_BYTES
    with pytest.raises(model_source_lock.ModelSourceLockError, match="aggregate 8 GiB"):
        model_source_lock.validate_source_lock(candidate)


def test_source_lock_rejects_release_aggregate_above_ten_gib() -> None:
    payload, _content = approved_source_lock()
    candidate = with_high_accuracy_speech(payload)
    model = next(
        item
        for item in candidate["requirements"][0]["files"]
        if item["path"] == "model/det/inference.onnx"
    )
    model["bytes"] = 4 * 1024**3
    with pytest.raises(model_source_lock.ModelSourceLockError, match="aggregate 10 GiB"):
        model_source_lock.validate_source_lock(candidate)


def _copied(payload: dict, path: str, *, source: str, target: str, notice: str) -> dict:
    """``payload`` with the locked file ``path`` also listed in another speech unit."""

    candidate = deepcopy(payload)
    units = {item["requirementId"]: item for item in candidate["requirements"]}
    entry = deepcopy(next(item for item in units[source]["files"] if item["path"] == path))
    entry["noticePath"] = notice
    units[target]["files"] = sorted([*units[target]["files"], entry], key=lambda item: item["path"])
    return candidate


def test_the_production_speech_units_each_hold_their_own_models() -> None:
    lock = model_source_lock.load_source_lock(
        Path(__file__).resolve().parents[2] / "model-sources" / "release-model-source-lock.json",
        require_approved=False,
    )

    def paths(requirement_id: str) -> set[str]:
        delivery = model_source_lock.model_delivery(lock, requirement_id)
        return {item["path"] for item in delivery["files"]}

    speech = paths("speech-recognition")
    high_accuracy = paths("speech-recognition-high-accuracy")
    high_accuracy_roots = ("model/primary/", "model/primary-architecture/")

    assert not any(path.startswith(high_accuracy_roots) for path in speech)
    assert all(
        path.startswith(high_accuracy_roots) for path in high_accuracy if path.startswith("model/")
    )
    # Each unit pins the licence its files cite.
    assert "licenses/LICENSE-Qwen3-ASR.txt" in speech & high_accuracy


@pytest.mark.parametrize(
    ("path", "source", "target", "notice", "message"),
    [
        (
            "model/primary/model.safetensors",
            "speech-recognition-high-accuracy",
            "speech-recognition",
            "licenses/NOTICE-fallback.md",
            "speech-recognition holds model files of another unit",
        ),
        (
            "model/fallback/model.safetensors",
            "speech-recognition",
            "speech-recognition-high-accuracy",
            "licenses/NOTICE-primary.md",
            "speech-recognition-high-accuracy holds model files of another unit",
        ),
    ],
    ids=["high-accuracy-in-the-pack", "mini-in-the-optional-unit"],
)
def test_source_lock_rejects_a_speech_model_in_the_wrong_unit(
    path: str, source: str, target: str, notice: str, message: str
) -> None:
    payload, _content = approved_source_lock()
    candidate = _copied(
        with_high_accuracy_speech(payload), path, source=source, target=target, notice=notice
    )

    with pytest.raises(model_source_lock.ModelSourceLockError, match=message):
        model_source_lock.validate_source_lock(candidate)


def test_source_lock_rejects_a_high_accuracy_unit_missing_a_model_file() -> None:
    payload, _content = approved_source_lock()
    candidate = with_high_accuracy_speech(payload)
    unit = candidate["requirements"][2]
    unit["files"] = [
        item for item in unit["files"] if item["path"] != "model/primary/tokenizer.json"
    ]

    with pytest.raises(
        model_source_lock.ModelSourceLockError, match="model/primary/tokenizer.json"
    ):
        model_source_lock.validate_source_lock(candidate)
