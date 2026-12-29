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


def encode_hires_frame(
    gray_320x200: bytes,
    prev_bitmap: bytes | None = None,
    cell_diff_bits: int = 6,
    style: str = "clean",
    threshold: int = -1,
    thresh_state: list[float] | None = None,
    deadband: int = 12,
    interlace_parity: int | None = None,
) -> bytes:
    """Encode 320x200 grayscale bytes -> 8000-byte C64 hires bitmap."""
    if len(gray_320x200) != 320 * 200:
        raise ValueError(f"Expected 64000 bytes (320x200), got {len(gray_320x200)}")
    use_prev = prev_bitmap is not None and len(prev_bitmap) == 8000 and cell_diff_bits > 0

    if style in ("clean", "wide"):
        if threshold < 0:
            lo = min(gray_320x200[::16])
            hi = max(gray_320x200[::16])
            raw_t = float((lo + hi) // 2) if hi > lo + 12 else 128.0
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
