"""Source-only runtime and speech entry points for strict device checks."""

import os
import runpy
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "packages/capture-runtime/src"))
TEMP = Path(os.environ["TEMP"])


def record(event):
    with (TEMP / "speech-device-check.txt").open("a", encoding="ascii") as trace:
        print(event, file=trace)


def runtime():
    from capture_runtime.__main__ import main
    from capture_runtime.processing_error import SpeechGpuUnavailable
    from capture_runtime.provisioning.infrastructure import engine_catalog
    from capture_runtime.provisioning.infrastructure.engine_installation import (
        EngineInstallationManager,
    )
    from capture_runtime.speech.infrastructure.progressive_capture import (
        ProgressiveCaptureProcessor,
    )

    resolve = EngineInstallationManager.resolve_active_engine
    prepare = ProgressiveCaptureProcessor._prepare_speech

    async def resolve_engine(manager, requirement_id):
        engine = await resolve(manager, requirement_id)
        if engine and requirement_id == "speech-recognition":
            return replace(engine, executable=Path(__file__).resolve())
        return engine

    async def prepare_speech(processor, options):
        try:
            return await prepare(processor, options)
        except SpeechGpuUnavailable:
            # Preparation resolves the installed content before session dispatch.
            if (
                options.get("require_speech_recognition_gpu")
                and (await processor._resolve_engine()).content_id == "cpu"
            ):
                record("cpu-rejected-before-dispatch")
            raise

    with (
        patch.object(
            engine_catalog,
            "default_catalog_path",
            return_value=Path.cwd() / "capture-engine-catalog.json",
        ),
        patch.object(EngineInstallationManager, "resolve_active_engine", resolve_engine),
        patch.object(ProgressiveCaptureProcessor, "_prepare_speech", prepare_speech),
    ):
        main()


def worker():
    # Both Python launch paths have already sanitized the child environment.
    if (TEMP / "hide-speech-gpu").exists():
        os.environ["CUDA_VISIBLE_DEVICES"] = "-1"

    from capture_runtime.speech.infrastructure import speech_recognition as speech

    class ObservedAdapter(speech.TeaAsrAdapter):
        def transcribe(self, *args, **kwargs):
            record("session" if sys.argv[1:] == ["session"] else "one-shot")
            return super().transcribe(*args, **kwargs)

        def _recognition_device(self):
            import torch

            (TEMP / "speech.pid").write_text(str(os.getpid()), encoding="ascii")
            record(f"selection={torch.cuda.device_count()}")
            return super()._recognition_device()

        def _attempt(self, audio, device, *args, **kwargs):
            record(f"attempt={device}")
            return super()._attempt(audio, device, *args, **kwargs)

        def _report_stage(self, stage):
            if stage.endswith("gpu-fallback"):
                record("fallback")
            return super()._report_stage(stage)

    with patch.object(speech, "TeaAsrAdapter", ObservedAdapter):
        runpy.run_module("capture_runtime.workers.speech_recognition_main", run_name="__main__")


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        runtime()
    else:
        worker()
