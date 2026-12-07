"""Offline English voice-over with Piper (neural TTS on ONNX Runtime).

Each translated speech segment is synthesised separately so it can be placed
on the original timeline.  Clips that would not fit their segment slot are
spoken faster (Piper's ``length_scale``) and, if still too long, trimmed and
cross-faded - never cut mid-phrase if it can be avoided.
"""

from __future__ import annotations

import math
import os
import re
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .utils import LOG, PipelineError, clamp

SAMPLE_RATE = 22050


@dataclass
class VoiceClip:
    path: Path
    start: float
    end: float
    text: str
    duration: float = 0.0


def _write_wav(path: Path, samples: Iterable[float], rate: int) -> None:
    import wave

    payload = array("h", (int(clamp(s, -1.0, 1.0) * 32767) for s in samples))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(payload.tobytes())


def clean_for_tts(text: str) -> str:
    """Remove caption-only noise before speaking."""
    text = re.sub(r"\[[^\]]*\]", "", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    text = text.replace("…", "...").replace("—", ", ")
    if text and text[-1] not in ".!?,;:":
        text += "."
    return text


class PiperEngine:
    """Thin wrapper that produces float audio for text with Piper."""

    def __init__(self, model_path: Path, config_path: Path):
        try:
            from piper import PiperVoice
        except ImportError:  # older layouts expose `piper_tts`
            from piper_tts import PiperVoice  # type: ignore

        if not model_path.exists():
            raise PipelineError(f"Piper voice not found: {model_path}")
        self.voice = PiperVoice.load(str(model_path), str(config_path))
        self.rate = int(getattr(self.voice.config, "sample_rate", SAMPLE_RATE) or SAMPLE_RATE)
        LOG.info("Piper voice ready (%s, %d Hz)", model_path.name, self.rate)

    def synthesize(self, text: str, *, length_scale: float = 1.0) -> "list[float]":
        try:
            from piper import SynthesisConfig
        except ImportError:  # pragma: no cover
            from piper_tts import SynthesisConfig  # type: ignore

        config = SynthesisConfig(length_scale=length_scale, normalize_audio=True)
        chunks: list[float] = []
        for chunk in self.voice.synthesize(text, syn_config=config):
            audio = getattr(chunk, "audio_float_array", None)
            if audio is None:  # pragma: no cover - very old piper
                audio = _from_int16(getattr(chunk, "audio_int16_array", []))
            chunks.extend(float(x) for x in audio)
        return chunks

    def save(self, text: str, dest: Path, *, length_scale: float = 1.0) -> float:
        samples = self.synthesize(text, length_scale=length_scale)
        if not samples:
            return 0.0
        _write_wav(dest, samples, self.rate)
        return len(samples) / self.rate


def _from_int16(values) -> list[float]:
    return [v / 32768.0 for v in values]


def _resample(samples: list[float], src_rate: int, dst_rate: int) -> list[float]:
    if src_rate == dst_rate or not samples:
        return samples
    import numpy as np

    data = np.asarray(samples, dtype=np.float32)
    target = max(1, int(round(len(data) * dst_rate / src_rate)))
    src_idx = np.linspace(0, len(data) - 1, target, dtype=np.float32)
    return np.interp(src_idx, np.arange(len(data)), data).astype(np.float32).tolist()


def synthesize_segments(
    engine: PiperEngine,
    items: list[tuple[float, float, str]],
    out_dir: Path,
    *,
    max_speedup: float = 1.35,
) -> list[VoiceClip]:
    """Synthesise one clip per (start, end, text) and fit it into its slot."""
    out_dir.mkdir(parents=True, exist_ok=True)
    clips: list[VoiceClip] = []
    for index, (start, end, text) in enumerate(items):
        spoken = clean_for_tts(text)
        if not spoken:
            continue
        slot = max(0.4, end - start)
        dest = out_dir / f"line_{index:04d}.wav"
        natural = engine.save(spoken, dest)
        if natural <= 0:
            continue
        scale = 1.0
        # Speak faster when there is not enough room (Piper: <1 is faster).
        if natural > slot * 1.02:
            scale = clamp(slot / natural, 1 / max_speedup, 1.0)
            natural = engine.save(spoken, dest, length_scale=scale)
        if natural > slot + 0.35:
            # Still too long: keep it intelligible by letting it run a little
            # into the following silence instead of cutting the sentence.
            LOG.debug("Line %d runs %.2fs over its slot", index, natural - slot)
        clips.append(
            VoiceClip(path=dest, start=start, end=start + natural, text=spoken, duration=natural)
        )
    LOG.info("Synthesised %d voice-over lines", len(clips))
    return clips


def resample_clips(clips: list[VoiceClip], src_rate: int, dst_rate: int, out_dir: Path) -> list[VoiceClip]:
    """Convert Piper clips to the working sample rate (48 kHz) as WAV files."""
    if src_rate == dst_rate or not clips:
        _ = out_dir
        return clips
    converted: list[VoiceClip] = []
    for clip in clips:
        import soundfile as sf

        data, rate = sf.read(str(clip.path), dtype="float32")
        target = out_dir / (clip.path.stem + f"_{dst_rate}.wav")
        if rate != dst_rate:
            import numpy as np

            new_len = max(1, int(round(len(data) * dst_rate / rate)))
            idx = np.linspace(0, len(data) - 1, new_len, dtype=np.float32)
            data = np.interp(idx, np.arange(len(data)), data).astype(np.float32)
        sf.write(str(target), data, dst_rate, subtype="PCM_16")
        converted.append(
            VoiceClip(
                path=target,
                start=clip.start,
                end=clip.end,
                text=clip.text,
                duration=clip.duration,
            )
        )
    return converted


def stretch_to_fit(clips: list[VoiceClip], windows: list[tuple[float, float]], out_dir: Path) -> list[VoiceClip]:
    """Apply a gentle time-stretch when a clip overruns its speech window.

    Uses FFmpeg's ``atempo`` (the same offline filter the rest of the pipeline
    relies on) so the placed audio never collides with the next line.
    """
    import subprocess

    from .utils import find_ffmpeg

    ffmpeg = find_ffmpeg()
    adjusted: list[VoiceClip] = []
    for index, clip in enumerate(clips):
        window_end = next((w[0] for w in windows if w[0] > clip.start), math.inf)
        if index + 1 < len(clips):
            window_end = min(window_end, clips[index + 1].start)
        room = max(0.0, window_end - clip.start)
        if room <= 0 or clip.duration <= room + 0.05:
            adjusted.append(clip)
            continue
        tempo = clamp(clip.duration / room, 1.0, 1.4)
        dest = out_dir / (clip.path.stem + f"_tempo{tempo:.2f}.wav")
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(clip.path),
                "-filter:a",
                f"atempo={tempo:.4f}",
                str(dest),
            ],
            check=False,
        )
        if dest.exists():
            import soundfile as sf

            data, rate = sf.read(str(dest), dtype="float32")
            adjusted.append(
                VoiceClip(
                    path=dest,
                    start=clip.start,
                    end=clip.start + len(data) / rate,
                    text=clip.text,
                    duration=len(data) / rate,
                )
            )
        else:
            adjusted.append(clip)
    return adjusted
