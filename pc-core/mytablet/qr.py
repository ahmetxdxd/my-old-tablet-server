"""A small QR code encoder (byte mode, error correction level M, versions 1-10), no dependencies.

Enough for the pairing address and code (up to 213 bytes). Output as terminal text or as SVG for
the PC app. Follows ISO/IEC 18004; checked against zbarimg in the tests when it is installed.
"""

# (error correction codewords per block, [(block count, data codewords per block), ...]) for level M
EC_M = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
    6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}
ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
         9: [6, 26, 46], 10: [6, 28, 50]}
FORMAT_BITS_M = 0

# GF(256) with the QR polynomial x^8 + x^4 + x^3 + x^2 + 1
EXP = [0] * 512
LOG = [0] * 256
_x = 1
for _i in range(255):
    EXP[_i] = _x
    LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    EXP[_i] = EXP[_i - 255]


def _gf_mul(a, b):
    return 0 if a == 0 or b == 0 else EXP[LOG[a] + LOG[b]]


def _rs_generator(degree):
    poly = [1]
    for i in range(degree):
        poly = [a ^ _gf_mul(b, EXP[i]) for a, b in zip(poly + [0], [0] + poly)]
    return poly


def _rs_remainder(data, degree):
    gen = _rs_generator(degree)
    rem = [0] * degree
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        for i in range(degree):
            rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def _capacity(version):
    return sum(count * size for count, size in EC_M[version][1])


def _encode_data(payload, version):
    bits = []

    def put(value, length):
        bits.extend((value >> (length - 1 - i)) & 1 for i in range(length))
    put(0b0100, 4)
    put(len(payload), 8 if version < 10 else 16)
    for byte in payload:
        put(byte, 8)
    capacity = _capacity(version) * 8
    put(0, min(4, capacity - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    data = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(data) < _capacity(version):
        data.append(pad)
        pad ^= 0xEC ^ 0x11
    return data


def _codewords(data, version):
    ec_len, groups = EC_M[version]
    blocks, pos = [], 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(data[pos:pos + size])
            pos += size
    ecs = [_rs_remainder(b, ec_len) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        out += [b[i] for b in blocks if i < len(b)]
    for i in range(ec_len):
        out += [e[i] for e in ecs]
    return out


class _Matrix:
    def __init__(self, version):
        self.version = version
        self.size = 17 + 4 * version
        self.dark = [[False] * self.size for _ in range(self.size)]
        self.fixed = [[False] * self.size for _ in range(self.size)]

    def set(self, x, y, dark):
        self.dark[y][x] = dark
        self.fixed[y][x] = True

    def finder(self, cx, cy):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < self.size and 0 <= y < self.size:
                    dist = max(abs(dx), abs(dy))
                    self.set(x, y, dist not in (2, 4))

    def alignment(self, cx, cy):
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                self.set(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def function_patterns(self):
        n = self.size
        for i in range(n):
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        self.finder(3, 3)
        self.finder(n - 4, 3)
        self.finder(3, n - 4)
        pos = ALIGN[self.version]
        for i, a in enumerate(pos):
            for j, b in enumerate(pos):
                if (i == 0 and j == 0) or (i == 0 and j == len(pos) - 1) or (i == len(pos) - 1 and j == 0):
                    continue
                self.alignment(a, b)
        self.format_bits(0)          # reserve; drawn for real after masking
        self.version_bits()

    def format_bits(self, mask):
        data = FORMAT_BITS_M << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        n = self.size

        def bit(i):
            return (bits >> i) & 1 == 1
        for i in range(6):
            self.set(8, i, bit(i))
        self.set(8, 7, bit(6))
        self.set(8, 8, bit(7))
        self.set(7, 8, bit(8))
        for i in range(9, 15):
            self.set(14 - i, 8, bit(i))
        for i in range(8):
            self.set(n - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self.set(8, n - 15 + i, bit(i))
        self.set(8, n - 8, True)

    def version_bits(self):
        if self.version < 7:
            return
        rem = self.version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = self.version << 12 | rem
        for i in range(18):
            dark = (bits >> i) & 1 == 1
            a, b = self.size - 11 + i % 3, i // 3
            self.set(a, b, dark)
            self.set(b, a, dark)

    def place(self, codewords):
        n, i, total = self.size, 0, len(codewords) * 8
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = n - 1 - vert if upward else vert
                    if not self.fixed[y][x] and i < total:
                        self.dark[y][x] = (codewords[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1
            right -= 2


MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


def _apply_mask(m, mask):
    test = MASKS[mask]
    for y in range(m.size):
        for x in range(m.size):
            if not m.fixed[y][x] and test(x, y):
                m.dark[y][x] = not m.dark[y][x]


def _penalty(grid):
    n = len(grid)
    score = 0
    lines = grid + [list(col) for col in zip(*grid)]
    finder_like = ([True, False, True, True, True, False, True, False, False, False, False],
                   [False, False, False, False, True, False, True, True, True, False, True])
    for line in lines:
        run, prev = 0, None
        for cell in line:
            if cell == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, cell
        if run >= 5:
            score += run - 2
        for i in range(n - 10):
            if line[i:i + 11] in finder_like:
                score += 40
    for y in range(n - 1):
        for x in range(n - 1):
            if grid[y][x] == grid[y][x + 1] == grid[y + 1][x] == grid[y + 1][x + 1]:
                score += 3
    dark = sum(sum(row) for row in grid)
    score += abs(dark * 20 - n * n * 10) // (n * n) * 10
    return score


def encode(text):
    """-> list of rows of booleans (True = dark), without the quiet zone."""
    payload = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    for version in EC_M:
        header_bits = 4 + (8 if version < 10 else 16)
        if header_bits + len(payload) * 8 <= _capacity(version) * 8:
            break
    else:
        raise ValueError("too long for a QR code here (213 bytes at most)")
    codewords = _codewords(_encode_data(payload, version), version)
    best, best_score = None, None
    for mask in range(8):
        m = _Matrix(version)
        m.function_patterns()
        m.place(codewords)
        _apply_mask(m, mask)
        m.format_bits(mask)
        score = _penalty(m.dark)
        if best_score is None or score < best_score:
            best, best_score = m, score
    return best.dark


def terminal(text, quiet=2):
    """Two rows per line with half blocks; light modules are drawn, so it reads on a dark terminal."""
    grid = encode(text)
    n = len(grid) + 2 * quiet

    def light(x, y):
        x, y = x - quiet, y - quiet
        return not (0 <= x < len(grid) and 0 <= y < len(grid) and grid[y][x])
    out = []
    for y in range(0, n, 2):
        row = ""
        for x in range(n):
            top, bottom = light(x, y), light(x, y + 1) if y + 1 < n else False
            row += "█" if top and bottom else "▀" if top else "▄" if bottom else " "
        out.append(row)
    return "\n".join(out)


def svg(text, scale=6, quiet=4):
    grid = encode(text)
    n = len(grid) + 2 * quiet
    rects = "".join(f'<rect x="{x + quiet}" y="{y + quiet}" width="1" height="1"/>'
                    for y, row in enumerate(grid) for x, dark in enumerate(row) if dark)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" width="{n * scale}" height="{n * scale}" '
            f'shape-rendering="crispEdges"><rect width="{n}" height="{n}" fill="#fff"/><g fill="#000">{rects}</g></svg>')


def pbm(text, scale=4, quiet=4):
    """A plain PBM image (for the tests and for tools that read images)."""
    grid = encode(text)
    n = (len(grid) + 2 * quiet) * scale
    rows = []
    for y in range(n):
        gy = y // scale - quiet
        row = []
        for x in range(n):
            gx = x // scale - quiet
            row.append("1" if 0 <= gx < len(grid) and 0 <= gy < len(grid) and grid[gy][gx] else "0")
        rows.append(" ".join(row))
    return f"P1\n{n} {n}\n" + "\n".join(rows) + "\n"
