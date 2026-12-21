# One-folder build: python -m PyInstaller --noconfirm exe/askdb.spec  (output: dist/askdb)
# With the `desktop` extra installed, Windows and macOS also get `askdb-app`, the windowed desktop app
# (macOS: dist/askdb.app too). The Linux server build leaves it out.
import importlib.metadata
import importlib.util
import os
import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def submodules(package, *skip):
    return collect_submodules(package, on_error="ignore", filter=lambda name: not (skip and name.startswith(skip)))


# From the source tree and as whole folders: files added to static/ need no change here.
datas = [(str(ROOT / "askdb" / folder), f"askdb/{folder}") for folder in ("sql", "static", "data")]
datas += [(str(ROOT / "askdb" / "shim.js"), "askdb")]
# Read at run time through importlib.metadata (versions, OpenTelemetry's entry points).
for package in ("mcp", "anthropic", "duckdb", "opentelemetry-api", "python-pptx"):
    datas += copy_metadata(package, recursive=True)
# python-pptx starts every deck from its own template file.
datas += collect_data_files("pptx")
# ... and reads some of them as <pptx/oxml>/../templates/x.xml (the notes master): the operating system resolves ".."
# only through a folder that exists, and pptx/oxml is a package inside the archive, not a folder. A file puts it there.
datas += [(str(ROOT / "exe" / "pptx-oxml-folder.txt"), "pptx/oxml")]

# What is imported by name, from compiled code, or only when a file of that kind appears.
hiddenimports = ["_duckdb", "olefile", "anyio._backends._asyncio", *submodules("askdb"),
                 *submodules("duckdb", "duckdb.experimental", "duckdb.polars_io"),
                 *submodules("mcp", "mcp.cli"), *submodules("mcp_types"),
                 *submodules("anthropic", "anthropic.lib.bedrock", "anthropic.lib.vertex", "anthropic.lib.aws"),
                 *submodules("uvicorn"), *submodules("starlette"), *submodules("openpyxl"),
                 # PC-to-PC (askdb/peer*.py imports these inside functions).
                 *submodules("cryptography"),
                 *submodules("pypdf"),
                 # Decks: charts embed a workbook (xlsxwriter); lxml loads _elementpath from C.
                 *submodules("pptx"), *submodules("xlsxwriter"), "lxml._elementpath"]

# 의미 검색: the model folder (exe/fetch_model.py puts it in models/, or ASKDB_MODEL_DIR names it) and the
# runtime that reads it. Without the folder the build is as before and the app searches by words only.
MODEL = Path(os.environ.get("ASKDB_MODEL_DIR") or ROOT / "models" / "multilingual-e5-small")
if (MODEL / "model.onnx").is_file():
    for package in ("onnxruntime", "tokenizers", "numpy"):  # a model the app cannot run is not shipped
        if importlib.util.find_spec(package) is None:
            raise SystemExit(f"{MODEL} is there but {package} is not installed")
    datas += [(str(MODEL / name), "models/multilingual-e5-small") for name in ("model.onnx", "tokenizer.json", "LICENSE.txt")]
    hiddenimports += ["onnxruntime", "tokenizers", "numpy"]
# Outlook data files: libpff-python's one extension module (libpff is linked into it). LGPL: it stays a
# file of its own in _internal, so it can be replaced, and its licence texts go beside it.
if importlib.util.find_spec("pypff") is None:
    raise SystemExit("libpff-python is not installed: pip install --only-binary libpff-python '.[mail]'")
hiddenimports += ["pypff"]
datas += copy_metadata("libpff-python")
LIBPFF = Path(importlib.util.find_spec("pypff").origin).parent / f"libpff_python-{importlib.metadata.version('libpff-python')}.dist-info"
datas += [(str(LIBPFF / "licenses" / name), "licenses/libpff-python") for name in ("COPYING", "COPYING.LESSER")]
datas += [(str(ROOT / "askdb" / "NOTICE-libpff.txt"), "licenses/libpff-python"), (str(ROOT / "askdb" / "NOTICE-libpff.txt"), "askdb")]
datas += [(str(ROOT / name), "licenses/askdb") for name in ("LICENSE", "NOTICE")]
datas += [(str(ROOT / "askdb" / "NOTICE-diagram-design.txt"), "askdb")]   # the look of the diagrams (MIT)
datas += [(str(ROOT / "askdb" / "koguard_hanja.txt"), "askdb")]   # koguard reads it next to its module (the hanja readings)

if sys.platform == "win32":  # zoneinfo finds its zones in the tzdata package
    datas += collect_data_files("tzdata")
    hiddenimports += submodules("tzdata")

DESKTOP = sys.platform in ("win32", "darwin") and importlib.util.find_spec("webview") is not None
if DESKTOP:  # pywebview's own hook brings its scripts and the WebView2 loader DLLs
    datas += collect_data_files("webview")
    if sys.platform == "win32":
        hiddenimports += ["webview.platforms.winforms", "webview.platforms.edgechromium", "clr", "pythonnet",
                          *submodules("clr_loader")]
    else:
        hiddenimports += ["webview.platforms.cocoa"]

a = Analysis([str(ROOT / "exe" / "entry.py")], pathex=[str(ROOT)], datas=datas,
             # huggingface_hub would only download models: the app never does. _build: a build script the
             # libpff-python wheel installs.
             hiddenimports=hiddenimports, excludes=["tkinter", "pytest", "huggingface_hub", "_build"])
pyz = PYZ(a.pure)
# No UPX: antivirus programs flag packed executables.
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="askdb", console=True, upx=False)
programs = [exe]
if DESKTOP:
    programs.append(EXE(pyz, a.scripts, [], exclude_binaries=True, name="askdb-app", console=False, upx=False,
                        icon=str(ROOT / "exe" / "askdb.ico") if sys.platform == "win32" else None,
                        manifest=str(ROOT / "exe" / "askdb-app.manifest") if sys.platform == "win32" else None))
coll = COLLECT(*programs, a.binaries, a.datas, name="askdb", upx=False)
if DESKTOP and sys.platform == "darwin":
    BUNDLE(coll, name="askdb.app", bundle_identifier="com.askdb.app", version=VERSION,
           icon=str(ROOT / "exe" / "askdb.icns"),
           info_plist={"CFBundleExecutable": "askdb-app", "NSHighResolutionCapable": True})
