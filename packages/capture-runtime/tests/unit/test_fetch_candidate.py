from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import sys
import threading
import zipfile
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from capture_runtime.provisioning.infrastructure._engine_download_cache import (
    VerifiedDownloadCache,
)

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "fetch_candidate.py"
SYNTHETIC_VERSION = "0.0.1-test"
FAKE_TOKEN = "ghs_synthetic_test_token_do_not_leak"


def _load_fetch_candidate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fetch_candidate", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


fetch_candidate_mod = _load_fetch_candidate()


class _FakeArtifactServers:
    """Loopback API server (redirects) and separate blob server (ranged reads)."""

    def __init__(self, zip_bytes: bytes, artifacts: list[dict[str, Any]]) -> None:
        self.zip_bytes = zip_bytes
        self.artifacts = artifacts
        self.api_auth_headers: list[str | None] = []
        self.blob_auth_headers: list[str | None] = []
        self.blob_range_requests: list[tuple[int, int]] = []
        self.blob_redirect_count = 0
        self.fail_next_range_once = False
        self.fail_next_api_redirect_status: int | None = None
        self.on_blob_range: Any = None
        self._lock = threading.Lock()

        self.blob_server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(_BlobHandler, self),
        )
        self.api_server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(_ApiHandler, self),
        )
        self._blob_thread = threading.Thread(target=self.blob_server.serve_forever, daemon=True)
        self._api_thread = threading.Thread(target=self.api_server.serve_forever, daemon=True)

    @property
    def api_base_url(self) -> str:
        port = self.api_server.server_address[1]
        return f"http://127.0.0.1:{port}"

    @property
    def blob_base_url(self) -> str:
        port = self.blob_server.server_address[1]
        return f"http://127.0.0.1:{port}"

    def __enter__(self) -> _FakeArtifactServers:
        self._blob_thread.start()
        self._api_thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.api_server.shutdown()
        self.api_server.server_close()
        self.blob_server.shutdown()
        self.blob_server.server_close()


class _ApiHandler(BaseHTTPRequestHandler):
    def __init__(self, state: _FakeArtifactServers, *args: Any, **kwargs: Any) -> None:
        self._state = state
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        with self._state._lock:
            self._state.api_auth_headers.append(self.headers.get("Authorization"))
        if "/artifacts?" in self.path or self.path.endswith("/artifacts"):
            body = json.dumps({"artifacts": self._state.artifacts}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("/zip"):
            with self._state._lock:
                if self._state.fail_next_api_redirect_status is not None:
                    status = self._state.fail_next_api_redirect_status
                    self._state.fail_next_api_redirect_status = None
                    self.send_response(status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._state.blob_redirect_count += 1
                gen = self._state.blob_redirect_count
            location = f"{self._state.blob_base_url}/blob/gen-{gen}/artifact.zip"
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()


class _BlobHandler(BaseHTTPRequestHandler):
    def __init__(self, state: _FakeArtifactServers, *args: Any, **kwargs: Any) -> None:
        self._state = state
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        with self._state._lock:
            self._state.blob_auth_headers.append(self.headers.get("Authorization"))
            if self._state.fail_next_range_once and self.headers.get("Range") != "bytes=0-0":
                self._state.fail_next_range_once = False
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

        range_header = self.headers.get("Range", "")
        if not range_header.startswith("bytes="):
            self.send_response(416)
            self.end_headers()
            return
        start_s, end_s = range_header.removeprefix("bytes=").split("-", 1)
        start = int(start_s)
        total = len(self._state.zip_bytes)
        end = min(int(end_s), total - 1)
        chunk = self._state.zip_bytes[start : end + 1]
        with self._state._lock:
            self._state.blob_range_requests.append((start, end))
            callback = self._state.on_blob_range
        if callback is not None:
            callback(start, end)
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_candidate_zip(
    members: list[tuple[str, bytes, int]],
    *,
    extra_unlisted: dict[str, bytes] | None = None,
    manifest_overrides: dict[str, tuple[int, str]] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    manifest_artifacts: list[dict[str, Any]] = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path, data, compress_type in members:
            zf.writestr(path, data, compress_type=compress_type)
            size, digest = (
                manifest_overrides[path]
                if manifest_overrides and path in manifest_overrides
                else (len(data), _sha256(data))
            )
            manifest_artifacts.append({"path": path, "bytes": size, "sha256": digest})
        manifest = {
            "releaseVersion": SYNTHETIC_VERSION,
            "artifacts": manifest_artifacts,
        }
        zf.writestr(
            "candidate-manifest.json",
            json.dumps(manifest).encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        for path, data in (extra_unlisted or {}).items():
            zf.writestr(path, data, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue(), manifest


def test_stored_and_deflated_members_and_second_fetch_uses_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    stored_bytes = b"stored-payload-" * 200
    deflated_bytes = b"deflated-payload-" * 300
    zip_bytes, _ = _build_candidate_zip(
        [
            ("package/stored.bin", stored_bytes, zipfile.ZIP_STORED),
            ("contracts/deflated.json", deflated_bytes, zipfile.ZIP_DEFLATED),
        ]
    )
    artifacts = [{"id": 101, "name": f"capture-runtime-candidate-{SYNTHETIC_VERSION}-42"}]

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        out1 = tmp_path / "out1"
        net1, cache1 = fetch_candidate_mod.fetch_candidate(
            run_id=42,
            kind="runtime",
            output=out1,
            members=["package/stored.bin", "contracts/deflated.json"],
            api_base_url=servers.api_base_url,
            token=FAKE_TOKEN,
            out_stream=io.StringIO(),
        )
        assert (out1 / "package/stored.bin").read_bytes() == stored_bytes
        assert (out1 / "contracts/deflated.json").read_bytes() == deflated_bytes
        assert (out1 / "candidate-manifest.json").is_file()
        assert net1 > 0
        assert cache1 == 0

        # Second fetch into a different output directory must read no member from the network.
        servers.blob_range_requests.clear()
        out2 = tmp_path / "out2"
        stream2 = io.StringIO()
        net2, cache2 = fetch_candidate_mod.fetch_candidate(
            run_id=42,
            kind="runtime",
            output=out2,
            members=["package/stored.bin", "contracts/deflated.json"],
            api_base_url=servers.api_base_url,
            token=FAKE_TOKEN,
            out_stream=stream2,
        )
        assert (out2 / "package/stored.bin").read_bytes() == stored_bytes
        assert (out2 / "contracts/deflated.json").read_bytes() == deflated_bytes
        assert cache2 == len(stored_bytes) + len(deflated_bytes)
        # Only central directory + candidate-manifest.json were read from the zip.
        assert net2 < len(stored_bytes) + len(deflated_bytes)
        assert "package/stored.bin" in stream2.getvalue()
        assert "cache" in stream2.getvalue()


def test_corrupted_server_bytes_are_refused_and_leave_no_cache_or_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    actual = b"corrupted-on-server"
    wrong_sha = _sha256(b"expected-different-bytes")
    zip_bytes, _ = _build_candidate_zip(
        [("package/bad.bin", actual, zipfile.ZIP_DEFLATED)],
        manifest_overrides={"package/bad.bin": (len(actual), wrong_sha)},
    )
    artifacts = [{"id": 102, "name": f"capture-runtime-candidate-{SYNTHETIC_VERSION}-43"}]

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        out = tmp_path / "out"
        with pytest.raises(fetch_candidate_mod.FetchError, match="SHA-256 mismatch"):
            fetch_candidate_mod.fetch_candidate(
                run_id=43,
                kind="runtime",
                output=out,
                members=["package/bad.bin"],
                api_base_url=servers.api_base_url,
                token=FAKE_TOKEN,
                out_stream=io.StringIO(),
            )
        assert not (out / "package/bad.bin").exists()
        assert not any(p.is_file() for p in cache_dir.glob("*/*") if p.parent.name != ".locks")


def test_modified_cache_entry_is_detected_and_fetched_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    payload = b"valid-member-bytes-" * 50
    digest = _sha256(payload)
    zip_bytes, _ = _build_candidate_zip([("package/item.bin", payload, zipfile.ZIP_STORED)])
    artifacts = [{"id": 103, "name": f"capture-runtime-candidate-{SYNTHETIC_VERSION}-44"}]

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        fetch_candidate_mod.fetch_candidate(
            run_id=44,
            kind="runtime",
            output=tmp_path / "out1",
            members=["package/item.bin"],
            api_base_url=servers.api_base_url,
            token=FAKE_TOKEN,
            out_stream=io.StringIO(),
        )
        entry = cache_dir / digest[:2] / digest
        assert entry.read_bytes() == payload

        # Tamper with the cache entry (keeping the same length).
        entry.write_bytes(b"X" * len(payload))

        out2 = tmp_path / "out2"
        fetch_candidate_mod.fetch_candidate(
            run_id=44,
            kind="runtime",
            output=out2,
            members=["package/item.bin"],
            api_base_url=servers.api_base_url,
            token=FAKE_TOKEN,
            out_stream=io.StringIO(),
        )
        assert (out2 / "package/item.bin").read_bytes() == payload
        assert entry.read_bytes() == payload


def test_seed_engines_assembles_split_archive_into_one_cache_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    part1 = b"part-one-archive-bytes-" * 40
    part2 = b"part-two-archive-bytes-" * 30
    whole = part1 + part2
    whole_sha = _sha256(whole)
    archive_name = f"capture-engine-speech-recognition-{SYNTHETIC_VERSION}-windows-x64.zip"
    cpu_bytes = b"cpu-archive-bytes-" * 20
    cpu_name = f"capture-engine-speech-recognition-cpu-{SYNTHETIC_VERSION}-windows-x64.zip"

    catalog = {
        "catalogVersion": "2",
        "requirements": [
            {
                "requirementId": "speech-recognition",
                "contents": [
                    {
                        "id": "cuda",
                        "artifacts": [
                            {
                                "fileName": archive_name,
                                "bytes": len(whole),
                                "sha256": whole_sha,
                                "parts": [
                                    {
                                        "fileName": f"{archive_name}.001",
                                        "bytes": len(part1),
                                        "sha256": _sha256(part1),
                                    },
                                    {
                                        "fileName": f"{archive_name}.002",
                                        "bytes": len(part2),
                                        "sha256": _sha256(part2),
                                    },
                                ],
                            }
                        ],
                    },
                    {
                        "id": "cpu",
                        "artifacts": [
                            {
                                "fileName": cpu_name,
                                "bytes": len(cpu_bytes),
                                "sha256": _sha256(cpu_bytes),
                            }
                        ],
                    },
                ],
            }
        ],
    }

    zip_bytes, _ = _build_candidate_zip(
        [
            (f"runtime/{archive_name}.001", part1, zipfile.ZIP_STORED),
            (f"runtime/{archive_name}.002", part2, zipfile.ZIP_DEFLATED),
            (f"runtime/{cpu_name}", cpu_bytes, zipfile.ZIP_DEFLATED),
            (
                "runtime/capture-engine-catalog.json",
                json.dumps(catalog).encode("utf-8"),
                zipfile.ZIP_DEFLATED,
            ),
        ],
    )
    artifacts = [{"id": 104, "name": f"capture-runtime-candidate-{SYNTHETIC_VERSION}-45"}]

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        out = tmp_path / "out"
        fetch_candidate_mod.fetch_candidate(
            run_id=45,
            kind="runtime",
            output=out,
            seed_engines=["speech-recognition:cuda"],
            api_base_url=servers.api_base_url,
            token=FAKE_TOKEN,
            out_stream=io.StringIO(),
        )

    # Not written to --output, only seeded into cache.
    assert not (out / "runtime" / f"{archive_name}.001").exists()
    assert not (out / "runtime" / archive_name).exists()

    cache = VerifiedDownloadCache(cache_dir)
    restored = tmp_path / "restored.zip"
    assert cache.restore(
        whole_sha,
        len(whole),
        restored,
        cancel_event=asyncio.Event(),
        progress=lambda _n: None,
    )
    assert restored.read_bytes() == whole
    # Only cuda was requested, not cpu.
    assert cache.held_bytes(_sha256(cpu_bytes), len(cpu_bytes)) == 0


def test_verification_artifact_is_not_matched_and_token_stays_on_api_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    zip_bytes, _ = _build_candidate_zip(
        [("contracts/schema.json", b"{}", zipfile.ZIP_STORED)],
        extra_unlisted={"contract-impact.json": b'{"classification":"no-impact"}'},
    )
    artifacts = [
        {"id": 201, "name": f"capture-candidate-verification-windows-{SYNTHETIC_VERSION}-46"},
        {"id": 202, "name": f"capture-candidate-verification-runtime-{SYNTHETIC_VERSION}-46"},
        {"id": 203, "name": f"capture-candidate-{SYNTHETIC_VERSION}-46"},
    ]

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        out = tmp_path / "out"
        fetch_candidate_mod.fetch_candidate(
            run_id=46,
            kind="release",
            output=out,
            members=["contracts/schema.json"],
            api_base_url=servers.api_base_url,
            token=FAKE_TOKEN,
            out_stream=io.StringIO(),
        )
        assert (out / "contracts/schema.json").read_bytes() == b"{}"
        assert all(h == f"Bearer {FAKE_TOKEN}" for h in servers.api_auth_headers)
        assert servers.blob_auth_headers
        assert all(h is None for h in servers.blob_auth_headers)


@pytest.mark.parametrize(
    "unsafe_path",
    ["../escape.txt", "a\\b.txt", "C:drive.txt", "/abs/path.txt", "sub/../../escape.txt"],
)
def test_unsafe_member_path_is_refused(tmp_path: Path, unsafe_path: str) -> None:
    with pytest.raises(fetch_candidate_mod.FetchError, match="unsafe member path"):
        fetch_candidate_mod.safe_member_path(tmp_path, unsafe_path)


def test_files_gate_selection_and_range_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    zip_bytes, _ = _build_candidate_zip(
        [
            ("checksums/sha256.txt", b"sum", zipfile.ZIP_STORED),
            ("contracts/c.json", b"contract", zipfile.ZIP_STORED),
            ("package/pkg.tgz", b"pkg", zipfile.ZIP_STORED),
            ("python/client.whl", b"whl", zipfile.ZIP_STORED),
            ("crate/launcher.crate", b"crate", zipfile.ZIP_STORED),
            ("runtime/capture-runtime.exe", b"exe", zipfile.ZIP_STORED),
            ("runtime/capture-engine-ocr-0.0.1-windows-x64.zip", b"ocr", zipfile.ZIP_STORED),
            (
                "runtime/capture-engine-speech-recognition-0.0.1-windows-x64.zip.001",
                b"speech1",
                zipfile.ZIP_STORED,
            ),
            (
                "runtime/capture-engine-speech-recognition-cpu-0.0.1-windows-x64.zip",
                b"speech-cpu",
                zipfile.ZIP_STORED,
            ),
            (
                "runtime/capture-engine-diarization-0.0.1-windows-x64.zip",
                b"diar",
                zipfile.ZIP_STORED,
            ),
            ("desktop/installer.exe", b"desktop", zipfile.ZIP_STORED),
        ],
        extra_unlisted={"contract-impact.json": b'{"classification":"breaking"}'},
    )
    artifacts = [{"id": 301, "name": f"capture-candidate-{SYNTHETIC_VERSION}-47"}]
    sleeps: list[float] = []

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        servers.fail_next_range_once = True
        out = tmp_path / "out"
        fetch_candidate_mod.fetch_candidate(
            run_id=47,
            kind="release",
            output=out,
            files="gate",
            api_base_url=servers.api_base_url,
            token=FAKE_TOKEN,
            sleep=sleeps.append,
            out_stream=io.StringIO(),
        )
        assert sleeps == [3.0]
        assert servers.blob_redirect_count >= 2
        assert (out / "candidate-manifest.json").is_file()
        assert (out / "contract-impact.json").read_bytes() == b'{"classification":"breaking"}'
        assert (out / "checksums/sha256.txt").is_file()
        assert (out / "contracts/c.json").is_file()
        assert (out / "package/pkg.tgz").is_file()
        assert (out / "python/client.whl").is_file()
        assert (out / "crate/launcher.crate").is_file()
        assert (out / "runtime/capture-runtime.exe").is_file()
        assert (out / "runtime/capture-engine-ocr-0.0.1-windows-x64.zip").is_file()
        assert not (
            out / "runtime/capture-engine-speech-recognition-0.0.1-windows-x64.zip.001"
        ).exists()
        assert not (
            out / "runtime/capture-engine-speech-recognition-cpu-0.0.1-windows-x64.zip"
        ).exists()
        assert not (out / "runtime/capture-engine-diarization-0.0.1-windows-x64.zip").exists()
        assert not (out / "desktop/installer.exe").exists()


def test_seed_engines_refused_when_cache_is_off(tmp_path: Path) -> None:
    # conftest.py sets CAPTURE_ENGINE_CACHE_DIR=off by default.
    with pytest.raises(fetch_candidate_mod.FetchError, match="CAPTURE_ENGINE_CACHE_DIR=off"):
        fetch_candidate_mod.fetch_candidate(
            run_id=48,
            kind="runtime",
            output=tmp_path / "out",
            seed_engines=[],
            api_base_url="http://127.0.0.1:1",
            token=FAKE_TOKEN,
            out_stream=io.StringIO(),
        )


def test_existing_output_file_checked_without_overwriting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    payload = b"existing-file-bytes"
    zip_bytes, _ = _build_candidate_zip([("package/keep.bin", payload, zipfile.ZIP_STORED)])
    artifacts = [{"id": 401, "name": f"capture-runtime-candidate-{SYNTHETIC_VERSION}-49"}]

    out = tmp_path / "out"
    (out / "package").mkdir(parents=True)
    (out / "package/keep.bin").write_bytes(payload)

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        net, cache = fetch_candidate_mod.fetch_candidate(
            run_id=49,
            kind="runtime",
            output=out,
            members=["package/keep.bin"],
            api_base_url=servers.api_base_url,
            token=FAKE_TOKEN,
            out_stream=io.StringIO(),
        )
        assert cache == len(payload)

        # Now corrupt the existing file in output; it must stop without overwriting.
        (out / "package/keep.bin").write_bytes(b"wrong-content")
        with pytest.raises(fetch_candidate_mod.FetchError, match="wrong SHA-256"):
            fetch_candidate_mod.fetch_candidate(
                run_id=49,
                kind="runtime",
                output=out,
                members=["package/keep.bin"],
                api_base_url=servers.api_base_url,
                token=FAKE_TOKEN,
                out_stream=io.StringIO(),
            )
        assert (out / "package/keep.bin").read_bytes() == b"wrong-content"


def test_manifest_sha256_mismatch_stops_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    zip_bytes, _ = _build_candidate_zip([("package/a.bin", b"aaa", zipfile.ZIP_STORED)])
    artifacts = [{"id": 402, "name": f"capture-runtime-candidate-{SYNTHETIC_VERSION}-50"}]

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        out = tmp_path / "out"
        with pytest.raises(fetch_candidate_mod.FetchError, match="expected SHA-256"):
            fetch_candidate_mod.fetch_candidate(
                run_id=50,
                kind="runtime",
                output=out,
                manifest_sha256="0" * 64,
                members=["package/a.bin"],
                api_base_url=servers.api_base_url,
                token=FAKE_TOKEN,
                out_stream=io.StringIO(),
            )
        assert not (out / "candidate-manifest.json").exists()
        assert not (out / "package/a.bin").exists()


def test_seed_engines_rejects_catalog_manifest_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    archive_bytes = b"engine-bytes"
    archive_name = f"capture-engine-ocr-{SYNTHETIC_VERSION}-windows-x64.zip"
    catalog = {
        "catalogVersion": "2",
        "requirements": [
            {
                "requirementId": "text-recognition",
                "artifacts": [
                    {
                        "fileName": archive_name,
                        "bytes": len(archive_bytes),
                        "sha256": _sha256(b"different-bytes"),
                    }
                ],
            }
        ],
    }
    zip_bytes, _ = _build_candidate_zip(
        [
            (f"runtime/{archive_name}", archive_bytes, zipfile.ZIP_STORED),
            (
                "runtime/capture-engine-catalog.json",
                json.dumps(catalog).encode("utf-8"),
                zipfile.ZIP_DEFLATED,
            ),
        ]
    )
    artifacts = [{"id": 501, "name": f"capture-runtime-candidate-{SYNTHETIC_VERSION}-51"}]

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        with pytest.raises(fetch_candidate_mod.FetchError, match="disagree"):
            fetch_candidate_mod.fetch_candidate(
                run_id=51,
                kind="runtime",
                output=tmp_path / "out",
                seed_engines=[],
                api_base_url=servers.api_base_url,
                token=FAKE_TOKEN,
                out_stream=io.StringIO(),
            )


def test_api_renewal_retries_transient_error_and_stops_on_403(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))

    payload = b"retry-api-renewal-payload"
    zip_bytes, _ = _build_candidate_zip([("package/x.bin", payload, zipfile.ZIP_STORED)])
    artifacts = [{"id": 601, "name": f"capture-runtime-candidate-{SYNTHETIC_VERSION}-52"}]
    sleeps: list[float] = []

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        servers.fail_next_range_once = True

        def inject_api_503(_start: int, _end: int) -> None:
            if servers.fail_next_range_once:
                servers.fail_next_api_redirect_status = 503

        servers.on_blob_range = inject_api_503

        out = tmp_path / "out"
        fetch_candidate_mod.fetch_candidate(
            run_id=52,
            kind="runtime",
            output=out,
            members=["package/x.bin"],
            api_base_url=servers.api_base_url,
            token=FAKE_TOKEN,
            sleep=sleeps.append,
            out_stream=io.StringIO(),
        )
        assert (out / "package/x.bin").read_bytes() == payload
        assert sleeps == [3.0, 6.0]

        # A 403 from the API redirect stops at once without sleeping.
        sleeps.clear()
        servers.on_blob_range = None
        servers.fail_next_api_redirect_status = 403
        with pytest.raises(fetch_candidate_mod.FetchError, match="HTTP 403"):
            fetch_candidate_mod.fetch_candidate(
                run_id=52,
                kind="runtime",
                output=tmp_path / "out2",
                members=["package/x.bin"],
                api_base_url=servers.api_base_url,
                token=FAKE_TOKEN,
                sleep=sleeps.append,
                out_stream=io.StringIO(),
            )
        assert sleeps == []


def test_cancel_event_stops_multi_range_download_and_cleans_temp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(cache_dir))
    monkeypatch.setattr(fetch_candidate_mod, "RANGE_CHUNK_BYTES", 64)
    monkeypatch.setattr(fetch_candidate_mod, "MAX_RANGE_WORKERS", 1)

    payload = b"cancel-chunk-" * 40
    zip_bytes, _ = _build_candidate_zip([("package/big.bin", payload, zipfile.ZIP_STORED)])
    artifacts = [{"id": 701, "name": f"capture-runtime-candidate-{SYNTHETIC_VERSION}-53"}]

    with _FakeArtifactServers(zip_bytes, artifacts) as servers:
        client = fetch_candidate_mod.RangeClient(
            api_base_url=servers.api_base_url,
            repo="gx-capture/capture-workbench",
            artifact_id=701,
            token=FAKE_TOKEN,
        )
        with zipfile.ZipFile(
            io.BufferedReader(fetch_candidate_mod._RangeFile(client), buffer_size=64 << 10)
        ) as zf:
            infos = {info.filename: info for info in zf.infolist()}

        inner = fetch_candidate_mod._RangeZipDownloader(client, infos)
        cancel_event = asyncio.Event()

        def cancel_after_first_chunk(_start: int, _end: int) -> None:
            if len(servers.blob_range_requests) >= 3:
                cancel_event.set()

        servers.on_blob_range = cancel_after_first_chunk
        descriptor = fetch_candidate_mod.DownloadDescriptor(
            label="package/big.bin",
            sha256=_sha256(payload),
            bytes=len(payload),
            members=(
                fetch_candidate_mod.ZipMemberSpec(
                    path="package/big.bin", bytes=len(payload), sha256=_sha256(payload)
                ),
            ),
        )
        dest = tmp_path / "dest.bin"
        with pytest.raises(fetch_candidate_mod.FetchError, match="cancelled"):
            asyncio.run(
                inner.download(
                    descriptor, dest, cancel_event=cancel_event, progress=lambda _n: None
                )
            )
        assert not dest.exists()
        assert not list(tmp_path.glob("*.tmp"))
