# One-folder build: python -m PyInstaller --noconfirm exe/askdb.spec  (output: dist/askdb)
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent


def submodules(package, *skip):
    return collect_submodules(package, on_error="ignore", filter=lambda name: not (skip and name.startswith(skip)))


# From the source tree and as whole folders: files added to static/ need no change here.
datas = [(str(ROOT / "askdb" / folder), f"askdb/{folder}") for folder in ("sql", "static")]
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

a = Analysis([str(ROOT / "exe" / "entry.py")], pathex=[str(ROOT)], datas=datas,
             hiddenimports=hiddenimports, excludes=["tkinter", "pytest"])
pyz = PYZ(a.pure)
# No UPX: antivirus programs flag packed executables.
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="askdb", console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="askdb", upx=False)
