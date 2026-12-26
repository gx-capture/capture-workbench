from __future__ import annotations

import argparse
import subprocess
import sys
import zipfile
from pathlib import Path

from capture_runtime.artifact_parts import JoinedParts, archive_parts

CORE_FORBIDDEN = (
    "PIL",
    "torch",
    "cv2",
    "transformers",
    "huggingface_hub",
    "numpy",
    "onnxruntime",
    "paddleocr",
    "paddlex",
    "pypdfium2",
    "capture_runtime.workers",
)
CORE_REQUIRED = (
    "av/_core.pyd",
    "av/audio/",
    "av/container/",
    "av.libs/avcodec-",
    "av.libs/avformat-",
    "av.libs/avutil-",
    "av.libs/swresample-",
    "capture_runtime/assets/contract-set.json",
    "capture_runtime/assets/contract-set.sha256",
)
OCR_FORBIDDEN = ("transformers", "torch", "huggingface_hub")
# File names, in any folder: a PaddleX stylesheet without a licence statement.
OCR_FORBIDDEN_FILES = ("MML2OMML.XSL",)
SPEECH_FORBIDDEN = ("paddleocr", "paddlex", "pypdfium2", "cv2")
# cu128 ships these inside filenames such as cublas64_12.dll and nvJitLink_120_0.dll.
# reject() matches a path segment, which those names are not. There is no checked-in
# inventory of the CUDA worker; these stems are the runtime libraries named for this check.
CUDA_RUNTIME_LIBRARY_NAMES = (
    "cublas",
    "cudnn",
    "cudart",
    "nvrtc",
    "cufft",
    "cusparse",
    "cusolver",
    "nvjitlink",
)
_NATIVE_LIBRARY_SUFFIXES = (".dll", ".pyd", ".so", ".dylib")
OTHER_PLATFORM = ("/linux", "/darwin", "aarch64", "arm64")


def executable_inventory(path: Path, *, recursive: bool = True) -> str:
    viewer_arguments = [
        sys.executable,
        "-m",
        "PyInstaller.utils.cliutils.archive_viewer",
    ]
    if recursive:
        viewer_arguments.append("-r")
    viewer_arguments.extend(("-b", str(path)))
    result = subprocess.run(
        viewer_arguments,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        shell=False,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"could not inspect PyInstaller executable:\n{result.stdout}")
    return result.stdout.replace("\\", "/")


def zip_inventory(path: Path) -> str:
    parts = archive_parts(path.parent, path.name)
    with JoinedParts(parts) as joined, zipfile.ZipFile(joined) as source:
        return "\n".join(info.filename for info in source.infolist())


def write_inventory(path: Path | None, inventory: str) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(inventory.rstrip() + "\n", encoding="utf-8")


def _native_library_name(name: str) -> bool:
    return name.endswith(_NATIVE_LIBRARY_SUFFIXES) or ".so." in name


def cuda_runtime_libraries(inventory: str) -> list[str]:
    found: list[str] = []
    lowered = inventory.casefold().replace("\\", "/")
    for line in lowered.splitlines():
        name = line.rsplit("/", 1)[-1]
        if not _native_library_name(name):
            continue
        for token in CUDA_RUNTIME_LIBRARY_NAMES:
            if token in name and token not in found:
                found.append(token)
    return found


def reject_cuda_runtime(inventory: str, label: str) -> None:
    found = cuda_runtime_libraries(inventory)
    if found:
        raise SystemExit(f"{label} boundary violation; cuda-runtime={found}")


def reject(inventory: str, forbidden: tuple[str, ...], label: str) -> None:
    lowered = inventory.casefold().replace("\\", "/")
    found = [
        token
        for token in forbidden
        if any(
            pattern in lowered
            for pattern in (
                f"\n{token.casefold()}\n",
                f"\n{token.casefold()}.",
                f"\n{token.casefold()}/",
                f"/{token.casefold()}/",
                f"\n{token.casefold()}-",
            )
        )
    ]
    names = [line.strip(" '") for line in lowered.splitlines()]
    binary_names = [
        name for name in names if name.endswith((".dll", ".exe", ".pyd", ".so", ".dylib"))
    ]
    binary_lines = "\n".join(binary_names)
    platform_found = [token for token in OTHER_PLATFORM if token.casefold() in binary_lines]
    platform_found.extend(
        suffix
        for suffix in (".so", ".dylib")
        if any(
            name.endswith(suffix) and ("/" in name or name.startswith("lib"))
            for name in binary_names
        )
    )
    if found or platform_found:
        raise SystemExit(
            f"{label} boundary violation; forbidden={found}, other-platform={platform_found}"
        )


def reject_files(inventory: str, forbidden: tuple[str, ...], label: str) -> None:
    lowered = inventory.casefold().replace("\\", "/")
    names = {line.rsplit("/", 1)[-1] for line in lowered.splitlines()}
    found = [name for name in forbidden if name.casefold() in names]
    if found:
        raise SystemExit(f"{label} boundary violation; forbidden-files={found}")


def require(inventory: str, required: tuple[str, ...], label: str) -> None:
    lowered = inventory.casefold().replace("\\", "/")
    missing = [token for token in required if token.casefold() not in lowered]
    if missing:
        raise SystemExit(f"{label} artifact incomplete; missing={missing}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--core", type=Path)
    parser.add_argument("--ocr-worker", type=Path)
    parser.add_argument("--speech-recognition-worker", type=Path)
    parser.add_argument("--speech-recognition-cpu-worker", type=Path)
    parser.add_argument("--core-inventory", type=Path)
    parser.add_argument("--core-recursive-inventory", type=Path)
    parser.add_argument("--ocr-inventory", type=Path)
    parser.add_argument("--speech-recognition-inventory", type=Path)
    parser.add_argument("--speech-recognition-cpu-inventory", type=Path)
    arguments = parser.parse_args()
    if arguments.core:
        recursive_inventory = executable_inventory(arguments.core)
        reject(recursive_inventory, CORE_FORBIDDEN, "core")
        require(recursive_inventory, CORE_REQUIRED, "core")
        write_inventory(arguments.core_recursive_inventory, recursive_inventory)
        if arguments.core_inventory is not None:
            write_inventory(
                arguments.core_inventory,
                executable_inventory(arguments.core, recursive=False),
            )
    if arguments.ocr_worker:
        inventory = zip_inventory(arguments.ocr_worker)
        reject(inventory, OCR_FORBIDDEN, "OCR worker")
        reject_files(inventory, OCR_FORBIDDEN_FILES, "OCR worker")
        write_inventory(arguments.ocr_inventory, inventory)
    if arguments.speech_recognition_worker:
        inventory = zip_inventory(arguments.speech_recognition_worker)
        reject(inventory, SPEECH_FORBIDDEN, "Speech recognition worker")
        write_inventory(arguments.speech_recognition_inventory, inventory)
    if arguments.speech_recognition_cpu_worker:
        inventory = zip_inventory(arguments.speech_recognition_cpu_worker)
        reject(inventory, SPEECH_FORBIDDEN, "CPU speech recognition worker")
        reject_cuda_runtime(inventory, "CPU speech recognition worker")
        write_inventory(arguments.speech_recognition_cpu_inventory, inventory)
    if not any(
        (
            arguments.core,
            arguments.ocr_worker,
            arguments.speech_recognition_worker,
            arguments.speech_recognition_cpu_worker,
        )
    ):
        raise SystemExit("at least one artifact must be supplied")


if __name__ == "__main__":
    main()
