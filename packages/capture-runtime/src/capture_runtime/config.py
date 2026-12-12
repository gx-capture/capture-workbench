"""Environment-backed runtime settings with loopback-only invariants."""

from __future__ import annotations

import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from capture_runtime.constants import CAPTURE_OLLAMA_BASE_MODEL, DEFAULT_OLLAMA_PROFILE_ID

_CHILD_PROCESS_ENVIRONMENT_ALLOWLIST = frozenset(
    {
        "APPDATA",
        # Locates the shared engine cache (or turns it off) for the OCR worker,
        # which keeps derived vertical-reader models there.
        "CAPTURE_ENGINE_CACHE_DIR",
        "COMSPEC",
        # Keep the non-secret CUDA toolkit locator for native workers while
        # continuing to exclude provider overrides and ambient credentials.
        "CUDA_PATH",
        "LOCALAPPDATA",
        "NUMBER_OF_PROCESSORS",
        "OS",
        "PATH",
        "PATHEXT",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "PROCESSOR_LEVEL",
        "PROCESSOR_REVISION",
        "PROGRAMDATA",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        # Python's getpass.getuser() reads it. PyTorch names its compile cache
        # with it when Transformers loads a model, and raises without it.
        "USERNAME",
        "USERPROFILE",
        "WINDIR",
    }
)


def sanitized_child_environment(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return only OS bootstrap variables safe for Capture-owned child processes."""

    source = os.environ if base is None else base
    return {
        key: value
        for key, value in source.items()
        if key.upper() in _CHILD_PROCESS_ENVIRONMENT_ALLOWLIST and value
    }


# PyTorch asks for the user name when a worker loads a model. A host that does
# not forward USERNAME, or forwards it empty, still has to name one. The Ollama
# installer keeps using sanitized_child_environment and must not receive this.
_WORKER_DEFAULT_USERNAME = "capture-runtime"


def worker_child_environment(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a sanitized worker environment that always has a user name."""

    environment = sanitized_child_environment(base)
    if not environment.get("USERNAME"):
        environment["USERNAME"] = _WORKER_DEFAULT_USERNAME
    # Only the local device-check harness opts in. Never forward ambient GPU settings.
    check = os.environ.get("CAPTURE_TEST_SPEECH_DEVICE_CHECK")
    if os.environ.get("CAPTURE_SMOKE_WORKER_MIRROR_OPT_IN") == "1" and check in {
        "observe",
        "hide-gpu",
    }:
        environment["CAPTURE_TEST_SPEECH_DEVICE_CHECK"] = check
    return environment


def _csv(value: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    if value is None:
        return default
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"invalid boolean value: {value!r}")


def _default_app_data(env: Mapping[str, str]) -> Path:
    local_app_data = env.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "CaptureWorkbench" / "runtime"
    return Path.cwd() / ".capture-workbench-runtime"


@dataclass(frozen=True, slots=True)
class OllamaRuntimeConfig:
    app_data_dir: Path
    pid_file: Path
    models_dir: Path
    base_model: str = CAPTURE_OLLAMA_BASE_MODEL
    profile_id: str = DEFAULT_OLLAMA_PROFILE_ID

    def process_environment(
        self, host_address: str, base: Mapping[str, str] | None = None
    ) -> dict[str, str]:
        result = sanitized_child_environment(base)
        result.update({"OLLAMA_HOST": host_address, "OLLAMA_MODELS": str(self.models_dir)})
        return result


@dataclass(frozen=True, slots=True)
class ExternalOllamaConfig:
    """Configuration for an Ollama endpoint owned by the host environment."""

    endpoint_url: str
    model: str
    api_key: str | None = None


@dataclass(frozen=True, slots=True)
class ExtractionRuntimeConfig:
    temp_dir: Path
    max_pdf_pages: int
    max_image_pixels: int
    ocr_render_scale: float
    max_audio_duration_ms: int
    speech_prefer_gpu: bool
    speech_recognition_allow_cpu_fallback: bool = True
    # "auto" runs tea-asr-1.1 on either device; an explicit choice also keeps its
    # checkpoint after a GPU fallback.
    speech_recognition_model: str = "auto"
    engine_resolution_timeout_seconds: float = 60.0
    # An idle speech recognition worker keeps its models loaded this long for
    # the next capture; 0 closes it after each capture.
    speech_worker_idle_seconds: float = 300.0
    # An idle OCR worker keeps its DirectML sessions (about 3 GB of GPU memory)
    # this long for the next capture; 0 starts a worker for each capture.
    ocr_worker_idle_seconds: float = 120.0
    # auto follows the NVIDIA driver; cuda or cpu forces that content.
    # A requirement without contents ignores it.
    speech_recognition_variant: str = "auto"
    require_speech_recognition_gpu: bool = False

    def for_speech(self, require_gpu: bool) -> ExtractionRuntimeConfig:
        if not require_gpu:
            return self
        return replace(
            self,
            speech_prefer_gpu=True,
            speech_recognition_allow_cpu_fallback=False,
            require_speech_recognition_gpu=True,
        )


def _external_ollama_endpoint(value: str) -> str:
    try:
        parsed = urlsplit(value)
    except ValueError as error:
        raise ValueError("CAPTURE_OLLAMA_ENDPOINT must be an absolute HTTP(S) URL") from error
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "CAPTURE_OLLAMA_ENDPOINT must be an HTTP(S) URL without credentials, path, "
            "query, or fragment"
        )
    try:
        _ = parsed.port
    except ValueError as error:
        raise ValueError("CAPTURE_OLLAMA_ENDPOINT must use a valid port") from error
    return value.rstrip("/")


def _external_ollama_model(value: str) -> str:
    model = value.strip()
    if not model or len(model) > 255 or any(character in model for character in "\r\n"):
        raise ValueError("CAPTURE_OLLAMA_MODEL must contain 1 to 255 characters")
    return model


def _external_ollama_api_key(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    api_key = value.strip()
    if len(api_key) > 4096 or any(character in api_key for character in "\r\n"):
        raise ValueError("CAPTURE_OLLAMA_API_KEY must contain at most 4096 characters")
    return api_key


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    host: str
    port: int
    api_token: str
    allowed_hosts: tuple[str, ...]
    allowed_origins: tuple[str, ...]
    enable_api_docs: bool
    app_data_dir: Path
    staging_root: Path
    retention_hours: int
    max_upload_bytes: int
    max_candidate_bytes: int
    extraction_provider: str
    structuring_provider: str
    extraction: ExtractionRuntimeConfig
    ollama: OllamaRuntimeConfig
    external_ollama: ExternalOllamaConfig | None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> RuntimeSettings:
        env = dict(os.environ if environ is None else environ)
        app_data_dir = Path(env.get("CAPTURE_APP_DATA_DIR") or _default_app_data(env))
        staging_root = app_data_dir / "jobs" / "staging"
        ollama_app_data = Path(env.get("CAPTURE_OLLAMA_APP_DATA") or app_data_dir / "ollama")
        host = env.get("CAPTURE_HOST", "127.0.0.1")
        if host != "127.0.0.1":
            raise ValueError("Capture Runtime may only bind 127.0.0.1")
        port = int(env.get("CAPTURE_PORT", "8766"))
        if not 1 <= port <= 65535:
            raise ValueError("CAPTURE_PORT must be between 1 and 65535")
        token = env.get("CAPTURE_API_TOKEN") or secrets.token_urlsafe(48)
        if len(token) < 32:
            raise ValueError("CAPTURE_API_TOKEN must contain at least 32 characters")
        allowed_hosts = _csv(env.get("CAPTURE_ALLOWED_HOSTS"), (f"127.0.0.1:{port}",))
        if not allowed_hosts:
            raise ValueError("CAPTURE_ALLOWED_HOSTS must not be empty")
        for authority in allowed_hosts:
            parsed_authority = urlsplit(f"//{authority}")
            if (
                parsed_authority.username is not None
                or parsed_authority.password is not None
                or parsed_authority.hostname != "127.0.0.1"
                or parsed_authority.port != port
                or parsed_authority.path not in {"", "/"}
            ):
                raise ValueError(
                    "CAPTURE_ALLOWED_HOSTS must contain only the exact "
                    "127.0.0.1:<CAPTURE_PORT> authority"
                )
        allowed_origins = _csv(env.get("CAPTURE_ALLOWED_ORIGINS"), ())
        provider = env.get("CAPTURE_STRUCTURING_PROVIDER", "ollama").strip().lower()
        if provider not in {"ollama", "external-ollama", "fake", "host"}:
            raise ValueError(
                "CAPTURE_STRUCTURING_PROVIDER must be ollama, external-ollama, fake, or host"
            )
        extraction_provider = env.get("CAPTURE_EXTRACTION_PROVIDER", "runtime").strip().lower()
        if extraction_provider not in {"runtime", "fake"}:
            raise ValueError("CAPTURE_EXTRACTION_PROVIDER must be runtime or fake")
        if "CAPTURE_OLLAMA_PROFILE_ID" in env:
            raise ValueError("CAPTURE_OLLAMA_PROFILE_ID is no longer supported; remove it")
        retention_hours = int(env.get("CAPTURE_RETENTION_HOURS", "24"))
        if retention_hours <= 0:
            raise ValueError("CAPTURE_RETENTION_HOURS must be positive")
        max_upload_bytes = int(env.get("CAPTURE_MAX_UPLOAD_BYTES", str(50 * 1024 * 1024)))
        if max_upload_bytes <= 0:
            raise ValueError("CAPTURE_MAX_UPLOAD_BYTES must be positive")
        max_candidate_bytes = int(env.get("CAPTURE_MAX_CANDIDATE_BYTES", str(8 * 1024 * 1024)))
        if max_candidate_bytes <= 0:
            raise ValueError("CAPTURE_MAX_CANDIDATE_BYTES must be positive")
        for retired, replacement in (
            ("CAPTURE_WHISPER_PREFER_GPU", "CAPTURE_SPEECH_PREFER_GPU"),
            (
                "CAPTURE_WHISPER_ALLOW_CPU_FALLBACK",
                "CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK",
            ),
        ):
            if retired in env:
                raise ValueError(f"{retired} is retired; use {replacement}")
        if "CAPTURE_WINDOWSML_DEVICE_ID" in env:
            raise ValueError(
                "CAPTURE_WINDOWSML_DEVICE_ID is retired; use worker-owned OCR selection"
            )
        if "CAPTURE_WINDOWSML_MODEL_DIR" in env:
            raise ValueError("CAPTURE_WINDOWSML_MODEL_DIR is no longer supported; remove it")
        max_pdf_pages = int(env.get("CAPTURE_MAX_PDF_PAGES", "200"))
        max_image_pixels = int(env.get("CAPTURE_MAX_IMAGE_PIXELS", "50000000"))
        ocr_render_scale = float(env.get("CAPTURE_OCR_RENDER_SCALE", "2"))
        max_audio_duration_ms = int(env.get("CAPTURE_MAX_AUDIO_DURATION_MS", "5400000"))
        engine_resolution_timeout_seconds = float(
            env.get("CAPTURE_ENGINE_RESOLUTION_TIMEOUT_SECONDS", "60")
        )
        if max_pdf_pages <= 0 or max_image_pixels <= 0 or max_audio_duration_ms <= 0:
            raise ValueError("Capture extraction limits must be positive")
        if not 0 < engine_resolution_timeout_seconds <= 300:
            raise ValueError("CAPTURE_ENGINE_RESOLUTION_TIMEOUT_SECONDS must be between 0 and 300")
        speech_worker_idle_seconds = float(env.get("CAPTURE_SPEECH_WORKER_IDLE_SECONDS", "300"))
        if not 0 <= speech_worker_idle_seconds <= 3600:
            raise ValueError("CAPTURE_SPEECH_WORKER_IDLE_SECONDS must be between 0 and 3600")
        ocr_worker_idle_seconds = float(env.get("CAPTURE_OCR_WORKER_IDLE_SECONDS", "120"))
        if not 0 <= ocr_worker_idle_seconds <= 3600:
            raise ValueError("CAPTURE_OCR_WORKER_IDLE_SECONDS must be between 0 and 3600")
        if not 1 <= ocr_render_scale <= 4:
            raise ValueError("CAPTURE_OCR_RENDER_SCALE must be between 1 and 4")

        extraction = ExtractionRuntimeConfig(
            temp_dir=Path(env.get("CAPTURE_EXTRACTION_TEMP_DIR") or app_data_dir / "temp"),
            max_pdf_pages=max_pdf_pages,
            max_image_pixels=max_image_pixels,
            ocr_render_scale=ocr_render_scale,
            max_audio_duration_ms=max_audio_duration_ms,
            # Prefer Nvidia CUDA when the bundled PyTorch runtime can
            # initialize it. Diagnostics retain the bounded CPU fallback;
            # source-lock production verification can explicitly fail closed.
            # GPU preference also applies to speaker diarization.
            speech_prefer_gpu=_bool(env.get("CAPTURE_SPEECH_PREFER_GPU"), True),
            speech_recognition_allow_cpu_fallback=_bool(
                env.get("CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK"), True
            ),
            speech_recognition_model=env.get("CAPTURE_SPEECH_RECOGNITION_MODEL", "auto"),
            engine_resolution_timeout_seconds=engine_resolution_timeout_seconds,
            speech_worker_idle_seconds=speech_worker_idle_seconds,
            ocr_worker_idle_seconds=ocr_worker_idle_seconds,
            speech_recognition_variant=env.get("CAPTURE_SPEECH_RECOGNITION_VARIANT", "auto"),
        )
        if extraction.speech_recognition_model not in {"auto", "tea-asr-1.1", "tea-asr-1.1-mini"}:
            raise ValueError(
                "CAPTURE_SPEECH_RECOGNITION_MODEL must be auto, tea-asr-1.1 or tea-asr-1.1-mini"
            )
        if extraction.speech_recognition_variant not in {"auto", "cuda", "cpu"}:
            raise ValueError("CAPTURE_SPEECH_RECOGNITION_VARIANT must be auto, cuda or cpu")

        external_ollama = None
        if provider == "external-ollama":
            endpoint = env.get("CAPTURE_OLLAMA_ENDPOINT", "").strip()
            if not endpoint:
                raise ValueError("CAPTURE_OLLAMA_ENDPOINT is required when using external-ollama")
            external_ollama = ExternalOllamaConfig(
                endpoint_url=_external_ollama_endpoint(endpoint),
                model=_external_ollama_model(
                    env.get("CAPTURE_OLLAMA_MODEL", CAPTURE_OLLAMA_BASE_MODEL)
                ),
                api_key=_external_ollama_api_key(env.get("CAPTURE_OLLAMA_API_KEY")),
            )

        ollama = OllamaRuntimeConfig(
            app_data_dir=ollama_app_data,
            pid_file=Path(
                env.get("CAPTURE_OLLAMA_PID_FILE") or ollama_app_data / "ollama.pid.json"
            ),
            models_dir=Path(env.get("CAPTURE_OLLAMA_MODELS_DIR") or ollama_app_data / "models"),
            base_model=env.get("CAPTURE_OLLAMA_MODEL", CAPTURE_OLLAMA_BASE_MODEL),
            profile_id=DEFAULT_OLLAMA_PROFILE_ID,
        )
        return cls(
            host=host,
            port=port,
            api_token=token,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
            enable_api_docs=_bool(env.get("CAPTURE_ENABLE_API_DOCS"), False),
            app_data_dir=app_data_dir,
            staging_root=staging_root,
            retention_hours=retention_hours,
            max_upload_bytes=max_upload_bytes,
            max_candidate_bytes=max_candidate_bytes,
            extraction_provider=extraction_provider,
            structuring_provider=provider,
            extraction=extraction,
            ollama=ollama,
            external_ollama=external_ollama,
        )
