# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all
from PyInstaller.building.datastruct import TOC
import os

_DEBUG = os.environ.get("PD_CONSOLE") == "1"

datas = []
binaries = []
hiddenimports = []

for pkg in ("faster_whisper", "ctranslate2", "av", "sounddevice", "soundfile",
            "PIL"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception as exc:
        print(f"collect_all({pkg}) skipped: {exc}")

# onnxruntime is only used for the small Silero VAD model: keep the CPU
# runtime, drop the huge CUDA/TensorRT providers.
hiddenimports += ["tokenizers", "huggingface_hub", "onnxruntime",
                  "onnxruntime.capi._pybind_state", "PIL.ImageTk"]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "torch", "torchaudio", "torchvision", "tensorflow", "transformers",
        "sklearn", "scipy", "pandas", "matplotlib", "sympy", "numba", "llvmlite",
        "dask", "pyarrow", "cv2", "IPython", "jupyter", "notebook", "pytest",
        "uvicorn", "fastapi", "starlette", "gradio", "nvidia", "tkinter.test",
        "test", "tcltest", "pydoc_data", "imageio", "imageio_ffmpeg",
        "pystray", "speech_recognition",
    ],
    noarchive=False,
    optimize=0,
)

_BAD = ("torch\\", "\\torch\\", "imageio_ffmpeg", "\\imageio\\",
        "onnxruntime_providers_cuda", "onnxruntime_providers_tensorrt",
        "onnxruntime_providers_dml")


def _keep(entry):
    dest = entry[0].lower().replace("/", "\\")
    return not any(b in dest for b in _BAD)


a.binaries = TOC([x for x in a.binaries if _keep(x)])
a.datas = TOC([x for x in a.datas if _keep(x)])

pyz = PYZ(a.pure)

_NAME = "PersianDictationDebug" if _DEBUG else "PersianDictation"

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=_NAME,
    icon="assets/persian_dictation.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=_DEBUG,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name=_NAME,
)
