"""Choose a cuda or cpu content without importing torch.

The desktop launcher treats ``nvcuda.dll`` in ``%SystemRoot%\\System32`` as an
NVIDIA driver (``speech_gpu.rs``). This process uses that file check. It does not
decide again after install: the chosen content is written into ``active.json``.

``capture_runtime.config`` cannot import provisioning, so the environment
variable is validated there. This module only answers which content id a
fresh install would use, and which speech models that installed content can
run. The rule stays here because import-linter forbids provisioning from
importing the speech adapter, while capture and the requirement listing are
downstream and may import this module. Tests pass their own driver callable
into ``EngineInstallationManager`` and never call :func:`detect_nvidia_driver`
against this machine.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

from capture_runtime.constants import HIGH_ACCURACY_SPEECH_REQUIREMENT_ID


def detect_nvidia_driver(
    environ: Mapping[str, str] | None = None,
    *,
    platform_name: str | None = None,
) -> bool:
    """True when ``System32/nvcuda.dll`` is a file under ``SystemRoot``.

    Non-Windows, a missing ``SystemRoot``, or anything that is not a file
    counts as no driver. ``platform_name`` lets a test pretend to be Windows
    without reading this machine.
    """

    system = sys.platform if platform_name is None else platform_name
    if system != "win32":
        return False
    env = os.environ if environ is None else environ
    system_root = _system_root(env)
    if system_root is None:
        return False
    return (Path(system_root) / "System32" / "nvcuda.dll").is_file()


def content_id_for_variant(variant: str, *, driver_present: bool) -> str:
    """The content id a fresh install prefers.

    ``cuda`` and ``cpu`` are honored even when the driver disagrees. ``auto``
    is ``cuda`` only when a driver is present. Settings and
    ``EngineInstallationManager`` have already rejected any other variant.
    """

    if variant in {"cuda", "cpu"}:
        return variant
    return "cuda" if driver_present else "cpu"


def _system_root(environ: Mapping[str, str]) -> str | None:
    for key, value in environ.items():
        if key.upper() == "SYSTEMROOT" and value.strip():
            return value
    return None


# ``auto`` on a cpu content loads mini. TEA-ASR-1.1 is not in that pack.
_CPU_SPEECH_MODELS = frozenset({"auto", "tea-asr-1.1-mini"})
# The optional unit that holds TEA-ASR-1.1 for the cuda content (issue #274).
_HIGH_ACCURACY_MODEL = "tea-asr-1.1"
_HIGH_ACCURACY_UNIT = HIGH_ACCURACY_SPEECH_REQUIREMENT_ID


def speech_content_allows_model(
    content_id: str | None, model: str, *, high_accuracy_installed: bool
) -> bool:
    """Whether this installed content can run the model the worker would receive.

    ``cpu`` can run ``auto`` and ``tea-asr-1.1-mini``. ``cuda`` and a legacy
    engine with no content id run ``auto`` and mini, and ``tea-asr-1.1`` only
    when the high-accuracy unit is installed. An unknown content id is not
    treated as ``cuda``; callers leave that failure to the worker.
    """

    if content_id == "cpu":
        return model in _CPU_SPEECH_MODELS
    if content_id in {None, "cuda"}:
        return model != _HIGH_ACCURACY_MODEL or high_accuracy_installed
    return False


def speech_model_not_installed_message(
    content_id: str | None, model: str, *, high_accuracy_installed: bool
) -> str | None:
    """The host-facing sentence when the installed speech units lack ``model``.

    A model the installed units can run, and an unknown content, return None.
    """

    if content_id not in {None, "cuda", "cpu"} or speech_content_allows_model(
        content_id, model, high_accuracy_installed=high_accuracy_installed
    ):
        return None
    if content_id == "cpu":
        return (
            f"Speech recognition model {model} is not in the installed cpu content. "
            "Set CAPTURE_SPEECH_RECOGNITION_MODEL to auto or tea-asr-1.1-mini, "
            "or uninstall speech-recognition and install it with "
            "CAPTURE_SPEECH_RECOGNITION_VARIANT=cuda."
        )
    return (
        f"Speech recognition model {model} is in the optional {_HIGH_ACCURACY_UNIT} unit, "
        f"which is not installed. Install {_HIGH_ACCURACY_UNIT}, or set "
        "CAPTURE_SPEECH_RECOGNITION_MODEL to auto or tea-asr-1.1-mini."
    )


def installed_high_accuracy_models(engine_manager: object, content_id: str | None) -> Path | None:
    """The installed high-accuracy unit's model folder for a speech engine of ``content_id``.

    None on the cpu content, which never loads TEA-ASR-1.1, and when the unit is
    not installed or its files do not verify. A cold check hashes the files:
    call it off the event loop.
    """

    if content_id == "cpu":
        return None
    resolver = getattr(engine_manager, "active_model_unit", None)
    if not callable(resolver):
        return None
    unit = resolver(_HIGH_ACCURACY_UNIT)
    return None if unit is None else Path(unit)


__all__ = [
    "content_id_for_variant",
    "installed_high_accuracy_models",
    "detect_nvidia_driver",
    "speech_content_allows_model",
    "speech_model_not_installed_message",
]
