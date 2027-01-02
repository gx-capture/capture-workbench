from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import pytest

import capture_runtime.workers.speech_recognition_main as speech_main
from capture_runtime.clock import SystemClock
from capture_runtime.contracts import (
    CaptureEngine,
    CaptureEventType,
    CaptureSource,
    RawCaptureSegment,
    TimeLocator,
)
from capture_runtime.processing_error import SpeechGpuUnavailable
from capture_runtime.speech.domain.transcript.models import SpeechProvenance
from capture_runtime.speech.domain.window.models import SealedSegment
from capture_runtime.speech.infrastructure.progressive_audio import (
    DecodedAudioWindow,
    ProgressiveAudioSession,
    ProgressiveSessionEvent,
    SessionEventKind,
)
from capture_runtime.speech.infrastructure.progressive_capture import _ProgressiveState
from capture_runtime.speech.infrastructure.progressive_capture_event import (
    ProgressiveCaptureEvent,
    checkpoint_event,
    completion_event,
    segment_event,
)
from capture_runtime.speech.infrastructure.progressive_speech import (
    ProgressiveSpeechWorkerBackend,
    SpeechRecognitionWindowTranscriber,
)
from capture_runtime.speech.infrastructure.speech_recognition import TeaAsrAdapter
from capture_runtime.speech.infrastructure.speech_session import (
    MAX_SESSION_FRAME_PAYLOAD,
    SessionFrameDecoder,
    SessionFrameType,
    SpeechSessionBackend,
    SpeechSessionProtocol,
    SpeechSessionProtocolError,
    encode_audio_input,
    encode_control,
    encode_credit,
)
from tests.speech_model_fakes import AUDIO, FakeModels, adapter, model_tree


class FakeBackend:
    def __init__(self) -> None:
        self.started: dict[str, Any] | None = None
        self.windows: list[DecodedAudioWindow] = []
        self.cancelled = False

    def start(self, metadata: dict[str, Any]) -> None:
        self.started = metadata

    def input(self, window: DecodedAudioWindow) -> list[ProgressiveSessionEvent]:
        self.windows.append(window)
        return []

    def finish(self) -> list[ProgressiveSessionEvent]:
        return [ProgressiveSessionEvent(SessionEventKind.COMPLETED)]

    def cancel(self) -> None:
        self.cancelled = True


def _start(session_id: str = "session-1", *, version: str = "3", **extra: Any) -> bytes:
    return encode_control(
        SessionFrameType.START,
        {
            **extra,
            "protocolVersion": version,
            "sessionId": session_id,
            "sampleRate": 16_000,
            "channels": 1,
            "windowMs": 120_000,
            "overlapMs": 30_000,
            "source": {
                "sha256": "a" * 64,
                "fileName": "sample.wav",
                "mediaType": "audio/wav",
                "bytes": 1_000,
            },
        },
    )


def test_session_protocol_requires_credit_and_accepts_fragmented_binary_input() -> None:
    backend = FakeBackend()
    protocol = SpeechSessionProtocol(backend)
    decoder = SessionFrameDecoder()
    wire = _start() + encode_credit(1) + encode_audio_input(DecodedAudioWindow(0, 1_000, b"pcm"))
    outputs: list[bytes] = []
    for byte in wire:
        for frame in decoder.feed(bytes([byte])):
            outputs.extend(protocol.handle(frame))

    assert len(outputs) == 1
    assert outputs[0][0] == ord(SessionFrameType.HEARTBEAT.value)
    assert backend.started is not None
    assert backend.windows == [DecodedAudioWindow(0, 1_000, b"pcm")]

    no_credit = SpeechSessionProtocol(FakeBackend())
    no_credit.handle(next(iter(SessionFrameDecoder().feed(_start()))))
    input_frame = next(
        iter(SessionFrameDecoder().feed(encode_audio_input(DecodedAudioWindow(0, 1, b"x"))))
    )
    error = no_credit.handle(input_frame)
    assert error[0][0] == ord(SessionFrameType.ERROR.value)


def test_a_completed_session_accepts_the_next_start_and_cancel_is_terminal() -> None:
    # A warm worker serves one capture after another with its models loaded.
    backend = FakeBackend()
    protocol = SpeechSessionProtocol(backend)
    decoder = SessionFrameDecoder()
    for frame in decoder.feed(_start() + encode_credit(1)):
        protocol.handle(frame)
    finished = protocol.handle(next(iter(decoder.feed(encode_control(SessionFrameType.FINISH)))))
    assert finished[-1][0] == ord(SessionFrameType.COMPLETED.value)

    assert protocol.handle(next(iter(decoder.feed(_start("session-2"))))) == []
    assert backend.started is not None and backend.started["sessionId"] == "session-2"
    assert backend.started["source"]["fileName"] == "sample.wav"

    closed = protocol.handle(next(iter(decoder.feed(encode_control(SessionFrameType.CANCEL)))))
    assert closed[0][0] == ord(SessionFrameType.ERROR.value)
    after_cancel = protocol.handle(next(iter(decoder.feed(_start("session-3")))))
    assert after_cancel[0][0] == ord(SessionFrameType.ERROR.value)
    assert backend.started["sessionId"] == "session-2"


@pytest.mark.parametrize("transcript", ["invented signal", ""])
def test_progressive_completion_carries_the_chunk_count_to_raw_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transcript: str
) -> None:
    fake = FakeModels(monkeypatch)
    fake.hit_limit = lambda _samples: True
    fake.transcript = transcript
    transcriber = SpeechRecognitionWindowTranscriber(adapter(tmp_path, fake), temp_dir=tmp_path)
    backend = ProgressiveSpeechWorkerBackend(
        lambda _metadata: ProgressiveAudioSession(transcriber=transcriber)
    )
    protocol = SpeechSessionProtocol(backend)
    decoder = SessionFrameDecoder()
    window = DecodedAudioWindow(90_000, 91_000, b"\x00\x00" * 16_000)
    incoming = (
        _start()
        + encode_credit(1)
        + encode_audio_input(window)
        + encode_control(SessionFrameType.FINISH)
    )
    frames = [
        result
        for request in decoder.feed(incoming)
        for wire in protocol.handle(request)
        for result in decoder.feed(wire)
    ]
    source = CaptureSource(
        sha256="a" * 64, file_name="sample.wav", media_type="audio/wav", bytes=1_000
    )
    state = _ProgressiveState(source, "capture-1", SystemClock())
    for frame in frames:
        if frame.frame_type is SessionFrameType.SEALED_SEGMENT:
            state.apply(segment_event(frame.payload))
    terminal = next(frame for frame in frames if frame.frame_type is SessionFrameType.COMPLETED)
    completion = completion_event(terminal.payload)
    state.apply(completion)
    raw = state.raw([completion])

    assert raw.source_text == transcript
    assert raw.warnings == ["Speech recognition generation limit reached in 1 chunk(s)."]
    assert list(tmp_path.glob("*.wav")) == []


@pytest.mark.parametrize("term_count", [None, 2])
def test_the_runtime_reads_the_workers_frames_into_contract_types(term_count: int | None) -> None:
    digest = f"sha256:{'b' * 64}"
    provenance = SpeechProvenance(
        model="tea-asr-1.1-mini",
        digest=digest,
        device="cuda",
        elapsed_ms=1_200,
        stage_ms={"modelLoad": 700, "transcription": 500},
        expected_term_count=term_count,
    )

    class HeardBackend(FakeBackend):
        def input(self, window: DecodedAudioWindow) -> list[ProgressiveSessionEvent]:
            return [
                ProgressiveSessionEvent(
                    SessionEventKind.SEGMENT,
                    partial_revision=1,
                    covered_until_ms=window.end_ms,
                    segments=(SealedSegment("segment-1", 0, 200, 900, "聽見了。"),),
                    provenance=provenance,
                ),
                ProgressiveSessionEvent(
                    SessionEventKind.CHECKPOINT, partial_revision=1, covered_until_ms=1_000
                ),
            ]

        def finish(self) -> list[ProgressiveSessionEvent]:
            return [
                ProgressiveSessionEvent(
                    SessionEventKind.COMPLETED, provenance=provenance, warnings=("one warning",)
                )
            ]

    protocol = SpeechSessionProtocol(HeardBackend())
    decoder = SessionFrameDecoder()
    wire = (
        _start()
        + encode_credit(1)
        + encode_audio_input(DecodedAudioWindow(0, 1_000, b"pcm"))
        + encode_control(SessionFrameType.FINISH)
    )
    sealed, checkpoint, _acknowledged, completed = (
        frame
        for request in decoder.feed(wire)
        for response in protocol.handle(request)
        for frame in SessionFrameDecoder().feed(response)
    )

    engine = CaptureEngine(
        engine="speech-recognition",
        model="tea-asr-1.1-mini",
        digest=digest,
        device="cuda",
        elapsed_ms=1_200,
        stage_ms={"modelLoad": 700, "transcription": 500},
        expected_term_count=term_count,
    )
    assert segment_event(sealed.payload) == ProgressiveCaptureEvent(
        CaptureEventType.SEGMENT,
        "extracting",
        partial_revision=1,
        covered_until_ms=1_000,
        segments=(
            RawCaptureSegment(
                segment_id="segment-1",
                order=0,
                locator=TimeLocator(start_ms=200, end_ms=900),
                text="聽見了。",
            ),
        ),
        extraction_engine=engine,
    )
    assert checkpoint_event(checkpoint.payload) == ProgressiveCaptureEvent(
        CaptureEventType.CHECKPOINT, "checkpoint", partial_revision=1, covered_until_ms=1_000
    )
    assert completion_event(completed.payload) == ProgressiveCaptureEvent(
        CaptureEventType.COMPLETED,
        "completed",
        extraction_engine=engine,
        warnings=("one warning",),
    )


def test_session_protocol_rejects_a_previous_version_or_a_missing_source() -> None:
    for wire in (
        _start(version="2"),
        encode_control(
            SessionFrameType.START,
            {
                "protocolVersion": "3",
                "sessionId": "session-1",
                "sampleRate": 16_000,
                "channels": 1,
                "windowMs": 120_000,
                "overlapMs": 30_000,
                "source": {
                    "sha256": "a" * 64,
                    "fileName": "",
                    "mediaType": "audio/wav",
                    "bytes": 1,
                },
            },
        ),
    ):
        backend = FakeBackend()
        error = SpeechSessionProtocol(backend).handle(next(iter(SessionFrameDecoder().feed(wire))))
        assert error[0][0] == ord(SessionFrameType.ERROR.value)
        assert backend.started is None


def test_session_start_carries_an_optional_spoken_language() -> None:
    for wire, language in ((_start(), None), (_start(spokenLanguage="ja"), "ja")):
        backend = FakeBackend()
        SpeechSessionProtocol(backend).handle(next(iter(SessionFrameDecoder().feed(wire))))
        assert backend.started is not None
        assert backend.started.get("spokenLanguage") == language


# The runtime checks the language against the contract before it starts the worker.
@pytest.mark.parametrize("language", ["", 7, None, "z" * 17])
def test_session_start_rejects_a_spoken_language_that_is_no_short_text(language: object) -> None:
    backend = FakeBackend()
    wire = _start(spokenLanguage=language)
    error = SpeechSessionProtocol(backend).handle(next(iter(SessionFrameDecoder().feed(wire))))
    assert error[0][0] == ord(SessionFrameType.ERROR.value)
    assert backend.started is None


@pytest.mark.parametrize(
    "extra",
    [
        {"expectedTerms": "霧禾環"},
        {"expectedTerms": ["霧禾環", 7]},
        {"expectedTerms": []},
        {"expectedTerms": ["霧禾環" * 10_000]},
        {"expectedTerms": ["霧禾環"], "spokenLanguage": "ja"},
        {"expectedTerms": ["霧禾環"], "unexpected": True},
    ],
)
def test_session_start_rejects_invalid_expected_terms_options(extra: dict[str, object]) -> None:
    backend = FakeBackend()
    start = SessionFrameDecoder().feed(_start(**extra))[0]
    response = SpeechSessionProtocol(backend).handle(start)[0]
    frame = SessionFrameDecoder().feed(response)[0]
    assert frame.frame_type is SessionFrameType.ERROR
    assert json.loads(frame.payload)["code"] == "session_start_invalid"
    assert "霧禾環" not in json.dumps(json.loads(frame.payload), ensure_ascii=False)
    assert backend.started is None


@pytest.mark.parametrize("pack", ["cpu", "cuda"])
def test_progressive_session_prompts_every_window_and_clears_terms_on_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pack: str
) -> None:
    fake = FakeModels(monkeypatch)
    model_root = tmp_path / "models"
    model_tree(model_root)
    monkeypatch.setenv("CAPTURE_SESSION_MODEL_PATH", str(model_root))
    monkeypatch.setenv("CAPTURE_SESSION_TEMP_DIR", str(tmp_path / "audio"))
    monkeypatch.setenv("CAPTURE_SESSION_SPEECH_CONTENT", pack)
    monkeypatch.setenv("CAPTURE_SESSION_PREFER_GPU", "1")
    monkeypatch.delenv("CAPTURE_SESSION_SPEECH_MODEL", raising=False)

    class TestAdapter(TeaAsrAdapter):
        def __init__(self, model_path: Path, **kwargs: Any) -> None:
            super().__init__(
                model_path,
                torch_module=fake._torch(),
                transformers_module=fake._transformers(),
                decoder=lambda *_args, **_kwargs: AUDIO,
                **kwargs,
            )

    def run_sessions(backend: SpeechSessionBackend, **_kwargs: Any) -> None:
        protocol = SpeechSessionProtocol(backend)
        decoder = SessionFrameDecoder()
        pcm = b"\x00\x00" * 16_000
        input_frames = (
            encode_credit(2)
            + encode_audio_input(DecodedAudioWindow(0, 1000, pcm))
            + encode_audio_input(DecodedAudioWindow(1000, 2000, pcm))
            + encode_control(SessionFrameType.FINISH)
        )
        for start, expected_count in (
            (_start(expectedTerms=["霧禾環", "澄梧塔"]), 2),
            (_start("session-2"), None),
        ):
            responses = [
                output
                for frame in decoder.feed(start + input_frames)
                for response in protocol.handle(frame)
                for output in decoder.feed(response)
            ]
            assert responses[-1].frame_type is SessionFrameType.COMPLETED
            engines = [
                json.loads(frame.payload)["extractionEngine"]
                for frame in responses
                if frame.frame_type is SessionFrameType.SEALED_SEGMENT
            ]
            assert engines
            assert all(engine.get("expectedTermCount") == expected_count for engine in engines)
            assert all(
                "霧禾環" not in json.dumps(json.loads(frame.payload), ensure_ascii=False)
                for frame in responses
            )

    monkeypatch.setattr(speech_main, "TeaAsrAdapter", TestAdapter)
    monkeypatch.setattr(speech_main, "_import_speech_runtime", lambda: None)
    monkeypatch.setattr("capture_runtime.workers.speech_session_server.serve_session", run_sessions)

    speech_main._session()

    assert fake.transcription_options == [
        {"prompt": "錄音中可能出現的專有名詞：霧禾環、澄梧塔"},
        {"prompt": "錄音中可能出現的專有名詞：霧禾環、澄梧塔"},
        {},
        {},
    ]


def test_session_protocol_adds_only_allowlisted_failure_context() -> None:
    class FailingBackend(FakeBackend):
        def input(self, _window: DecodedAudioWindow) -> list[ProgressiveSessionEvent]:
            raise ValueError("private backend detail")

    protocol = SpeechSessionProtocol(
        FailingBackend(),
        failure_context=lambda: "speech-transcription-call-complete",
    )
    decoder = SessionFrameDecoder()
    for frame in decoder.feed(_start() + encode_credit(1)):
        protocol.handle(frame)

    output = protocol.handle(
        next(iter(decoder.feed(encode_audio_input(DecodedAudioWindow(0, 1, b"x")))))
    )
    payload = json.loads(output[0][5:].decode("utf-8"))
    assert payload["code"] == "session_failed"
    assert payload["message"] == (
        "Speech recognition session failed at ValueError "
        "after stage speech-transcription-call-complete."
    )
    assert "private backend detail" not in payload["message"]


def test_session_protocol_rejects_oversized_declared_frame_before_buffering() -> None:
    decoder = SessionFrameDecoder()
    with pytest.raises(SpeechSessionProtocolError, match="exceeds"):
        decoder.feed(
            struct.pack(">BI", ord(SessionFrameType.INPUT.value), MAX_SESSION_FRAME_PAYLOAD + 1)
        )


def test_gpu_failure_has_a_distinct_terminal_session_frame() -> None:
    class UnavailableBackend(FakeBackend):
        def input(self, _window: DecodedAudioWindow) -> list[ProgressiveSessionEvent]:
            raise SpeechGpuUnavailable()

    protocol = SpeechSessionProtocol(UnavailableBackend())
    decoder = SessionFrameDecoder()
    for frame in decoder.feed(_start() + encode_credit(1)):
        protocol.handle(frame)
    audio = encode_audio_input(DecodedAudioWindow(0, 1, b"x"))
    output = protocol.handle(next(iter(decoder.feed(audio))))
    frame = next(iter(decoder.feed(output[0])))
    assert frame.frame_type is SessionFrameType.ERROR
    payload = json.loads(frame.payload)
    assert payload["code"] == "speech_recognition_gpu_unavailable"
    assert payload["retryable"] is False
    # The failure ends the session: a later frame is refused, not processed.
    finish = protocol.handle(next(iter(decoder.feed(encode_control(SessionFrameType.FINISH)))))
    closed = next(iter(decoder.feed(finish[0])))
    assert closed.frame_type is SessionFrameType.ERROR
    assert json.loads(closed.payload)["code"] == "session_closed"
