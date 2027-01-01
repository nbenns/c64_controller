"""Shared C64 Pepto palette, bitmap frame container, and Koala/Hires image encoders."""

from dataclasses import dataclass

# Authentic Pepto C64 16-color RGB palette
C64_PALETTE: list[tuple[int, int, int]] = [
    (0x00, 0x00, 0x00),  # 0  black
    (0xFF, 0xFF, 0xFF),  # 1  white
    (0x81, 0x33, 0x38),  # 2  red
    (0x75, 0xCE, 0xC8),  # 3  cyan
    (0x8E, 0x3C, 0x97),  # 4  purple
    (0x56, 0xAC, 0x4D),  # 5  green
    (0x2E, 0x2C, 0x9B),  # 6  blue
    (0xED, 0xF1, 0x71),  # 7  yellow
    (0x8E, 0x50, 0x29),  # 8  orange
    (0x55, 0x38, 0x00),  # 9  brown
    (0xC4, 0x6C, 0x71),  # 10 light red
    (0x4A, 0x4A, 0x4A),  # 11 dark grey
    (0x7B, 0x7B, 0x7B),  # 12 grey
    (0xA9, 0xFF, 0x9F),  # 13 light green
    (0x70, 0x6D, 0xEB),  # 14 light blue
    (0xB2, 0xB2, 0xB2),  # 15 light grey
]

# 4x4 Bayer ordered dither matrix (0..240)
BAYER_4X4 = (
    (0, 128, 32, 160),
    (192, 64, 224, 96),
    (48, 176, 16, 144),
    (240, 112, 208, 80),
)


@dataclass
class C64BitmapFrame:
    mode: str                 # "hires" or "koala"
    bitmap: bytes             # 8000 bytes
    screen: bytes             # 1000 bytes
    color_ram: bytes | None   # 1000 bytes for koala, None for hires
    bg_color: int = 0         # $D021 for koala


def color_dist2(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    """Perceptually weighted squared RGB distance."""
    dr = a[0] - b[0]
    dg = a[1] - b[1]
    db = a[2] - b[2]
    return 3 * dr * dr + 4 * dg * dg + 2 * db * db


def nearest_c64(rgb: tuple[int, int, int], allowed: list[int] | None = None) -> int:
    """Return index of nearest C64 palette color in `allowed` (default all 16)."""
    candidates = allowed if allowed is not None else list(range(16))
    best_idx = candidates[0]
    best_d = color_dist2(rgb, C64_PALETTE[best_idx])
    for idx in candidates[1:]:
        d = color_dist2(rgb, C64_PALETTE[idx])
        if d < best_d:
            best_d = d
            best_idx = idx
    return best_idx


def temporal_smooth(raw: bytes, prev_raw: bytes | None, thresh: int = 14) -> bytes:
    """Motion-adaptive temporal denoise: blends sensor noise (|Δ| < thresh), passes motion straight through."""
    if prev_raw is None or len(prev_raw) != len(raw) or thresh <= 0 or raw == prev_raw:
        return raw
    out = bytearray(len(raw))
    for i in range(len(raw)):
        a = raw[i]
        b = prev_raw[i]
        d = a - b
        if -thresh < d < thresh:
            out[i] = (a + b * 3) >> 2
        else:
            out[i] = a
    return bytes(out)


def _srgb_to_linear(c: int) -> float:
    x = c / 255.0
    return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4


_SRGB_LIN = tuple(_srgb_to_linear(i) for i in range(256))


def _rgb_to_oklab(r: int, g: int, b: int) -> tuple[float, float, float]:
    """Convert sRGB (0..255) to perceptual OKLab (L, a, b) using Björn Ottosson's matrix."""
    rl, gl, bl = _SRGB_LIN[r], _SRGB_LIN[g], _SRGB_LIN[b]
    l = 0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl
    m = 0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl
    s = 0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl
    l_ = l ** (1.0 / 3.0) if l > 0.0 else 0.0
    m_ = m ** (1.0 / 3.0) if m > 0.0 else 0.0
    s_ = s ** (1.0 / 3.0) if s > 0.0 else 0.0
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


_C64_OKLAB = tuple(_rgb_to_oklab(r, g, b) for r, g, b in C64_PALETTE)


def _oklab_dist2(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    dl = a[0] - b[0]
    da = a[1] - b[1]
    db = a[2] - b[2]
    return dl * dl + da * da + db * db


def _nearest_c64_oklab(lab: tuple[float, float, float]) -> int:
    best_i = 0
    best_d = _oklab_dist2(lab, _C64_OKLAB[0])
    for i in range(1, 16):
        d = _oklab_dist2(lab, _C64_OKLAB[i])
        if d < best_d:
            best_d = d
            best_i = i
    return best_i


def _solve_cell_pair_oklab(samples_lab: list[tuple[float, float, float]]) -> tuple[int, int, bool]:
    """2-color k-means in perceptual OKLab -> optimal (c_fg, c_bg, is_single) C64 pair."""
    # Seed centroids from darkest & brightest sampled pixels (deterministic, fast)
    c0 = min(samples_lab, key=lambda p: p[0])
    c1 = max(samples_lab, key=lambda p: p[0])
    if _oklab_dist2(c0, c1) < 1e-4:
        ci = _nearest_c64_oklab(c0)
        return ci, 0, True
    for _ in range(3):
        s0l = s0a = s0b = 0.0
        s1l = s1a = s1b = 0.0
        n0 = n1 = 0
        for p in samples_lab:
            if _oklab_dist2(p, c0) <= _oklab_dist2(p, c1):
                s0l += p[0]; s0a += p[1]; s0b += p[2]; n0 += 1
            else:
                s1l += p[0]; s1a += p[1]; s1b += p[2]; n1 += 1
        if n0 == 0 or n1 == 0:
            break
        c0 = (s0l / n0, s0a / n0, s0b / n0)
        c1 = (s1l / n1, s1a / n1, s1b / n1)
    i0 = _nearest_c64_oklab(c0)
    i1 = _nearest_c64_oklab(c1)
    if i0 == i1:
        return i0, 0, True
    if _C64_OKLAB[i0][0] >= _C64_OKLAB[i1][0]:
        return i0, i1, False
    return i1, i0, False


def _encode_hires_color_oklab(
    rgb_320x200: bytes,
    prev_bitmap: bytes | None,
    prev_screen: bytes | None,
    cell_diff_bits: int,
    style: str,
    interlace_parity: int | None,
    attr_deadband: int,
) -> tuple[bytes, bytes]:
    """Perceptual OKLab + 2-color k-means cell solver with optional Atkinson error diffusion."""
    c64_lab = _C64_OKLAB
    use_prev = (
        prev_bitmap is not None
        and prev_screen is not None
        and len(prev_bitmap) == 8000
        and len(prev_screen) == 1000
        and cell_diff_bits > 0
    )
    out_bmp = bytearray(8000)
    out_scr = bytearray(1000)
    grid_pts = ((0, 0), (2, 0), (5, 0), (7, 0), (0, 2), (2, 2), (5, 2), (7, 2),
                (0, 5), (2, 5), (5, 5), (7, 5), (0, 7), (2, 7), (5, 7), (7, 7))
    # Threshold in OKLab^2 for per-cell attr hysteresis
    ok_db = (attr_deadband / 255.0) ** 2 * 12.0 if attr_deadband > 0 else 0.0

    for cy in range(25):
        for cx in range(40):
            cell = cy * 40 + cx
            base = cell * 8
            x0, y0 = cx * 8, cy * 8
            samples = [
                _rgb_to_oklab(
                    rgb_320x200[((y0 + sy) * 320 + x0 + sx) * 3],
                    rgb_320x200[((y0 + sy) * 320 + x0 + sx) * 3 + 1],
                    rgb_320x200[((y0 + sy) * 320 + x0 + sx) * 3 + 2],
                )
                for sx, sy in grid_pts
            ]
            c_fg, c_bg, single = _solve_cell_pair_oklab(samples)

            if use_prev and attr_deadband > 0:
                p_attr = prev_screen[cell]
                p_fg, p_bg = (p_attr >> 4) & 0x0F, p_attr & 0x0F
                if (c_fg != p_fg) or (c_bg != p_bg):
                    pfg_l, pbg_l = c64_lab[p_fg], c64_lab[p_bg]
                    cfg_l, cbg_l = c64_lab[c_fg], c64_lab[c_bg]
                    e_prev = sum(min(_oklab_dist2(s, pfg_l), _oklab_dist2(s, pbg_l)) for s in samples)
                    e_new = sum(min(_oklab_dist2(s, cfg_l), _oklab_dist2(s, cbg_l)) for s in samples)
                    if e_prev - e_new < ok_db:
                        c_fg, c_bg = p_fg, p_bg
                        single = (p_fg == p_bg)

            out_scr[cell] = (c_fg << 4) | c_bg
            fg_l, bg_l = c64_lab[c_fg], c64_lab[c_bg]
            diff_bits = 0

            if style == "atkinson":
                # 1D perceptual projection onto bg->fg axis (0..1) + Bill Atkinson 6/8 diffusion!
                dl, da, db = fg_l[0] - bg_l[0], fg_l[1] - bg_l[1], fg_l[2] - bg_l[2]
                denom = dl * dl + da * da + db * db
                buf = [0.0] * 64
                if denom > 1e-6:
                    inv = 1.0 / denom
                    for py in range(8):
                        row_off = (y0 + py) * 960 + x0 * 3
                        rb = py * 8
                        for px in range(8):
                            off = row_off + px * 3
                            pl = _rgb_to_oklab(rgb_320x200[off], rgb_320x200[off + 1], rgb_320x200[off + 2])
                            t = ((pl[0] - bg_l[0]) * dl + (pl[1] - bg_l[1]) * da + (pl[2] - bg_l[2]) * db) * inv
                            buf[rb + px] = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
                else:
                    fill_v = 1.0 if c_fg != 0 else 0.0
                    for i in range(64):
                        buf[i] = fill_v

                for py in range(8):
                    byte = 0
                    rb = py * 8
                    for px in range(8):
                        old = buf[rb + px]
                        new = 1.0 if old >= 0.5 else 0.0
                        if new > 0.5:
                            byte |= 0x80 >> px
                        e8 = (old - new) * 0.125  # 1/8 each to 6 neighbors (6/8 total!)
                        if px + 1 < 8:
                            buf[rb + px + 1] += e8
                        if px + 2 < 8:
                            buf[rb + px + 2] += e8
                        if py + 1 < 8:
                            if px > 0:
                                buf[rb + 8 + px - 1] += e8
                            buf[rb + 8 + px] += e8
                            if px + 1 < 8:
                                buf[rb + 8 + px + 1] += e8
                        if py + 2 < 8:
                            buf[rb + 16 + px] += e8
                    out_bmp[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()
            elif single:
                fill_b = 0xFF if c_fg != 0 else 0x00
                for py in range(8):
                    out_bmp[base + py] = fill_b
                if use_prev and out_scr[cell] == prev_screen[cell]:
                    diff_bits = sum((fill_b ^ prev_bitmap[base + py]).bit_count() for py in range(8))
                    if diff_bits < cell_diff_bits:
                        out_bmp[base : base + 8] = prev_bitmap[base : base + 8]
                continue
            elif style == "wide":
                for py in range(0, 8, 2):
                    row_off = (y0 + py) * 960 + x0 * 3
                    byte = 0
                    for px in range(0, 8, 2):
                        off = row_off + px * 3
                        pl = _rgb_to_oklab(rgb_320x200[off], rgb_320x200[off + 1], rgb_320x200[off + 2])
                        if _oklab_dist2(pl, fg_l) < _oklab_dist2(pl, bg_l):
                            byte |= 0xC0 >> px
                    out_bmp[base + py] = byte
                    out_bmp[base + py + 1] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count() * 2
            elif style == "dither":
                dl, da, db = fg_l[0] - bg_l[0], fg_l[1] - bg_l[1], fg_l[2] - bg_l[2]
                inv = 255.0 / max(1e-6, dl * dl + da * da + db * db)
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity and out_scr[cell] == prev_screen[cell]:
                        out_bmp[base + py] = prev_bitmap[base + py]
                        continue
                    row_off = (y0 + py) * 960 + x0 * 3
                    bayer_row = BAYER_4X4[py & 3]
                    byte = 0
                    for px in range(8):
                        off = row_off + px * 3
                        pl = _rgb_to_oklab(rgb_320x200[off], rgb_320x200[off + 1], rgb_320x200[off + 2])
                        t = ((pl[0] - bg_l[0]) * dl + (pl[1] - bg_l[1]) * da + (pl[2] - bg_l[2]) * db) * inv
                        if t > bayer_row[px & 3]:
                            byte |= 0x80 >> px
                    out_bmp[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()
            else:  # clean
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity and out_scr[cell] == prev_screen[cell]:
                        out_bmp[base + py] = prev_bitmap[base + py]
                        continue
                    row_off = (y0 + py) * 960 + x0 * 3
                    byte = 0
                    for px in range(8):
                        off = row_off + px * 3
                        pl = _rgb_to_oklab(rgb_320x200[off], rgb_320x200[off + 1], rgb_320x200[off + 2])
                        if _oklab_dist2(pl, fg_l) < _oklab_dist2(pl, bg_l):
                            byte |= 0x80 >> px
                    out_bmp[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()

            if use_prev and out_scr[cell] == prev_screen[cell] and diff_bits < cell_diff_bits:
                out_bmp[base : base + 8] = prev_bitmap[base : base + 8]

    return bytes(out_bmp), bytes(out_scr)


def encode_hires_color_frame(
    rgb_320x200: bytes,
    prev_bitmap: bytes | None = None,
    prev_screen: bytes | None = None,
    cell_diff_bits: int = 6,
    style: str = "clean",
    interlace_parity: int | None = None,
    brightness: float = 1.0,
    attr_deadband: int = 18,
    solver: str = "fast",
) -> tuple[bytes, bytes]:
    """Encode 320x200 RGB24 -> (bitmap_8000b, screen_1000b) true 16-color C64 hires.

    solver='fast' uses a 4-bit/channel RGB LUT + 9-point histogram.
    solver='oklab' uses perceptual OKLab + 2-color k-means (pairs with style='atkinson').
    """
    if len(rgb_320x200) != 320 * 200 * 3:
        raise ValueError(f"Expected 192000 bytes (320x200 RGB24), got {len(rgb_320x200)}")
    if brightness != 1.0:
        rgb_320x200 = bytes(min(255, max(0, int(v * brightness))) for v in rgb_320x200)
    if solver == "oklab" or style == "atkinson":
        return _encode_hires_color_oklab(
            rgb_320x200, prev_bitmap, prev_screen, cell_diff_bits, style, interlace_parity, attr_deadband,
        )

    lut = _get_rgb4_lut()
    luma_tbl = _C64_LUMA
    use_prev = (
        prev_bitmap is not None
        and prev_screen is not None
        and len(prev_bitmap) == 8000
        and len(prev_screen) == 1000
        and cell_diff_bits > 0
    )

    out_bmp = bytearray(8000)
    out_scr = bytearray(1000)
    sample_pts = ((0, 0), (3, 0), (6, 1), (1, 2), (5, 3), (2, 5), (6, 5), (0, 7), (4, 7))

    for cy in range(25):
        for cx in range(40):
            cell = cy * 40 + cx
            base = cell * 8
            x0 = cx * 8
            y0 = cy * 8

            # Fast 9-point palette histogram for dominant fg/bg pair
            counts: dict[int, int] = {}
            samples_rgb: list[tuple[int, int, int]] = []
            for sx, sy in sample_pts:
                off = ((y0 + sy) * 320 + x0 + sx) * 3
                r, g, b = rgb_320x200[off], rgb_320x200[off + 1], rgb_320x200[off + 2]
                samples_rgb.append((r, g, b))
                c = lut[((r & 0xF0) << 4) | (g & 0xF0) | (b >> 4)]
                counts[c] = counts.get(c, 0) + 1
            ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
            c0 = ranked[0][0]
            if len(ranked) == 1:
                # Single flat color: pair with black so uniform cells stay crisp
                c_bg, c_fg = 0, c0
                single = True
            else:
                c1 = ranked[1][0]
                if luma_tbl[c0] >= luma_tbl[c1]:
                    c_fg, c_bg = c0, c1
                else:
                    c_fg, c_bg = c1, c0
                single = False

            # Per-cell $4000 attribute hysteresis: suppress boundary chatter on sensor noise
            if use_prev and attr_deadband > 0:
                prev_attr = prev_screen[cell]
                p_fg, p_bg = (prev_attr >> 4) & 0x0F, prev_attr & 0x0F
                if (c_fg != p_fg) or (c_bg != p_bg):
                    pfg_rgb, pbg_rgb = C64_PALETTE[p_fg], C64_PALETTE[p_bg]
                    cfg_rgb, cbg_rgb = C64_PALETTE[c_fg], C64_PALETTE[c_bg]
                    err_prev = sum(min(color_dist2(s, pfg_rgb), color_dist2(s, pbg_rgb)) for s in samples_rgb)
                    err_new = sum(min(color_dist2(s, cfg_rgb), color_dist2(s, cbg_rgb)) for s in samples_rgb)
                    if err_prev - err_new < attr_deadband * 600:
                        c_fg, c_bg = p_fg, p_bg
                        single = (p_fg == p_bg) or (
                            all(color_dist2(s, pfg_rgb) < color_dist2(s, pbg_rgb) for s in samples_rgb)
                            and p_bg == 0
                        )

            out_scr[cell] = (c_fg << 4) | c_bg
            fg_l = luma_tbl[c_fg]
            bg_l = luma_tbl[c_bg]
            mid_l = (fg_l + bg_l) >> 1
            diff_bits = 0

            if single:
                fill_b = 0xFF if c_fg != 0 else 0x00
                for py in range(8):
                    out_bmp[base + py] = fill_b
                if use_prev and out_scr[cell] == prev_screen[cell]:
                    for py in range(8):
                        diff_bits += (fill_b ^ prev_bitmap[base + py]).bit_count()
                    if diff_bits < cell_diff_bits:
                        out_bmp[base : base + 8] = prev_bitmap[base : base + 8]
                continue

            span_l = max(1, fg_l - bg_l)
            if style == "wide":
                for py in range(0, 8, 2):
                    row_off = (y0 + py) * 960 + x0 * 3
                    byte = 0
                    for px in range(0, 8, 2):
                        off = row_off + px * 3
                        lum = (rgb_320x200[off] * 77 + rgb_320x200[off + 1] * 150 + rgb_320x200[off + 2] * 29) >> 8
                        if lum >= mid_l:
                            byte |= 0xC0 >> px
                    out_bmp[base + py] = byte
                    out_bmp[base + py + 1] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count() * 2
            elif style == "dither":
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity and out_scr[cell] == prev_screen[cell]:
                        out_bmp[base + py] = prev_bitmap[base + py]
                        continue
                    row_off = (y0 + py) * 960 + x0 * 3
                    bayer_row = BAYER_4X4[py & 3]
                    byte = 0
                    for px in range(8):
                        off = row_off + px * 3
                        lum = (rgb_320x200[off] * 77 + rgb_320x200[off + 1] * 150 + rgb_320x200[off + 2] * 29) >> 8
                        t = ((lum - bg_l) * 255) // span_l
                        if t > bayer_row[px & 3]:
                            byte |= 0x80 >> px
                    out_bmp[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()
            else:  # clean
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity and out_scr[cell] == prev_screen[cell]:
                        out_bmp[base + py] = prev_bitmap[base + py]
                        continue
                    row_off = (y0 + py) * 960 + x0 * 3
                    byte = 0
                    for px in range(8):
                        off = row_off + px * 3
                        lum = (rgb_320x200[off] * 77 + rgb_320x200[off + 1] * 150 + rgb_320x200[off + 2] * 29) >> 8
                        if lum >= mid_l:
                            byte |= 0x80 >> px
                    out_bmp[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()

            if use_prev and out_scr[cell] == prev_screen[cell] and diff_bits < cell_diff_bits:
                out_bmp[base : base + 8] = prev_bitmap[base : base + 8]

    return bytes(out_bmp), bytes(out_scr)


_C64_LUMA = tuple(int(0.299 * r + 0.587 * g + 0.114 * b) for r, g, b in C64_PALETTE)
_C64_GRAY_INDICES = (0, 11, 12, 15, 1)  # black, dk-gray, gray, lt-gray, white
_C64_GRAY_LUMA = tuple(_C64_LUMA[i] for i in _C64_GRAY_INDICES)


def _nearest_gray_idx(lum: int) -> int:
    best_i = 0
    best_d = abs(lum - _C64_GRAY_LUMA[0])
    for i in range(1, 5):
        d = abs(lum - _C64_GRAY_LUMA[i])
        if d < best_d:
            best_d = d
            best_i = i
    return _C64_GRAY_INDICES[best_i]


def encode_hires_gray_frame(
    gray_320x200: bytes,
    prev_bitmap: bytes | None = None,
    prev_screen: bytes | None = None,
    cell_diff_bits: int = 6,
    style: str = "clean",
    interlace_parity: int | None = None,
    brightness: float = 1.0,
    attr_deadband: int = 18,
) -> tuple[bytes, bytes]:
    """Encode 320x200 grayscale -> (bitmap_8000b, screen_1000b) true 5-level C64 grayscale.

    Restricts every 8x8 cell to the 5 C64 luminance grays (0=black, 11=dk-gray, 12=gray,
    15=lt-gray, 1=white) so there is zero chroma noise and $4000 attrs compress tightly.
    """
    if len(gray_320x200) != 320 * 200:
        raise ValueError(f"Expected 64000 bytes (320x200), got {len(gray_320x200)}")
    if brightness != 1.0:
        gray_320x200 = bytes(min(255, max(0, int(v * brightness))) for v in gray_320x200)

    luma_tbl = _C64_LUMA
    use_prev = (
        prev_bitmap is not None
        and prev_screen is not None
        and len(prev_bitmap) == 8000
        and len(prev_screen) == 1000
        and cell_diff_bits > 0
    )

    out_bmp = bytearray(8000)
    out_scr = bytearray(1000)
    sample_pts = ((0, 0), (3, 0), (6, 1), (1, 2), (5, 3), (2, 5), (6, 5), (0, 7), (4, 7))

    for cy in range(25):
        for cx in range(40):
            cell = cy * 40 + cx
            base = cell * 8
            x0 = cx * 8
            y0 = cy * 8

            vals = sorted(gray_320x200[(y0 + sy) * 320 + x0 + sx] for sx, sy in sample_pts)
            lo_v = vals[1]  # p11 outlier-resistant low
            hi_v = vals[7]  # p89 outlier-resistant high

            if hi_v - lo_v < 22:
                # Flat cell: solid nearest gray, with hysteresis so walls never flicker
                c_fg = _nearest_gray_idx(vals[4])
                if use_prev and attr_deadband > 0:
                    prev_attr = prev_screen[cell]
                    p_fg, p_bg = (prev_attr >> 4) & 0x0F, prev_attr & 0x0F
                    if p_bg == 0 and p_fg != c_fg:
                        if abs(vals[4] - luma_tbl[p_fg]) <= abs(vals[4] - luma_tbl[c_fg]) + attr_deadband:
                            c_fg = p_fg
                out_scr[cell] = (c_fg << 4) | 0x00
                fill_b = 0xFF if c_fg != 0 else 0x00
                for py in range(8):
                    out_bmp[base + py] = fill_b
                if use_prev and out_scr[cell] == prev_screen[cell]:
                    diff_bits = sum((fill_b ^ prev_bitmap[base + py]).bit_count() for py in range(8))
                    if diff_bits < cell_diff_bits:
                        out_bmp[base : base + 8] = prev_bitmap[base : base + 8]
                continue

            c_bg = _nearest_gray_idx(lo_v)
            c_fg = _nearest_gray_idx(hi_v)
            if use_prev and attr_deadband > 0:
                prev_attr = prev_screen[cell]
                p_fg, p_bg = (prev_attr >> 4) & 0x0F, prev_attr & 0x0F
                if p_bg != c_bg and abs(lo_v - luma_tbl[p_bg]) <= abs(lo_v - luma_tbl[c_bg]) + attr_deadband:
                    c_bg = p_bg
                if p_fg != c_fg and abs(hi_v - luma_tbl[p_fg]) <= abs(hi_v - luma_tbl[c_fg]) + attr_deadband:
                    c_fg = p_fg
            if luma_tbl[c_fg] < luma_tbl[c_bg]:
                c_fg, c_bg = c_bg, c_fg
            if c_fg == c_bg:
                out_scr[cell] = (c_fg << 4) | 0x00
                fill_b = 0xFF if c_fg != 0 else 0x00
                for py in range(8):
                    out_bmp[base + py] = fill_b
                continue

            out_scr[cell] = (c_fg << 4) | c_bg
            bg_l = luma_tbl[c_bg]
            fg_l = luma_tbl[c_fg]
            mid_l = (bg_l + fg_l) >> 1
            span_l = max(1, fg_l - bg_l)
            diff_bits = 0

            if style == "wide":
                for py in range(0, 8, 2):
                    row_off = (y0 + py) * 320 + x0
                    byte = 0
                    for px in range(0, 8, 2):
                        if gray_320x200[row_off + px] >= mid_l:
                            byte |= 0xC0 >> px
                    out_bmp[base + py] = byte
                    out_bmp[base + py + 1] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count() * 2
            elif style == "dither":
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity and out_scr[cell] == prev_screen[cell]:
                        out_bmp[base + py] = prev_bitmap[base + py]
                        continue
                    row_off = (y0 + py) * 320 + x0
                    bayer_row = BAYER_4X4[py & 3]
                    byte = 0
                    for px in range(8):
                        t = ((gray_320x200[row_off + px] - bg_l) * 255) // span_l
                        if t > bayer_row[px & 3]:
                            byte |= 0x80 >> px
                    out_bmp[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()
            else:  # clean
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity and out_scr[cell] == prev_screen[cell]:
                        out_bmp[base + py] = prev_bitmap[base + py]
                        continue
                    row_off = (y0 + py) * 320 + x0
                    byte = 0
                    for px in range(8):
                        if gray_320x200[row_off + px] >= mid_l:
                            byte |= 0x80 >> px
                    out_bmp[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()

            if use_prev and out_scr[cell] == prev_screen[cell] and diff_bits < cell_diff_bits:
                out_bmp[base : base + 8] = prev_bitmap[base : base + 8]

    return bytes(out_bmp), bytes(out_scr)


def encode_koala_live_frame(
    rgb_160x200: bytes,
    bg_color: int = 0,
    prev_bitmap: bytes | None = None,
    prev_screen: bytes | None = None,
    prev_color: bytes | None = None,
    cell_diff_bits: int = 6,
) -> C64BitmapFrame:
    """Fast real-time 160x200 Koala multicolor encoder (1 global bg + 3 colors per 8x8 cell).

    Uses the 4-bit/channel RGB->C64 LUT for real-time webcam/YouTube streaming (~10 ms/frame).
    """
    if len(rgb_160x200) != 160 * 200 * 3:
        raise ValueError(f"Expected 96000 bytes (160x200 RGB24), got {len(rgb_160x200)}")
    lut = _get_rgb4_lut()
    bg = bg_color & 0x0F
    bg_rgb = C64_PALETTE[bg]
    out_bmp = bytearray(8000)
    out_scr = bytearray(1000)
    out_col = bytearray(1000)
    use_prev = (
        prev_bitmap is not None
        and prev_screen is not None
        and prev_color is not None
        and len(prev_bitmap) == 8000
        and len(prev_screen) == 1000
        and len(prev_color) == 1000
        and cell_diff_bits > 0
    )

    # Pre-map 160x200 pixels once via LUT? Do per cell to avoid extra allocation & stay cache-hot
    for cy in range(25):
        for cx in range(40):
            cell = cy * 40 + cx
            base = cell * 8
            x0 = cx * 4
            y0 = cy * 8
            counts: dict[int, int] = {}
            cell_c = [0] * 32
            k = 0
            for py in range(8):
                row_off = (y0 + py) * 480 + x0 * 3
                for px in range(4):
                    off = row_off + px * 3
                    c = lut[((rgb_160x200[off] & 0xF0) << 4) | (rgb_160x200[off + 1] & 0xF0) | (rgb_160x200[off + 2] >> 4)]
                    cell_c[k] = c
                    k += 1
                    if c != bg:
                        counts[c] = counts.get(c, 0) + 1

            top = [c for c, _ in sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:3]]
            while len(top) < 3:
                top.append(0)
            c1, c2, c3 = top[0], top[1], top[2]
            out_scr[cell] = (c1 << 4) | c2
            out_col[cell] = c3

            # Map each of the 4x8 multicolor pixels to nearest of (bg, c1, c2, c3) -> 2-bit code
            pal = (bg, c1, c2, c3)
            pal_rgb = (bg_rgb, C64_PALETTE[c1], C64_PALETTE[c2], C64_PALETTE[c3])
            c_map = {bg: 0, c1: 1, c2: 2, c3: 3}
            diff_bits = 0
            for py in range(8):
                byte = 0
                rbase = py * 4
                for px in range(4):
                    c = cell_c[rbase + px]
                    code = c_map.get(c)
                    if code is None:
                        rgb = C64_PALETTE[c]
                        best_i = 0
                        best_d = color_dist2(rgb, pal_rgb[0])
                        for i in range(1, 4):
                            d = color_dist2(rgb, pal_rgb[i])
                            if d < best_d:
                                best_d = d
                                best_i = i
                        code = best_i
                        c_map[c] = code
                    byte |= code << (6 - px * 2)
                out_bmp[base + py] = byte
                if use_prev:
                    diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()

            if (
                use_prev
                and out_scr[cell] == prev_screen[cell]
                and out_col[cell] == prev_color[cell]
                and diff_bits < cell_diff_bits
            ):
                out_bmp[base : base + 8] = prev_bitmap[base : base + 8]

    return C64BitmapFrame(
        mode="koala",
        bitmap=bytes(out_bmp),
        screen=bytes(out_scr),
        color_ram=bytes(out_col),
        bg_color=bg,
    )


def load_koala(path: str) -> C64BitmapFrame:
    """Load a native Koala Painter (.kla / .koa) file (10003 B with load addr or 10001 B raw)."""
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) == 10003:
        raw = raw[2:]
    if len(raw) != 10001:
        raise ValueError(f"Expected 10003 or 10001 byte Koala file, got {len(raw)} bytes: {path}")
    return C64BitmapFrame(
        mode="koala",
        bitmap=raw[0:8000],
        screen=raw[8000:9000],
        color_ram=raw[9000:10000],
        bg_color=raw[10000] & 0x0F,
    )


def convert_image_to_c64(path_or_img, mode: str = "koala", dither: bool = True) -> C64BitmapFrame:
    """Convert a PNG/JPG/BMP/GIF (or PIL Image) to a C64 hires or Koala multicolor frame."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError(
            "Pillow is required to convert PNG/JPG/BMP images (install with: pip install pillow)."
        ) from exc

    img = Image.open(path_or_img).convert("RGB") if isinstance(path_or_img, str) else path_or_img.convert("RGB")
    all_colors = list(range(16))

    if mode == "hires":
        resized = img.resize((320, 200), Image.Resampling.LANCZOS)
        if dither:
            pal_img = Image.new("P", (1, 1))
            flat = [c for rgb in C64_PALETTE for c in rgb] + [0] * (768 - 48)
            pal_img.putpalette(flat)
            quant = resized.quantize(palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG)
            idx_px = quant.load()
            pixels = [[idx_px[x, y] for x in range(320)] for y in range(200)]
        else:
            rgb_px = resized.load()
            pixels = [[nearest_c64(rgb_px[x, y], all_colors) for x in range(320)] for y in range(200)]

        bitmap = bytearray(8000)
        screen = bytearray(1000)
        for cy in range(25):
            for cx in range(40):
                counts: dict[int, int] = {}
                for py in range(8):
                    row = pixels[cy * 8 + py]
                    for px in range(8):
                        c = row[cx * 8 + px]
                        counts[c] = counts.get(c, 0) + 1
                ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
                bg = ranked[0][0]
                fg = ranked[1][0] if len(ranked) > 1 else bg
                cell_idx = cy * 40 + cx
                screen[cell_idx] = ((fg & 0x0F) << 4) | (bg & 0x0F)
                for py in range(8):
                    byte = 0
                    row = pixels[cy * 8 + py]
                    for px in range(8):
                        c = row[cx * 8 + px]
                        if c == fg or (c != bg and color_dist2(C64_PALETTE[c], C64_PALETTE[fg]) < color_dist2(C64_PALETTE[c], C64_PALETTE[bg])):
                            byte |= 0x80 >> px
                    bitmap[cell_idx * 8 + py] = byte
        return C64BitmapFrame(mode="hires", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=None)

    # Koala multicolor (160x200 double-wide pixels)
    resized = img.resize((160, 200), Image.Resampling.LANCZOS)
    if dither:
        pal_img = Image.new("P", (1, 1))
        flat = [c for rgb in C64_PALETTE for c in rgb] + [0] * (768 - 48)
        pal_img.putpalette(flat)
        quant = resized.quantize(palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG)
        idx_px = quant.load()
        pixels = [[idx_px[x, y] for x in range(160)] for y in range(200)]
    else:
        rgb_px = resized.load()
        pixels = [[nearest_c64(rgb_px[x, y], all_colors) for x in range(160)] for y in range(200)]

    global_counts = [0] * 16
    for row in pixels:
        for c in row:
            global_counts[c] += 1
    bg = max(range(16), key=lambda c: global_counts[c])

    bitmap = bytearray(8000)
    screen = bytearray(1000)
    color_ram = bytearray(1000)
    for cy in range(25):
        for cx in range(40):
            counts: dict[int, int] = {}
            for py in range(8):
                row = pixels[cy * 8 + py]
                for px in range(4):
                    c = row[cx * 4 + px]
                    if c != bg:
                        counts[c] = counts.get(c, 0) + 1
            ranked = [c for c, _ in sorted(counts.items(), key=lambda kv: kv[1], reverse=True)]
            c1 = ranked[0] if len(ranked) > 0 else bg
            c2 = ranked[1] if len(ranked) > 1 else c1
            c3 = ranked[2] if len(ranked) > 2 else c2
            cell_colors = [bg, c1, c2, c3]
            cell_idx = cy * 40 + cx
            screen[cell_idx] = ((c1 & 0x0F) << 4) | (c2 & 0x0F)
            color_ram[cell_idx] = c3 & 0x0F
            for py in range(8):
                byte = 0
                row = pixels[cy * 8 + py]
                for px in range(4):
                    c = row[cx * 4 + px]
                    if c in cell_colors:
                        slot = cell_colors.index(c)
                    else:
                        rgb = C64_PALETTE[c]
                        slot = min(range(4), key=lambda s: color_dist2(rgb, C64_PALETTE[cell_colors[s]]))
                    byte |= slot << (6 - px * 2)
                bitmap[cell_idx * 8 + py] = byte

    return C64BitmapFrame(
        mode="koala",
        bitmap=bytes(bitmap),
        screen=bytes(screen),
        color_ram=bytes(color_ram),
        bg_color=bg,
    )


_RGB4_TO_C64: tuple[int, ...] | None = None


def _get_rgb4_lut() -> tuple[int, ...]:
    """Lazy 4096-entry (4-bit/channel) RGB -> nearest C64 color lookup table."""
    global _RGB4_TO_C64
    if _RGB4_TO_C64 is None:
        all_c = list(range(16))
        lut = [
            nearest_c64((r * 17, g * 17, b * 17), all_c)
            for r in range(16)
            for g in range(16)
            for b in range(16)
        ]
        _RGB4_TO_C64 = tuple(lut)
    return _RGB4_TO_C64


def encode_hires_frame(
    gray_320x200: bytes,
    prev_bitmap: bytes | None = None,
    cell_diff_bits: int = 6,
    style: str = "clean",
    threshold: int = -1,
    thresh_state: list[float] | None = None,
    deadband: int = 12,
    interlace_parity: int | None = None,
    brightness: float = 1.0,
) -> bytes:
    """Encode 320x200 grayscale bytes -> 8000-byte C64 hires bitmap."""
    if len(gray_320x200) != 320 * 200:
        raise ValueError(f"Expected 64000 bytes (320x200), got {len(gray_320x200)}")
    if brightness != 1.0:
        gray_320x200 = bytes(min(255, max(0, int(v * brightness))) for v in gray_320x200)
    use_prev = prev_bitmap is not None and len(prev_bitmap) == 8000 and cell_diff_bits > 0

    if style in ("clean", "wide"):
        if threshold < 0:
            # Use 45th percentile instead of (min+max)//2 so a single lamp/window
            # cannot crush indoor faces and shadows straight to pure black!
            samples = sorted(gray_320x200[::16])
            raw_t = float(samples[int(len(samples) * 0.45)])
            if thresh_state is not None:
                thresh_state[0] = raw_t if thresh_state[0] < 0 else (thresh_state[0] * 0.90 + raw_t * 0.10)
                t = int(thresh_state[0])
            else:
                t = int(raw_t)
        else:
            t = threshold
        hi_t = t + deadband
        lo_t = t - deadband

    out = bytearray(8000)
    for cy in range(25):
        for cx in range(40):
            base = (cy * 40 + cx) * 8
            x0 = cx * 8
            diff_bits = 0
            if style == "wide":
                for py in range(0, 8, 2):
                    y = cy * 8 + py
                    row_off = y * 320 + x0
                    prev_b = prev_bitmap[base + py] if use_prev else 0
                    byte = 0
                    for px in range(0, 8, 2):
                        v = gray_320x200[row_off + px]
                        bit_mask = 0xC0 >> px
                        on = (v >= lo_t) if (use_prev and (prev_b & bit_mask)) else (v >= hi_t)
                        if on:
                            byte |= bit_mask
                    out[base + py] = byte
                    out[base + py + 1] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_b).bit_count() * 2
            elif style == "clean":
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity:
                        out[base + py] = prev_bitmap[base + py]
                        continue
                    y = cy * 8 + py
                    row_off = y * 320 + x0
                    prev_b = prev_bitmap[base + py] if use_prev else 0
                    byte = 0
                    for px in range(8):
                        v = gray_320x200[row_off + px]
                        mask = 0x80 >> px
                        on = (v >= lo_t) if (use_prev and (prev_b & mask)) else (v >= hi_t)
                        if on:
                            byte |= mask
                    out[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_b).bit_count()
            else:  # dither
                for py in range(8):
                    if use_prev and interlace_parity is not None and (py & 1) != interlace_parity:
                        out[base + py] = prev_bitmap[base + py]
                        continue
                    y = cy * 8 + py
                    row_off = y * 320 + x0
                    bayer_row = BAYER_4X4[y & 3]
                    byte = 0
                    for px in range(8):
                        if gray_320x200[row_off + px] > bayer_row[px & 3]:
                            byte |= 0x80 >> px
                    out[base + py] = byte
                    if use_prev:
                        diff_bits += (byte ^ prev_bitmap[base + py]).bit_count()
            if use_prev and diff_bits < cell_diff_bits:
                out[base : base + 8] = prev_bitmap[base : base + 8]
    return bytes(out)
