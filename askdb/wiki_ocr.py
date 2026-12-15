"""Readers of the words in a picture (design wiki more §1.2). Everything runs on this PC: nothing is
installed and no picture leaves it.

An engine gives `available() -> (bool, why)` and `read(paths) -> {path: text or an Exception}`.
`paths` are files `wiki_text` listed and sniffed, never anything from a request.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

from . import osdep

TIMEOUT = 60
NO_ENGINE = "이 PC에서는 그림 속 글자를 읽을 수 없습니다. HTML 문서의 글자는 찾을 수 있습니다."


class Failed(RuntimeError):
    """One picture, or a whole batch, that could not be read."""


class Reading(NamedTuple):
    """What `read_words` gives for one picture: the text, and each word with its box in the pixels of the
    file that was read (`{"t", "x", "y", "w", "h"}`), the file's size when the engine told it."""
    text: str
    words: list
    width: int | None
    height: int | None


class Tesseract:
    """Only when a `tesseract` with Korean data is already on PATH; askdb never installs one."""
    name, label = "tesseract", "이 PC에 설치된 Tesseract(한국어)"

    def __init__(self):
        self._found: tuple[bool, str] | None = None
        self.path: str | None = None

    def available(self) -> tuple[bool, str]:
        if self._found is None:
            self.path = shutil.which("tesseract")
            self._found = (False, NO_ENGINE)
            if self.path:
                try:
                    out = self.run("--list-langs")
                    if "kor" in out.split():
                        self._found = (True, "")
                except Failed:
                    pass
        return self._found

    def run(self, *args: str) -> str:
        try:
            done = subprocess.run([self.path, *args], capture_output=True, timeout=TIMEOUT,
                                  stdin=subprocess.DEVNULL, **osdep.hidden_options())
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Failed(type(exc).__name__) from None
        if done.returncode:
            raise Failed(f"exit {done.returncode}")
        return done.stdout.decode("utf-8", "replace")

    def read(self, paths: list[Path]) -> dict:
        out = {}
        for path in paths:
            try:
                out[path] = self.run(str(path), "stdout", "-l", "kor+eng")
            except Failed as exc:
                out[path] = exc
        return out


    max_side = 8000

    def read_words(self, paths: list[Path]) -> dict:
        out = {}
        for path in paths:
            try:
                out[path] = self.parse_tsv(self.run(str(path), "stdout", "-l", "kor+eng", "tsv"))
            except Failed as exc:
                out[path] = exc
        return out

    @staticmethod
    def parse_tsv(tsv: str) -> Reading:
        """Tesseract's `tsv` output: level 5 rows are words (left, top, width, height, conf, text)."""
        words, lines, last, size = [], [], None, [None, None]
        for row in tsv.splitlines()[1:]:
            cols = row.split("\t")
            if len(cols) < 12:
                continue
            try:
                level, block, par, line = (int(c) for c in cols[:5][:1] + cols[2:5])
                x, y, w, h = (int(c) for c in cols[6:10])
            except ValueError:
                continue
            if level == 1:
                size = [w, h]
            elif level == 5 and cols[11].strip():
                words.append({"t": cols[11].strip(), "x": x, "y": y, "w": w, "h": h})
                key = (block, par, line)
                if key != last:
                    lines.append([])
                    last = key
                lines[-1].append(cols[11].strip())
        return Reading("\n".join(" ".join(line) for line in lines), words, size[0], size[1])


# The whole script, constant: no name, path or other text is ever put into it. It holds no double quote, so that
# it goes through the Windows command line unchanged. Picture paths come as JSON (ASCII only) on stdin;
# every reply is one JSON line, the words in base64 of UTF-8 so that no console code page touches them.
SCRIPT = r"""$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $null = $task.Wait(-1); $task.Result }
function Say($value) { [Console]::Out.WriteLine((ConvertTo-Json -Compress -InputObject $value)) }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('ko'))
$korean = $null -ne $engine
if (-not $korean) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
Say @{ready = ($null -ne $engine); korean = $korean; max = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension}
$paths = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
$i = 0
foreach ($path in $paths) {
  try {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
      $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
      $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
      $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
      $text = ($result.Lines | ForEach-Object { $_.Text }) -join [string][char]10
      $list = New-Object System.Collections.ArrayList
      foreach ($line in $result.Lines) { foreach ($word in $line.Words) { $r = $word.BoundingRect; $null = $list.Add(@{t = [string]$word.Text; x = [int][Math]::Round($r.X); y = [int][Math]::Round($r.Y); w = [int][Math]::Round($r.Width); h = [int][Math]::Round($r.Height)}) } }
      $words = ConvertTo-Json -Compress -InputObject @($list)
      $width = [int]$bitmap.PixelWidth
      $height = [int]$bitmap.PixelHeight
    } finally { $stream.Dispose() }
    Say @{i = $i; text = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$text)); words = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$words)); width = $width; height = $height}
  } catch {
    Say @{i = $i; error = $_.Exception.GetType().Name}
  }
  $i++
}
"""
NO_KOREAN = "Windows에 한국어 글자 인식이 없습니다. 설치는 관리자 권한이 필요할 수 있습니다."


class WinOcr:
    """The OCR that is part of Windows 10/11, called through Windows PowerShell as a child process.
    **Not yet verified on a Windows PC** (design wiki more §8, step 9a)."""
    name, label = "winocr", "이 PC의 Windows 글자 인식(한국어)"
    max_side = 8000   # a little under the engine's own limit (about 10,000), which `available` reads

    def __init__(self):
        self._found: tuple[bool, str] | None = None

    def command(self) -> list[str]:
        root = os.environ.get("SystemRoot") or r"C:\Windows"   # a full path: no `powershell` of PATH
        exe = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        return [exe, "-NoProfile", "-NonInteractive", "-Command", SCRIPT]

    def run(self, paths: list[str]) -> tuple[dict, list[dict]]:
        """(the engine line, one line a picture that was done)."""
        try:
            child = subprocess.Popen(self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, **osdep.hidden_options())
        except OSError as exc:
            raise Failed(type(exc).__name__) from None
        try:
            out, _ = child.communicate(json.dumps(paths).encode("ascii"), timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            osdep.kill_tree(child.pid, child.poll() is None)
            child.kill()   # in case the tree could not be ended
            child.communicate()
            raise Failed("시간 초과") from None
        lines = []
        for line in out.decode("utf-8", "replace").splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                lines.append(value)
        if not lines or "ready" not in lines[0]:   # blocked by policy, or the types are not there
            raise Failed("Windows PowerShell에서 글자 인식을 열지 못했습니다.")
        return lines[0], lines[1:]

    def available(self) -> tuple[bool, str]:
        if not osdep.WINDOWS:
            return False, NO_ENGINE
        if self._found is None:
            try:
                head, _ = self.run([])
                if type(head.get("max")) is int and head["max"] > 100:
                    self.max_side = min(head["max"] - 100, 10_000)
                ok = head.get("ready") is True and head.get("korean") is True
                self._found = (ok, "" if ok else NO_KOREAN)
            except Failed as exc:
                self._found = (False, f"{NO_ENGINE} ({exc})")
        return self._found

    def read(self, paths: list[Path]) -> dict:
        _, lines = self.run([str(path) for path in paths])
        out: dict = {path: Failed("no reply") for path in paths}
        for line in lines:
            at = line.get("i")
            if type(at) is not int or not 0 <= at < len(paths):
                continue
            try:
                out[paths[at]] = base64.b64decode(line["text"], validate=True).decode("utf-8", "replace")
            except (KeyError, TypeError, ValueError):
                out[paths[at]] = Failed(str(line.get("error") or "bad reply")[:100])
        return out

    def read_words(self, paths: list[Path]) -> dict:
        """Like `read`, with the box of every word. **Not yet verified on a Windows PC.**"""
        _, lines = self.run([str(path) for path in paths])
        out: dict = {path: Failed("no reply") for path in paths}
        for line in lines:
            at = line.get("i")
            if type(at) is not int or not 0 <= at < len(paths):
                continue
            try:
                text = base64.b64decode(line["text"], validate=True).decode("utf-8", "replace")
                words = []
                if line.get("words"):
                    raw = json.loads(base64.b64decode(line["words"], validate=True).decode("utf-8", "replace"))
                    for item in raw if isinstance(raw, list) else []:
                        if (isinstance(item, dict) and isinstance(item.get("t"), str)
                                and all(type(item.get(k)) is int for k in "xywh")):
                            words.append({k: item[k] for k in ("t", "x", "y", "w", "h")})
                size = [line.get(k) if type(line.get(k)) is int else None for k in ("width", "height")]
                out[paths[at]] = Reading(text, words, *size)
            except (KeyError, TypeError, ValueError):
                out[paths[at]] = Failed(str(line.get("error") or "bad reply")[:100])
        return out


def powershell(script: str, jobs: list, timeout: float = TIMEOUT) -> list[dict]:
    """Run a constant Windows PowerShell script with `jobs` (JSON, ASCII) on stdin; every JSON line it
    prints, the first being its `ready` line. Raises Failed. Used by `imgtools` for pixel work."""
    engine = WinOcr()
    command = engine.command()
    command[-1] = script
    try:
        child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, **osdep.hidden_options())
    except OSError as exc:
        raise Failed(type(exc).__name__) from None
    try:
        out, _ = child.communicate(json.dumps(jobs).encode("ascii"), timeout=timeout)
    except subprocess.TimeoutExpired:
        osdep.kill_tree(child.pid, child.poll() is None)
        child.kill()
        child.communicate()
        raise Failed("시간 초과") from None
    lines = []
    for line in out.decode("utf-8", "replace").splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            lines.append(value)
    if not lines or "ready" not in lines[0]:
        raise Failed("Windows PowerShell에서 실행하지 못했습니다.")
    return lines


ENGINES = [WinOcr(), Tesseract()]   # tried in this order


def pick() -> tuple[object | None, str]:
    """(the engine to use, "") or (None, why there is none)."""
    why = NO_ENGINE
    for engine in ENGINES:
        ok, said = engine.available()
        if ok:
            return engine, ""
        why = said or why
    return None, why
