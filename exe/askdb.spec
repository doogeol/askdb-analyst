# One-folder build: python -m PyInstaller --noconfirm exe/askdb.spec  (output: dist/askdb)
# With the `desktop` extra installed, Windows and macOS also get `askdb-app`, the windowed desktop app
# (macOS: dist/askdb.app too). The Linux server build leaves it out.
import importlib.util
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent


def submodules(package, *skip):
    return collect_submodules(package, on_error="ignore", filter=lambda name: not (skip and name.startswith(skip)))


# From the source tree and as whole folders: files added to static/ need no change here.
datas = [(str(ROOT / "askdb" / folder), f"askdb/{folder}") for folder in ("sql", "static")]
datas += [(str(ROOT / "askdb" / "shim.js"), "askdb")]
# Read at run time through importlib.metadata (versions, OpenTelemetry's entry points).
for package in ("mcp", "anthropic", "duckdb", "opentelemetry-api", "python-pptx"):
    datas += copy_metadata(package, recursive=True)
# python-pptx starts every deck from its own template file.
datas += collect_data_files("pptx")

# What is imported by name, from compiled code, or only when a file of that kind appears.
hiddenimports = ["_duckdb", "olefile", "anyio._backends._asyncio", *submodules("askdb"),
                 *submodules("duckdb", "duckdb.experimental", "duckdb.polars_io"),
                 *submodules("mcp", "mcp.cli"), *submodules("mcp_types"),
                 *submodules("anthropic", "anthropic.lib.bedrock", "anthropic.lib.vertex", "anthropic.lib.aws"),
                 *submodules("uvicorn"), *submodules("starlette"), *submodules("openpyxl"),
                 *submodules("pypdf"),
                 # Decks: charts embed a workbook (xlsxwriter); lxml loads _elementpath from C.
                 *submodules("pptx"), *submodules("xlsxwriter"), "lxml._elementpath"]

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
             hiddenimports=hiddenimports, excludes=["tkinter", "pytest"])
pyz = PYZ(a.pure)
# No UPX: antivirus programs flag packed executables.
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="askdb", console=True, upx=False)
programs = [exe]
if DESKTOP:
    programs.append(EXE(pyz, a.scripts, [], exclude_binaries=True, name="askdb-app", console=False, upx=False,
                        manifest=str(ROOT / "exe" / "askdb-app.manifest") if sys.platform == "win32" else None))
coll = COLLECT(*programs, a.binaries, a.datas, name="askdb", upx=False)
if DESKTOP and sys.platform == "darwin":
    BUNDLE(coll, name="askdb.app", bundle_identifier="com.askdb.app",
           info_plist={"CFBundleExecutable": "askdb-app", "NSHighResolutionCapable": True})
