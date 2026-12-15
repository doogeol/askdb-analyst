"""Pixel and file tools for pictures (design spec images §2.6). Nothing is installed and no model is called.

What needs no tool at all: reading the size of a picture from its first bytes (`sniff`), PNG decoding and
cropping (`zlib`), a 9x8 hash, finding pictures inside a PDF or a pptx. What needs the OS: cropping or
shrinking a JPEG, rendering a PDF page. Windows does that through its own WinRT (the same PowerShell child
`wiki_ocr` uses; **not yet verified on a Windows PC**), macOS through `sips`; elsewhere the tool says "none"
(`None`) and the caller sends the picture whole.
"""
from __future__ import annotations

import html
import os
import re
import struct
import subprocess
import tempfile
import time
import zipfile
import zlib
from pathlib import Path
from typing import Iterator, NamedTuple

from . import extract, osdep

MAX_DECODE = 24_000_000  # bytes of pixels that pure Python will unfilter
MAX_PICTURE = 20_000_000  # one picture taken out of a file
TOOL_TIMEOUT = 60
PNG_SIG = b"\x89PNG\r\n\x1a\n"
ZIPPED = {".emz": "emf", ".wmz": "wmf"}


class Sniffed(NamedTuple):
    format: str
    width: int | None
    height: int | None


# --- what a file is, from its first bytes -----------------------------------------------------------

def sniff(data: bytes) -> Sniffed | None:
    head = data[:4096]
    try:
        if head.startswith(PNG_SIG) and head[12:16] == b"IHDR":
            return Sniffed("png", *struct.unpack(">II", head[16:24]))
        if head.startswith(b"\xff\xd8"):
            return Sniffed("jpg", *_jpeg_size(data))
        if head[:6] in (b"GIF87a", b"GIF89a"):
            return Sniffed("gif", *struct.unpack("<HH", head[6:10]))
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            return Sniffed("webp", *_webp_size(head))
        if head[:2] == b"BM" and len(head) >= 26:
            w, h = struct.unpack("<ii", head[18:26])
            return Sniffed("bmp", w, abs(h))
        if head[:4] in (b"II*\x00", b"MM\x00*"):
            return Sniffed("tiff", *_tiff_size(data))
        if head[:12] == b"\x00\x00\x00\x0cjP  \r\n\x87\n":
            return Sniffed("jp2", None, None)
        if len(head) >= 44 and head[40:44] == b" EMF" and head[:4] == b"\x01\x00\x00\x00":
            left, top, right, bottom = struct.unpack("<4i", head[8:24])
            return Sniffed("emf", max(right - left + 1, 0) or None, max(bottom - top + 1, 0) or None)
        if head[:4] == b"\xd7\xcd\xc6\x9a" and len(head) >= 14:
            left, top, right, bottom = struct.unpack("<4h", head[6:14])
            return Sniffed("wmf", abs(right - left) or None, abs(bottom - top) or None)
        if head[:6] in (b"\x01\x00\x09\x00\x00\x03", b"\x02\x00\x09\x00\x00\x03"):
            return Sniffed("wmf", None, None)
        text = head[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
        if text[:5] == b"<?xml" or text[:4] == b"<svg":
            if re.search(rb"<svg[\s>]", head[:4096]):
                return Sniffed("svg", None, None)
    except (struct.error, ValueError):
        return None
    return None


def _jpeg_size(data: bytes) -> tuple[int | None, int | None]:
    at, end = 2, min(len(data), 4_000_000)
    while at + 9 < end:
        if data[at] != 0xFF:
            at += 1
            continue
        marker = data[at + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
            at += 1 if marker == 0xFF else 2
            continue
        size = struct.unpack(">H", data[at + 2:at + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return width, height
        at += 2 + max(size, 2)
    return None, None


def _webp_size(head: bytes) -> tuple[int | None, int | None]:
    kind = head[12:16]
    if kind == b"VP8X":
        return (int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1)
    if kind == b"VP8L":
        bits = int.from_bytes(head[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if kind == b"VP8 ":
        w, h = struct.unpack("<HH", head[26:30])
        return w & 0x3FFF, h & 0x3FFF
    return None, None


def _tiff_size(data: bytes) -> tuple[int | None, int | None]:
    order = "<" if data[:2] == b"II" else ">"
    (offset,) = struct.unpack(order + "I", data[4:8])
    (count,) = struct.unpack(order + "H", data[offset:offset + 2])
    found = {}
    for k in range(min(count, 64)):
        tag, kind, _, value = struct.unpack(order + "HHII", data[offset + 2 + 12 * k:offset + 14 + 12 * k])
        if tag in (256, 257):
            found[tag] = value >> 16 if kind == 3 and order == ">" else value & 0xFFFF if kind == 3 else value
    return found.get(256), found.get(257)


def unzip_metafile(data: bytes, limit: int = MAX_PICTURE) -> bytes | None:
    """The bytes inside a gzip (`.emz`, `.wmz`), at most `limit`; None when it is not gzip or too big."""
    if data[:2] != b"\x1f\x8b":
        return None
    unpacker = zlib.decompressobj(31)
    try:
        out = unpacker.decompress(data, limit + 1)
    except zlib.error:
        return None
    return None if len(out) > limit else out


# --- PNG in pure Python ---------------------------------------------------------------------------------

def png_encode(width: int, height: int, channels: int, pixels: bytes) -> bytes:
    mode = {1: 0, 2: 4, 3: 2, 4: 6}[channels]
    stride = width * channels
    raw = b"".join(b"\x00" + pixels[y * stride:(y + 1) * stride] for y in range(height))

    def chunk(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    return (PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, mode, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def png_decode(data: bytes) -> tuple[int, int, int, bytes] | None:
    """(width, height, channels, pixels) of an 8-bit, non-interlaced, non-palette PNG, else None."""
    if not data.startswith(PNG_SIG):
        return None
    at, header, idat = 8, None, []
    while at + 8 <= len(data):
        size, name = struct.unpack(">I4s", data[at:at + 8])
        body = data[at + 8:at + 8 + size]
        if name == b"IHDR":
            header = struct.unpack(">IIBBBBB", body[:13])
        elif name == b"IDAT":
            idat.append(body)
        elif name == b"IEND":
            break
        at += 12 + size
    if not header:
        return None
    width, height, depth, mode, _, _, interlace = header
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(mode)
    if channels is None or depth != 8 or interlace or width * height * channels > MAX_DECODE:
        return None
    stride = width * channels
    try:
        unpacker = zlib.decompressobj()
        raw = unpacker.decompress(b"".join(idat), (stride + 1) * height + 1)
    except zlib.error:
        return None
    if len(raw) != (stride + 1) * height:
        return None
    out = bytearray(stride * height)
    for y in range(height):
        kind, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        above = out[(y - 1) * stride:y * stride] if y else bytes(stride)
        if kind == 1:
            for x in range(channels, stride):
                line[x] = (line[x] + line[x - channels]) & 255
        elif kind == 2:
            for x in range(stride):
                line[x] = (line[x] + above[x]) & 255
        elif kind == 3:
            for x in range(stride):
                left = line[x - channels] if x >= channels else 0
                line[x] = (line[x] + ((left + above[x]) >> 1)) & 255
        elif kind == 4:
            for x in range(stride):
                a = line[x - channels] if x >= channels else 0
                b = above[x]
                c = above[x - channels] if x >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        elif kind != 0:
            return None
        out[y * stride:(y + 1) * stride] = line
    return width, height, channels, bytes(out)


def _png_crop(data: bytes, box: tuple[int, int, int, int]) -> bytes | None:
    got = png_decode(data)
    if not got:
        return None
    width, height, channels, pixels = got
    x, y, w, h = box
    x, y = max(x, 0), max(y, 0)
    w, h = min(w, width - x), min(h, height - y)
    if w <= 0 or h <= 0:
        return None
    stride = width * channels
    rows = b"".join(pixels[(y + r) * stride + x * channels:(y + r) * stride + (x + w) * channels] for r in range(h))
    return png_encode(w, h, channels, rows)


def png_scale_up(data: bytes, factor: int) -> bytes | None:
    """A PNG enlarged by a whole factor (nearest neighbour): small text is read better when it is bigger."""
    got = png_decode(data)
    if not got or factor < 1:
        return None
    width, height, channels, pixels = got
    stride, rows = width * channels, []
    for y in range(height):
        row = pixels[y * stride:(y + 1) * stride]
        wide = b"".join(row[x * channels:(x + 1) * channels] * factor for x in range(width))
        rows.extend([wide] * factor)
    return png_encode(width * factor, height * factor, channels, b"".join(rows))


def _gray(got) -> tuple[int, int, bytes]:
    width, height, channels, pixels = got
    if channels in (1, 2):
        step = channels
        return width, height, bytes(pixels[0::step])
    step = channels
    r, g, b = pixels[0::step], pixels[1::step], pixels[2::step]
    return width, height, bytes((299 * r[i] + 587 * g[i] + 114 * b[i]) // 1000 for i in range(len(r)))


def dhash(data: bytes) -> str | None:
    """A 64-bit difference hash from a 9x8 grey reduction (hex), for PNG only: pictures that differ by
    a few pixels (an empty page background) hash alike."""
    got = png_decode(data)
    if not got:
        return None
    width, height, gray = _gray(got)
    cells = []
    for gy in range(8):
        y0, y1 = gy * height // 8, max((gy + 1) * height // 8, gy * height // 8 + 1)
        row = []
        for gx in range(9):
            x0, x1 = gx * width // 9, max((gx + 1) * width // 9, gx * width // 9 + 1)
            total = count = 0
            for y in range(y0, y1, max((y1 - y0) // 4, 1)):
                for x in range(x0, x1, max((x1 - x0) // 4, 1)):
                    total += gray[y * width + x]
                    count += 1
            row.append(total / count)
        cells.append(row)
    bits = 0
    for row in cells:
        for k in range(8):
            bits = (bits << 1) | (row[k] > row[k + 1])
    return f"{bits:016x}"


def is_flat(data: bytes) -> bool | None:
    """One colour all over (PNG only; None when it cannot be told)."""
    got = png_decode(data)
    if not got:
        return None
    width, height, channels, pixels = got
    return pixels == pixels[:channels] * (width * height)


def tiles(width: int, height: int, max_side: int, overlap: float = 0.1,
          max_n: int | None = None) -> list[tuple[int, int, int, int]]:
    """(x, y, w, h) tiles of at most `max_side` a side that overlap by `overlap` of a side; the whole
    picture as one tile when it fits. With `max_n` the tiles that would exceed it are not made."""
    if width <= max_side and height <= max_side:
        return [(0, 0, width, height)]
    step = max(int(max_side * (1 - overlap)), 1)

    def starts(total: int) -> list[int]:
        if total <= max_side:
            return [0]
        out = list(range(0, total - max_side, step))
        return out + [total - max_side]

    out = [(x, y, min(max_side, width - x), min(max_side, height - y)) for y in starts(height) for x in starts(width)]
    return out[:max_n] if max_n else out


# --- the OS tools --------------------------------------------------------------------------------------

def backend() -> str | None:
    """"windows", "sips" or None: what can crop, shrink and convert a picture here."""
    if osdep.WINDOWS:
        return "windows"
    if osdep.macos() and osdep.which("sips"):
        return "sips"
    return None


def _run(argv: list[str]) -> bool:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=TOOL_TIMEOUT, stdin=subprocess.DEVNULL,
                              **osdep.hidden_options())
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


EXT = {"png": ".png", "jpg": ".jpg", "gif": ".gif", "webp": ".webp", "bmp": ".bmp", "tiff": ".tif",
       "emf": ".emf", "wmf": ".wmf"}

# The pixel script: constant, no double quote, jobs as JSON on stdin, one JSON line a job. Ops:
#   convert {src,dst,crop:[x,y,w,h]|null,max:int}  a file in a format Windows decodes -> PNG (cropped, or shrunk)
#   gdi {src,dst}                                    an EMF/WMF -> PNG through System.Drawing
#   pdf {src,dst,page,width}                         a page (0-based) of a PDF -> PNG through Windows.Data.Pdf
PIXEL_SCRIPT = r"""$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Drawing
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapEncoder,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapTransform,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument,Windows.Data.Pdf,ContentType=WindowsRuntime]
$ext = [System.WindowsRuntimeSystemExtensions]
$asTask = ($ext.GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$asAction = ($ext.GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]
function Await($op, $type) { $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $null = $task.Wait(-1); $task.Result }
function AwaitAction($op) { $task = $asAction.Invoke($null, @($op)); $null = $task.Wait(-1) }
function Say($value) { [Console]::Out.WriteLine((ConvertTo-Json -Compress -InputObject $value)) }
function SavePng($bitmap, $dst) {
  $mem = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
  $enc = Await ([Windows.Graphics.Imaging.BitmapEncoder]::CreateAsync([Windows.Graphics.Imaging.BitmapEncoder]::PngEncoderId, $mem)) ([Windows.Graphics.Imaging.BitmapEncoder])
  $enc.SetSoftwareBitmap($bitmap)
  AwaitAction ($enc.FlushAsync())
  $mem.Seek(0)
  $net = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($mem)
  $out = [System.IO.File]::Create($dst)
  try { $net.CopyTo($out) } finally { $out.Dispose(); $net.Dispose(); $mem.Dispose() }
}
Say @{ready = $true}
$jobs = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
$i = 0
foreach ($job in $jobs) {
  try {
    if ($job.op -eq 'convert') {
      $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($job.src)) ([Windows.Storage.StorageFile])
      $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
      try {
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $tf = New-Object Windows.Graphics.Imaging.BitmapTransform
        if ($job.crop) {
          $b = New-Object Windows.Graphics.Imaging.BitmapBounds
          $b.X = [uint32]$job.crop[0]; $b.Y = [uint32]$job.crop[1]; $b.Width = [uint32]$job.crop[2]; $b.Height = [uint32]$job.crop[3]
          $tf.Bounds = $b
        } elseif ($job.max -gt 0) {
          $big = [Math]::Max($decoder.PixelWidth, $decoder.PixelHeight)
          if ($big -gt $job.max) {
            $k = $job.max / $big
            $tf.ScaledWidth = [uint32][Math]::Max(1, [Math]::Round($decoder.PixelWidth * $k))
            $tf.ScaledHeight = [uint32][Math]::Max(1, [Math]::Round($decoder.PixelHeight * $k))
            $tf.InterpolationMode = [Windows.Graphics.Imaging.BitmapInterpolationMode]::Fant
          }
        }
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied, $tf, [Windows.Graphics.Imaging.ExifOrientationMode]::IgnoreExifOrientation, [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage)) ([Windows.Graphics.Imaging.SoftwareBitmap])
        SavePng $bitmap $job.dst
      } finally { $stream.Dispose() }
    } elseif ($job.op -eq 'gdi') {
      $img = [System.Drawing.Image]::FromFile($job.src)
      try {
        $w = [Math]::Max(1, [int]$img.Width); $h = [Math]::Max(1, [int]$img.Height)
        $k = 1
        if ([Math]::Max($w, $h) -lt 1200) { $k = [Math]::Ceiling(1200 / [Math]::Max($w, $h)) }
        $canvas = New-Object System.Drawing.Bitmap ([int]($w * $k)), ([int]($h * $k))
        $g = [System.Drawing.Graphics]::FromImage($canvas)
        $g.Clear([System.Drawing.Color]::White)
        $g.DrawImage($img, 0, 0, [int]($w * $k), [int]($h * $k))
        $g.Dispose()
        $canvas.Save($job.dst, [System.Drawing.Imaging.ImageFormat]::Png)
        $canvas.Dispose()
      } finally { $img.Dispose() }
    } elseif ($job.op -eq 'pdf') {
      $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($job.src)) ([Windows.Storage.StorageFile])
      $doc = Await ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
      $page = $doc.GetPage([uint32]$job.page)
      $mem = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
      $opts = New-Object Windows.Data.Pdf.PdfPageRenderOptions
      $opts.DestinationWidth = [uint32]$job.width
      AwaitAction ($page.RenderToStreamAsync($mem, $opts))
      $mem.Seek(0)
      $net = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($mem)
      $out = [System.IO.File]::Create($job.dst)
      try { $net.CopyTo($out) } finally { $out.Dispose(); $net.Dispose(); $mem.Dispose(); $page.Dispose() }
    } else { throw 'op' }
    Say @{i = $i; ok = $true}
  } catch {
    Say @{i = $i; error = $_.Exception.GetType().Name}
  }
  $i++
}
"""


def _windows(jobs: list[dict], tmp: Path | None) -> list[bool]:
    """Run `jobs` (each with `dst` a path under a folder made here) in the Windows child; which succeeded."""
    from . import wiki_ocr

    try:
        lines = wiki_ocr.powershell(PIXEL_SCRIPT, jobs, TOOL_TIMEOUT * 2)
    except wiki_ocr.Failed:
        return [False] * len(jobs)
    done = [False] * len(jobs)
    for line in lines[1:]:
        at = line.get("i")
        if type(at) is int and 0 <= at < len(jobs) and line.get("ok") is True:
            done[at] = True
    return done


class _Work:
    """A folder for one tool call; removed at the end."""

    def __init__(self, tmp: Path | None):
        self.root = Path(tempfile.mkdtemp(prefix="askdb-img-", dir=tmp))

    def __enter__(self) -> Path:
        return self.root

    def __exit__(self, *_) -> None:
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)


def _convert(data: bytes, fmt: str, crop_box, max_side: int, tmp: Path | None) -> bytes | None:
    kind = backend()
    if kind is None:
        return None
    with _Work(tmp) as work:
        src, dst = work / f"in{EXT.get(fmt, '.bin')}", work / "out.png"
        src.write_bytes(data)
        if kind == "windows":
            job = {"op": "convert", "src": str(src), "dst": str(dst),
                   "crop": list(crop_box) if crop_box else None, "max": max_side or 0}
            if not _windows([job], tmp)[0]:
                return None
        else:
            argv = ["sips", "-s", "format", "png"]
            if crop_box:
                x, y, w, h = crop_box
                argv += ["-c", str(h), str(w), "--cropOffset", str(y), str(x)]
            elif max_side:
                argv += ["-Z", str(max_side)]
            if not _run(argv + [str(src), "--out", str(dst)]):
                return None
        try:
            out = dst.read_bytes()
        except OSError:
            return None
    return out if out.startswith(PNG_SIG) else None


def crop(data: bytes, box: tuple[int, int, int, int], tmp: Path | None = None) -> bytes | None:
    """A PNG of the region (x, y, w, h) in pixels. PNG input is cropped here; other formats by the OS tool;
    None when nothing here can (the caller then sends the whole picture and marks it coarse)."""
    known = sniff(data)
    if not known or box[2] <= 0 or box[3] <= 0 or box[0] < 0 or box[1] < 0:
        return None
    if known.width and known.height and (box[0] >= known.width or box[1] >= known.height):
        return None
    if known.format == "png":
        out = _png_crop(data, box)
        if out is not None:
            return out
    return _convert(data, known.format, box, 0, tmp)


def scale(data: bytes, max_side: int, tmp: Path | None = None) -> bytes | None:
    """A PNG whose longer side is at most `max_side` (the picture itself, as PNG, when it already is)."""
    known = sniff(data)
    if not known:
        return None
    if known.width and known.height and max(known.width, known.height) <= max_side and known.format == "png":
        return data
    return _convert(data, known.format, None, max_side, tmp)


def to_png(data: bytes, tmp: Path | None = None) -> bytes | None:
    """The picture as PNG: BMP, TIFF, EMF, WMF (and any other format) through the OS; PNG as it is."""
    known = sniff(data)
    if not known:
        return None
    if known.format == "png":
        return data
    if known.format in ("emf", "wmf"):
        if backend() != "windows":
            return None
        with _Work(tmp) as work:
            src, dst = work / f"in.{known.format}", work / "out.png"
            src.write_bytes(data)
            if not _windows([{"op": "gdi", "src": str(src), "dst": str(dst)}], tmp)[0]:
                return None
            try:
                out = dst.read_bytes()
            except OSError:
                return None
        return out if out.startswith(PNG_SIG) else None
    if known.format in ("svg", "jp2"):
        return None
    return _convert(data, known.format, None, 0, tmp)


def render_pdf_page(path: Path, page: int, width: int = 1600, tmp: Path | None = None) -> bytes | None:
    """A PNG of page `page` (1-based) of a PDF: Windows.Data.Pdf on Windows (**unverified there**), `sips` on
    macOS (72 dpi: for development), nothing elsewhere."""
    kind = backend()
    if kind is None or page < 1:
        return None
    with _Work(tmp) as work:
        dst = work / "page.png"
        if kind == "windows":
            if not _windows([{"op": "pdf", "src": str(path), "dst": str(dst), "page": page - 1, "width": width}],
                            tmp)[0]:
                return None
        else:
            from . import specparse

            src = work / "page.pdf"
            try:
                src.write_bytes(specparse.page_pdf(path, page))
            except Exception:
                return None
            if not _run(["sips", "-s", "format", "png", str(src), "--out", str(dst)]):
                return None
        try:
            out = dst.read_bytes()
        except OSError:
            return None
    return out if out.startswith(PNG_SIG) else None


# --- text that is already text: SVG --------------------------------------------------------------------

_SVG_TEXT = re.compile(r"<text\b([^>]*)>(.*?)</text>", re.IGNORECASE | re.DOTALL)
_SVG_TITLE = re.compile(r"<(title|desc)\b[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_ATTR = re.compile(r"""\b(x|y|font-size)\s*=\s*["']\s*(-?[\d.]+)""", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def svg_words(data: bytes) -> tuple[str, list[dict]]:
    """(all text, [{t, x, y, w, h}]) of an SVG's `<text>` (position from x, y, font-size: approximate), then
    `<title>` and `<desc>` (no position). The text is the original: better than any OCR. Nothing is run."""
    text = data[:5_000_000].decode("utf-8", "replace")
    words, lines = [], []
    for attrs, body in _SVG_TEXT.findall(text):
        values = {k.lower(): float(v) for k, v in _ATTR.findall(attrs) if re.fullmatch(r"-?\d+(\.\d+)?", v)}
        line = " ".join(html.unescape(_TAG.sub(" ", body)).split())
        if not line:
            continue
        lines.append(line)
        size = values.get("font-size", 12.0)
        x = values.get("x", 0.0)
        for part in line.split():
            words.append({"t": part, "x": int(x), "y": int(values.get("y", 0.0) - size),
                          "w": int(len(part) * size * 0.6), "h": int(size)})
            x += (len(part) + 1) * size * 0.6
    for _, body in _SVG_TITLE.findall(text):
        line = " ".join(html.unescape(_TAG.sub(" ", body)).split())
        if line:
            lines.append(line)
            words.extend({"t": part, "x": 0, "y": 0, "w": 0, "h": 0} for part in line.split())
    return "\n".join(lines), words


# --- pictures inside PDF and pptx ----------------------------------------------------------------------

def _components(space, depth: int = 0) -> int | None:
    try:
        space = space.get_object() if hasattr(space, "get_object") else space
        if isinstance(space, str):
            return {"/DeviceGray": 1, "/DeviceRGB": 3, "/CalRGB": 3, "/CalGray": 1}.get(space)
        if isinstance(space, list) and space and depth < 2:
            head = str(space[0])
            if head == "/ICCBased":
                count = space[1].get_object().get("/N")
                return int(count) if count in (1, 3) else None
            if head in ("/CalRGB", "/CalGray"):
                return 3 if head == "/CalRGB" else 1
    except Exception:
        return None
    return None


def pdf_bitmaps(path: Path, deadline: float | None = None,
                max_pages: int = 5000) -> Iterator[tuple[int, str | None, bytes | None, str | None]]:
    """(page, extension, bytes, why) of every bitmap in a PDF, once for every page that shows it (a logo
    repeats; the store counts that). JPEG (DCT) and JPEG 2000 come out as they are; an 8-bit grey or RGB
    flate image is written as PNG. Others are not taken: (page, None, None, why). pypdf's `.images` (which
    needs Pillow) is not used. Raises extract.Unreadable for a locked file."""
    cache: dict = {}
    with extract.pdf_reader(path) as reader:
        for number, page in enumerate(reader.pages, 1):
            if number > max_pages or (deadline is not None and time.monotonic() > deadline):
                return
            try:
                resources = page.get("/Resources")
                yield from _page_bitmaps(resources, number, cache, 0)
            except Exception:
                yield number, None, None, "unreadable"


def _page_bitmaps(resources, number: int, cache: dict, depth: int):
    if resources is None or depth > 2:
        return
    objects = resources.get_object().get("/XObject")
    if objects is None:
        return
    for _, ref in objects.get_object().items():
        obj = ref.get_object()
        subtype = obj.get("/Subtype")
        if subtype == "/Form":
            yield from _page_bitmaps(obj.get("/Resources"), number, cache, depth + 1)
            continue
        if subtype != "/Image":
            continue
        key = getattr(ref, "idnum", None)
        if key in cache:
            found = cache[key]
        else:
            found = cache[key] = _one_bitmap(obj)
        yield (number, *found)


def _one_bitmap(obj) -> tuple[str | None, bytes | None, str | None]:
    filters = obj.get("/Filter")
    if isinstance(filters, list):
        filters = [str(f) for f in filters]
        filters = filters[0] if len(filters) == 1 else None
    else:
        filters = str(filters) if filters is not None else ""
    try:
        if filters == "/DCTDecode":
            data = obj._data
            return ("jpg", data, None) if len(data) <= MAX_PICTURE else (None, None, "too_big")
        if filters == "/JPXDecode":
            data = obj._data
            return ("jp2", data, None) if len(data) <= MAX_PICTURE else (None, None, "too_big")
        if filters in ("/FlateDecode", ""):
            width, height = int(obj["/Width"]), int(obj["/Height"])
            channels = _components(obj.get("/ColorSpace"))
            if int(obj.get("/BitsPerComponent", 0)) != 8 or channels not in (1, 3) or obj.get("/Mask") is not None:
                return None, None, "unsupported"
            if width * height * channels > MAX_PICTURE:
                return None, None, "too_big"
            data = obj.get_data()
            if len(data) != width * height * channels:
                return None, None, "unsupported"
            return "png", png_encode(width, height, channels, data), None
    except Exception:
        return None, None, "unreadable"
    return None, None, "unsupported"


def pptx_pictures(path: Path, budget: int = MAX_PICTURE) -> Iterator[tuple[int, str, str, bytes]]:
    """(slide number, extension, name in the file, bytes) of the pictures the slides show (not those of
    layouts and masters: they are decoration)."""
    with extract.open_zip(path) as archive:
        names = {info.filename: info for info in archive.infolist()}
        for name in sorted(names, key=lambda n: (len(n), n)):
            found = re.fullmatch(r"ppt/slides/_rels/slide(\d+)\.xml\.rels", name)
            if not found:
                continue
            rels = extract.zip_member(archive, names[name], 2_000_000).decode("utf-8", "replace")
            for target in re.findall(r'Target\s*=\s*"\.\./media/([^"/\\]+)"', rels):
                member = names.get("ppt/media/" + target)
                suffix = os.path.splitext(target)[1].lower()
                if member is None or member.file_size > budget or suffix not in {
                        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".emf", ".wmf", ".svg"}:
                    continue
                try:
                    yield int(found[1]), suffix, target, extract.zip_member(archive, member, budget)
                except extract.Unreadable:
                    continue


# --- a synthetic picture: 5x7 dot font -----------------------------------------------------------------

_GLYPHS = {
    "A": "01110 10001 10001 11111 10001 10001 10001", "B": "11110 10001 10001 11110 10001 10001 11110",
    "C": "01110 10001 10000 10000 10000 10001 01110", "D": "11110 10001 10001 10001 10001 10001 11110",
    "E": "11111 10000 10000 11110 10000 10000 11111", "F": "11111 10000 10000 11110 10000 10000 10000",
    "G": "01110 10001 10000 10111 10001 10001 01111", "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "01110 00100 00100 00100 00100 00100 01110", "J": "00111 00010 00010 00010 00010 10010 01100",
    "K": "10001 10010 10100 11000 10100 10010 10001", "L": "10000 10000 10000 10000 10000 10000 11111",
    "M": "10001 11011 10101 10101 10001 10001 10001", "N": "10001 11001 10101 10011 10001 10001 10001",
    "O": "01110 10001 10001 10001 10001 10001 01110", "P": "11110 10001 10001 11110 10000 10000 10000",
    "Q": "01110 10001 10001 10001 10101 10010 01101", "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110", "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110", "V": "10001 10001 10001 10001 10001 01010 00100",
    "W": "10001 10001 10001 10101 10101 11011 10001", "X": "10001 10001 01010 00100 01010 10001 10001",
    "Y": "10001 10001 01010 00100 00100 00100 00100", "Z": "11111 00001 00010 00100 01000 10000 11111",
    "0": "01110 10001 10011 10101 11001 10001 01110", "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111", "3": "11110 00001 00001 01110 00001 00001 11110",
    "4": "00010 00110 01010 10010 11111 00010 00010", "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110", "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110", "9": "01110 10001 10001 01111 00001 00010 01100",
    "_": "00000 00000 00000 00000 00000 00000 11111", "-": "00000 00000 00000 11111 00000 00000 00000",
    ".": "00000 00000 00000 00000 00000 01100 01100", ":": "00000 01100 01100 00000 01100 01100 00000",
    "/": "00001 00010 00010 00100 01000 01000 10000", "#": "01010 01010 11111 01010 11111 01010 01010",
    " ": "00000 00000 00000 00000 00000 00000 00000",
}


def font_rows(text: str) -> list[str]:
    """Seven strings of 0/1 for `text` in the 5x7 dot font (one blank column between letters); characters
    the font lacks are drawn as blanks."""
    glyphs = [_GLYPHS.get(c, _GLYPHS[" "]).split() for c in text.upper()]
    return ["0".join(g[row] for g in glyphs) for row in range(7)] if glyphs else ["0"] * 7


def png_font_text(text: str, scale: int = 4, margin: int = 3) -> bytes:
    """A grey PNG of dark text on white: for the self-check and for tests (words with known positions)."""
    rows = font_rows(text)
    width, height = (len(rows[0]) * scale + 2 * margin * scale), (7 * scale + 2 * margin * scale)
    pixels = bytearray(b"\xff" * (width * height))
    for ry, row in enumerate(rows):
        for rx, bit in enumerate(row):
            if bit == "1":
                for dy in range(scale):
                    start = (margin * scale + ry * scale + dy) * width + margin * scale + rx * scale
                    pixels[start:start + scale] = b"\x00" * scale
    return png_encode(width, height, 1, bytes(pixels))
