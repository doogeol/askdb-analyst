"""dist/askdb -> dist/askdb-<version>-<os>-<arch>.zip, with the README beside the executable.
On macOS the zip also holds dist/askdb.app, which the README tells people to open."""
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb import __version__  # noqa: E402

SYSTEMS = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}
MACHINES = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def write_zip(archive: Path, folders: list[Path], base: Path) -> None:
    """For images without the zip tool. ZipFile.write records the Unix mode; links are
    stored as links, the way `zip -y` does."""
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as out:
        for path in (p for folder in folders for p in sorted(folder.rglob("*"))):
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

    for name in ("LICENSE", "NOTICE"):
        shutil.copyfile(ROOT / name, folder / name)

    skill = Path("skills/askdb-visuals/SKILL.md")
    (folder / skill).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / skill, folder / skill)

    folders = [folder]
    app = dist / "askdb.app"
    if system == "macos" and app.is_dir():  # built when the desktop extra is installed (askdb.spec)
        folders.append(app)

    archive = dist / f"askdb-{version}-{target}.zip"
    archive.unlink(missing_ok=True)
    if system == "windows" or not shutil.which("zip"):
        write_zip(archive, folders, dist)
    else:  # keeps symlinks and the executable bit
        subprocess.run(["zip", "-q", "-r", "-y", str(archive), *(f.name for f in folders)], cwd=dist, check=True)
    print(archive)
    if system == "linux":  # for a server: unpacked with `tar`, which every server has
        tarball = dist / f"askdb-{version}-linux-{machine}.tar.gz"
        with tarfile.open(tarball, "w:gz") as out:
            out.add(folder, "askdb")
        print(tarball)


if __name__ == "__main__":
    main()
