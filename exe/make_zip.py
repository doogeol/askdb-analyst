"""dist/askdb -> dist/askdb-<version>-<os>-<arch>.zip, with the README beside the executable."""
import os
import platform
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb import __version__  # noqa: E402

SYSTEMS = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}
MACHINES = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def write_zip(archive: Path, folder: Path, base: Path) -> None:
    """For images without the zip tool. ZipFile.write records the Unix mode; links are
    stored as links, the way `zip -y` does."""
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as out:
        for path in sorted(folder.rglob("*")):
            name = path.relative_to(base).as_posix()
            if path.is_symlink():
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                out.writestr(info, os.readlink(path))
            else:
                out.write(path, name)


def main() -> None:
    dist = ROOT / "dist"
    folder = dist / "askdb"
    system, machine = SYSTEMS[platform.system()], platform.machine().lower()
    target = f"{system}-{MACHINES.get(machine, machine)}"
    # A tag build is named after its tag.
    tag = os.environ.get("GITHUB_REF_NAME", "") if os.environ.get("GITHUB_REF_TYPE") == "tag" else ""
    version = tag.removeprefix("v") or __version__

    text = (ROOT / "exe" / "README.txt").read_text(encoding="utf-8")
    text = text.replace("@VERSION@", version).replace("@PLATFORM@", target)
    # With a BOM and CRLF, so that every Windows Notepad shows the Korean text.
    (folder / "README.txt").write_text(text, encoding="utf-8-sig", newline="\r\n")

    archive = dist / f"askdb-{version}-{target}.zip"
    archive.unlink(missing_ok=True)
    if system == "windows" or not shutil.which("zip"):
        write_zip(archive, folder, dist)
    else:  # keeps symlinks and the executable bit
        subprocess.run(["zip", "-q", "-r", "-y", str(archive), "askdb"], cwd=dist, check=True)
    print(archive)


if __name__ == "__main__":
    main()
