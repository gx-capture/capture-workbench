from __future__ import annotations

import importlib.util
import json
import struct
import sys
import zlib
from pathlib import Path
from types import ModuleType

import pypdfium2 as pdfium

SCRIPT_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "generate_text_recognition_sources.py"
)
FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "model-sources" / "text-recognition"


def _load_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("generate_text_recognition_sources", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


generator = _load_generator()


def _sha256(value: bytes) -> str:
    import hashlib

    return hashlib.sha256(value).hexdigest()


def test_text_recognition_generator_reproduces_exact_tracked_bytes() -> None:
    tracked = {
        path.relative_to(FIXTURE_ROOT).as_posix(): path.read_bytes()
        for path in FIXTURE_ROOT.rglob("*")
        if path.is_file()
    }
    assert tracked == generator.build_files()


def test_the_generator_records_no_release_in_the_profile_or_the_provenance() -> None:
    files = generator.build_files()
    for relative in ("model/pipeline.json", "provenance/text-recognition.json"):
        assert "releaseVersion" not in json.loads(files[relative])


def test_text_recognition_provenance_binds_bytes_and_fixed_revisions() -> None:
    provenance = json.loads((FIXTURE_ROOT / "provenance/text-recognition.json").read_text("utf-8"))
    assert "releaseVersion" not in provenance
    assert provenance["stage"] == "text-recognition"
    assert provenance["licensePath"] == "licenses/LICENSE.txt"
    assert provenance["noticePath"] == "licenses/NOTICE.txt"
    assert provenance["fixedUpstreamRevisions"] == {
        "ndlocrLite": "636d1cfeb1331f89f4048f416e49e23a09a714b5",
        "paddleocrDetection": "61323801669c338b7891481ec7bac61ce31b576a",
        "paddleocrDictionary": "b03f46425e8ff4442b268ce449e3eef758146cd4",
        "paddleocrPageOrientation": "7330ab7039123e46af2dc03154b9969aa412c61d",
        "paddleocrRecognition": "50c7eacafc52fa7bcf4194e8cd08e46f8558504b",
    }
    assert provenance["sourceRepositories"] == {
        "ndlocrLite": "ndl-lab/ndlocr-lite",
        "paddleocrDetection": "PaddlePaddle/PP-OCRv6_medium_det_onnx",
        "paddleocrPageOrientation": "PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx",
        "paddleocrRecognition": "PaddlePaddle/PP-OCRv6_medium_rec_onnx",
    }
    for item in provenance["files"]:
        content = (FIXTURE_ROOT / item["path"]).read_bytes()
        assert item["bytes"] == len(content)
        assert item["sha256"] == _sha256(content)

    pipeline = json.loads((FIXTURE_ROOT / "model/pipeline.json").read_text("utf-8"))
    assert pipeline["model"] == "pp-ocrv6-medium"
    assert pipeline["device"] == "directml"
    assert pipeline["cpuFallback"] == "provider-missing-only"
    assert pipeline["failClosedOnDmlError"] is True
    assert pipeline["algorithm"] == "capture-workbench-ocr-profile-v3"
    assert pipeline["models"]["det"] == {
        "modelDir": "det",
        "modelName": "PP-OCRv6_medium_det",
        "revision": "61323801669c338b7891481ec7bac61ce31b576a",
        "source": "PaddlePaddle/PP-OCRv6_medium_det_onnx",
    }
    assert pipeline["models"]["orientation"] == {
        "modelDir": "orientation",
        "modelName": "PP-LCNet_x1_0_doc_ori",
        "revision": "7330ab7039123e46af2dc03154b9969aa412c61d",
        "source": "PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx",
    }
    assert pipeline["models"]["rec"] == {
        "modelDir": "rec",
        "modelName": "PP-OCRv6_medium_rec",
        "revision": "50c7eacafc52fa7bcf4194e8cd08e46f8558504b",
        "source": "PaddlePaddle/PP-OCRv6_medium_rec_onnx",
    }
    assert [item["path"] for item in pipeline["artifacts"]] == [
        "det/inference.onnx",
        "det/inference.yml",
        "orientation/inference.onnx",
        "orientation/inference.yml",
        "rec/inference.onnx",
        "rec/inference.yml",
        "rec/ppocrv6_dict.txt",
    ]

    ocr = next(item for item in provenance["files"] if item["kind"] == "ocr-fixture")
    assert ocr["expectedText"] == "CAPTURE OCR FIXTURE"
    assert ocr["expectedEngine"] == "text-recognition"
    assert ocr["expectedModel"] == "pp-ocrv6-medium"
    assert ocr["expectedDevice"] == "directml"
    assert "audio" not in json.dumps(provenance).lower()


def test_generator_declares_the_vertical_reader_as_the_runtime_does() -> None:
    from capture_runtime.ocr.infrastructure.ocr_vertical_routing import vertical_reader_declaration

    pipeline = json.loads((FIXTURE_ROOT / "model/pipeline.json").read_text("utf-8"))
    assert generator.VERTICAL_READER == vertical_reader_declaration()
    assert pipeline["verticalReader"] == vertical_reader_declaration()


def test_generator_declares_the_page_orientation_rule_as_the_runtime_does() -> None:
    from capture_runtime.ocr.infrastructure.ocr_page_orientation import (
        page_orientation_declaration,
    )

    pipeline = json.loads((FIXTURE_ROOT / "model/pipeline.json").read_text("utf-8"))
    assert generator.PAGE_ORIENTATION == page_orientation_declaration()
    assert pipeline["pageOrientation"] == page_orientation_declaration()


def test_reference_png_is_valid_deterministic_rgb_image() -> None:
    data = (FIXTURE_ROOT / "fixtures/ocr-reference.png").read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    offset = 8
    chunks: dict[bytes, bytes] = {}
    while offset < len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        payload = data[offset + 8 : offset + 8 + length]
        chunks[kind] = chunks.get(kind, b"") + payload
        offset += 12 + length
    assert struct.unpack(">IIBBBBB", chunks[b"IHDR"]) == (1024, 256, 8, 2, 0, 0, 0)
    rows = zlib.decompress(chunks[b"IDAT"])
    assert len(rows) == 256 * (1 + 1024 * 3)
    assert b"\x00\x00\x00" in rows


def test_scanned_pdf_is_one_page_image_only_and_has_no_embedded_text() -> None:
    data = (FIXTURE_ROOT / "fixtures/ocr-scanned.pdf").read_bytes()
    document = pdfium.PdfDocument(FIXTURE_ROOT / "fixtures/ocr-scanned.pdf")
    try:
        assert len(document) == 1
        text_page = document[0].get_textpage()
        try:
            assert text_page.get_text_range() == ""
        finally:
            text_page.close()
    finally:
        document.close()
    assert b"CAPTURE OCR FIXTURE" not in data
    assert b"BT" not in data


def test_text_recognition_contains_only_project_owned_non_model_media() -> None:
    files = sorted(
        path.relative_to(FIXTURE_ROOT).as_posix()
        for path in FIXTURE_ROOT.rglob("*")
        if path.is_file()
    )
    assert files == [
        "fixtures/ocr-reference.png",
        "fixtures/ocr-scanned.pdf",
        "licenses/LICENSE.txt",
        "licenses/NOTICE.txt",
        "model/pipeline.json",
        "provenance/text-recognition.json",
    ]
    license_text = (FIXTURE_ROOT / "licenses/LICENSE.txt").read_text("utf-8")
    assert license_text.startswith("MIT License\n")
    assert "Permission is hereby granted" in license_text
    assert 'THE SOFTWARE IS PROVIDED "AS IS"' in license_text
    for path in FIXTURE_ROOT.rglob("*"):
        if not path.is_file():
            continue
        payload = path.read_bytes().lower()
        assert b"model.bin" not in payload
        if path.name == "pipeline.json":
            continue
        assert b".onnx" not in payload
        assert b".wav" not in payload
        assert b".mp3" not in payload
        assert b"private" not in payload
        assert "audio" not in path.relative_to(FIXTURE_ROOT).as_posix().lower()
