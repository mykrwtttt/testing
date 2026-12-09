#!/usr/bin/env python3
"""Draw the RedNote Lens toolbar icons (16/32/48/128 px PNG).

Pillow only, no external assets, so the icons can be regenerated in CI:

    python tools/make_extension_icons.py
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw

SIZES = (16, 32, 48, 128)
SUPERSAMPLE = 8
ACCENT_START = (255, 59, 92)   # #ff3b5c
ACCENT_END = (255, 122, 69)    # #ff7a45


def rounded_mask(size: int, radius_ratio: float) -> Image.Image:
    scale = SUPERSAMPLE
    mask = Image.new("L", (size * scale, size * scale), 0)
    draw = ImageDraw.Draw(mask)
    radius = int(size * scale * radius_ratio)
    draw.rounded_rectangle(
        (0, 0, size * scale - 1, size * scale - 1), radius=radius, fill=255
    )
    return mask.resize((size, size), Image.LANCZOS)


def gradient(size: int) -> Image.Image:
    image = Image.new("RGB", (size, size))
    pixels = image.load()
    for y in range(size):
        for x in range(size):
            # Diagonal blend, slightly biased so the top-left stays lighter.
            t = min(1.0, max(0.0, (x / size) * 0.55 + (y / size) * 0.45))
            pixels[x, y] = tuple(
                int(ACCENT_START[i] + (ACCENT_END[i] - ACCENT_START[i]) * t) for i in range(3)
            )
    return image


def draw_mark(size: int) -> Image.Image:
    scale = SUPERSAMPLE
    canvas = Image.new("RGBA", (size * scale, size * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    centre = size * scale / 2
    ring_r = size * scale * 0.285
    ring_w = max(2, int(size * scale * 0.085))
    pupil_r = size * scale * 0.105

    draw.ellipse(
        (centre - ring_r, centre - ring_r, centre + ring_r, centre + ring_r),
        outline=(255, 255, 255, 255),
        width=ring_w,
    )
    draw.ellipse(
        (centre - pupil_r, centre - pupil_r, centre + pupil_r, centre + pupil_r),
        fill=(255, 255, 255, 255),
    )
    # A small diagonal glint, skipped at 16 px where it turns into mush.
    if size >= 48:
        glint = size * scale * 0.055
        gx = centre + ring_r * 0.05
        gy = centre - ring_r * 0.62
        draw.ellipse((gx - glint, gy - glint, gx + glint, gy + glint), fill=(255, 190, 180, 235))
    return canvas.resize((size, size), Image.LANCZOS)


def build(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for size in SIZES:
        base = gradient(size).convert("RGBA")
        base.putalpha(rounded_mask(size, 0.26))
        base.alpha_composite(draw_mark(size))
        path = out_dir / f"icon-{size}.png"
        base.save(path, optimize=True)
        written.append(path)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parents[1] / "extension" / "icons"),
    )
    args = parser.parse_args()
    for path in build(Path(args.out)):
        print(f"wrote {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
