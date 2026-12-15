"""Put the model of 의미 검색 in models/multilingual-e5-small, for the build (askdb.spec bundles it).

    python exe/fetch_model.py                 # from huggingface.co, at the pinned revision
    python exe/fetch_model.py --from DIR      # from files already downloaded (same names as on the hub)

Every file is checked against its pinned sha256; a mismatch leaves nothing behind. The folder is ignored
by git (the model is over GitHub's 100 MB limit). The app itself never downloads anything.
"""
import argparse
import hashlib
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb import vectors  # noqa: E402

REPO = "https://huggingface.co/intfloat/multilingual-e5-small/resolve/" + vectors.REVISION + "/"
NOTICE = """multilingual-e5-small (intfloat/multilingual-e5-small, revision {revision})
Model: Liang Wang, Nan Yang, Xiaolong Huang, Linjun Yang, Rangan Majumder, Furu Wei,
"Multilingual E5 Text Embeddings: A Technical Report", arXiv:2402.05672, 2024.
Files: onnx/model_qint8_avx512_vnni.onnx (as model.onnx) and onnx/tokenizer.json, unchanged.
Licence: MIT, as declared by the model card (license: mit) of https://huggingface.co/intfloat/multilingual-e5-small
The repository has no LICENSE file of its own; the copyright belongs to the model's authors named above.

MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the
following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO
EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
USE OR OTHER DEALINGS IN THE SOFTWARE.
"""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="given", help="a folder that already holds the files")
    parser.add_argument("--to", default=str(ROOT / "models" / vectors.NAME))
    args = parser.parse_args()
    target = Path(args.to)
    with tempfile.TemporaryDirectory(dir=target.parent if target.parent.is_dir() else None) as tmp:
        for name, (remote, expected) in vectors.FILES.items():
            got = Path(tmp) / name
            if args.given:
                shutil.copyfile(Path(args.given) / Path(remote).name, got)
            else:
                with urllib.request.urlopen(REPO + remote, timeout=600) as response, open(got, "wb") as out:
                    shutil.copyfileobj(response, out, 1 << 20)
            actual = sha256(got)
            if actual != expected:
                sys.exit(f"{remote}: sha256 {actual}, pinned {expected}")
            print(f"{name}  {got.stat().st_size} bytes  sha256 {actual}")
        (Path(tmp) / "LICENSE.txt").write_text(NOTICE.format(revision=vectors.REVISION), encoding="utf-8", newline="\n")
        target.mkdir(parents=True, exist_ok=True)
        for item in Path(tmp).iterdir():
            shutil.move(str(item), target / item.name)
    print(f"-> {target}")


if __name__ == "__main__":
    main()
