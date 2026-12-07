#!/usr/bin/env python3
"""Build a RedNote-like demo clip with burned-in Japanese captions.

Used by the self-test workflow and for local development without touching
RedNote.  Produces an H.264/AAC MP4 with:

* moving background shapes (so the blur is visible),
* white Japanese captions on a dark band in the lower third,
* a small platform watermark in the top-left corner (outside the caption band),
* a quiet music bed plus bursty "speech" so VAD/ASR/voice-over all have work.

Only Pillow, numpy, soundfile and FFmpeg are required.

    python tools/make_demo_clip.py --out assets/demo/sample.mp4
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from soundfile import write as write_wav

CAPTIONS = [
    (0.0, 4.0, "今日はカフェに行きました"),
    (4.0, 8.0, "ケーキがすごく美味しい"),
    (8.0, 12.0, "また来たいと思います！"),
]


def find_font(explicit: str | None) -> str:
    if explicit and Path(explicit).exists():
        return explicit
    here = Path(__file__).resolve().parent.parent
    for candidate in (here / "assets" / "fonts" / "IPAexGothic.ttf",):
        if candidate.exists():
            return str(candidate)
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf",
    ):
        if Path(candidate).exists():
            return candidate
    raise SystemExit("No font found - pass --font /path/to/IPAexGothic.ttf")


def build(out: Path, *, width: int, height: int, fps: float, duration: float, font_path: str) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    frames_dir = out.parent / "_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("*.png"):
        old.unlink()

    caption_font = ImageFont.truetype(font_path, int(height * 0.036))
    small_font = ImageFont.truetype(font_path, int(height * 0.024))
    band_top = int(height * 0.795)
    band_height = int(height * 0.072)
    rng = np.random.default_rng(11)
    total = int(duration * fps)

    for index in range(total):
        t = index / fps
        img = Image.new("RGB", (width, height), (238, 232, 224))
        draw = ImageDraw.Draw(img)
        for k in range(5):
            cx = int(width / 2 + width * 0.36 * np.sin(t * 0.7 + k * 1.3) + rng.normal(0, 3))
            cy = int(height * 0.42 + height * 0.26 * np.cos(t * 0.5 + k) + rng.normal(0, 3))
            radius = int(height * 0.045 + k * height * 0.007)
            draw.ellipse(
                [cx - radius, cy - radius, cx + radius, cy + radius],
                fill=(70 + 15 * k, 130, 190 - 12 * k),
            )
        # watermark: must stay visible (outside the caption band)
        draw.text((int(width * 0.04), int(height * 0.05)), "RedNote", font=small_font, fill=(255, 255, 255))

        for start, end, text in CAPTIONS:
            if start <= t < end:
                text_width = draw.textlength(text, font=caption_font)
                x0 = (width - text_width) / 2
                draw.rectangle(
                    [x0 - 26, band_top, x0 + text_width + 26, band_top + band_height],
                    fill=(25, 25, 25),
                )
                draw.text(
                    (x0, band_top + band_height * 0.22),
                    text,
                    font=caption_font,
                    fill=(255, 255, 255),
                )
                break
        img.save(frames_dir / f"{index:05d}.png")

    # audio: music bed + speech-like bursts
    rate = 44100
    timeline = np.arange(int(duration * rate)) / rate
    audio = 0.04 * np.sin(2 * np.pi * 220 * timeline)
    for start, end in ((1.0, 4.5), (6.0, 10.5)):
        window = (timeline >= start) & (timeline < end)
        envelope = np.minimum(1.0, np.minimum((timeline[window] - start) * 8, (end - timeline[window]) * 8))
        audio[window] += 0.26 * np.sin(2 * np.pi * 175 * timeline[window]) * envelope
    wav_path = out.parent / "_demo_audio.wav"
    write_wav(str(wav_path), np.clip(audio, -1, 1), rate)

    ffmpeg = _ffmpeg()
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-framerate", str(fps), "-i", str(frames_dir / "%05d.png"),
        "-i", str(wav_path),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
        "-c:a", "aac", "-b:a", "128k", "-shortest", str(out),
    ]
    subprocess.run(cmd, check=True)
    print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {total} frames)")
    return out


def _ffmpeg() -> str:
    import shutil

    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"FFmpeg not found: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="assets/demo/sample.mp4")
    parser.add_argument("--width", type=int, default=720)
    parser.add_argument("--height", type=int, default=1280)
    parser.add_argument("--fps", type=float, default=30)
    parser.add_argument("--duration", type=float, default=12)
    parser.add_argument("--font")
    args = parser.parse_args(argv)
    build(
        Path(args.out),
        width=args.width,
        height=args.height,
        fps=args.fps,
        duration=args.duration,
        font_path=find_font(args.font),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
