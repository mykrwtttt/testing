"""Build the English voice-over track from synthesised line clips.

Placement is millisecond-exact: every line lands precisely where its source
speech segment starts - quantised to whole milliseconds, converted to whole
samples - so the dub is frame-accurately locked to the original speech.
When one line would run into the next, its tail is trimmed with a short fade at
the exact boundary; the next line is never pushed late.
"""

from __future__ import annotations

import math
from pathlib import Path

from .utils import LOG, PipelineError, to_ms

SAMPLE_RATE = 48000


def build_voiceover(
    clips,  # list[VoiceClip] with .path/.start/.duration
    duration: float,
    dest: Path,
    *,
    gap: float = 0.02,
    sample_rate: int = SAMPLE_RATE,
) -> Path:
    """Place each clip at its exact source timestamp and write one WAV track.

    ``gap`` is the clearance (seconds) kept at a hard boundary: if a clip
    overruns into the next line (or past the end of the video) its tail is
    faded out over the final ~30 ms and trimmed at that boundary.  The next
    clip's start is never altered - the start timestamps stay exact to the
    millisecond.
    """
    import numpy as np
    import soundfile as sf

    if not clips:
        raise PipelineError("No voice-over clips to place")

    def source_ms_of(clip) -> int:
        value = getattr(clip, "source_start_ms", -1)
        if value is None or value < 0:
            value = to_ms(clip.start)
        return int(value)

    # Place in chronological order but keep the caller's clip objects (the
    # pipeline reads the sync bookkeeping back from them).
    order = sorted(range(len(clips)), key=lambda i: (source_ms_of(clips[i]), i))
    media_end_ms = to_ms(duration)

    total = int(math.ceil((duration + 0.5) * sample_rate))
    track = np.zeros(total, dtype=np.float32)
    placed = 0
    for rank, index in enumerate(order):
        clip = clips[index]
        data, rate = sf.read(str(clip.path), dtype="float32", always_2d=True)
        mono = data.mean(axis=1)
        if rate != sample_rate:
            new_len = max(1, int(round(len(mono) * sample_rate / rate)))
            idx = np.linspace(0, len(mono) - 1, new_len, dtype=np.float32)
            mono = np.interp(idx, np.arange(len(mono)), mono).astype(np.float32)

        start_ms = source_ms_of(clip)
        # Hard boundary: end of the video, or the exact start of the next line.
        boundary_ms = media_end_ms
        if rank + 1 < len(order):
            boundary_ms = min(boundary_ms, source_ms_of(clips[order[rank + 1]]))
        room_ms = boundary_ms - start_ms

        clip_ms = to_ms(len(mono) / sample_rate)
        trimmed_ms = 0
        if room_ms <= 0:
            LOG.debug("Skipping line with no room at %dms: %s", start_ms, clip.text[:40])
            clip.placed_start_ms = start_ms
            clip.trimmed_ms = clip_ms
            continue
        if clip_ms > room_ms:
            keep_ms = max(1, room_ms - int(gap * 1000))
            if keep_ms < 250 and rank + 1 < len(order):
                # A sliver would be unintelligible: leave the tail to the fade
                # and let the next line take over at its exact start.
                keep_ms = room_ms
            keep = min(len(mono), int(round(keep_ms * sample_rate / 1000.0)))
            if keep < sample_rate * 0.25 and rank + 1 == len(order):
                LOG.debug("Skipping line that would not fit at %dms: %s", start_ms, clip.text[:40])
                clip.placed_start_ms = start_ms
                clip.trimmed_ms = clip_ms
                continue
            trimmed_ms = clip_ms - to_ms(keep / sample_rate)
            mono = _fade_out(mono[:keep], sample_rate)

        # Exact placement: integer milliseconds -> exact whole samples.
        offset = int(start_ms * sample_rate // 1000)
        end = offset + len(mono)
        if end > track.shape[0]:
            track = np.pad(track, (0, end - track.shape[0]))
        track[offset:end] += mono
        clip.placed_start_ms = start_ms  # == source_start_ms by construction
        clip.trimmed_ms = int(trimmed_ms)
        placed += 1

    # Gentle limiter so overlapping lines do not clip.
    peak = float(np.max(np.abs(track))) if track.size else 0.0
    if peak > 0.98:
        track = np.tanh(track * (1.0 / peak) * 1.1) * 0.97
    # 40 ms fade in/out to avoid clicks at the edges of the track.
    track = _fade_in(_fade_out(track, sample_rate), sample_rate)

    dest.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(dest), track, sample_rate, subtype="PCM_16")
    worst = max(
        (abs(int(getattr(c, "placed_start_ms", -1)) - source_ms_of(c)) for c in clips),
        default=0,
    )
    LOG.info(
        "Voice-over track: %d/%d lines placed at exact source ms (worst drift %d ms), "
        "%.1fs total (%.1f%% speech)",
        placed,
        len(clips),
        worst,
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
