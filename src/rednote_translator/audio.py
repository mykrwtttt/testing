"""Build the English voice-over track from synthesised line clips.

The voice-over is placed on the *original* timeline (each line starts where its
Japanese sentence started) so lip-sync and visual timing survive the
translation.  Lines are nudged forward only when the previous one is still
speaking, and the whole bed is normalised to broadcast-ish loudness.
"""

from __future__ import annotations

import math
from pathlib import Path

from .utils import LOG, PipelineError

SAMPLE_RATE = 48000


def build_voiceover(
    clips,  # list[VoiceClip] with .path/.start/.duration
    duration: float,
    dest: Path,
    *,
    gap: float = 0.06,
    sample_rate: int = SAMPLE_RATE,
) -> Path:
    """Concatenate positioned clips into one WAV track (silence where empty)."""
    import numpy as np
    import soundfile as sf

    if not clips:
        raise PipelineError("No voice-over clips to place")

    total = int(math.ceil((duration + 0.5) * sample_rate))
    track = np.zeros(total, dtype=np.float32)
    cursor = 0.0
    placed = 0
    for clip in clips:
        data, rate = sf.read(str(clip.path), dtype="float32", always_2d=True)
        mono = data.mean(axis=1)
        if rate != sample_rate:
            new_len = max(1, int(round(len(mono) * sample_rate / rate)))
            idx = np.linspace(0, len(mono) - 1, new_len, dtype=np.float32)
            mono = np.interp(idx, np.arange(len(mono)), mono).astype(np.float32)
        start = max(float(clip.start), cursor)
        if start + len(mono) / sample_rate > duration:
            limit = int(max(0.0, duration - start) * sample_rate)
            if limit < sample_rate * 0.25:
                LOG.debug("Skipping line that would not fit at %.2fs: %s", start, clip.text[:40])
                continue
            mono = _fade_out(mono[:limit], sample_rate)
        offset = int(round(start * sample_rate))
        end = offset + len(mono)
        if end > track.shape[0]:
            track = np.pad(track, (0, end - track.shape[0]))
        track[offset:end] += mono
        cursor = start + len(mono) / sample_rate + gap
        placed += 1

    # Gentle limiter so overlapping lines do not clip.
    peak = float(np.max(np.abs(track))) if track.size else 0.0
    if peak > 0.98:
        track = np.tanh(track * (1.0 / peak) * 1.1) * 0.97
    # 40 ms fade in/out to avoid clicks at the edges of the track.
    track = _fade_in(_fade_out(track, sample_rate), sample_rate)

    dest.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(dest), track, sample_rate, subtype="PCM_16")
    LOG.info(
        "Voice-over track: %d/%d lines placed, %.1fs total (%.1f%% speech)",
        placed,
        len(clips),
        len(track) / sample_rate,
        100 * float(np.mean(np.abs(track) > 0.002)),
    )
    return dest


def _fade_out(data, sample_rate: int, ms: int = 30):
    import numpy as np

    n = min(len(data), int(sample_rate * ms / 1000))
    if n <= 1:
        return data
    ramp = np.linspace(1.0, 0.0, n, dtype=np.float32)
    data = data.copy()
    data[-n:] *= ramp
    return data


def _fade_in(data, sample_rate: int, ms: int = 30):
    import numpy as np

    n = min(len(data), int(sample_rate * ms / 1000))
    if n <= 1:
        return data
    ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
    data = data.copy()
    data[:n] *= ramp
    return data


def timeline_preview(events, clips, dest: Path) -> Path:
    """Write a human-readable timeline used in the job summary."""
    lines = ["| start | end | kind | text |", "|-------|-----|------|------|"]
    for event in events or []:
        lines.append(
            f"| {event.start:6.2f} | {event.end:6.2f} | caption "
            f"| {event.text[:60]} |"
        )
    for clip in clips or []:
        lines.append(
            f"| {clip.start:6.2f} | {clip.end:6.2f} | voice "
            f"| {clip.text[:60]} |"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest
