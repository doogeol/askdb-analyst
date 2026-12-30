"""exe/make_zip.py: the macOS zip holds askdb.app, which README.txt tells people to open."""
import importlib.util
import os
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("system, app, with_tool", [("Darwin", True, False), ("Darwin", True, True),
                                                    ("Darwin", False, False), ("Windows", True, False),
                                                    ("Linux", False, False)])
def test_what_the_zip_holds(tmp_path, monkeypatch, system, app, with_tool):
    if with_tool and not shutil.which("zip"):
        pytest.skip("no zip tool")
    spec = importlib.util.spec_from_file_location("make_zip", ROOT / "exe" / "make_zip.py")
    make_zip = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(make_zip)
    (tmp_path / "exe").mkdir()
    shutil.copy(ROOT / "exe" / "README.txt", tmp_path / "exe")
    for name in ("LICENSE", "NOTICE"):
        shutil.copy(ROOT / name, tmp_path)
    skill = Path("skills/askdb-visuals/SKILL.md")
    (tmp_path / skill).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / skill, tmp_path / skill)
    dist = tmp_path / "dist"
    (dist / "askdb").mkdir(parents=True)
    (dist / "askdb" / "askdb").write_text("x")
    if app:
        (dist / "askdb.app" / "Contents").mkdir(parents=True)
        (dist / "askdb.app" / "Contents" / "Info.plist").write_text("x")
        if os.name != "nt":
            (dist / "askdb.app" / "Contents" / "link").symlink_to("Info.plist")
    monkeypatch.setattr(make_zip, "ROOT", tmp_path)
    monkeypatch.setattr(make_zip.platform, "system", lambda: system)
    monkeypatch.delenv("GITHUB_REF_TYPE", raising=False)
    if not with_tool:
        monkeypatch.setattr(make_zip.shutil, "which", lambda name: None)
    make_zip.main()
    (archive,) = dist.glob("*.zip")
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        assert z.read("askdb/" + skill.as_posix()) == (ROOT / skill).read_bytes()
        for name in ("LICENSE", "NOTICE"):
            assert z.read("askdb/" + name) == (ROOT / name).read_bytes()
        assert "MITNC-1.0" in z.read("askdb/README.txt").decode("utf-8-sig")
    if system == "Linux":
        with tarfile.open(next(dist.glob("*.tar.gz"))) as archive_tar:
            assert archive_tar.extractfile("askdb/" + skill.as_posix()).read() == (ROOT / skill).read_bytes()
            for name in ("LICENSE", "NOTICE"):
                assert archive_tar.extractfile("askdb/" + name).read() == (ROOT / name).read_bytes()
    assert "askdb/README.txt" in names and "askdb/askdb" in names
    assert ("askdb.app/Contents/Info.plist" in names) == (app and system == "Darwin")
    if app and system == "Darwin" and os.name != "nt":
        assert "askdb.app/Contents/link" in names
