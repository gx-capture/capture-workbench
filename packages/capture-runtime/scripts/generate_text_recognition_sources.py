from __future__ import annotations

import argparse
import hashlib
import json
import struct
import zlib
from pathlib import Path
from typing import Final

DET_ONNX_BYTES: Final = 62032837
DET_ONNX_SHA256: Final = "eb13b44b25bb36f89528b68720af8a61d9cf381176107f465db1757b65d086e1"
DET_YAML_BYTES: Final = 886
DET_YAML_SHA256: Final = "7298d5ead546584af2504d03355f881ac7a7bc0eb1e282d3e159277c1d0af871"
ORIENTATION_ONNX_BYTES: Final = 6788069
ORIENTATION_ONNX_SHA256: Final = "af9a0a4f317ff0709ce752067807f819cb15d883f8ecad89f28df1c6ee2d9c92"
ORIENTATION_YAML_BYTES: Final = 766
ORIENTATION_YAML_SHA256: Final = "9e195eb729a8173588cd0e8a852c8b373aa606e79e77b4ac7d8346f5426caf26"
REC_ONNX_BYTES: Final = 76554979
REC_ONNX_SHA256: Final = "9c09abf0957f7968c7586464b7397b84ad2387a0497a351af40e9acc71b673ba"
REC_YAML_BYTES: Final = 150580
REC_YAML_SHA256: Final = "991b700facf5b50a7de193468207d5f4255b538dde0d312ae3b7c7a9b6873129"
PADDLEOCR_DICT_BYTES: Final = 74947
PADDLEOCR_DICT_SHA256: Final = "b5f2bfe2bdd9448429e3e82b51c789775d9b42f2403d082b00662eb77e401c5d"
DET_REVISION: Final = "61323801669c338b7891481ec7bac61ce31b576a"
ORIENTATION_REVISION: Final = "7330ab7039123e46af2dc03154b9969aa412c61d"
REC_REVISION: Final = "50c7eacafc52fa7bcf4194e8cd08e46f8558504b"
PADDLEOCR_DICT_REVISION: Final = "b03f46425e8ff4442b268ce449e3eef758146cd4"
NDLOCR_LITE_REPOSITORY: Final = "ndl-lab/ndlocr-lite"
NDLOCR_LITE_REVISION: Final = "636d1cfeb1331f89f4048f416e49e23a09a714b5"
# Kept equal to
# capture_runtime.ocr.infrastructure.ocr_vertical_routing.vertical_reader_declaration();
# this script runs without the runtime package, and a unit test compares the two.
VERTICAL_READER: Final[dict[str, object]] = {
    "artifacts": [
        {
            "bytes": 42434,
            "path": "vertical/NDLmoji.yaml",
            "sha256": "f6ad5a2de444b495155866af811cf1a98309dcae3225db802767ea531a2dc529",
        },
        {
            "bytes": 40256763,
            "path": "vertical/deim-s-1024x1024.onnx",
            "sha256": "c156ce0c4e704bc3bf7e4016d0a87b949cffa8b3724f4b4cc696b8284c3c7373",
        },
        {
            "bytes": 299,
            "path": "vertical/ndl.yaml",
            "sha256": "0c2a6a184dd322375b76f2ce3842f8ac555d53edad0ab63655c013f4c471c5a0",
        },
        {
            "bytes": 36457393,
            "path": "vertical/parseq-ndl-24x256-30-tiny-189epoch-tegaki3-r8data-202604.onnx",
            "sha256": "9e651bae4c1a4d5254da1127e86e82e21ef62d5339b37e62d4a3d3d30831772d",
        },
        {
            "bytes": 37808553,
            "path": "vertical/parseq-ndl-24x384-50-tiny-300epoch-tegaki3-r8data-202604.onnx",
            "sha256": "49cea9db4552f19eb05c8ee202fcf74714977749b2f4c9376b127fde41b07a99",
        },
        {
            "bytes": 42588187,
            "path": "vertical/parseq-ndl-24x768-100-tiny-153epoch-tegaki3-r8data-202604.onnx",
            "sha256": "06462b0dbd5b0b8508545c8c3d485cf20dbf4ffa652fe145e69c9e7457080602",
        },
    ],
    "derivedRecognizers": {
        "artifacts": [
            {
                "bytes": 35793563,
                "sha256": "5730246a2b34af0f468a3ff425ac9ce379a4b3d7971574be0c4c7705f0e2da83",
                "source": "vertical/parseq-ndl-24x256-30-tiny-189epoch-tegaki3-r8data-202604.onnx",
            },
            {
                "bytes": 36841180,
                "sha256": "1fb8f416d3055fc25cd21623343b3d1dbcf92e57e64feafe1fac53aef81661fc",
                "source": "vertical/parseq-ndl-24x384-50-tiny-300epoch-tegaki3-r8data-202604.onnx",
            },
            {
                "bytes": 40857625,
                "sha256": "8ee4578450853d5ea02e55b8aa20f052bca528b59ca7727e61d5f027a4cf7104",
                "source": "vertical/parseq-ndl-24x768-100-tiny-153epoch-tegaki3-r8data-202604.onnx",
            },
        ],
        "level": "extended",
        "onnxruntime": "1.24.4",
        "provider": "CPUExecutionProvider",
        "storage": "engine-cache",
    },
    "detectorDevice": "cpu",
    "license": "CC-BY-4.0",
    "modelDir": "vertical",
    "recognizerDevice": "regular-pipeline-device",
    "revision": NDLOCR_LITE_REVISION,
    "routing": {
        "confidentFirstPass": 0.85,
        "minimumKanaCharacterShare": 0.05,
        "minimumReaderCharacterShare": 0.5,
        "minimumTallBoxes": 3,
        "minimumVerticalCharacterShare": 0.8,
        "tallBoxAspect": 2.0,
    },
    "source": NDLOCR_LITE_REPOSITORY,
}
# Kept equal to
# capture_runtime.ocr.infrastructure.ocr_page_orientation.page_orientation_declaration()
# in the same way.
PAGE_ORIENTATION: Final[dict[str, object]] = {
    "classifierDevice": "cpu",
    "confirmation": {
        "alikeLines": 4,
        "minimumScoreMargin": 0.2,
        "minimumVerticalScore": 0.6,
        "sampledLines": 8,
        "tallLineAspect": 1.5,
    },
}
DET_REPOSITORY: Final = "PaddlePaddle/PP-OCRv6_medium_det_onnx"
ORIENTATION_REPOSITORY: Final = "PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx"
REC_REPOSITORY: Final = "PaddlePaddle/PP-OCRv6_medium_rec_onnx"
OCR_TEXT: Final = "CAPTURE OCR FIXTURE"
IMAGE_WIDTH: Final = 1024
IMAGE_HEIGHT: Final = 256
IMAGE_SCALE: Final = 8
PNG_MEDIA_TYPE: Final = "image/png"
PDF_MEDIA_TYPE: Final = "application/pdf"

_GLYPHS: Final[dict[str, tuple[str, ...]]] = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "I": ("11111", "00100", "00100", "00100", "00100", "00100", "11111"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
}


def _canonical_json(value: object) -> bytes:

    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    checksum = struct.pack(">I", zlib.crc32(kind + payload))
    return struct.pack(">I", len(payload)) + kind + payload + checksum


def render_fixture_rgb() -> bytes:
    """Render the fixed OCR phrase with a dependency-free bitmap font."""

    pixels = bytearray(b"\xff" * (IMAGE_WIDTH * IMAGE_HEIGHT * 3))
    glyph_width = 5 * IMAGE_SCALE
    gap_width = IMAGE_SCALE
    space_width = 3 * IMAGE_SCALE
    text_width = sum(
        space_width if character == " " else glyph_width for character in OCR_TEXT
    ) + gap_width * (len(OCR_TEXT) - 1)
    x_origin = (IMAGE_WIDTH - text_width) // 2
    y_origin = (IMAGE_HEIGHT - 7 * IMAGE_SCALE) // 2

    cursor = x_origin
    for character in OCR_TEXT:
        glyph = _GLYPHS.get(character)
        if glyph is None:
            cursor += space_width + gap_width
            continue
        for row, bits in enumerate(glyph):
            for column, bit in enumerate(bits):
                if bit != "1":
                    continue
                for dy in range(IMAGE_SCALE):
                    pixel_y = y_origin + row * IMAGE_SCALE + dy
                    for dx in range(IMAGE_SCALE):
                        pixel_x = cursor + column * IMAGE_SCALE + dx
                        offset = (pixel_y * IMAGE_WIDTH + pixel_x) * 3
                        pixels[offset : offset + 3] = b"\x00\x00\x00"
        cursor += glyph_width + gap_width
    return bytes(pixels)


def render_png(rgb: bytes) -> bytes:
    rows = bytearray()
    row_bytes = IMAGE_WIDTH * 3
    for row in range(IMAGE_HEIGHT):
        rows.append(0)
        start = row * row_bytes
        rows.extend(rgb[start : start + row_bytes])
    header = struct.pack(">IIBBBBB", IMAGE_WIDTH, IMAGE_HEIGHT, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(bytes(rows), level=9))
        + _png_chunk(b"IEND", b"")
    )


def render_image_only_pdf(rgb: bytes) -> bytes:
    """Create a deterministic one-page PDF containing only the rendered image."""

    image_stream = zlib.compress(rgb, level=9)
    contents = b"q\n256 0 0 64 50 700 cm\n/Im0 Do\nQ\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 356 792] "
            b"/Resources << /XObject << /Im0 5 0 R >> >> /Contents 4 0 R >>"
        ),
        b"<< /Length "
        + str(len(contents)).encode("ascii")
        + b" >>\nstream\n"
        + contents
        + b"endstream",
        (
            b"<< /Type /XObject /Subtype /Image /Width "
            + str(IMAGE_WIDTH).encode("ascii")
            + b" /Height "
            + str(IMAGE_HEIGHT).encode("ascii")
            + b" /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length "
            + str(len(image_stream)).encode("ascii")
            + b" >>\nstream\n"
            + image_stream
            + b"\nendstream"
        ),
    ]
    output = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(output)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _license_text() -> bytes:
    return (
        b"MIT License\n\n"
        b"Copyright (c) 2026 Capture Workbench contributors\n\n"
        b"Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        b'of this software and associated documentation files (the "Software"), to deal\n'
        b"in the Software without restriction, including without limitation the rights\n"
        b"to use, copy, modify, merge, publish, distribute, sublicense, and/or sell\n"
        b"copies of the Software, and to permit persons to whom the Software is\n"
        b"furnished to do so, subject to the following conditions:\n\n"
        b"The above copyright notice and this permission notice shall be included in all\n"
        b"copies or substantial portions of the Software.\n\n"
        b'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR\n'
        b"IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,\n"
        b"FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE\n"
        b"AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER\n"
        b"LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,\n"
        b"OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE\n"
        b"SOFTWARE.\n"
    )


def _notice_text() -> bytes:
    return (
        b"Capture Workbench text recognition notice\n\n"
        b"These files contain no model weights. The fixed OCR\n"
        b"phrase is intentionally limited to `CAPTURE OCR FIXTURE`. PaddleOCR\n"
        b"and model-revision metadata identify user-directed upstream inputs; their\n"
        b"licenses and attribution remain a later Commit B/source-lock gate.\n"
    )


def _provenance(
    png: bytes,
    pdf: bytes,
    pipeline: bytes,
    license_bytes: bytes,
    notice_bytes: bytes,
) -> bytes:
    files = [
        {
            "bytes": len(license_bytes),
            "kind": "license",
            "mediaType": "text/plain",
            "path": "licenses/LICENSE.txt",
            "sha256": _sha256(license_bytes),
        },
        {
            "bytes": len(notice_bytes),
            "kind": "notice",
            "mediaType": "text/plain",
            "path": "licenses/NOTICE.txt",
            "sha256": _sha256(notice_bytes),
        },
        {
            "bytes": len(pipeline),
            "kind": "derived",
            "mediaType": "application/json",
            "path": "model/pipeline.json",
            "sha256": _sha256(pipeline),
        },
        {
            "bytes": len(png),
            "expectedDevice": "directml",
            "expectedEngine": "text-recognition",
            "expectedModel": "pp-ocrv6-medium",
            "expectedText": OCR_TEXT,
            "kind": "ocr-fixture",
            "licensePath": "licenses/LICENSE.txt",
            "mediaType": PNG_MEDIA_TYPE,
            "noticePath": "licenses/NOTICE.txt",
            "path": "fixtures/ocr-reference.png",
            "sha256": _sha256(png),
        },
        {
            "bytes": len(pdf),
            "imageOnly": True,
            "kind": "scanned-pdf-fixture",
            "licensePath": "licenses/LICENSE.txt",
            "mediaType": PDF_MEDIA_TYPE,
            "noticePath": "licenses/NOTICE.txt",
            "pageCount": 1,
            "path": "fixtures/ocr-scanned.pdf",
            "sha256": _sha256(pdf),
        },
    ]
    return _canonical_json(
        {
            "algorithm": "capture-workbench-ocr-fixtures-v1",
            "files": files,
            "fixedUpstreamRevisions": {
                "ndlocrLite": NDLOCR_LITE_REVISION,
                "paddleocrDictionary": PADDLEOCR_DICT_REVISION,
                "paddleocrDetection": DET_REVISION,
                "paddleocrPageOrientation": ORIENTATION_REVISION,
                "paddleocrRecognition": REC_REVISION,
            },
            "generator": "packages/capture-runtime/scripts/generate_text_recognition_sources.py",
            "licensePath": "licenses/LICENSE.txt",
            "noticePath": "licenses/NOTICE.txt",
            "sourceRepositories": {
                "ndlocrLite": NDLOCR_LITE_REPOSITORY,
                "paddleocrDetection": DET_REPOSITORY,
                "paddleocrPageOrientation": ORIENTATION_REPOSITORY,
                "paddleocrRecognition": REC_REPOSITORY,
            },
            "stage": "text-recognition",
        }
    )


def build_files() -> dict[str, bytes]:
    """The tracked files."""

    rgb = render_fixture_rgb()
    png = render_png(rgb)
    pdf = render_image_only_pdf(rgb)
    pipeline = _canonical_json(
        {
            "algorithm": "capture-workbench-ocr-profile-v3",
            "artifacts": [
                {
                    "bytes": DET_ONNX_BYTES,
                    "path": "det/inference.onnx",
                    "sha256": DET_ONNX_SHA256,
                },
                {
                    "bytes": DET_YAML_BYTES,
                    "path": "det/inference.yml",
                    "sha256": DET_YAML_SHA256,
                },
                {
                    "bytes": ORIENTATION_ONNX_BYTES,
                    "path": "orientation/inference.onnx",
                    "sha256": ORIENTATION_ONNX_SHA256,
                },
                {
                    "bytes": ORIENTATION_YAML_BYTES,
                    "path": "orientation/inference.yml",
                    "sha256": ORIENTATION_YAML_SHA256,
                },
                {
                    "bytes": REC_ONNX_BYTES,
                    "path": "rec/inference.onnx",
                    "sha256": REC_ONNX_SHA256,
                },
                {
                    "bytes": REC_YAML_BYTES,
                    "path": "rec/inference.yml",
                    "sha256": REC_YAML_SHA256,
                },
                {
                    "bytes": PADDLEOCR_DICT_BYTES,
                    "path": "rec/ppocrv6_dict.txt",
                    "sha256": PADDLEOCR_DICT_SHA256,
                },
            ],
            "cpuFallback": "provider-missing-only",
            "device": "directml",
            "dictionary": {
                "languageCoverage": "traditional-chinese-multilingual",
                "path": "rec/ppocrv6_dict.txt",
                "revision": PADDLEOCR_DICT_REVISION,
                "sha256": PADDLEOCR_DICT_SHA256,
            },
            "directml": {
                "enableMemPattern": False,
                "executionMode": "sequential",
                "fallbackProvider": "CPUExecutionProvider",
                "preferredProvider": "DmlExecutionProvider",
                "providerOrder": ["DmlExecutionProvider", "CPUExecutionProvider"],
                "requireExecutionEvidence": True,
            },
            "failClosedOnDmlError": True,
            "model": "pp-ocrv6-medium",
            "models": {
                "det": {
                    "modelDir": "det",
                    "modelName": "PP-OCRv6_medium_det",
                    "revision": DET_REVISION,
                    "source": DET_REPOSITORY,
                },
                "orientation": {
                    "modelDir": "orientation",
                    "modelName": "PP-LCNet_x1_0_doc_ori",
                    "revision": ORIENTATION_REVISION,
                    "source": ORIENTATION_REPOSITORY,
                },
                "rec": {
                    "modelDir": "rec",
                    "modelName": "PP-OCRv6_medium_rec",
                    "revision": REC_REVISION,
                    "source": REC_REPOSITORY,
                },
            },
            "orientation": {
                "useDocOrientationClassify": False,
                "useDocUnwarping": False,
                "useTextlineOrientation": False,
            },
            "pageOrientation": PAGE_ORIENTATION,
            "paddle": {
                "acceptedOrientationKwargs": [
                    "use_doc_orientation_classify",
                    "use_doc_unwarping",
                    "use_textline_orientation",
                ],
                "engine": "onnxruntime",
            },
            "preprocessing": {
                "contrast": {"enabled": False, "owner": "none"},
                "deskew": {"enabled": False, "owner": "none"},
                "owner": "capture-runtime",
                "render": {"colorMode": "RGB", "image": "pillow", "pdf": "pdfium"},
                "normalization": {
                    "alphaComposite": "white",
                    "exifTranspose": True,
                    "resize": "bounded-lanczos",
                },
            },
            "schemaVersion": "3",
            "verticalReader": VERTICAL_READER,
        }
    )
    license_bytes = _license_text()
    notice_bytes = _notice_text()
    return {
        "fixtures/ocr-reference.png": png,
        "fixtures/ocr-scanned.pdf": pdf,
        "licenses/LICENSE.txt": license_bytes,
        "licenses/NOTICE.txt": notice_bytes,
        "model/pipeline.json": pipeline,
        "provenance/text-recognition.json": _provenance(
            png, pdf, pipeline, license_bytes, notice_bytes
        ),
    }


def _write_or_check(root: Path, *, check: bool) -> None:
    expected = build_files()
    if check:
        tracked = {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }
        if set(tracked) != set(expected):
            raise SystemExit(
                "Text recognition fixture file set drifted: "
                f"expected {sorted(expected)}, found {sorted(tracked)}"
            )
        if tracked != expected:
            drifted = sorted(path for path in expected if tracked[path] != expected[path])
            raise SystemExit(f"Text recognition fixture bytes drifted: {', '.join(drifted)}")
        return
    for relative, content in expected.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "model-sources" / "text-recognition",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify tracked Text recognition bytes without writing files",
    )
    arguments = parser.parse_args()
    _write_or_check(arguments.output.resolve(), check=arguments.check)


if __name__ == "__main__":
    main()
