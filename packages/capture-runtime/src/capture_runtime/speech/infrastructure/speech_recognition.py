"""Local TEA-ASR recognition and Qwen forced alignment in the speech worker.

The loader and splitting/alignment algorithms follow the tested transcript-workbench
adapter. Heavy dependencies stay lazy and all pretrained paths are installed assets.
"""

from __future__ import annotations

import errno
import gc
import importlib.util
import itertools
import sys
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from copy import copy
from dataclasses import replace
from pathlib import Path
from typing import Any, NotRequired, TypedDict, Unpack, cast

from capture_runtime.processing_error import (
    CaptureProcessingError,
    SpeechGpuUnavailable,
    SpeechRecognitionMemoryExhausted,
)
from capture_runtime.speech.application.use_cases import DetectRepetitionLoop, expected_terms_prompt
from capture_runtime.speech.domain import (
    LOOP_MAX_PERIOD,
    LOOP_REPEATS,
    RepetitionLoopPolicy,
    SpeechTranscriptSegment,
    SpeechWord,
)
from capture_runtime.speech.domain.transcript.models import (
    ASR_CHUNK_SECONDS,
    CHUNK_CUT_MARGIN_SECONDS,
    MAX_UNFINISHED_CHUNKS,
    SENTENCE_ENDINGS,
    SpeechRecognitionResult,
    UnfinishedChunk,
)
from capture_runtime.speech.infrastructure.available_commit import available_commit_bytes
from capture_runtime.speech.infrastructure.digital_pauses import (
    SAMPLE_RATE,
    SpeechTimeline,
    shorten_digital_pauses,
)
from capture_runtime.speech.infrastructure.japanese_kanji import TABLE as JAPANESE_KANJI
from capture_runtime.speech.infrastructure.speech_level import (
    LEVEL_FILTER,
    can_raise_quiet_speech,
    raise_quiet_speech,
)
from capture_runtime.worker_probe import (
    EngineProbe,
    EngineRuntimeUnavailableError,
    labelled_files_digest,
)
from capture_runtime.worker_stage_policy import (
    os_error_number,
    sanitize_worker_stage,
    speech_model_load_stage,
    speech_output_stage,
    speech_stage,
)

MAX_CHUNK_MS = (ASR_CHUNK_SECONDS + CHUNK_CUT_MARGIN_SECONDS) * 1000
# A session worker keeps both models for its next window. Below this much free system
# commit it releases the other model before loading one. Measured for #515 with
# tea-asr-1.1 on CUDA, where Windows charges a worker's GPU memory to its commit: the
# aligner's 1.71 GiB of bf16 weights are committed once while the file opens and again on
# the GPU, and alignment adds about 0.5 GiB; reloading the recognizer beside the aligner
# took about 3.9 GiB more, its 3.85 GiB of weights included, and failed with Windows
# error 1455 when 3.2 GiB were free.
ALIGNER_LOAD_COMMIT_RESERVE_BYTES = 5 * 1024**3 // 2
RECOGNIZER_LOAD_COMMIT_RESERVE_BYTES = 9 * 1024**3 // 2
_MODEL_LOAD_COMMIT_RESERVE_BYTES = {
    "aligner": ALIGNER_LOAD_COMMIT_RESERVE_BYTES,
    "recognizer": RECOGNIZER_LOAD_COMMIT_RESERVE_BYTES,
}
# Windows errors that say an allocation could not be committed: not enough memory (8),
# out of memory (14), and the commit limit reached (1455, the paging file is too small).
_WINDOWS_MEMORY_ERRORS = frozenset({8, 14, 1455})
# After shortening, words on both sides of a longer pause are separate utterances.
MAX_PAUSE_IN_SENTENCE_MS = 5_000
RETRY_MIN_SECONDS = 5
# A generation whose last LOOP_REPEATS patterns of up to LOOP_MAX_PERIOD tokens are the
# same is stopped and treated as reaching the length limit. Greedy decoding that starts
# repeating keeps on until the limit: 0.7.1 generated one character 564 times (20 s) for
# a 25 s chunk before halving it. The parsed transcript already collapses a character
# repeated over 20 times, or a pattern repeated 20 times, to one, so stopping later than
# that changes when the chunk is halved, not what it reads.
LOOP_REPEATS = LOOP_REPEATS
LOOP_MAX_PERIOD = LOOP_MAX_PERIOD
ASR_KEY_MAPPING = {
    r"^thinker\.audio_tower\.proj1\.": "model.multi_modal_projector.linear_1.",
    r"^thinker\.audio_tower\.proj2\.": "model.multi_modal_projector.linear_2.",
    r"^thinker\.audio_tower\.": "model.audio_tower.",
    r"^thinker\.model\.": "model.language_model.",
}
CHECKPOINT_FILES = (
    "model.safetensors",
    "generation_config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "added_tokens.json",
)
ARCHITECTURE_FILES = (
    "config.json",
    "processor_config.json",
    "chat_template.jinja",
    "tokenizer.json",
    "tokenizer_config.json",
)
ALIGNER_FILES = (*ARCHITECTURE_FILES, "model.safetensors")
LOCAL_OPTIONS = {"local_files_only": True, "trust_remote_code": False}


class _CleanupError(RuntimeError):
    """Resource cleanup cannot authorize repeating successful inference."""


class _ProgressError(RuntimeError):
    """A caller's callback is outside the device failure boundary."""


def _cuda_failure_reason(error: BaseException) -> str | None:
    causes: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in causes:
        if isinstance(current, (InterruptedError, _CleanupError, _ProgressError)):
            return None
        if not isinstance(current, (RuntimeError, OSError)):
            return None
        message = str(current).lower()
        if any(
            phrase in message
            for phrase in (
                "unauthorized",
                "forbidden",
                "authentication",
                "access was denied",
                "local cache",
                "model files",
                "invalid input",
            )
        ):
            return None
        causes.append(current)
        current = current.__cause__
    for cause in causes:
        message = str(cause).lower()
        if type(cause).__name__ == "OutOfMemoryError" or (
            any(name in message for name in ("cuda", "cudnn", "cublas"))
            and any(phrase in message for phrase in ("out of memory", "memory allocation"))
        ):
            return "cuda_out_of_memory"
        if any(
            name in message for name in ("cublas", "cudnn", "cudart", "nvrtc", "nvcuda")
        ) and any(
            phrase in message
            for phrase in (
                "could not load",
                "cannot load",
                "failed to load",
                "unable to load",
                "not found",
                "missing",
                "dll load failed",
                "cannot be loaded",
                "undefined symbol",
            )
        ):
            return "cuda_library_error"
        if any(
            phrase in message
            for phrase in (
                "cuda driver version is insufficient",
                "cuda initialization",
                "cuda error: initialization error",
                "cuda_error_not_initialized",
                "cuda_error_insufficient_driver",
                "cuda_error_no_device",
                "cuda driver initialization failed",
                "found no nvidia driver",
                "no cuda gpus are available",
            )
        ):
            return "cuda_initialization_error"
    return None


def _clear_fallback_error(error: BaseException) -> None:
    pending, seen = [error], set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        pending.extend(
            item for item in (current.__cause__, current.__context__) if item is not None
        )
        current.__traceback__ = current.__cause__ = current.__context__ = None


def _out_of_memory(error: BaseException, torch: Any) -> bool:
    kinds = tuple(
        kind
        for kind in (
            getattr(torch, "OutOfMemoryError", None),
            getattr(torch.cuda, "OutOfMemoryError", None),
        )
        if isinstance(kind, type)
    )
    return bool(kinds) and isinstance(error, kinds)


class _LoopStop:
    """Stopping criterion for one generation: true once its tail repeats one pattern."""

    def __init__(self, policy: RepetitionLoopPolicy | None = None) -> None:
        self.tokens: list[int] = []
        self.stopped = False
        self._detector = DetectRepetitionLoop(policy)

    def __call__(self, input_ids: Any, *_args: Any, **_kwargs: Any) -> bool:
        self.tokens.append(int(input_ids[0, -1]))
        if self._detector.execute(self.tokens):
            self.stopped = True
            return True
        return False


class _Background:
    """A call on a daemon thread, so a cancelled capture's worker can still exit."""

    def __init__(self, call: Callable[[], Any]) -> None:
        self._result: Any = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, args=(call,), daemon=True)
        self._thread.start()

    def _run(self, call: Callable[[], Any]) -> None:
        try:
            self._result = call()
        except BaseException as error:
            self._error = error

    def result(self) -> Any:
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._result


def _memory_exhausted(error: BaseException) -> bool:
    """Whether a failure, or an error it was raised from, ran out of memory.

    An allocation that failed (``MemoryError``), a GPU out of memory, or an OSError
    whose number says memory could not be committed. A Rust library's OSError has
    its number only in its message; ``os_error_number`` reads it from there.
    """

    if _cuda_failure_reason(error) == "cuda_out_of_memory":
        return True
    current: BaseException | None = error
    for _ in range(4):
        if current is None:
            return False
        if isinstance(current, MemoryError) or any(
            kind.__name__ == "OutOfMemoryError" for kind in type(current).__mro__
        ):
            return True
        if isinstance(current, OSError) and _memory_os_error(current):
            return True
        current = current.__cause__
    return False


def _memory_os_error(error: OSError) -> bool:
    if error.errno == errno.ENOMEM:
        return True
    windows = sys.platform == "win32"
    # On Windows a number set as errno alone is a C library errno, not a Windows error.
    if windows and getattr(error, "winerror", None) is None and error.errno is not None:
        return False
    number = os_error_number(error)
    return number in _WINDOWS_MEMORY_ERRORS if windows else number == errno.ENOMEM


def _release(torch: Any, device: str) -> None:
    gc.collect()
    if device == "cuda":
        torch.cuda.empty_cache()


@contextmanager
def _cleanup_on_exit(cleanup: Callable[[], None]) -> Any:
    try:
        yield
    except BaseException:
        try:
            cleanup()
        except BaseException:
            pass
        raise
    else:
        try:
            cleanup()
        except Exception as error:
            raise _CleanupError("Speech model resource cleanup failed") from error


def _asr_dtype(requested: str, device: str, torch: Any) -> str:
    if device == "cpu" and requested == "float16":
        requested = "auto"
    if requested != "auto":
        return requested
    if device == "cuda":
        return "bfloat16" if torch.cuda.is_bf16_supported() else "float16"
    return "float32"


def _split_at_long_pauses(sentence: list[SpeechWord]) -> list[list[SpeechWord]]:
    """End a sentence at a pause that only shortening brought into one chunk.

    The recognizer often joins two utterances with a comma. Minutes apart they would be one
    row. Two windows could also group them differently, and then both publish the later one,
    because the middle of a sentence decides which window keeps it.
    """
    if len(sentence) == 1:
        return [sentence]
    pauses = [after.start_ms - before.end_ms for before, after in itertools.pairwise(sentence)]
    widest = max(pauses)
    length = max(word.end_ms for word in sentence) - sentence[0].start_ms
    if widest <= MAX_PAUSE_IN_SENTENCE_MS and length <= MAX_CHUNK_MS:
        return [sentence]
    cut = pauses.index(widest) + 1
    return [*_split_at_long_pauses(sentence[:cut]), *_split_at_long_pauses(sentence[cut:])]


def _rows(
    sentence: list[SpeechWord], audio: SpeechTimeline, *, keep_words: bool
) -> list[SpeechTranscriptSegment]:
    """The rows of one recognized sentence, in the time of the recording."""
    rows = []
    for words in _split_at_long_pauses(sentence) if audio.cuts else [sentence]:
        start_ms = words[0].start_ms
        end_ms = max(word.end_ms for word in words)
        if audio.cuts and start_ms == end_ms:
            # The split or the time map can leave a row without a length.
            start_ms = min(start_ms, audio.duration_ms - 1)
            end_ms = start_ms + 1
        text = "".join(word.text for word in words).strip()
        rows.append(
            SpeechTranscriptSegment(start_ms, end_ms, text, tuple(words) if keep_words else ())
        )
    return rows


def _quiet_point(audio: Any, left: int, right: int) -> int:
    """Quietest sample of the quietest 100 ms within audio[left:right]."""
    import numpy as np

    window = SAMPLE_RATE // 10
    magnitude = np.abs(audio[left:right])
    sums = np.convolve(magnitude, np.ones(window, dtype=np.float32), mode="valid")
    quiet = int(np.argmin(sums))
    return left + quiet + int(np.argmin(magnitude[quiet : quiet + window]))


def _aligner_language(language: str) -> str | None:
    """Return the language the forced aligner splits words by.

    For Japanese and Korean the aligner would import a tokenizer package the worker does not
    ship (nagisa, soynlp). Its default split, each kanji alone and other runs whole, is enough
    to time the segments.
    """
    return None if language in {"ja", "ko"} else language


def _split_audio(audio: Any) -> list[tuple[int, Any]]:
    """Qwen-ASR quiet-point splitter (Apache-2.0), without gaps or overlap."""
    limit = ASR_CHUNK_SECONDS * SAMPLE_RATE
    if len(audio) <= limit:
        return [(0, audio)]
    expand = CHUNK_CUT_MARGIN_SECONDS * SAMPLE_RATE
    chunks, start = [], 0
    while len(audio) - start > limit:
        cut = start + limit
        boundary = _quiet_point(audio, max(start, cut - expand), min(len(audio), cut + expand))
        boundary = min(max(boundary, start + 1), len(audio))
        chunks.append((start, audio[start:boundary]))
        start = boundary
    chunks.append((start, audio[start:]))
    return chunks


def _raised_chunks(audio: Any) -> tuple[Any, list[tuple[int, Any]]]:
    """The audio with quiet speech raised, and the chunks of it that both models hear.

    The chunks are cut where the audio was quiet before. Raising speech moves the quietest
    points, and a moved cut alone can cost a turn.
    """
    raised = raise_quiet_speech(audio)
    return raised, [
        (start, raised[start : start + len(chunk)]) for start, chunk in _split_audio(audio)
    ]


def _halve(audio: Any) -> list[tuple[int, Any]]:
    cut = _quiet_point(audio, len(audio) // 3, 2 * len(audio) // 3)
    return [(0, audio[:cut]), (cut, audio[cut:])]


def _aligned_pieces(text: str, tokens: list[str]) -> list[str]:
    """Reattach punctuation and spaces so aligned pieces reconstruct the transcript."""
    starts, position = [], 0
    for token in tokens:
        for index, char in enumerate(token):
            found = text.find(char, position)
            if found < 0:
                return tokens
            if index == 0:
                starts.append(found)
            position = found + 1
    if not starts:
        return []
    starts[0] = 0
    return [text[start:end] for start, end in zip(starts, [*starts[1:], len(text)], strict=True)]


def _load_asr(
    checkpoint: Path, architecture: Path, transformers: Any, dtype: Any
) -> tuple[Any, Any]:
    processor = transformers.AutoProcessor.from_pretrained(str(architecture), **LOCAL_OPTIONS)
    # AutoTokenizer rebuilds Qwen2 and loses TEA's private-marker deletion decoder.
    processor.tokenizer = transformers.PreTrainedTokenizerFast.from_pretrained(
        str(checkpoint), **LOCAL_OPTIONS
    )
    model = transformers.Qwen3ASRForConditionalGeneration.from_pretrained(
        str(checkpoint),
        config=transformers.AutoConfig.from_pretrained(str(architecture), **LOCAL_OPTIONS),
        key_mapping=ASR_KEY_MAPPING,
        dtype=dtype,
        **LOCAL_OPTIONS,
    )
    return processor, model


def decode_audio(source: Path, *, max_duration_ms: int, should_cancel: Callable[[], bool]) -> Any:
    import av
    import av.audio.resampler
    import numpy as np

    pieces, samples = [], 0
    resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    with av.open(str(source)) as container:
        stream = next((item for item in container.streams if item.type == "audio"), None)
        if stream is None:
            raise ValueError("Source has no audio stream.")
        for frame in itertools.chain(container.decode(stream), [None]):
            if should_cancel():
                raise InterruptedError("Speech recognition was cancelled.")
            for decoded in resampler.resample(cast(Any, frame)) or ():
                piece = decoded.to_ndarray().reshape(-1)
                samples += len(piece)
                if samples * 1000 > max_duration_ms * SAMPLE_RATE:
                    raise ValueError("Audio duration exceeds the configured limit.")
                pieces.append(piece)
    if not pieces:
        raise ValueError("Source has no audio samples.")
    return np.concatenate(pieces).astype(np.float32) / 32768.0


class _TranscriptionRequestOptions(TypedDict):
    language: str
    prompt: NotRequired[str]


class _DeviceOptions(TypedDict, total=False):
    require_gpu: bool
    allow_cpu_fallback: bool
    one_model_resident: bool
    available_commit: Callable[[], int | None]


class TeaAsrAdapter:
    """One checkpoint on CUDA when a GPU is available, otherwise on CPU.

    A classified CUDA failure retries that same checkpoint once on CPU. The
    speech recognition unit holds TEA-ASR-1.1-mini and the aligner; TEA-ASR-1.1
    is the optional high-accuracy unit, passed as ``high_accuracy_models_dir``
    (issue #274). Without a model choice the adapter runs TEA-ASR-1.1 when that
    unit is installed and mini otherwise; an explicit choice is independent of
    device, and TEA-ASR-1.1 without its unit fails before any load.

    A ``cpu`` content has no GPU build. It loads TEA-ASR-1.1-mini and reports
    device ``cpu``, and never uses the high-accuracy unit.
    """

    # The installed folders, and the model names provenance reports for them.
    primary_model = "primary"
    fallback_model = "fallback"
    primary_provenance_model = "tea-asr-1.1"
    fallback_provenance_model = "tea-asr-1.1-mini"

    def __init__(
        self,
        models_dir: Path,
        *,
        high_accuracy_models_dir: Path | None = None,
        model: str | None = None,
        content: str | None = None,
        prefer_gpu: bool,
        max_duration_ms: int,
        word_timestamps: bool = False,
        torch_module: Any = None,
        transformers_module: Any = None,
        decoder: Callable[..., Any] = decode_audio,
        stage_reporter: Callable[[str], None] | None = None,
        progress_reporter: Callable[[int, int], None] | None = None,
        **device_options: Unpack[_DeviceOptions],
    ) -> None:
        self.models_dir = models_dir.resolve()
        # None and "cuda" are today's pack. "cpu" is the CPU content. Anything
        # else must fail closed: guessing from a missing primary/ would hide a
        # truncated CUDA install.
        if content not in {None, "cuda", "cpu"}:
            raise ValueError("Speech recognition content is invalid")
        self.content = content
        # The cpu content never loads TEA-ASR-1.1, so it ignores the unit's folder.
        self.high_accuracy_models_dir = (
            None
            if high_accuracy_models_dir is None or content == "cpu"
            else high_accuracy_models_dir.resolve()
        )
        # A model chosen by its provenance name runs on either device, also after a
        # GPU fallback; None picks TEA-ASR-1.1 when its unit is installed, else mini.
        if model not in {None, self.primary_provenance_model, self.fallback_provenance_model}:
            raise ValueError("Speech recognition model is invalid")
        self.chosen_model = model
        self.require_gpu = device_options.get("require_gpu", False)
        self._reject_uninstalled_model()
        self.prefer_gpu = self.require_gpu or prefer_gpu
        self.allow_cpu_fallback = (
            device_options.get("allow_cpu_fallback", True) and not self.require_gpu
        )
        self.max_duration_ms, self.word_timestamps = max_duration_ms, word_timestamps
        # A worker that transcribes once and exits keeps one model at a time. On
        # Windows the GPU memory a worker holds also counts against its commit
        # charge, and loading the aligner beside the recognizer raised that peak by
        # about 1.8 GiB, enough to reach the commit limit (Windows error 1455, #515).
        # A session worker keeps both models for its next window instead, unless the
        # system's free commit before a load is below that model's reserve.
        self.one_model_resident = device_options.get("one_model_resident", False)
        self._available_commit = device_options.get("available_commit", available_commit_bytes)
        # The default spoken language. TEA-ASR is a Taiwan Mandarin model; its card recommends
        # forcing Chinese, which also keeps dense Chinese-English code-switching from being
        # translated into English. A capture can name another language per call.
        self.language = "zh"
        self._torch, self._transformers = torch_module, transformers_module
        self._decoder, self._stage_reporter = decoder, stage_reporter
        self._progress_reporter = progress_reporter
        # Model digests by model folder. Hashing about 6 GB took 5-7 s after the
        # first capture's alignment, so it runs beside the model load instead.
        self._digests: dict[str, _Background] = {}
        # Loaded models by role, kept for the worker's next window: a streaming
        # capture transcribes 120 s windows, and 0.7.1 reloaded both models for
        # each (about 10 s a window).
        self._models: dict[str, tuple[tuple[str, str, str], Any, Any]] = {}

    def requiring_gpu(self) -> TeaAsrAdapter:
        """Isolate the in-process capture from the adapter's settings and model caches."""
        adapter = copy(self)
        adapter.require_gpu = adapter.prefer_gpu = True
        adapter.allow_cpu_fallback = False
        # A cpu content cannot use a GPU: fail before any model is loaded on the CPU.
        adapter._reject_uninstalled_model()
        adapter._models = {}
        adapter._digests = {}
        return adapter

    def _resident(
        self,
        role: str,
        key: tuple[str, str, str],
        load: Callable[[], tuple[Any, Any]],
        device: str,
        torch: Any,
    ) -> tuple[Any, Any]:
        """Load a model once per worker; drop the other one if both do not fit on the GPU.

        With ``one_model_resident`` the other one is dropped before every load;
        otherwise when the system's free commit is low (see ``_commit_is_low``).
        """

        cached = self._models.get(role)
        if cached is not None and cached[0] == key:
            return cached[1], cached[2]
        # A model of this role loaded for another key must not stay alive during the load.
        cached = None
        self._models.pop(role, None)
        if self._models and (self.one_model_resident or self._commit_is_low(role)):
            self._models.clear()
            _release(torch, device)
        try:
            processor, model = load()
        except Exception as error:
            # A required GPU still allows this: both models stay on CUDA.
            if device != "cuda" or not self._models or not _out_of_memory(error, torch):
                raise
            self._models.clear()
            _release(torch, device)
            processor, model = load()
        self._models[role] = (key, processor, model)
        return processor, model

    def _commit_is_low(self, role: str) -> bool:
        """Whether the system's free commit is below what loading ``role`` needs beside another.

        Where it is not read, both models stay as before.
        """

        available = self._available_commit()
        return available is not None and available < _MODEL_LOAD_COMMIT_RESERVE_BYTES[role]

    def _reject_uninstalled_model(self) -> None:
        """TEA-ASR-1.1 chosen without its unit, or on a cpu content. Do not substitute mini."""

        if self.require_gpu and self.content == "cpu":
            raise SpeechGpuUnavailable()
        if (
            self.chosen_model == self.primary_provenance_model
            and self.high_accuracy_models_dir is None
        ):
            raise EngineRuntimeUnavailableError("model not installed")

    def _selection(self) -> tuple[str, str]:
        """The chosen model folder and provenance name, independent of device."""

        if self.content == "cpu":
            return self.fallback_model, self.fallback_provenance_model
        identity = self.chosen_model or (
            self.primary_provenance_model
            if self.high_accuracy_models_dir is not None
            else self.fallback_provenance_model
        )
        if identity == self.primary_provenance_model:
            return self.primary_model, identity
        return self.fallback_model, identity

    def _model_root(self, selected: str) -> Path:
        """Where the selected checkpoint and its architecture folder are installed."""

        if selected == self.primary_model and self.high_accuracy_models_dir is not None:
            return self.high_accuracy_models_dir
        return self.models_dir

    def _model_digest(self, selected: str) -> str:
        # Labelled by the folder names alone, so the digest of TEA-ASR-1.1 is the same
        # as when it was installed beside mini in one folder.
        root = self._model_root(selected)
        files = [
            (path.relative_to(base).as_posix(), path)
            for base, folders in (
                (root, (selected, f"{selected}-architecture")),
                (self.models_dir, ("aligner",)),
            )
            for folder in folders
            for path in (base / folder).rglob("*")
            if path.is_file()
        ]
        return labelled_files_digest(sorted(files))

    def _report_stage(self, stage: str) -> None:
        safe = sanitize_worker_stage(stage)
        if safe is not None and self._stage_reporter is not None:
            self._stage_reporter(safe)

    def _progress(self, position: int, total: int) -> None:
        if self._progress_reporter is not None:
            try:
                self._progress_reporter(position, total)
            except InterruptedError:
                raise
            except Exception as error:
                raise _ProgressError("Speech progress callback failed") from error

    def probe(self) -> EngineProbe:
        code_ready = (self._torch is not None and self._transformers is not None) or all(
            importlib.util.find_spec(name) is not None
            for name in ("torch", "transformers", "numpy", "librosa", "av")
        )
        # Every content runs mini and the aligner. TEA-ASR-1.1 is checked only
        # where its unit was passed: it is optional.
        required = [
            (self.models_dir, self.fallback_model, CHECKPOINT_FILES),
            (self.models_dir, f"{self.fallback_model}-architecture", ARCHITECTURE_FILES),
            (self.models_dir, "aligner", ALIGNER_FILES),
        ]
        if self.high_accuracy_models_dir is not None:
            required += [
                (self.high_accuracy_models_dir, self.primary_model, CHECKPOINT_FILES),
                (
                    self.high_accuracy_models_dir,
                    f"{self.primary_model}-architecture",
                    ARCHITECTURE_FILES,
                ),
            ]
        missing = [
            f"{folder}/{name}"
            for root, folder, names in required
            for name in names
            if not (root / folder / name).is_file()
        ]
        code_detail = None if code_ready else "Missing speech recognition runtime dependencies."
        if code_ready and not can_raise_quiet_speech():
            code_ready = False
            code_detail = f"PyAV's FFmpeg lacks the {LEVEL_FILTER} filter."
        assets_detail = (
            "Missing local speech model assets: " + ", ".join(missing) if missing else None
        )
        detail = (
            code_detail or assets_detail or "TEA recognizers and Qwen aligner are locally ready."
        )
        return EngineProbe(
            code_ready and not missing,
            code_ready,
            not missing,
            detail,
            code_detail=code_detail,
            assets_detail=assets_detail,
        )

    def _dependencies(self) -> tuple[Any, Any]:
        if self._torch is None:
            import torch

            self._torch = torch
        if self._transformers is None:
            import transformers

            self._transformers = transformers
        return self._torch, self._transformers

    def cuda_available(self) -> bool:
        torch, _ = self._dependencies()
        return bool(torch.cuda.is_available())

    def transcribe(
        self,
        source_path: Path,
        *,
        should_cancel: Callable[[], bool],
        language: str | None = None,
        expected_terms: list[str] | None = None,
    ) -> SpeechRecognitionResult:
        """Transcribe ``source_path``; ``language`` is the spoken language (default Chinese)."""
        started = time.perf_counter()
        request_options: _TranscriptionRequestOptions = {"language": language or self.language}
        if expected_terms:
            request_options["prompt"] = expected_terms_prompt(expected_terms)
        callback_error: BaseException | None = None
        try:
            result = self._transcribe(
                source_path,
                should_cancel=should_cancel,
                **request_options,
            )
            return replace(result, elapsed_ms=round((time.perf_counter() - started) * 1000))
        except _ProgressError as error:
            callback_error = error.__cause__
        except CaptureProcessingError:
            raise
        except Exception as error:
            if not _memory_exhausted(error):
                raise
            raise SpeechRecognitionMemoryExhausted() from error
        # Preserve the callback's original exception without exposing our retry marker.
        assert callback_error is not None
        raise callback_error

    def _can_retry_on_cpu(self, error: Exception) -> bool:
        if _cuda_failure_reason(error) is None:
            return False
        if self.require_gpu:
            raise SpeechGpuUnavailable() from error
        return self.allow_cpu_fallback

    def _recognition_device(self) -> str:
        if self.content == "cpu" or not self.prefer_gpu:
            return "cpu"
        try:
            if self.cuda_available():
                return "cuda"
        except Exception as error:
            if not self._can_retry_on_cpu(error):
                raise
            _clear_fallback_error(error)
        if self.require_gpu:
            raise SpeechGpuUnavailable()
        if not self.allow_cpu_fallback:
            raise EngineRuntimeUnavailableError("Speech recognition CUDA device is unavailable.")
        return "cpu"

    def _transcribe(
        self,
        source_path: Path,
        *,
        should_cancel: Callable[[], bool],
        **request_options: Unpack[_TranscriptionRequestOptions],
    ) -> SpeechRecognitionResult:
        self._reject_uninstalled_model()
        self._report_stage(speech_stage("assets-probe-start"))
        probe = self.probe()
        if not probe.ready:
            raise EngineRuntimeUnavailableError(probe.detail)
        self._report_stage(speech_stage("assets-probe-complete"))
        if should_cancel():
            raise InterruptedError("Speech recognition was cancelled.")
        torch, transformers = self._dependencies()
        audio = self._decoder(
            source_path, max_duration_ms=self.max_duration_ms, should_cancel=should_cancel
        )
        if len(audio) * 1000 > self.max_duration_ms * SAMPLE_RATE:
            raise ValueError("Audio duration exceeds the configured limit.")
        recording = shorten_digital_pauses(audio)
        del audio
        self._report_stage(speech_stage("device-probe-start"))
        device = self._recognition_device()
        warning = None
        self._report_stage(speech_stage("device-probe-complete"))
        if recording.silent:
            return self._silent_result(recording.duration_ms, device, should_cancel)
        raised, chunks = _raised_chunks(recording.samples)
        recording = recording._replace(samples=raised)
        if device == "cuda":
            try:
                return self._attempt(
                    recording,
                    chunks,
                    device,
                    torch,
                    transformers,
                    should_cancel,
                    **request_options,
                )
            except Exception as error:
                if not self._can_retry_on_cpu(error):
                    raise
                warning = f"Speech recognition GPU fallback: {type(error).__name__}"
                _clear_fallback_error(error)
                self._models.clear()
                try:
                    _release(torch, device)
                except BaseException:
                    raise error from None
            self._report_stage(speech_stage("gpu-fallback"))
        result = self._attempt(
            recording,
            chunks,
            "cpu",
            torch,
            transformers,
            should_cancel,
            **request_options,
        )
        return replace(result, device_warning=warning)

    def _silent_result(
        self, duration_ms: int, device: str, should_cancel: Callable[[], bool]
    ) -> SpeechRecognitionResult:
        if should_cancel():
            raise InterruptedError("Speech recognition was cancelled.")
        selected, identity = self._selection()
        digest = self._read_digest(selected, self._digest_job(selected))
        if should_cancel():
            raise InterruptedError("Speech recognition was cancelled.")
        self._report_stage(speech_output_stage(False))
        self._progress(duration_ms, duration_ms)
        return SpeechRecognitionResult((), duration_ms, device, identity, digest, silent=True)

    def _digest_job(self, selected: str) -> _Background:
        if selected not in self._digests:
            self._digests[selected] = _Background(lambda: self._model_digest(selected))
        return self._digests[selected]

    def _read_digest(self, selected: str, job: _Background) -> str:
        try:
            return cast(str, job.result())
        except BaseException:
            self._digests.pop(selected, None)
            raise

    def _attempt(
        self,
        audio: SpeechTimeline,
        chunks: list[tuple[int, Any]],
        device: str,
        torch: Any,
        transformers: Any,
        should_cancel: Callable[[], bool],
        **request_options: Unpack[_TranscriptionRequestOptions],
    ) -> SpeechRecognitionResult:
        processor = aligner = model = inputs = output = generated = None

        def cleanup() -> None:
            nonlocal processor, aligner, model, inputs, output, generated
            processor = aligner = model = inputs = output = generated = None
            _release(torch, device)

        def check_cancel(*_args: Any, **_kwargs: Any) -> bool:
            if should_cancel():
                raise InterruptedError("Speech recognition was cancelled.")
            return False

        with _cleanup_on_exit(cleanup):
            stage_ms: dict[str, int] = {}
            selected, identity = self._selection()
            dtype = getattr(torch, _asr_dtype("auto", device, torch))
            duration_ms = audio.duration_ms
            check_cancel()
            digest_job = self._digest_job(selected)
            self._report_stage(speech_model_load_stage(device, "start"))
            started = time.perf_counter()

            def load_recognizer() -> tuple[Any, Any]:
                loaded_processor, loaded = _load_asr(
                    self._model_root(selected) / selected,
                    self._model_root(selected) / f"{selected}-architecture",
                    transformers,
                    dtype,
                )
                loaded.to(torch.device(device))
                return loaded_processor, loaded

            try:
                processor, model = self._resident(
                    "recognizer", (selected, device, str(dtype)), load_recognizer, device, torch
                )
            except Exception as error:
                self._report_stage(speech_model_load_stage(device, "failed", error))
                raise
            stage_ms["modelLoad"] = round((time.perf_counter() - started) * 1000)
            self._report_stage(speech_model_load_stage(device, "complete"))
            started = time.perf_counter()
            pending, pieces, unfinished = chunks[::-1], [], []
            self._report_stage(speech_stage("transcription-call-start"))
            while pending:
                check_cancel()
                start, chunk = pending.pop()
                request = chunk
                if len(chunk) < SAMPLE_RATE // 2:
                    import numpy as np

                    request = np.pad(chunk, (0, SAMPLE_RATE // 2 - len(chunk)))
                inputs = processor.apply_transcription_request(audio=request, **request_options).to(
                    torch.device(device), dtype
                )
                limit = int(len(request) / SAMPLE_RATE * 20) + 64
                loop = _LoopStop()
                with torch.inference_mode():
                    output = model.generate(
                        **inputs,
                        do_sample=False,
                        max_new_tokens=limit,
                        stopping_criteria=transformers.StoppingCriteriaList([check_cancel, loop]),
                    )
                check_cancel()
                generated = output[:, inputs["input_ids"].shape[1] :]
                if generated.shape[1] >= limit or loop.stopped:
                    if len(chunk) >= 2 * RETRY_MIN_SECONDS * SAMPLE_RATE:
                        pending.extend(
                            [(start + offset, half) for offset, half in _halve(chunk)][::-1]
                        )
                        continue
                    unfinished.append(
                        UnfinishedChunk(
                            loop.stopped,
                            audio.milliseconds(start),
                            audio.milliseconds(start + len(chunk), end=True),
                        )
                    )
                pieces.append(
                    (start, chunk, processor.decode(generated, return_format="parsed")[0])
                )
                done_seconds = audio.original(start + len(chunk), end=True) / SAMPLE_RATE
                self._progress(round(done_seconds * 500), duration_ms)
            stage_ms["transcription"] = round((time.perf_counter() - started) * 1000)
            self._report_stage(speech_stage("transcription-call-complete"))
            # Release this window's inputs and token tensor before alignment. The
            # recognizer stays loaded unless the aligner needs its GPU memory or the
            # adapter keeps one model at a time.
            try:
                cleanup()
            except Exception as error:
                raise _CleanupError("Speech model resource cleanup failed") from error
            check_cancel()
            started = time.perf_counter()
            aligner_dir = str(self.models_dir / "aligner")

            def load_aligner() -> tuple[Any, Any]:
                loaded_processor = transformers.AutoProcessor.from_pretrained(
                    aligner_dir, **LOCAL_OPTIONS
                )
                loaded = transformers.Qwen3ASRForTokenClassification.from_pretrained(
                    aligner_dir, dtype=dtype, **LOCAL_OPTIONS
                )
                loaded.to(torch.device(device))
                return loaded_processor, loaded

            aligner, model = self._resident(
                "aligner", ("aligner", device, str(dtype)), load_aligner, device, torch
            )
            stage_ms["alignerLoad"] = round((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            segments: list[SpeechTranscriptSegment] = []
            self._report_stage(speech_stage("transcription-iteration-start"))
            for start, chunk, result in pieces:
                check_cancel()
                text = result["transcription"].strip()
                if not text:
                    continue
                if request_options["language"] == "ja":
                    # TEA-ASR learned Taiwan Mandarin and keeps many kanji in their old forms
                    # (會議 for 会議); align the Japanese forms so the words carry them too.
                    text = text.translate(JAPANESE_KANJI)
                offset, chunk_end = start / SAMPLE_RATE, (start + len(chunk)) / SAMPLE_RATE
                inputs, word_lists = aligner.prepare_forced_aligner_inputs(
                    audio=chunk,
                    transcript=text,
                    language=_aligner_language(request_options["language"]),
                )
                inputs = inputs.to(torch.device(device), dtype)
                with torch.inference_mode():
                    output = model(**inputs)
                check_cancel()
                items = aligner.decode_forced_alignment(
                    logits=output.logits,
                    input_ids=inputs["input_ids"],
                    word_lists=word_lists,
                    timestamp_token_id=model.config.timestamp_token_id,
                )[0]
                if not items:
                    raise ValueError("Speech recognition returned speech without word timestamps.")
                aligned = _aligned_pieces(text, [item["text"] for item in items])
                sentence: list[SpeechWord] = []
                for index, (item, piece) in enumerate(zip(items, aligned, strict=True)):
                    begin = offset + item["start_time"]
                    end = offset + item["end_time"]
                    sentence.append(SpeechWord(*audio.word_times(begin, end, chunk_end), piece))
                    if piece.rstrip().endswith(SENTENCE_ENDINGS) or index == len(items) - 1:
                        segments.extend(_rows(sentence, audio, keep_words=self.word_timestamps))
                        sentence = []
                done_seconds = audio.original(start + len(chunk), end=True) / SAMPLE_RATE
                self._progress(round(duration_ms / 2 + done_seconds * 500), duration_ms)
            stage_ms["alignment"] = round((time.perf_counter() - started) * 1000)
            check_cancel()
            self._report_stage(speech_output_stage(bool(segments)))
            digest = self._read_digest(selected, digest_job)
            return SpeechRecognitionResult(
                tuple(segments),
                duration_ms,
                device,
                identity,
                digest,
                stage_ms=stage_ms,
                unfinished_chunks=tuple(unfinished[:MAX_UNFINISHED_CHUNKS]),
            )
