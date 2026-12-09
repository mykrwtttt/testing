"""FFmpeg rendering: blur, subtitle burn-in, voice-over mixing and encoding."""

from __future__ import annotations

import math
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .captions import Cue
from .overlay_plan import OverlayPlan
from .utils import LOG, MediaInfo, PipelineError, run, to_ms

CAPTION_COLOUR = "&H00FFFFFF"
OUTLINE_COLOUR = "&H00141414"
SHADOW_COLOUR = "&H96000000"


# ---------------------------------------------------------------------------
# Subtitle files
# ---------------------------------------------------------------------------
def _ass_time(seconds: float) -> str:
    # Round to whole centiseconds (ASS format limit) with correct carry, so
    # 59.999s becomes 1:00:00.00 and never 0:00:60.00.
    total_cs = int(math.floor(max(0.0, float(seconds)) * 100.0 + 0.5))
    cs = total_cs % 100
    total_s = total_cs // 100
    hours, rest = divmod(total_s, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{int(hours)}:{int(minutes):02d}:{int(secs):02d}.{cs:02d}"


def _srt_time(seconds: float) -> str:
    # Round to whole milliseconds (SRT format) with correct carry.
    total_ms = to_ms(seconds)
    millis = total_ms % 1000
    total_s = total_ms // 1000
    hours, rest = divmod(total_s, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{int(hours):02d}:{int(minutes):02d}:{int(secs):02d},{millis:03d}"


def escape_ass_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


@dataclass
class CaptionStyle:
    font_name: str
    font_size: int
    margin_v: int
    outline: float
    shadow: float
    max_chars: int
    alignment: int = 2
    margin_l: int = 60
    margin_r: int = 60
    border_style: int = 1
    primary_colour: str = CAPTION_COLOUR
    back_colour: str = SHADOW_COLOUR
    uppercase: bool = False

    def as_ass_style(self, name: str = "EN", font_name: str | None = None) -> str:
        return (
            f"Style: {name},{font_name or self.font_name},{self.font_size},"
            f"{self.primary_colour},&H000000FF,{OUTLINE_COLOUR},{self.back_colour},"
            f"-1,0,0,0,100,100,0.3,0,{self.border_style},"
            f"{self.outline:.1f},{self.shadow:.1f},{self.alignment},"
            f"{self.margin_l},{self.margin_r},{self.margin_v},1"
        )


def compute_style(
    info: MediaInfo,
    region_y: int | None,
    *,
    gap: float = 0.012,
    plan: OverlayPlan | None = None,
) -> CaptionStyle:
    """Pick a font size and a bottom margin that sits above the caption band.

    When an overlay plan is supplied (the user placed the captions in the
    extension), its geometry, size and colours win over the heuristic: the
    rendered MP4 should look like the live overlay, not merely similar.
    """
    width, height = info.width or 720, info.height or 1280
    if plan is not None and plan.captions.enabled:
        metrics = plan.caption_metrics(width, height)
        return CaptionStyle(
            font_name="Inter SemiBold",
            font_size=metrics["font_size"],
            margin_v=metrics["margin_v"],
            outline=metrics["outline"],
            shadow=max(0.8, metrics["font_size"] * 0.025),
            max_chars=metrics["max_chars"],
            alignment=metrics["alignment"],
            margin_l=metrics["margin_l"],
            margin_r=metrics["margin_r"],
            border_style=metrics["border_style"],
            primary_colour=metrics["primary_colour"],
            back_colour=metrics["back_colour"],
            uppercase=plan.captions.uppercase,
        )
    # Keep 42 characters inside 92% of the frame width.
    size_by_width = 0.92 * width / (42 * 0.52)
    size_by_height = 0.055 * height
    font_size = int(max(18, min(size_by_width, size_by_height)))
    font_size = min(font_size, int(height * 0.075))

    if region_y is not None:
        # Push the block so its bottom edge is just above the blurred band.
        margin_v = int(height - (region_y - height * gap))
    else:
        margin_v = int(height * 0.07)
    margin_v = max(int(height * 0.03), min(margin_v, int(height * 0.92)))
    outline = max(2.0, font_size * 0.055)
    shadow = max(0.8, font_size * 0.025)
    return CaptionStyle(
        font_name="Inter SemiBold",
        font_size=font_size,
        margin_v=margin_v,
        outline=outline,
        shadow=shadow,
        max_chars=42,
    )


def write_ass(cues: list[Cue], style: CaptionStyle, info: MediaInfo, dest: Path) -> Path:
    width, height = info.width or 720, info.height or 1280
    header = f"""[Script Info]
ScriptType: v4.00+
Title: RedNote English translation
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
Kerning: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{style.as_ass_style()}
{style.as_ass_style("EN_JP", "IPAexGothic")}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for cue in cues:
        if cue.end <= cue.start or not cue.text.strip():
            continue
        # Soft line breaks: libass wraps automatically, but explicit breaks at
        # balanced widths look better for two-line captions.
        text = escape_ass_text(cue.text.strip())
        if style.uppercase:
            text = text.upper()
        words = text.split()
        if len(text) > style.max_chars and len(words) > 2:
            middle = len(words) // 2
            line1, line2 = " ".join(words[:middle]), " ".join(words[middle:])
            if len(line1) <= style.max_chars + 6 and len(line2) <= style.max_chars + 6:
                text = f"{line1}\\N{line2}"
        # Fall back to a Japanese-capable style when the line still has kana.
        style_name = "EN_JP" if any(0x3040 <= ord(c) <= 0x30FF for c in cue.text) else "EN"
        lines.append(
            f"Dialogue: 0,{_ass_time(cue.start)},{_ass_time(cue.end)},{style_name},,0,0,0,,"
            f"{{\\fad(140,140)\\blur0.6}}{text}\n"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("".join(lines), encoding="utf-8")
    LOG.info("Wrote %d caption cues to %s", len(cues), dest.name)
    return dest


def write_srt(cues: list[Cue], dest: Path) -> Path:
    blocks = []
    for index, cue in enumerate(cues, start=1):
        if cue.end <= cue.start or not cue.text.strip():
            continue
        blocks.append(
            f"{index}\n{_srt_time(cue.start)} --> {_srt_time(cue.end)}\n{cue.text.strip()}\n"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(blocks), encoding="utf-8")
    return dest


# ---------------------------------------------------------------------------
# Filter graph construction
# ---------------------------------------------------------------------------
def escape_filter_path(path: str) -> str:
    """Escape a filename for use inside an FFmpeg filter option."""
    out = path.replace("\\", "/")
    out = re.sub(r"([:'\[\],;=])", r"\\\1", out)
    return out


def _merge_intervals(intervals: list[tuple[float, float]], gap: float = 0.35) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(intervals):
        if end - start <= 0.02:
            continue
        if merged and start <= merged[-1][1] + gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def blur_geometry(info: MediaInfo, region, events) -> tuple[int, int, int, int]:
    """Round the caption region to even numbers suitable for FFmpeg crops."""
    width, height = info.width, info.height
    x = max(0, int(region.x)) // 2 * 2
    y = max(0, int(region.y)) // 2 * 2
    w = max(16, int(region.w)) // 2 * 2
    h = max(16, int(region.h)) // 2 * 2
    # A little extra bleed so anti-aliased edges disappear.
    bleed_x = max(4, int(h * 0.12))
    bleed_y = max(2, int(h * 0.06))
    x = max(0, x - bleed_x)
    y = max(0, y - bleed_y)
    w = min(width - x, w + 2 * bleed_x) // 2 * 2
    h = min(height - y, h + 2 * bleed_y) // 2 * 2
    if w < 16 or h < 16:
        raise PipelineError("Caption region is too small to blur reliably")
    return x, y, w, h


def build_blur_graph(
    info: MediaInfo,
    region,
    events,
    *,
    label_in: str,
    label_out: str,
    sigma: float | None = None,
) -> str:
    """Overlay a strongly blurred copy of the caption band, only when visible."""
    if region is None:
        return f"[{label_in}]null[{label_out}]"
    x, y, w, h = blur_geometry(info, region, events)
    intervals = _merge_intervals([(e.start, e.end) for e in events])
    if not intervals:
        return f"[{label_in}]null[{label_out}]"
    if sigma is None or sigma <= 0:
        sigma = max(7.0, min(24.0, h * 0.14))
    else:
        sigma = max(1.0, min(60.0, float(sigma)))
    chain = (
        f"[{label_in}]split=2[blur_src][blur_base];"
        f"[blur_src]crop={w}:{h}:{x}:{y},"
        f"gblur=sigma={sigma:.2f}:steps=2,"
        f"eq=contrast=0.55:brightness=-0.02:saturation=0.6[blur_patch];"
    )
    if len(intervals) == 1 and intervals[0][0] <= 0.01 and intervals[0][1] >= info.duration - 0.05:
        chain += f"[blur_base][blur_patch]overlay={x}:{y}[{label_out}]"
        return chain
    # The filter graph is comma-delimited, so commas inside the enable
    # expression must be escaped once.
    enable = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in intervals)
    enable = enable.replace(",", r"\,")
    chain += (
        f"[blur_base][blur_patch]overlay={x}:{y}:enable='{enable}'[{label_out}]"
    )
    return chain


def build_audio_graph(
    *,
    has_original: bool,
    has_voice: bool,
    mode: str,
    original_gain: float = 1.0,
    duck_ratio: float = 6.0,
) -> str:
    """Original audio (optionally ducked) mixed with the English voice-over."""
    if not has_voice:
        if has_original:
            return "[0:a]anull[aout]"
        return ""
    voice = "[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume=1.0"
    if not has_original:
        return voice + "[aout]"
    if mode == "mix":
        return (
            f"[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={original_gain:.2f},highpass=f=70[orig];"
            f"{voice},asplit=2[vo_mix][vo_sc];"
            f"[orig][vo_sc]sidechaincompress=threshold=0.03:ratio={duck_ratio:.1f}:"
            f"attack=8:release=320:makeup=1[ducked];"
            f"[ducked][vo_mix]amix=inputs=2:duration=longest:normalize=0:dropout_transition=0[aout]"
        )
    # replace: keep only a quiet bed of the original soundtrack
    return (
        f"[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        f"volume=0.10,highpass=f=120,lowpass=f=9000[bed];"
        f"{voice}[vo];"
        f"[bed][vo]amix=inputs=2:duration=longest:normalize=0:dropout_transition=0[aout]"
    )


def render_video(
    ffmpeg_exe: str,
    source: Path,
    dest: Path,
    info: MediaInfo,
    *,
    subtitles: Path | None,
    fonts_dir: Path | None,
    region,
    events,
    voice_path: Path | None,
    audio_mode: str,
    blur_caption_band: bool = True,
    blur_sigma: float | None = None,
    crf: int = 20,
    preset: str = "medium",
    extra_env: dict[str, str] | None = None,
) -> Path:
    """One-pass encode: blur the original captions, burn English ones, mix audio."""
    inputs = ["-i", str(source)]
    if voice_path is not None:
        inputs += ["-i", str(voice_path)]

    graph: list[str] = []
    if blur_caption_band and region is not None and events:
        graph.append(
            build_blur_graph(
                info,
                region,
                events,
                label_in="0:v",
                label_out="vblur",
                sigma=blur_sigma,
            )
        )
        video_label = "vblur"
    else:
        graph.append("[0:v]null[vblur]")
        video_label = "vblur"

    if subtitles is not None:
        ass = escape_filter_path(str(subtitles))
        options = [f"filename={ass}", f"original_size={info.width}x{info.height}"]
        if fonts_dir is not None:
            options.append(f"fontsdir={escape_filter_path(str(fonts_dir))}")
        graph.append(f"[{video_label}]ass={':'.join(options)}[vout]")
        video_label = "vout"

    audio_graph = build_audio_graph(
        has_original=info.has_audio,
        has_voice=voice_path is not None,
        mode=audio_mode,
    )
    if audio_graph:
        graph.append(audio_graph)
        audio_label = "aout"
    else:
        audio_label = None

    filters = ";".join(graph)
    cmd = [ffmpeg_exe, "-hide_banner", "-loglevel", "warning", "-stats", "-y", *inputs]
    cmd += ["-filter_complex", filters, "-map", f"[{video_label}]"]
    if audio_label:
        cmd += ["-map", f"[{audio_label}]"]
    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-profile:v",
        "high",
        "-level",
        "4.1",
    ]
    if audio_label:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    else:  # no audio at all
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", "-shortest", str(dest)]

    LOG.info("Rendering final video (single pass, x264 crf=%d)", crf)
    LOG.debug("filter_complex: %s", filters)
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    run(cmd, env=env)
    if not dest.exists() or dest.stat().st_size < 10_000:
        raise PipelineError("FFmpeg did not produce a valid output video")
    LOG.info("Rendered %s (%.1f MB)", dest.name, dest.stat().st_size / (1 << 20))

    return dest


def verify_output(ffmpeg_exe: str, path: Path) -> bool:
    proc = subprocess.run(
        [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-sseof", "-1", "-i", str(path), "-f", "null", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if proc.returncode != 0:
        LOG.warning("Output verification warning: %s", proc.stderr.strip()[:400])
        return False
    return True


def silence_wav(dest: Path, seconds: float, rate: int = 48000) -> Path:
    """A silent WAV of ``seconds`` length (used when nothing was spoken)."""
    import wave

    dest.parent.mkdir(parents=True, exist_ok=True)
    frames = int(max(0.1, seconds) * rate)
    with wave.open(str(dest), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * frames)
    return dest


def estimate_bitrate(width: int, height: int) -> float:
    """Rough kbps estimate used for the summary report."""
    pixels = max(1, width * height)
    return (pixels * 0.09) / 1000 * 1.9 + 128


def aspect_pad(info: MediaInfo) -> int:
    return int(math.ceil(info.height / 2) * 2)
