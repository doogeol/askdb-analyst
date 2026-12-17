"""A small QR code encoder: byte mode, error correction level M, versions 1-10 (up to 213 bytes), all eight
masks with the standard penalty rules. Used to show a link as a picture other devices can scan; it makes
the matrix only, `static/qrcode.js` draws it. Standard library only.

`matrix(text)` -> rows of booleans (True is a dark module), `ValueError` when the text does not fit.
The pieces the tests check against published tables are public: `rs_ecc`, `format_bits`, `version_bits`.
"""
from __future__ import annotations

# version -> (error correction codewords per block, [(blocks, data codewords per block), ...]) for level M
BLOCKS = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
    6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}
ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
         9: [6, 26, 46], 10: [6, 28, 50]}
REMAINDER = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}  # bits after the last codeword
MAX_VERSION = 10


def capacity(version: int) -> int:
    """How many bytes of text fit in `version` (level M)."""
    ec, groups = BLOCKS[version]
    data = sum(count * size for count, size in groups)
    return (data * 8 - 4 - (8 if version < 10 else 16)) // 8


# --- Reed-Solomon over GF(256), polynomial 0x11D ---------------------------------------------------------

EXP, LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    EXP[_i], LOG[_x] = _x, _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    EXP[_i] = EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else EXP[LOG[a] + LOG[b]]


def _generator(degree: int) -> list[int]:
    out = [1]
    for i in range(degree):
        nxt = [0] * (len(out) + 1)
        for j, coef in enumerate(out):
            nxt[j] ^= coef
            nxt[j + 1] ^= _mul(coef, EXP[i])
        out = nxt
    return out  # highest power first, leading 1


def rs_ecc(data: list[int], length: int) -> list[int]:
    """The `length` error correction codewords of `data` (the remainder of data * x^length by the generator)."""
    gen = _generator(length)
    rest = list(data) + [0] * length
    for i in range(len(data)):
        lead = rest[i]
        if lead:
            for j in range(1, len(gen)):
                rest[i + j] ^= _mul(gen[j], lead)
    return rest[len(data):]


# --- format and version information ----------------------------------------------------------------------

def format_bits(mask: int) -> int:
    """The 15 format bits of level M with `mask` (BCH 0x537, XOR 0x5412)."""
    data = (0b00 << 3) | mask  # level M is 00
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def version_bits(version: int) -> int:
    """The 18 version bits of versions 7 and up (BCH 0x1F25)."""
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | rem


# --- the codewords ----------------------------------------------------------------------------------------

def _pick_version(size: int) -> int:
    for version in range(1, MAX_VERSION + 1):
        if size <= capacity(version):
            return version
    raise ValueError(f"The text is too long for a QR code here ({size} bytes; at most {capacity(MAX_VERSION)}).")


def _codewords(payload: bytes, version: int) -> list[int]:
    ec, groups = BLOCKS[version]
    total = sum(count * size for count, size in groups)
    bits = "0100" + format(len(payload), "08b" if version < 10 else "016b") + "".join(format(b, "08b") for b in payload)
    bits += "0" * min(4, total * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    while len(data) < total:
        data.append(pad[(len(data) - len(bits) // 8) % 2])
    blocks, at = [], 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(data[at:at + size])
            at += size
    ecc = [rs_ecc(block, ec) for block in blocks]
    out = []
    for i in range(max(len(block) for block in blocks)):
        out += [block[i] for block in blocks if i < len(block)]
    for i in range(ec):
        out += [block[i] for block in ecc]
    return out


# --- the matrix ---------------------------------------------------------------------------------------------

class _Grid:
    def __init__(self, version: int):
        self.version, self.size = version, 17 + 4 * version
        self.dark = [[False] * self.size for _ in range(self.size)]
        self.fixed = [[False] * self.size for _ in range(self.size)]  # function modules: never masked, never data

    def set(self, x: int, y: int, dark: bool) -> None:
        self.dark[y][x] = dark
        self.fixed[y][x] = True

    def finder(self, cx: int, cy: int) -> None:
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < self.size and 0 <= y < self.size:
                    ring = max(abs(dx), abs(dy))
                    self.set(x, y, ring not in (2, 4))

    def align(self, cx: int, cy: int) -> None:
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                self.set(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def patterns(self) -> None:
        size = self.size
        for i in range(size):
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        self.finder(3, 3)
        self.finder(size - 4, 3)
        self.finder(3, size - 4)
        spots = ALIGN[self.version]
        for i, cy in enumerate(spots):
            for j, cx in enumerate(spots):
                if not ((i == 0 and j == 0) or (i == 0 and j == len(spots) - 1) or (i == len(spots) - 1 and j == 0)):
                    self.align(cx, cy)
        self.format(0)  # reserves the format areas; written again with the chosen mask
        if self.version >= 7:
            bits = version_bits(self.version)
            for i in range(18):
                bit = (bits >> i) & 1 == 1
                a, b = size - 11 + i % 3, i // 3
                self.set(a, b, bit)
                self.set(b, a, bit)

    def format(self, mask: int) -> None:
        bits, size = format_bits(mask), self.size
        for i in range(6):
            self.set(8, i, (bits >> i) & 1 == 1)
        self.set(8, 7, (bits >> 6) & 1 == 1)
        self.set(8, 8, (bits >> 7) & 1 == 1)
        self.set(7, 8, (bits >> 8) & 1 == 1)
        for i in range(9, 15):
            self.set(14 - i, 8, (bits >> i) & 1 == 1)
        for i in range(8):
            self.set(size - 1 - i, 8, (bits >> i) & 1 == 1)
        for i in range(8, 15):
            self.set(8, size - 15 + i, (bits >> i) & 1 == 1)
        self.set(8, size - 8, True)  # the dark module

    def place(self, words: list[int]) -> None:
        size, i, right = self.size, 0, self.size - 1
        while right >= 1:  # two columns at a time from the right, zigzag; the vertical timing column is skipped
            if right == 6:
                right = 5
            for vert in range(size):
                for j in range(2):
                    x = right - j
                    y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                    if not self.fixed[y][x] and i < len(words) * 8:
                        self.dark[y][x] = (words[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1
            right -= 2

    def mask(self, number: int) -> None:
        for y in range(self.size):
            for x in range(self.size):
                if self.fixed[y][x]:
                    continue
                flip = (
                    (x + y) % 2 == 0, y % 2 == 0, x % 3 == 0, (x + y) % 3 == 0, (x // 3 + y // 2) % 2 == 0,
                    x * y % 2 + x * y % 3 == 0, (x * y % 2 + x * y % 3) % 2 == 0, ((x + y) % 2 + x * y % 3) % 2 == 0)[number]
                self.dark[y][x] ^= flip

    def penalty(self) -> int:
        size, grid, score = self.size, self.dark, 0
        lines = [["1" if cell else "0" for cell in row] for row in grid]
        lines += [["1" if grid[y][x] else "0" for y in range(size)] for x in range(size)]
        for line in lines:  # rule 1: five or more of one colour in a row, and rule 3: the finder-like pattern
            run = 1
            for k in range(1, size):
                if line[k] == line[k - 1]:
                    run += 1
                    continue
                score += 3 + (run - 5) if run >= 5 else 0
                run = 1
            score += 3 + (run - 5) if run >= 5 else 0
            text = "".join(line)
            for pattern in ("10111010000", "00001011101"):
                at = text.find(pattern)
                while at != -1:
                    score += 40
                    at = text.find(pattern, at + 1)
        for y in range(size - 1):  # rule 2: 2x2 blocks of one colour
            for x in range(size - 1):
                if grid[y][x] == grid[y][x + 1] == grid[y + 1][x] == grid[y + 1][x + 1]:
                    score += 3
        dark = sum(sum(row) for row in grid)  # rule 4: how far the dark share is from half
        score += 10 * (abs(dark * 20 - size * size * 10) // (size * size))
        return score


def matrix(text: str) -> list[list[bool]]:
    """The QR code of `text` (UTF-8, byte mode, level M) as rows of booleans; `ValueError` when too long."""
    payload = text.encode("utf-8")
    version = _pick_version(len(payload))
    words = _codewords(payload, version)
    best = None
    for number in range(8):
        grid = _Grid(version)
        grid.patterns()
        grid.place(words)
        grid.mask(number)
        grid.format(number)
        score = grid.penalty()
        if best is None or score < best[0]:
            best = (score, grid)
    return [list(row) for row in best[1].dark]


def rows(text: str) -> list[str]:
    """The matrix as strings of 0 and 1 (what the screen is sent)."""
    return ["".join("1" if cell else "0" for cell in row) for row in matrix(text)]
