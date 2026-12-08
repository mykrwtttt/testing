"""Small shared helpers: logging, subprocess plumbing, JSON and text utilities."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

LOG = logging.getLogger("rednote")

# Punctuation that ends a caption / sentence.
SENTENCE_END = ("。", "！", "？", "!", "?", "…", ".", "、", "，", ":", "：")
# Trailing decorations that picture caption OCR loves to pick up.
DECORATION_RE = re.compile(r"[\s\u3000~〜～♪☆★♥♡✨🔥💕😊😆！!。、,.…・\-—\)\]】》〉」』]+$")


# ---------------------------------------------------------------------------
# Timing.  Everything the voice-over and the subtitles touch is quantised to
# whole milliseconds so placement is exact (and reproducible run to run).
# ---------------------------------------------------------------------------
def to_ms(seconds: float) -> int:
    """Round a time in seconds to whole milliseconds (half up)."""
    return int(math.floor(float(seconds) * 1000.0 + 0.5))


def ms_to_seconds(ms: int | float) -> float:
    """Inverse of :func:`to_ms` - exact for every integer millisecond."""
    return float(ms) / 1000.0


class PipelineError(RuntimeError):
    """Raised for expected, user-facing failures (bad URL, missing model, ...)."""


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
        force=True,
    )
    for noisy in ("urllib3", "httpx", "httpcore", "PIL", "faster_whisper", "matplotlib"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def run(
    cmd: Sequence[str],
    *,
    capture: bool = False,
    check: bool = True,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """Run a command, streaming its output unless ``capture`` is set."""
    printable = " ".join(str(c) for c in cmd)
    LOG.debug("exec: %s", printable)
    kwargs: dict[str, Any] = {}
    if capture:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if env is not None:
        kwargs["env"] = env
    try:
        proc = subprocess.run(cmd, check=False, timeout=timeout, **kwargs)
    except FileNotFoundError as exc:  # pragma: no cover - environment problem
        raise PipelineError(f"Required program not found: {cmd[0]}") from exc
    if check and proc.returncode != 0:
        detail = ""
        if capture:
            detail = (proc.stderr or proc.stdout or "").strip()
            detail = detail[-2000:]
        raise PipelineError(f"Command failed ({proc.returncode}): {printable}\n{detail}")
    return proc


def which(program: str) -> str | None:
    return shutil.which(program)


def find_ffmpeg() -> str:
    """Locate an FFmpeg binary that has libass (subtitles/ass filters)."""
    candidates: list[str] = []
    env_exe = os.environ.get("FFMPEG_BINARY")
    if env_exe:
        candidates.append(env_exe)
    found = which("ffmpeg")
    if found:
        candidates.append(found)
    try:  # imageio-ffmpeg ships a static build with libass
        import imageio_ffmpeg

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:  # pragma: no cover - optional dependency
        pass

    for candidate in candidates:
        if candidate and Path(candidate).exists():
            try:
                proc = subprocess.run(
                    [candidate, "-hide_banner", "-filters"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=60,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if not re.search(r"\bass\b", proc.stdout):
                LOG.debug("FFmpeg %s has no libass subtitle filter", candidate)
                continue
            encoders = subprocess.run(
                [candidate, "-hide_banner", "-encoders"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=60,
            ).stdout
            if "libx264" not in encoders:
                LOG.debug("FFmpeg %s has no libx264 encoder", candidate)
                continue
            LOG.info("Using FFmpeg: %s", candidate)
            return candidate
    raise PipelineError(
        "No FFmpeg build with libass/libx264 found. Install ffmpeg or imageio-ffmpeg."
    )


@dataclass
class MediaInfo:
    path: Path
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    vcodec: str = ""
    acodec: str = ""

    @property
    def aspect_ratio(self) -> float:
        return self.width / self.height if self.height else 9 / 16


def probe_media(ffmpeg_exe: str, path: Path) -> MediaInfo:
    """Return basic stream information using ffprobe, falling back to ffmpeg -i."""
    data: dict[str, Any] = {}
    ffprobe = which("ffprobe")
    if ffprobe:
        proc = run(
            [
                ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            try:
                data = json.loads(proc.stdout)
            except json.JSONDecodeError:
                data = {}
    if not data:  # static imageio builds have no ffprobe: parse "ffmpeg -i"
        proc = run([ffmpeg_exe, "-hide_banner", "-i", str(path)], capture=True, check=False)
        text = (proc.stderr or "") + (proc.stdout or "")
        match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", text)
        vmatch = re.search(r"Stream #\S+.*?Video:.*?(\d{2,5})x(\d{2,5})", text)
        fps_match = re.search(r"(\d+(?:\.\d+)?)\s*fps", text)
        return MediaInfo(
            path=path,
            duration=(
                int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
                if match
                else 0.0
            ),
            width=int(vmatch.group(1)) if vmatch else 0,
            height=int(vmatch.group(2)) if vmatch else 0,
            fps=float(fps_match.group(1)) if fps_match else 30.0,
            has_audio="Audio:" in text,
        )

    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    fmt = data.get("format") or {}
    duration = float(fmt.get("duration") or video.get("duration") or 0.0)
    fps = (
        parse_fraction(video.get("avg_frame_rate"))
        or parse_fraction(video.get("r_frame_rate"))
        or 30.0
    )
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if not width or not height:  # cover art or rotated phone video
        for side in video.get("side_data_list") or []:
            if "rotation" in side:
                width, height = height, width
    return MediaInfo(
        path=path,
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        has_audio=bool(audio),
        vcodec=str(video.get("codec_name") or ""),
        acodec=str(audio.get("codec_name") or ""),
    )


def parse_fraction(value: str | None) -> float | None:
    """Parse ffprobe rationals such as ``30000/1001``."""
    if not value:
        return None
    if "/" in value:
        num, _, den = value.partition("/")
        try:
            num_f, den_f = float(num), float(den)
        except ValueError:
            return None
        return num_f / den_f if den_f else None
    try:
        return float(value)
    except ValueError:
        return None


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        LOG.warning("Corrupt JSON in %s (%s) - ignoring", path, exc)
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def sha1_of(*parts: str) -> str:
    import hashlib

    digest = hashlib.sha1()
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def retry(times: int = 3, delay: float = 2.0, what: str = "operation"):
    """Decorator: retry a callable that may fail on flaky networks."""

    def decorator(func):
        def wrapper(*args, **kwargs):
            last: Exception | None = None
            for attempt in range(1, times + 1):
                try:
                    return func(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001 - network libraries vary
                    last = exc
                    if attempt == times:
                        break
                    LOG.warning("%s failed (%s), retry %d/%d", what, exc, attempt, times - 1)
                    time.sleep(delay * attempt)
            raise last  # type: ignore[misc]

        return wrapper

    return decorator


def normalise_spaces(text: str) -> str:
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def strip_decoration(text: str) -> str:
    """Remove decorative trailing symbols and whitespace from OCR text."""
    cleaned = DECORATION_RE.sub("", text.strip())
    return cleaned.strip()


def word_count(text: str) -> int:
    return len([w for w in re.findall(r"[A-Za-z0-9']+", text)])


def wrap_text(text: str, max_chars: int, max_lines: int = 2) -> list[str]:
    """Greedy word wrap - good enough for burned-in English captions."""
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if len(candidate) <= max_chars:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    while len(lines) > max_lines:  # merge the leftovers into the last line
        tail = lines.pop()
        lines[-1] = f"{lines[-1]} {tail}"
    return lines


def average(values: Iterable[float], default: float = 0.0) -> float:
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else default


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
