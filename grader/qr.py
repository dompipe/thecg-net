"""Small QR code generator for payment links: byte mode, level L, versions 1-10, SVG."""

from __future__ import annotations

from html import escape

MAX_VERSION = 10
DATA_CODEWORDS_LONG_COUNT_BITS = 16
DATA_CODEWORDS_SHORT_COUNT_BITS = 8
BYTE_MODE = 0b0100
PAD_CODEWORDS = (0xEC, 0x11)
FORMAT_EC_LEVEL_L = 0b01
SVG_SIZE = 180
DEFAULT_BORDER = 4
DEFAULT_LABEL = "QR code"

# version: (error correction codewords per block, ((block count, data codewords), ...))
_BLOCKS_L = {
    1: (7, ((1, 19),)),
    2: (10, ((1, 34),)),
    3: (15, ((1, 55),)),
    4: (20, ((1, 80),)),
    5: (26, ((1, 108),)),
    6: (18, ((2, 68),)),
    7: (20, ((2, 78),)),
    8: (24, ((2, 97),)),
    9: (30, ((2, 116),)),
    10: (18, ((2, 68), (2, 69))),
}

_ALIGN = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}


def _gf_mul(a: int, b: int) -> int:
    product = 0
    while b:
        if b & 1:
            product ^= a
        a <<= 1
        if a & 0x100:
            a ^= 0x11D
        b >>= 1
    return product & 0xFF


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    root = 1
    for _ in range(degree):
        nxt = [0] * (len(poly) + 1)
        for i, coef in enumerate(poly):
            nxt[i] ^= coef
            nxt[i + 1] ^= _gf_mul(coef, root)
        poly = nxt
        root = _gf_mul(root, 2)
    return poly


def _rs_remainder(data: list[int], degree: int) -> list[int]:
    gen = _rs_generator(degree)
    rem = list(data) + [0] * degree
    for i in range(len(data)):
        factor = rem[i]
        if factor:
            for j, coef in enumerate(gen):
                rem[i + j] ^= _gf_mul(coef, factor)
    return rem[len(data):]


def _count_bits(version: int) -> int:
    return (DATA_CODEWORDS_LONG_COUNT_BITS if version >= MAX_VERSION
            else DATA_CODEWORDS_SHORT_COUNT_BITS)


def _data_capacity(version: int) -> int:
    _ecc_len, groups = _BLOCKS_L[version]
    return sum(count * size for count, size in groups)


def _version_for(length: int) -> int:
    for candidate in range(1, MAX_VERSION + 1):
        bits = 4 + _count_bits(candidate) + 8 * length
        if bits <= _data_capacity(candidate) * 8:
            return candidate
    raise ValueError("data is too long for this QR code")


def _bit_list(data: bytes, version: int) -> list[int]:
    bits: list[int] = []

    def add(value: int, width: int) -> None:
        bits.extend((value >> shift) & 1 for shift in range(width - 1, -1, -1))

    add(BYTE_MODE, 4)
    add(len(data), _count_bits(version))
    for byte in data:
        add(byte, 8)
    capacity_bits = _data_capacity(version) * 8
    add(0, min(4, capacity_bits - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    return bits


def _bits_to_codewords(bits: list[int]) -> list[int]:
    codewords = []
    for i in range(0, len(bits), 8):
        value = 0
        for bit in bits[i:i + 8]:
            value = (value << 1) | bit
        codewords.append(value)
    return codewords


def _pad_codewords(codewords: list[int], capacity: int) -> list[int]:
    out = list(codewords)
    while len(out) < capacity:
        out.append(PAD_CODEWORDS[(len(out) - len(codewords)) % len(PAD_CODEWORDS)])
    return out


def _blocks(groups, codewords: list[int], ecc_len: int):
    blocks, block_ecc = [], []
    pos = 0
    for count, size in groups:
        for _ in range(count):
            block = codewords[pos:pos + size]
            pos += size
            blocks.append(block)
            block_ecc.append(_rs_remainder(block, ecc_len))
    return blocks, block_ecc


def _interleave(blocks: list[list[int]], block_ecc: list[list[int]], ecc_len: int) -> list[int]:
    out: list[int] = []
    longest = max(len(block) for block in blocks)
    for i in range(longest):
        for block in blocks:
            if i < len(block):
                out.append(block[i])
    for i in range(ecc_len):
        for ecc in block_ecc:
            out.append(ecc[i])
    return out


def _encode(data: bytes) -> tuple[int, list[int]]:
    """Return the QR version and the interleaved data and error correction bytes."""
    version = _version_for(len(data))
    ecc_len, groups = _BLOCKS_L[version]
    codewords = _bits_to_codewords(_bit_list(data, version))
    codewords = _pad_codewords(codewords, _data_capacity(version))
    blocks, block_ecc = _blocks(groups, codewords, ecc_len)
    return version, _interleave(blocks, block_ecc, ecc_len)


def _format_coords(size: int):
    first = [(8, i) for i in range(6)]
    first += [(8, 7), (8, 8), (7, 8)]
    first += [(14 - i, 8) for i in range(9, 15)]
    second = [(size - 1 - i, 8) for i in range(8)]
    second += [(8, size - 15 + i) for i in range(8, 15)]
    return first, second


def _format_bits(mask: int) -> int:
    data = (FORMAT_EC_LEVEL_L << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _place_format(mat: list[list[bool]], size: int, mask: int) -> None:
    bits = _format_bits(mask)
    first, second = _format_coords(size)
    for i, (x, y) in enumerate(first):
        mat[y][x] = bool((bits >> i) & 1)
    for i, (x, y) in enumerate(second):
        mat[y][x] = bool((bits >> i) & 1)
    mat[size - 8][8] = True


def _set_module(mat, reserved, size: int, x: int, y: int, dark: bool) -> None:
    if 0 <= x < size and 0 <= y < size:
        mat[y][x] = bool(dark)
        reserved[y][x] = True


def _finder_dark(dx: int, dy: int) -> bool:
    inside = 0 <= dx <= 6 and 0 <= dy <= 6
    return inside and (dx in (0, 6) or dy in (0, 6) or (2 <= dx <= 4 and 2 <= dy <= 4))


def _place_finders(mat, reserved, size: int) -> None:
    for fx, fy in ((0, 0), (size - 7, 0), (0, size - 7)):
        for dy in range(-1, 8):
            for dx in range(-1, 8):
                _set_module(mat, reserved, size, fx + dx, fy + dy, _finder_dark(dx, dy))


def _overlaps_finder(cx: int, cy: int, size: int) -> bool:
    return ((cx == 6 and cy == 6) or (cx == 6 and cy == size - 7)
            or (cx == size - 7 and cy == 6))


def _place_alignments(mat, reserved, size: int, version: int) -> None:
    for cy in _ALIGN[version]:
        for cx in _ALIGN[version]:
            if _overlaps_finder(cx, cy, size):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    _set_module(mat, reserved, size, cx + dx, cy + dy,
                                max(abs(dx), abs(dy)) != 1)


def _place_timing(mat, reserved, size: int) -> None:
    for i in range(size):
        if not reserved[6][i]:
            _set_module(mat, reserved, size, i, 6, i % 2 == 0)
        if not reserved[i][6]:
            _set_module(mat, reserved, size, 6, i, i % 2 == 0)


def _place_format_reserve(mat, reserved, size: int) -> None:
    first, second = _format_coords(size)
    for x, y in first + second:
        _set_module(mat, reserved, size, x, y, False)
    _set_module(mat, reserved, size, 8, size - 8, True)


def _version_bits(version: int) -> int:
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | rem


def _place_version_info(mat, reserved, size: int, version: int) -> None:
    if version < 7:
        return
    bits = _version_bits(version)
    for i in range(18):
        bit = (bits >> i) & 1
        a = size - 11 + (i % 3)
        b = i // 3
        _set_module(mat, reserved, size, a, b, bit)
        _set_module(mat, reserved, size, b, a, bit)


def _data_bits(codewords: list[int]) -> list[int]:
    bits = []
    for byte in codewords:
        bits.extend((byte >> shift) & 1 for shift in range(7, -1, -1))
    return bits


def _place_data(mat, reserved, size: int, codewords: list[int]) -> None:
    bits = _data_bits(codewords)
    bit_index = 0
    right = size - 1
    upward = True
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if upward else vert
                if not reserved[y][x]:
                    value = bits[bit_index] if bit_index < len(bits) else 0
                    mat[y][x] = bool(value)
                    bit_index += 1
        upward = not upward
        right -= 2


def _base_matrix(version: int, codewords: list[int]):
    size = 21 + 4 * (version - 1)
    mat = [[False] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]
    _place_finders(mat, reserved, size)
    _place_alignments(mat, reserved, size, version)
    _place_timing(mat, reserved, size)
    _place_format_reserve(mat, reserved, size)
    _place_version_info(mat, reserved, size, version)
    _place_data(mat, reserved, size, codewords)
    return size, mat, reserved


def _mask_0(x: int, y: int) -> bool:
    return (x + y) % 2 == 0


def _mask_1(x: int, y: int) -> bool:
    return y % 2 == 0


def _mask_2(x: int, y: int) -> bool:
    return x % 3 == 0


def _mask_3(x: int, y: int) -> bool:
    return (x + y) % 3 == 0


def _mask_4(x: int, y: int) -> bool:
    return (y // 2 + x // 3) % 2 == 0


def _mask_5(x: int, y: int) -> bool:
    return (x * y) % 2 + (x * y) % 3 == 0


def _mask_6(x: int, y: int) -> bool:
    return ((x * y) % 2 + (x * y) % 3) % 2 == 0


def _mask_7(x: int, y: int) -> bool:
    return ((x + y) % 2 + (x * y) % 3) % 2 == 0


_MASKS = (_mask_0, _mask_1, _mask_2, _mask_3, _mask_4, _mask_5, _mask_6, _mask_7)


def _line_penalties(line: str) -> int:
    score = 0
    run = 1
    for i in range(1, len(line)):
        if line[i] == line[i - 1]:
            run += 1
        else:
            if run >= 5:
                score += run - 2
            run = 1
    if run >= 5:
        score += run - 2
    for pattern in ("00001011101", "10111010000"):
        start = 0
        while True:
            pos = line.find(pattern, start)
            if pos < 0:
                break
            score += 40
            start = pos + 1
    return score


def _block_penalties(mat: list[list[bool]]) -> int:
    score = 0
    for y in range(len(mat) - 1):
        for x in range(len(mat) - 1):
            value = mat[y][x]
            if value == mat[y][x + 1] == mat[y + 1][x] == mat[y + 1][x + 1]:
                score += 3
    return score


def _dark_penalty(mat: list[list[bool]]) -> int:
    dark = sum(1 for row in mat for value in row if value)
    total = len(mat) * len(mat)
    return int(abs(dark * 100 / total - 50) // 5) * 10


def _penalty(mat: list[list[bool]]) -> int:
    n = len(mat)
    rows = ["".join("1" if value else "0" for value in row) for row in mat]
    cols = ["".join("1" if mat[y][x] else "0" for y in range(n)) for x in range(n)]
    return sum(_line_penalties(line) for line in rows + cols) + _block_penalties(mat) + _dark_penalty(mat)


def _apply_mask(base: list[list[bool]], reserved: list[list[bool]], size: int, mask: int):
    cand = [row[:] for row in base]
    rule = _MASKS[mask]
    for y in range(size):
        for x in range(size):
            if not reserved[y][x] and rule(x, y):
                cand[y][x] = not cand[y][x]
    _place_format(cand, size, mask)
    return cand


def _final_matrix(version: int, codewords: list[int]) -> list[list[bool]]:
    size, base, reserved = _base_matrix(version, codewords)
    best = base
    best_score = -1
    for mask in range(8):
        cand = _apply_mask(base, reserved, size, mask)
        score = _penalty(cand)
        if best_score < 0 or score < best_score:
            best = cand
            best_score = score
    return best


def _path_for(mat: list[list[bool]], border: int) -> str:
    pieces = []
    for y, row in enumerate(mat):
        for x, dark in enumerate(row):
            if dark:
                pieces.append("M%d,%dh1v1h-1z" % (x + border, y + border))
    return "".join(pieces)


def svg(text: str, *, border: int = DEFAULT_BORDER, label: str = DEFAULT_LABEL) -> str:
    """Return an SVG QR code for the text."""
    data = str(text or "").encode("utf-8")
    if not data:
        raise ValueError("no data for QR code")
    version, codewords = _encode(data)
    mat = _final_matrix(version, codewords)
    dim = len(mat) + border * 2
    safe_label = escape(str(label or DEFAULT_LABEL), quote=True)
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
            'viewBox="0 0 %d %d" shape-rendering="crispEdges" role="img" '
            'aria-label="%s" class="qr-svg">'
            '<rect width="%d" height="%d" fill="#fff"/>'
            '<path d="%s" fill="#000"/></svg>') % (
                SVG_SIZE, SVG_SIZE, dim, dim, safe_label, dim, dim, _path_for(mat, border))
