"""Japanese speech recognition and voice activity detection (fully local).

Whisper runs through faster-whisper (CTranslate2, CPU, int8).  Silero VAD -
shipped inside faster-whisper - gives exact speech intervals, which lets the
voice-over be placed on the original timeline instead of re-timing the whole
video.  If VAD is unavailable a simple energy detector is used instead.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .utils import LOG, MediaInfo, PipelineError, read_json, run, write_json

AUDIO_RATE = 16000


@dataclass
class SpeechSegment:
    start: float
    end: float
    text: str
    translation: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def as_dict(self) -> dict:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
            "translation": self.translation,
        }


@dataclass
class TranscriptResult:
    segments: list[SpeechSegment]
    language: str
    speech_windows: list[tuple[float, float]] = field(default_factory=list)
    stats: dict = field(default_factory=dict)


def extract_audio(ffmpeg_exe: str, video: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            ffmpeg_exe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(AUDIO_RATE),
            "-c:a",
            "pcm_s16le",
            str(dest),
        ]
    )
    if not dest.exists() or dest.stat().st_size < 1000:
        raise PipelineError("The video has no usable audio track")
    return dest


def _load_mono(path: Path):
    import numpy as np
    import soundfile as sf

    audio, rate = sf.read(str(path), dtype="float32", always_2d=False)
    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1)
    if rate != AUDIO_RATE:
        raise PipelineError(f"Expected {AUDIO_RATE} Hz audio, got {rate}")
    return np.asarray(audio, dtype=np.float32)


def energy_vad(
    audio, *, frame_ms: int = 30, min_speech: float = 0.25, pad: float = 0.25
) -> list[tuple[float, float]]:
    """Simple adaptive energy VAD (fallback when Silero cannot be loaded)."""
    import numpy as np

    frame = int(AUDIO_RATE * frame_ms / 1000)
    if len(audio) < frame:
        return []
    frames = len(audio) // frame
    rms = np.array(
        [float(np.sqrt(np.mean(np.square(audio[i * frame : (i + 1) * frame])))) for i in range(frames)]
    )
    if rms.size == 0:
        return []
    noise = float(np.percentile(rms, 20))
    peak = float(np.percentile(rms, 95))
    threshold = max(noise * 2.4, peak * 0.18, 1e-4)
    voiced = rms > threshold
    windows: list[tuple[float, float]] = []
    start_idx = None
    for index, flag in enumerate(voiced):
        if flag and start_idx is None:
            start_idx = index
        elif not flag and start_idx is not None:
            if (index - start_idx) * frame_ms / 1000 >= min_speech:
                windows.append((start_idx * frame_ms / 1000, index * frame_ms / 1000))
            start_idx = None
    if start_idx is not None:
        windows.append((start_idx * frame_ms / 1000, frames * frame_ms / 1000))
    merged: list[tuple[float, float]] = []
    for start, end in windows:
        if merged and start - merged[-1][1] < 0.4:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return [
        (max(0.0, s - pad), e + pad)
        for s, e in merged
        if e - s >= min_speech
    ]


def silero_vad(audio) -> list[tuple[float, float]]:
    """Exact speech intervals using the Silero VAD shipped with faster-whisper."""
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except ImportError:
        return []
    try:
        stamps = get_speech_timestamps(
            audio,
            VadOptions(min_silence_duration_ms=350, speech_pad_ms=120, threshold=0.5),
            sampling_rate=AUDIO_RATE,
        )
    except Exception as exc:  # noqa: BLE001 - onnx runtime problems
        LOG.debug("Silero VAD failed: %s", exc)
        return []
    return [(s["start"] / AUDIO_RATE, s["end"] / AUDIO_RATE) for s in stamps]


def detect_speech(audio) -> tuple[list[tuple[float, float]], str]:
    windows = silero_vad(audio)
    if windows:
        return windows, "silero"
    return energy_vad(audio), "energy"


def _clean_text(text: str) -> str:
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", "", text or "")  # drop [Music] etc.
    text = re.sub(r"\s+", " ", text).strip()
    return text


def transcribe_audio(
    audio_path: Path,
    model_dir: Path,
    *,
    language: str = "ja",
    compute_type: str = "int8",
    beam_size: int = 5,
    speech_windows: list[tuple[float, float]] | None = None,
) -> TranscriptResult:
    """Transcribe Japanese speech to text segments with timestamps."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:  # pragma: no cover
        raise PipelineError(f"faster-whisper is not installed: {exc}") from exc

    threads = max(2, min(8, (os.cpu_count() or 4)))
    LOG.info("Loading Whisper (CTranslate2, %s, %d threads) from %s", compute_type, threads, model_dir)
    model = WhisperModel(
        str(model_dir),
        device="cpu",
        compute_type=compute_type,
        cpu_threads=threads,
        num_workers=1,
    )
    LOG.info("Transcribing Japanese audio")
    segments_iter, info = model.transcribe(
        str(audio_path),
        language=language,
        task="transcribe",
        beam_size=beam_size,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400, "speech_pad_ms": 150},
        condition_on_previous_text=False,
        temperature=[0.0, 0.2, 0.4],
        no_speech_threshold=0.6,
        word_timestamps=False,
    )
    segments: list[SpeechSegment] = []
    for seg in segments_iter:
        text = _clean_text(getattr(seg, "text", ""))
        if not text:
            continue
        start, end = float(seg.start), float(seg.end)
        if end - start < 0.2:
            continue
        segments.append(SpeechSegment(start=start, end=end, text=text))
    detected = getattr(info, "language", language) or language
    LOG.info(
        "Whisper produced %d segments (language=%s, probability=%.2f)",
        len(segments),
        detected,
        float(getattr(info, "language_probability", 0.0) or 0.0),
    )

    windows = speech_windows or []
    if not windows:
        # Fall back to the ASR segmentation for timing purposes.
        windows = [(s.start, s.end) for s in segments]
    return TranscriptResult(
        segments=segments,
        language=detected,
        speech_windows=windows,
        stats={
            "segments": len(segments),
            "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 3),
            "compute_type": compute_type,
        },
    )


def run_transcription(
    ffmpeg_exe: str,
    video: Path,
    workdir: Path,
    model_dir: Path,
    *,
    info: MediaInfo | None = None,
    compute_type: str | None = None,
) -> TranscriptResult:
    """End-to-end: audio extraction -> VAD -> ASR (with resume cache)."""
    cache = workdir / "transcript.json"
    cached = read_json(cache)
    if cached:
        segments = [
            SpeechSegment(
                start=float(item["start"]),
                end=float(item["end"]),
                text=item.get("text", ""),
                translation=item.get("translation", ""),
            )
            for item in cached.get("segments", [])
        ]
        if segments:
            LOG.info("Reusing cached transcript (%d segments)", len(segments))
            return TranscriptResult(
                segments=segments,
                language=cached.get("language", "ja"),
                speech_windows=[tuple(w) for w in cached.get("speech_windows", [])],
                stats=cached.get("stats", {}),
            )

    audio = extract_audio(ffmpeg_exe, video, workdir / "audio" / "speech.wav")
    samples = _load_mono(audio)
    windows, vad_kind = detect_speech(samples)
    speech_seconds = sum(end - start for start, end in windows)
    LOG.info(
        "VAD (%s): %d speech windows, %.1fs of speech in %.1fs of audio",
        vad_kind,
        len(windows),
        speech_seconds,
        (info.duration if info else len(samples) / AUDIO_RATE),
    )
    if speech_seconds < 0.8:
        LOG.warning("Very little speech detected - the video may be music only")
        return TranscriptResult(segments=[], language="ja", speech_windows=windows, stats={"sparse_speech": True})

    compute = compute_type or os.environ.get("WHISPER_COMPUTE_TYPE", "int8")
    if model_dir is None or not Path(model_dir).exists():
        LOG.warning(
            "Whisper weights are not available - skipping speech recognition. "
            "English captions will be generated from the on-screen text only."
        )
        return TranscriptResult(
            segments=[],
            language="ja",
            speech_windows=windows,
            stats={"skipped": "no whisper weights"},
        )
    try:
        result = transcribe_audio(
            audio,
            model_dir,
            compute_type=compute,
            speech_windows=windows,
        )
    except PipelineError:
        raise
    except Exception as exc:  # noqa: BLE001 - retry with float32 on CPU quirks
        if compute != "float32":
            LOG.warning("Whisper failed with %s (%s); retrying in float32", compute, str(exc)[:160])
            try:
                result = transcribe_audio(
                    audio, model_dir, compute_type="float32", speech_windows=windows
                )
            except Exception as retry_exc:  # noqa: BLE001 - never abort the pipeline
                LOG.error("Speech recognition failed (%s)", str(retry_exc)[:200])
                return TranscriptResult(
                    segments=[], language="ja", speech_windows=windows,
                    stats={"error": str(retry_exc)[:200], "vad": vad_kind},
                )
        else:
            LOG.error("Speech recognition failed (%s) - continuing without voice-over", str(exc)[:200])
            return TranscriptResult(
                segments=[],
                language="ja",
                speech_windows=windows,
                stats={"error": str(exc)[:200], "vad": vad_kind},
            )
    result.stats.update({"vad": vad_kind, "speech_seconds": round(speech_seconds, 2)})
    result.speech_windows = windows
    write_json(
        cache,
        {
            "language": result.language,
            "speech_windows": [[round(a, 3), round(b, 3)] for a, b in windows],
            "stats": result.stats,
            "segments": [segment.as_dict() for segment in result.segments],
        },
    )
    return result
