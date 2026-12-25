"""Minimal self-contained ISO/IEC 18004 QR Code (EC Level M, Byte mode, Versions 1-10) SVG generator.

Zero third-party dependencies. Suitable for encoding URLs up to 213 UTF-8 bytes
(e.g., Bilibili web login QR URLs ~115 bytes).
"""

from __future__ import annotations

from typing import List, Tuple

# Version 1..10 tables for Error Correction Level M:
# (total_data_codewords, ec_codewords_per_block, [(num_blocks, data_cw_per_block), ...])
_VERSION_M_SPEC = {
    1: (16, 10, [(1, 16)]),
    2: (28, 16, [(1, 28)]),
    3: (44, 26, [(1, 44)]),
    4: (64, 18, [(2, 32)]),
    5: (86, 24, [(2, 43)]),
    6: (108, 16, [(4, 27)]),
    7: (124, 18, [(4, 31)]),
    8: (154, 22, [(2, 38), (2, 39)]),
    9: (182, 22, [(3, 36), (2, 37)]),
    10: (216, 26, [(4, 43), (1, 44)]),
}

_ALIGNMENT_POSITIONS = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

# Precomputed GF(256) exp & log tables (primitive polynomial 0x11D)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        factor = [1, _GF_EXP[i]]
        nxt = [0] * (len(poly) + 1)
        for j, a in enumerate(poly):
            nxt[j] ^= _gf_mul(a, factor[0])
            nxt[j + 1] ^= _gf_mul(a, factor[1])
        poly = nxt
    return poly


def _rs_remainder(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_generator(ec_len)
    rem = [0] * ec_len
    for byte in data:
        factor = byte ^ rem.pop(0)
        rem.append(0)
        if factor != 0:
            for i in range(ec_len):
                rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def _select_version(byte_len: int) -> int:
    for ver in range(1, 11):
        data_cap = _VERSION_M_SPEC[ver][0]
        cc_bits = 8 if ver <= 9 else 16
        # 4-bit mode indicator + cc_bits + 8 * byte_len
        needed_bits = 4 + cc_bits + byte_len * 8
        if needed_bits <= data_cap * 8:
            return ver
    raise ValueError(f"QR payload too long ({byte_len} bytes; max 213 bytes for V10-M)")


def _encode_data_codewords(payload: bytes, version: int) -> List[int]:
    data_cap = _VERSION_M_SPEC[version][0]
    cc_bits = 8 if version <= 9 else 16
    bits: List[int] = []

    def append_bits(val: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((val >> shift) & 1)

    # Byte mode = 0100
    append_bits(0b0100, 4)
    append_bits(len(payload), cc_bits)
    for b in payload:
        append_bits(b, 8)

    cap_bits = data_cap * 8
    # Terminator (up to 4 zero bits)
    append_bits(0, min(4, cap_bits - len(bits)))
    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords: List[int] = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | b
        codewords.append(byte)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < data_cap:
        codewords.append(pad_bytes[pad_idx % 2])
        pad_idx += 1
    return codewords


def _interleave_blocks(data_cw: List[int], version: int) -> List[int]:
    _, ec_len, groups = _VERSION_M_SPEC[version]
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    offset = 0
    for count, block_data_len in groups:
        for _ in range(count):
            blk = data_cw[offset : offset + block_data_len]
            offset += block_data_len
            data_blocks.append(blk)
            ec_blocks.append(_rs_remainder(blk, ec_len))

    result: List[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for i in range(max_data_len):
        for blk in data_blocks:
            if i < len(blk):
                result.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            result.append(blk[i])
    return result


def _format_bits(mask: int) -> int:
    # EC Level M = 00
    data = (0b00 << 3) | mask
    rem = data << 10
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= 0x537 << (bit - 10)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for bit in range(17, 11, -1):
        if rem & (1 << bit):
            rem ^= 0x1F25 << (bit - 12)
    return (version << 12) | rem


def _build_matrix(version: int, all_codewords: List[int]) -> List[List[bool]]:
    size = version * 4 + 17
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = val
            is_func[r][c] = True

    # Finder patterns + 1-module white separator
    def draw_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_func(r, c, in_outer and (on_border or in_center))

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # Alignment patterns
    coords = _ALIGNMENT_POSITIONS[version]
    for r_c in coords:
        for c_c in coords:
            # Skip positions overlapping the 3 finder corners
            if (r_c <= 8 and c_c <= 8) or (r_c <= 8 and c_c >= size - 9) or (r_c >= size - 9 and c_c <= 8):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dist = max(abs(dr), abs(dc))
                    set_func(r_c + dr, c_c + dc, dist != 1)

    # Reserve format info cells & dark module
    for i in range(9):
        if i != 6:
            set_func(8, i, False)
            set_func(i, 8, False)
    for i in range(size - 8, size):
        set_func(8, i, False)
    for i in range(size - 7, size):
        set_func(i, 8, False)
    set_func(size - 8, 8, True)  # Fixed dark module

    # Version info for V7+
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            a = size - 11 + (i % 3)
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    # Place data + EC bits in zigzag columns
    bit_stream: List[bool] = []
    for cw in all_codewords:
        for shift in range(7, -1, -1):
            bit_stream.append(bool((cw >> shift) & 1))

    bit_idx = 0
    upward = True
    col = size - 1
    while col >= 1:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[row][c]:
                    val = bit_stream[bit_idx] if bit_idx < len(bit_stream) else False
                    modules[row][c] = val
                    bit_idx += 1
        upward = not upward
        col -= 2

    # Evaluate all 8 mask patterns and pick lowest penalty
    best_matrix: List[List[bool]] | None = None
    best_penalty = 10**9

    for mask in range(8):
        cand = [row[:] for row in modules]
        for r in range(size):
            for c in range(size):
                if is_func[r][c]:
                    continue
                if _mask_cond(mask, r, c):
                    cand[r][c] = not cand[r][c]
        _draw_format_bits(cand, mask)
        penalty = _calc_penalty(cand)
        if penalty < best_penalty:
            best_penalty = penalty
            best_matrix = cand

    assert best_matrix is not None
    return best_matrix


def _mask_cond(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _draw_format_bits(mat: List[List[bool]], mask: int) -> None:
    size = len(mat)
    bits = _format_bits(mask)

    # First copy around top-left finder
    for i in range(6):
        mat[8][i] = bool((bits >> (14 - i)) & 1)
    mat[8][7] = bool((bits >> 8) & 1)
    mat[8][8] = bool((bits >> 7) & 1)
    mat[7][8] = bool((bits >> 6) & 1)
    for i in range(9, 15):
        mat[14 - i][8] = bool((bits >> (14 - i)) & 1)

    # Second copy split between bottom-left and top-right
    for i in range(7):
        mat[size - 1 - i][8] = bool((bits >> (14 - i)) & 1)
    for i in range(7, 15):
        mat[8][size - 15 + i] = bool((bits >> (14 - i)) & 1)


def _calc_penalty(mat: List[List[bool]]) -> int:
    size = len(mat)
    penalty = 0

    # Rule 1: runs of 5+ same color in rows and columns
    for r in range(size):
        run_color = mat[r][0]
        run_len = 1
        for c in range(1, size):
            if mat[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    penalty += 3 + (run_len - 5)
                run_color = mat[r][c]
                run_len = 1
        if run_len >= 5:
            penalty += 3 + (run_len - 5)

    for c in range(size):
        run_color = mat[0][c]
        run_len = 1
        for r in range(1, size):
            if mat[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    penalty += 3 + (run_len - 5)
                run_color = mat[r][c]
                run_len = 1
        if run_len >= 5:
            penalty += 3 + (run_len - 5)

    # Rule 2: 2x2 blocks of same color
    for r in range(size - 1):
        for c in range(size - 1):
            v = mat[r][c]
            if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                penalty += 3

    # Rule 3: finder-like pattern 1011101 with 4 light modules on either side
    pat1 = [True, False, True, True, True, False, True, False, False, False, False]
    pat2 = [False, False, False, False, True, False, True, True, True, False, True]
    for r in range(size):
        row = mat[r]
        for c in range(size - 10):
            seg = row[c : c + 11]
            if seg == pat1 or seg == pat2:
                penalty += 40
    for c in range(size):
        for r in range(size - 10):
            seg = [mat[r + k][c] for k in range(11)]
            if seg == pat1 or seg == pat2:
                penalty += 40

    # Rule 4: dark module balance
    dark = sum(1 for row in mat for cell in row if cell)
    pct = (dark * 100) / (size * size)
    penalty += int(abs(pct - 50) // 5) * 10
    return penalty


def encode_qr_matrix(text: str) -> List[List[bool]]:
    payload = text.encode("utf-8")
    version = _select_version(len(payload))
    data_cw = _encode_data_codewords(payload, version)
    all_cw = _interleave_blocks(data_cw, version)
    return _build_matrix(version, all_cw)


def encode_qr_svg(text: str, quiet_zone: int = 4) -> str:
    """Encode UTF-8 text into a crisp, self-contained inline SVG QR code."""
    mat = encode_qr_matrix(text)
    size = len(mat)
    vb = size + quiet_zone * 2
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb} {vb}" '
        f'shape-rendering="crispEdges" role="img" aria-label="Bilibili Login QR Code">',
        f'<rect width="{vb}" height="{vb}" fill="#ffffff"/>',
        '<path fill="#000000" d="',
    ]
    path_cmds: List[str] = []
    for r, row in enumerate(mat):
        y = r + quiet_zone
        c = 0
        while c < size:
            if row[c]:
                start = c
                while c < size and row[c]:
                    c += 1
                width = c - start
                path_cmds.append(f"M{start + quiet_zone} {y}h{width}v1h-{width}z")
            else:
                c += 1
    parts.append("".join(path_cmds))
    parts.append('"/>')
    parts.append("</svg>")
    return "".join(parts)
