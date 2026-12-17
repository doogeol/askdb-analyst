"""The QR encoder (askdb/qr.py): its tables against the published ones, its parts, and a read of whole codes back
(unmask, de-interleave, check the error correction, read the text) by a small reader written here."""
from __future__ import annotations

import pytest

from askdb import qr

# thonky.com/qr-code-tutorial: 1-M "HELLO WORLD" data codewords and their error correction codewords
HELLO_DATA = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
HELLO_ECC = [196, 35, 39, 119, 235, 215, 231, 226, 93, 23]
FORMAT_M = ["101010000010010", "101000100100101", "101111001111100", "101101101001011",
            "100010111111001", "100000011001110", "100111110010111", "100101010100000"]
URL = "http://192.168.0.23:8780/s/" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_AbCdE"


def test_the_error_correction_codewords_are_the_published_ones():
    assert qr.rs_ecc(HELLO_DATA, 10) == HELLO_ECC
    assert qr.rs_ecc([0] * 5, 7) == [0] * 7
    # the remainder of any message is zero when the ecc is appended (a codeword is a multiple of the generator)
    word = [7, 99, 200, 1, 2, 3]
    assert qr.rs_ecc(word + qr.rs_ecc(word, 12), 12) == [0] * 12


def test_the_format_bits_of_level_m_for_every_mask():
    assert [format(qr.format_bits(mask), "015b") for mask in range(8)] == FORMAT_M


def test_the_version_information():
    assert format(qr.version_bits(7), "018b") == "000111110010010100"
    assert format(qr.version_bits(10), "018b") == "001010010011010011"


def test_sizes_and_capacities():
    sizes = {len(qr.matrix("x" * n)) for n in (1, 14)}
    assert sizes == {21}, "version 1 up to 14 bytes: 21 x 21"
    assert len(qr.matrix("x" * 15)) == 25 and len(qr.matrix("x" * 213)) == 17 + 4 * 10
    assert [qr.capacity(v) for v in range(1, 11)] == [14, 26, 42, 62, 84, 106, 122, 152, 180, 213]
    for version in range(1, 11):
        assert len(qr.matrix("a" * qr.capacity(version))) == 17 + 4 * version
    with pytest.raises(ValueError):
        qr.matrix("x" * 214)


def test_the_fixed_patterns():
    m = qr.matrix(URL)
    size = len(m)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):  # three finders: 3x3 dark, a light ring, a dark ring
        for dy in range(-3, 4):
            for dx in range(-3, 4):
                ring = max(abs(dx), abs(dy))
                assert m[cy + dy][cx + dx] is (ring != 2), (cx, cy, dx, dy)
    for i in range(8, size - 8):  # timing: alternating between the finders
        assert m[6][i] is (i % 2 == 0) and m[i][6] is (i % 2 == 0)
    assert m[size - 8][8] is True, "the dark module"
    version = (size - 17) // 4
    last = qr.ALIGN[version][-1]
    assert version >= 2 and m[last][last] is True and m[last - 1][last - 1] is False and m[last - 2][last - 2] is True


def test_every_mask_gives_a_whole_valid_code(monkeypatch):
    """Each of the eight masks (forced one by one) still reads back to the same text."""
    original = qr._Grid.penalty
    for forced in range(8):
        chosen = []

        def score(self, forced=forced):
            chosen.append(1)
            return 0 if len(chosen) == forced + 1 else 1000
        monkeypatch.setattr(qr._Grid, "penalty", score)
        grid = qr.matrix(URL)
        assert read(grid) == URL
        assert read_mask(grid) == forced
    monkeypatch.setattr(qr._Grid, "penalty", original)


# --- a small reader ------------------------------------------------------------------------------------

def read_mask(m) -> int:
    bits = 0
    cells = [(i, 8) for i in range(6)] + [(7, 8), (8, 8), (8, 7)] + [(8, 14 - i) for i in range(9, 15)]  # (row, col), bit by bit
    for i, (row, col) in enumerate(cells):
        bits |= int(m[row][col]) << i
    bits ^= 0x5412
    assert bits >> 13 == 0, "level M"
    return (bits >> 10) & 7


def read(m) -> str:
    size = len(m)
    version = (size - 17) // 4
    mask = read_mask(m)
    grid = qr._Grid(version)
    grid.patterns()
    out, bit = [], 0
    up = True
    words = []
    current = 0
    count = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if grid.fixed[y][x]:
                    continue
                flip = (
                    (x + y) % 2 == 0, y % 2 == 0, x % 3 == 0, (x + y) % 3 == 0, (x // 3 + y // 2) % 2 == 0,
                    x * y % 2 + x * y % 3 == 0, (x * y % 2 + x * y % 3) % 2 == 0, ((x + y) % 2 + x * y % 3) % 2 == 0)[mask]
                current = (current << 1) | int(m[y][x] ^ flip)
                count += 1
                if count == 8:
                    words.append(current)
                    current, count = 0, 0
        right -= 2
    ec, groups = qr.BLOCKS[version]
    sizes = [size for blocks, size in groups for _ in range(blocks)]
    total_data = sum(sizes)
    data_part, ecc_part = words[:total_data], words[total_data:total_data + ec * len(sizes)]
    blocks = [[] for _ in sizes]
    at = 0
    for i in range(max(sizes)):
        for n, size_n in enumerate(sizes):
            if i < size_n:
                blocks[n].append(data_part[at])
                at += 1
    eccs = [[ecc_part[i * len(sizes) + n] for i in range(ec)] for n in range(len(sizes))]
    for block, ecc in zip(blocks, eccs):
        assert qr.rs_ecc(block, ec) == ecc, "the error correction matches the data"
    flat = [w for block in blocks for w in block]
    text = "".join(format(w, "08b") for w in flat)
    assert text[:4] == "0100", "byte mode"
    width = 8 if version < 10 else 16
    length = int(text[4:4 + width], 2)
    body = text[4 + width:4 + width + length * 8]
    return bytes(int(body[i:i + 8], 2) for i in range(0, len(body), 8)).decode("utf-8")


@pytest.mark.parametrize("text", ["http://10.0.0.5:8780/s/" + "a" * 43, "http://pc.tail1234.ts.net:8780/s/" + "Z" * 43,
                                  "한글 주소 http://x", "a", "http://192.168.0.23:8765/remote#" + "k" * 32])
def test_whole_codes_read_back(text):
    assert read(qr.matrix(text)) == text


def test_versions_one_to_ten_all_read_back():
    for version in range(1, 11):
        text = "".join(chr(97 + i % 26) for i in range(qr.capacity(version)))
        grid = qr.matrix(text)
        assert len(grid) == 17 + 4 * version and read(grid) == text, version


def test_rows_are_strings_of_zero_and_one():
    lines = qr.rows(URL)
    assert len(lines) == len(lines[0]) and set("".join(lines)) == {"0", "1"}
