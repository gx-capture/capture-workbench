"""DirectML execution evidence of the vertical reader's recognizer sessions."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from capture_runtime.ocr.infrastructure import ocr_vertical_reader
from capture_runtime.ocr.infrastructure.ocr_vertical_routing import (
    CHARSET,
    CLASSES,
    VerticalReaderDeviceError,
)

_DML = "DmlExecutionProvider"
_CPU = "CPUExecutionProvider"
_RECORDING_OPTION = "session.record_ep_graph_assignment_info"
_DEVICE_ID = 1


class _SessionOptions:
    def __init__(self) -> None:
        self.config: dict[str, str] = {}

    def add_session_config_entry(self, name: str, value: str) -> None:
        self.config[name] = value


class _Assignment:
    def __init__(self, provider: str, nodes: int) -> None:
        self.ep_name = provider
        self._nodes = nodes

    def get_nodes(self) -> list[object]:
        return [object()] * self._nodes


class _Session:
    """An ONNX Runtime session double; each keyword is one thing the runtime did differently."""

    def __init__(
        self,
        options: _SessionOptions,
        requested: list[object],
        *,
        providers: list[str] | None = None,
        device_id: object = str(_DEVICE_ID),
        nodes: dict[str, int] | None = None,
        records: bool = True,
        fallback_result: object = None,
    ) -> None:
        self.options = options
        names = [item[0] if isinstance(item, tuple) else item for item in requested]
        self._providers = names if providers is None else providers
        self._device_id = device_id
        self._nodes = {_DML: 40, _CPU: 3} if nodes is None else nodes
        self._records = records
        self._fallback_result = fallback_result
        self.fallback_enabled = True
        self.runs = 0

    def get_inputs(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="images", shape=[1, 3, 24, 256])]

    def get_outputs(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="logits")]

    def get_providers(self) -> list[str]:
        return list(self._providers)

    def get_provider_options(self) -> dict[str, dict[str, object]]:
        if self._device_id is None:
            return {name: {} for name in self._providers}
        return {_DML: {"device_id": self._device_id}, _CPU: {}}

    def disable_fallback(self) -> object:
        if self._fallback_result is not False:
            self.fallback_enabled = False
        return self._fallback_result

    def get_provider_graph_assignment_info(self) -> list[_Assignment]:
        if not self._records or self.options.config.get(_RECORDING_OPTION) != "1":
            raise RuntimeError(f"Session configuration entry '{_RECORDING_OPTION}' must be set")
        return [_Assignment(name, count) for name, count in self._nodes.items()]

    def run(self, _outputs: object, _feed: object) -> object:
        self.runs += 1
        raise AssertionError("the evidence must not need a run")


class _OnnxRuntime:
    """The parts of the onnxruntime module the reader uses, creating doubles."""

    __version__ = "0.0.0"
    GraphOptimizationLevel = SimpleNamespace(ORT_DISABLE_ALL=0, ORT_ENABLE_ALL=99)
    ExecutionMode = SimpleNamespace(ORT_SEQUENTIAL=0)
    SessionOptions = _SessionOptions

    def __init__(self, *behaviours: dict[str, object]) -> None:
        self._behaviours = list(behaviours)
        self.sessions: list[_Session] = []

    def InferenceSession(  # noqa: N802 - the name of the ONNX Runtime class
        self, _model: bytes, options: _SessionOptions, *, providers: list[object]
    ) -> _Session:
        behaviour = self._behaviours.pop(0) if self._behaviours else {}
        session = _Session(options, providers, **behaviour)  # type: ignore[arg-type]
        self.sessions.append(session)
        return session


def _onnxruntime(monkeypatch: pytest.MonkeyPatch, *behaviours: dict[str, object]) -> _OnnxRuntime:
    module = _OnnxRuntime(*behaviours)
    monkeypatch.setitem(sys.modules, "onnxruntime", module)
    return module


def _recognizer(device_id: int | None = _DEVICE_ID) -> object:
    return ocr_vertical_reader._Recognizer(b"model", "あい", device_id, optimized=True)


def test_recognizer_on_directml_is_proven_when_created(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = _onnxruntime(monkeypatch)

    _recognizer()

    (session,) = runtime.sessions
    assert session.fallback_enabled is False
    assert session.runs == 0


@pytest.mark.parametrize(
    ("behaviour", "message"),
    [
        ({"providers": [_CPU]}, "provider identity mismatch"),
        ({"providers": ["CUDAExecutionProvider", _CPU]}, "provider identity mismatch"),
        ({"device_id": "0"}, "does not match the retained OCR plan"),
        ({"device_id": True}, "device_id is invalid"),
        ({"nodes": {_CPU: 43}}, "zero assigned DML nodes"),
        ({"nodes": {_DML: 0, _CPU: 43}}, "zero assigned DML nodes"),
        ({"nodes": {}}, "zero assigned DML nodes"),
        ({"nodes": {_DML: 40, "CUDAExecutionProvider": 3}}, "unknown provider"),
        ({"records": False}, "did not record its graph assignment"),
        ({"fallback_result": False}, "could not disable ONNX Runtime fallback"),
    ],
)
def test_recognizer_without_directml_evidence_is_refused(
    monkeypatch: pytest.MonkeyPatch, behaviour: dict[str, object], message: str
) -> None:
    _onnxruntime(monkeypatch, behaviour)

    with pytest.raises(VerticalReaderDeviceError, match=message):
        _recognizer()


def test_recognizer_is_refused_when_onnxruntime_has_no_graph_assignment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _onnxruntime(monkeypatch)
    monkeypatch.setattr(_Session, "get_provider_graph_assignment_info", None)

    with pytest.raises(VerticalReaderDeviceError, match="does not expose its graph assignment"):
        _recognizer()


def test_device_id_that_onnxruntime_does_not_expose_is_not_a_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # As for the regular pipeline: the adapter map checks then bind the device.
    runtime = _onnxruntime(monkeypatch, {"device_id": None})

    _recognizer()

    assert runtime.sessions[0].fallback_enabled is False


def test_recognizer_on_the_cpu_needs_no_directml_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _onnxruntime(monkeypatch, {"nodes": {_CPU: 43}})

    _recognizer(None)

    (session,) = runtime.sessions
    assert session.get_providers() == [_CPU]
    assert _RECORDING_OPTION not in session.options.config


def _reader(monkeypatch: pytest.MonkeyPatch, directory: Path) -> object:
    documents = {CLASSES: b"classes", CHARSET: b"charset"}
    parsed = {
        "classes": {"names": {0: "text_block"}},
        "charset": {"model": {"charset_train": "あい"}},
    }
    monkeypatch.setitem(sys.modules, "yaml", SimpleNamespace(safe_load=parsed.__getitem__))
    monkeypatch.setattr(
        ocr_vertical_reader,
        "read_reader_file",
        lambda _directory, name: documents.get(name, b"model"),
    )
    monkeypatch.setattr(ocr_vertical_reader, "_Detector", lambda *_args: None)
    return ocr_vertical_reader.VerticalPageReader(directory, dml_device_id=_DEVICE_ID)


def test_every_recognizer_is_proven_before_a_page_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _onnxruntime(monkeypatch)

    _reader(monkeypatch, tmp_path)

    assert [session.fallback_enabled for session in runtime.sessions] == [False] * 3


@pytest.mark.parametrize("unproven", [0, 1, 2])
def test_one_unproven_recognizer_refuses_the_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unproven: int
) -> None:
    # A page may have no line for a recognizer, so none is left to be found out in a run.
    behaviours: list[dict[str, object]] = [{}, {}, {}]
    behaviours[unproven] = {"nodes": {_CPU: 43}}
    _onnxruntime(monkeypatch, *behaviours)

    with pytest.raises(VerticalReaderDeviceError, match="zero assigned DML nodes"):
        _reader(monkeypatch, tmp_path)
