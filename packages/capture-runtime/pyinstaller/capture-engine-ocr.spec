# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

root = Path(SPEC).resolve().parents[1]

hiddenimports = (
    collect_submodules("paddleocr")
    + collect_submodules("paddlex")
    + collect_submodules("onnxruntime")
    + ["PIL.BmpImagePlugin", "PIL.JpegImagePlugin", "PIL.PngImagePlugin", "PIL.WebPImagePlugin"]
)
datas = (
    collect_data_files("paddleocr")
    # PaddleX uses this stylesheet only to export formulas to Word, and it carries no
    # licence statement. verify_boundaries.py rejects an archive that contains it.
    + collect_data_files("paddlex", excludes=["**/MML2OMML.XSL"])
    + collect_data_files("pypdfium2")
)
datas += [
    (
        str(root / "src" / "capture_runtime" / "assets" / "ocr-profile.json"),
        "capture_runtime/assets",
    )
]
# Attribution for the vendored NDLOCR-Lite sources (CC BY 4.0) travels with the worker.
datas += [
    (
        str(
            root
            / "src"
            / "capture_runtime"
            / "ocr"
            / "infrastructure"
            / "_vendor"
            / "ndlocr_lite"
            / name
        ),
        "capture_runtime/ocr/infrastructure/_vendor/ndlocr_lite",
    )
    for name in ("LICENCE", "README.md")
]
for distribution in (
    "imagesize",
    "opencv-contrib-python",
    "pyclipper",
    "pypdfium2",
    "python-bidi",
    "shapely",
):
    datas += copy_metadata(distribution)
binaries = (
    collect_dynamic_libs("onnxruntime")
    + collect_dynamic_libs("pypdfium2")
    + collect_dynamic_libs("cv2")
)

a = Analysis(
    [str(root / "src" / "capture_runtime" / "workers" / "ocr_main.py")],
    pathex=[str(root / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[str(root / "pyinstaller" / "hooks")],
    excludes=[
        "av",
        "torch",
        "transformers",
        "huggingface_hub",
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="capture-engine-ocr",
    debug=False,
    strip=False,
    upx=False,
    console=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="capture-engine-ocr",
)
