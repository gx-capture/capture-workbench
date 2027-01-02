"""The speech recognition and diarization workers contain no published contract module (#681).

An installed engine is identified by its content, so a contract module inside a worker
makes every contract change a new download of the whole engine. The test follows the
imports as PyInstaller does: those inside functions and under ``TYPE_CHECKING`` count, and
a module brings its parent packages. import-linter cannot state this, because it does not
follow a parent package that is only passed on the way to a submodule.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "src"
SPEECH_WORKER = "capture_runtime.workers.speech_recognition_main"
DIARIZATION_WORKER = "capture_runtime.workers.diarization_main"
# The contract set is built from these, or they carry its values: the API version, the
# requirement ids and the release version.
CONTRACT_MODULES = (
    "capture_runtime._contract_set_bundle",
    "capture_runtime.constants",
    "capture_runtime.contract_set",
    "capture_runtime.contracts",
    "capture_runtime.problem_registry",
    "capture_runtime.release",
)


def _path(module: str) -> Path | None:
    base = SOURCE.joinpath(*module.split("."))
    candidates = (base / "__init__.py", base.with_suffix(".py"))
    return next((path for path in candidates if path.is_file()), None)


def _imported_names(source: str, package: str) -> Iterator[str]:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parents = package.split(".")[: len(package.split(".")) - node.level + 1]
                base = ".".join([*parents, base] if base else parents)
            yield base
            yield from (f"{base}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else node.func
            called = called.id if isinstance(called, ast.Name) else called
            if called in {"import_module", "__import__"}:
                yield from (
                    argument.value
                    for argument in node.args[:1]
                    if isinstance(argument, ast.Constant) and isinstance(argument.value, str)
                )


def _parents(module: str) -> list[str]:
    parts = module.split(".")
    return [".".join(parts[:length]) for length in range(1, len(parts))]


def _contained_modules(entry: str, replaced: dict[str, str] | None = None) -> dict[str, str]:
    """Every first-party module a worker frozen from ``entry`` contains, and who imports it."""
    importers = {entry: "", **{parent: entry for parent in _parents(entry)}}
    pending = list(importers)
    while pending:
        module = pending.pop()
        path = _path(module)
        assert path is not None, module
        source = (replaced or {}).get(module) or path.read_text(encoding="utf-8")
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        for name in _imported_names(source, package):
            if name.split(".")[0] != "capture_runtime" or _path(name) is None:
                continue
            for contained in (*_parents(name), name):
                if contained not in importers:
                    importers[contained] = module
                    pending.append(contained)
    return importers


def _contract_modules(contained: dict[str, str]) -> dict[str, str]:
    return {
        module: importer
        for module, importer in contained.items()
        if any(module == name or module.startswith(f"{name}.") for name in CONTRACT_MODULES)
    }


@pytest.mark.parametrize(
    ("entry", "known"),
    [
        (SPEECH_WORKER, "capture_runtime.speech.infrastructure.speech_session"),
        (DIARIZATION_WORKER, "capture_runtime.diarization.infrastructure.speaker_diarization"),
    ],
)
def test_the_worker_contains_no_contract_module(entry: str, known: str) -> None:
    assert all(_path(module) is not None for module in CONTRACT_MODULES)
    contained = _contained_modules(entry)
    assert known in contained
    assert _contract_modules(contained) == {}


@pytest.mark.parametrize(
    ("module", "statement"),
    [
        (
            "capture_runtime.speech.domain.window.models",
            "from capture_runtime.contracts import CaptureEngine",
        ),
        (SPEECH_WORKER, "def late():\n    from capture_runtime import problem_registry"),
        (
            "capture_runtime.workers.server",
            "if TYPE_CHECKING:\n    import capture_runtime.constants.versions",
        ),
        ("capture_runtime.speech.infrastructure", "from ...contracts import CaptureEngine"),
        ("capture_runtime.workers", "importlib.import_module('capture_runtime.release')"),
    ],
    ids=["module", "function", "type checking", "parent package", "module name in a string"],
)
def test_an_import_of_a_contract_module_is_found(module: str, statement: str) -> None:
    path = _path(module)
    assert path is not None
    source = f"{path.read_text(encoding='utf-8')}\n{statement}\n"
    assert module in _contract_modules(_contained_modules(SPEECH_WORKER, {module: source})).values()
