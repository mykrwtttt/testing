"""Detect burned-in Japanese subtitles and read them with a local OCR model.

Strategy
--------
1. Sample the video (scene aware + uniform fallback) and downscale frames.
2. For every sampled frame run RapidOCR (PaddleOCR PP-OCR models on ONNX
   Runtime, 15 MB, downloaded during the run).  Text boxes are scored for
   "Japanese-ness": kana/kanji ratio, aspect ratio (captions are wide), font
   height, horizontal band and edge/boxing heuristics.
3. Keep boxes that look like captions and group them per frame; the *region*
   is the union of the retained boxes over the whole video (plus a safety
   margin), so a single blur can cover the captions wherever they appear.
4. Fine grained pass: OCR one frame per candidate time window, keeping the box
   with the most Japanese characters.  Equal consecutive readings collapse into
   one caption event with first/last-seen timestamps.

Everything runs on CPU.  When RapidOCR is unavailable the module degrades to a
purely visual detector (high-contrast, wide, centred bands) so the blur and the
English caption placement still work.
"""

from __future__ import annotations

import os
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from .japanese import (
    has_japanese,
    is_kana,
    is_kanji,
    japanese_ratio,
    normalise_ja,
)
from .textfix import join_caption_lines
from .utils import LOG, MediaInfo, PipelineError, normalise_spaces, run

WARMUP_FRAMES = 240  # max frames used to find the caption region
FINE_WINDOWS = 160  # max OCR passes for the transcript


@dataclass
class OcrLine:
    """One detected piece of on-screen text."""

    text: str
    x: int
    y: int
    w: int
    h: int
    score: float = 0.0
    japanese: float = 0.0

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass
class OcrFrame:
    time: float
    lines: list[OcrLine] = field(default_factory=list)


@dataclass
class CaptionRegion:
    """Axis aligned rectangle around the burned-in Japanese subtitles."""

    x: int
    y: int
    w: int
    h: int
    confidence: float
    source: str = "ocr"

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def as_dict(self) -> dict:
        return {
            "x": self.x,
            "y": self.y,
            "w": self.w,
            "h": self.h,
            "confidence": round(self.confidence, 3),
            "source": self.source,
        }


@dataclass
class CaptionEvent:
    """A stretch of video where the same Japanese picture caption is visible."""

    start: float
    end: float
    text: str
    region: CaptionRegion
    translations: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
            "region": self.region.as_dict(),
            "translations": self.translations,
        }


class OcrEngine:
    """Thin wrapper around RapidOCR's ONNX pipeline."""

    def __init__(self, workdir: Path, coverage_dir: Path | None = None, models_dir: Path | None = None):
        self.workdir = workdir
        self.coverage_dir = coverage_dir
        self.models_dir = models_dir or workdir / "models"
        self.engine = None
        self.recogniser = None
        self._load()

    def _load(self) -> None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except Exception as exc:  # noqa: BLE001 - import errors vary
            LOG.warning(
                "RapidOCR is unavailable (%s). Continuing with visual caption "
                "detection only - English captions still render, but Japanese "
                "text cannot be read or translated.",
                str(exc)[:200],
            )
            return
        kwargs: dict = {
            "intra_op_num_threads": max(2, (os.cpu_count() or 4) // 2),
            # Dense CJK captions need a slightly looser detector: the default
            # settings happily merge or clip tightly spaced kana.
            "box_thresh": float(os.environ.get("OCR_BOX_THRESH", "0.3")),
            "unclip_ratio": float(os.environ.get("OCR_UNCLIP_RATIO", "1.9")),
            "text_score": float(os.environ.get("OCR_TEXT_SCORE", "0.3")),
        }
        try:
            self.engine = RapidOCR(**kwargs)
            LOG.info("RapidOCR detector (PP-OCRv4, ONNX Runtime, CPU) ready")
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Could not initialise RapidOCR: %s", str(exc)[:200])
            self.engine = None
            return

        # Recognition: a Japanese model is essential for kana accuracy. The
        # Chinese PP-OCR recogniser is only a last resort.
        from .ocr_backends import build_recogniser

        try:
            self.recogniser = build_recogniser(self.models_dir)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Japanese recogniser could not start: %s", str(exc)[:200])
            self.recogniser = None
        if self.recogniser is not None:
            LOG.info("OCR recognition backend: %s", type(self.recogniser).__name__)
        else:
            LOG.warning(
                "No Japanese recogniser available - falling back to PP-OCR's "
                "Chinese model (kana accuracy will be poor; captions are still "
                "found and blurred)."
            )

    @property
    def available(self) -> bool:
        return self.engine is not None

    def read(
        self,
        image_path: Path,
        offset_x: float = 0,
        offset_y: float = 0,
        scale: float = 1.0,
    ) -> list[OcrLine]:
        """OCR an image; ``scale`` maps image pixels back to video pixels."""
        if self.engine is None:
            return []
        try:
            result, _ = self.engine(str(image_path), use_det=True, use_rec=True, use_cls=True)
        except Exception as exc:  # noqa: BLE001
            LOG.debug("OCR failed on %s: %s", image_path.name, exc)
            return []
        return self._parse(result, offset_x, offset_y, scale)

    def read_crop(self, image, *, use_det: bool = True, offset_x: float = 0, offset_y: float = 0, scale: float = 1.0) -> list[OcrLine]:
        """OCR an in-memory image (PIL or numpy)."""
        if self.engine is None or image is None:
            return []
        import numpy as np

        from PIL import Image as PILImage

        pil = image if hasattr(image, "convert") else PILImage.fromarray(image)
        array = np.asarray(pil.convert("RGB"))
        use_builtin_rec = self.recogniser is None
        try:
            result, _ = self.engine(array, use_det=use_det, use_rec=use_builtin_rec, use_cls=False)
        except Exception as exc:  # noqa: BLE001
            LOG.debug("OCR failed on crop: %s", exc)
            return []
        if use_det:
            lines = self._parse(result, offset_x, offset_y, scale)
            boxes = [(line.x, line.y, line.w, line.h) for line in lines]
        else:
            lines, boxes = [], []

        if self.recogniser is None:
            return lines

        # A Japanese recogniser is available.  For line crops the recogniser's
        # own layout analysis is more reliable than the Chinese detector's
        # boxes, so try it first on the whole crop.
        if not use_det:
            text = self.recogniser.read_chunked(pil.convert("RGB"))
            text = normalise_spaces(normalise_ja(text))
            if text and _cjk(text) >= 2:
                return [
                    OcrLine(
                        text=text,
                        x=int(offset_x),
                        y=int(offset_y),
                        w=int(pil.width / scale),
                        h=int(pil.height / scale),
                        score=0.95,
                        japanese=japanese_ratio(text),
                    )
                ]

        # Otherwise fall back to the detector's boxes, read by the recogniser.
        if not boxes:
            boxes = [tuple(int(v) for v in (0, 0, pil.width, pil.height))]
        refined: list[OcrLine] = []
        for left, top, width, height in boxes:
            if width < 6 or height < 6:
                continue
            pad_y = max(4, int(height * 0.35))
            crop = pil.convert("RGB").crop(
                (
                    max(0, left - 2),
                    max(0, top - pad_y),
                    min(pil.width, left + width + 2),
                    min(pil.height, top + height + pad_y),
                )
            )
            text = self.recogniser.read_chunked(crop).strip()
            if not text:
                continue
            refined.append(
                OcrLine(
                    text=normalise_spaces(normalise_ja(text)),
                    x=int(left / scale + offset_x),
                    y=int(top / scale + offset_y),
                    w=int(width / scale),
                    h=int(height / scale),
                    score=0.9,
                    japanese=japanese_ratio(text),
                )
            )
        return refined or lines

    def _parse(self, result, offset_x: float, offset_y: float, scale: float) -> list[OcrLine]:
        lines: list[OcrLine] = []
        for entry in result or []:
            box, text, score = entry[0], entry[1], entry[2]
            text = normalise_spaces(normalise_ja(str(text)))
            if not text:
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            width = int(max(xs) - min(xs))
            height = int(max(ys) - min(ys))
            if width < 8 or height < 6:
                continue
            lines.append(
                OcrLine(
                    text=text,
                    x=int(min(xs) / scale + offset_x),
                    y=int(min(ys) / scale + offset_y),
                    w=int(width / scale),
                    h=int(height / scale),
                    score=float(score or 0.0),
                    japanese=japanese_ratio(text),
                )
            )
        return lines

    # PP-OCR's recogniser squashes any crop into a 320x48 canvas, so a long
    # caption line loses characters.  Wide lines are therefore recognised in
    # overlapping chunks and stitched back together.
    def recognise_box(self, frame: Path, box: tuple[int, int, int, int], factor: float = 1.0, pad_ratio: float = 0.6) -> str:
        """Crop ``box`` (video coordinates) with padding and read it as a line."""
        from PIL import Image

        try:
            with Image.open(frame) as handle:
                image = handle.convert("RGB")
                left, top, right, bottom = box
                pad_y = int((bottom - top) * pad_ratio) + 3
                pad_x = int((bottom - top) * 0.3) + 2
                crop_box = (
                    max(0, int(left * factor) - pad_x),
                    max(0, int(top * factor) - pad_y),
                    min(image.width, int(right * factor) + pad_x),
                    min(image.height, int(bottom * factor) + pad_y),
                )
                if crop_box[2] - crop_box[0] < 10 or crop_box[3] - crop_box[1] < 10:
                    return ""
                return self._recognise_strip(image.crop(crop_box))
        except Exception as exc:  # noqa: BLE001
            LOG.debug("Could not read caption box: %s", exc)
            return ""

    def recognise_line(self, frame: Path, line: OcrLine, factor: float = 1.0) -> str:
        from PIL import Image

        try:
            with Image.open(frame) as handle:
                image = handle.convert("RGB")
                pad_y = int(line.h * 0.22 * factor) + 3
                pad_x = int(line.h * 0.15 * factor) + 2
                box = (
                    max(0, int(line.x * factor) - pad_x),
                    max(0, int(line.y * factor) - pad_y),
                    min(image.width, int(line.right * factor) + pad_x),
                    min(image.height, int(line.bottom * factor) + pad_y),
                )
                if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                    return ""
                crop = image.crop(box)
        except Exception as exc:  # noqa: BLE001
            LOG.debug("Could not crop caption line: %s", exc)
            return ""
        return self._recognise_strip(crop)

    def _recognise_strip(self, crop) -> str:
        """Read a single caption line, chunking it when it is very wide."""
        width, height = crop.size
        if height <= 0:
            return ""
        aspect = width / height
        if aspect <= 5.0:
            return self._best_line_text(crop, chunked=False)
        n_chunks = max(2, int(np_ceil(aspect / 4.2)))
        return self._best_line_text(crop, chunked=n_chunks)

    def _best_line_text(self, crop, chunked: bool | int = False) -> str:
        """Try several crop geometries and keep the most trustworthy reading."""
        if self.recogniser is not None:
            text = self.recogniser.read_chunked(crop)
            text = normalise_spaces(normalise_ja(text))
            if text:
                return text
            # fall through to the built-in recogniser as a second opinion
        base = []
        raw = self.read_crop(crop, use_det=True)
        if raw:
            base.append("".join(line.text for line in raw).strip())
        pad = max(8, int(crop.size[1] * 0.35))
        canvas = _padded_canvas(crop, pad, pad)
        padded = self.read_crop(canvas, use_det=True, offset_x=-pad, offset_y=-pad)
        if padded:
            base.append("".join(line.text for line in padded).strip())

        best = max(base, key=_text_quality) if base else ""

        # Long lines lose detail in the recogniser's fixed 320 px canvas.
        # Splitting at the gaps between glyphs gives clean chunk boundaries.
        if chunked:
            segmented = self._read_by_glyph_gaps(crop)
            if segmented and _is_better(segmented, best):
                best = segmented
        return best

    def _read_by_glyph_gaps(self, crop) -> str:
        """Split a wide caption line at inter-glyph gaps and read the pieces."""
        import numpy as np

        gray = np.asarray(crop.convert("L"), dtype=np.float32)
        if gray.ndim != 2 or gray.size == 0:
            return ""
        height, width = gray.shape
        # Ink = pixels that differ most from the background (works for white
        # text on dark boxes and dark text on light backgrounds alike).
        background = float(np.median(gray))
        deviation = np.abs(gray - background)
        ink = deviation > max(24.0, float(deviation.max()) * 0.35)
        column_ink = ink.sum(axis=0).astype(np.float32)
        if width < 24:
            return ""
        window = max(1, int(height * 0.08))
        smooth = np.convolve(column_ink, np.ones(window) / window, mode="same")
        gap_threshold = max(0.5, smooth.max() * 0.06)
        is_gap = smooth <= gap_threshold

        # Build runs of ink and note where gaps are.
        segments: list[tuple[int, int]] = []
        index = 0
        while index < width:
            if is_gap[index]:
                index += 1
                continue
            start = index
            while index < width and not is_gap[index]:
                index += 1
            segments.append((start, index))
        if len(segments) < 2:
            return ""

        # Greedily pack glyph groups into chunks of at most ~4.5 glyph widths.
        max_chunk = max(60, int(height * 4.5))
        chunks: list[tuple[int, int]] = []
        current_start, current_end = segments[0]
        for seg_start, seg_end in segments[1:]:
            if seg_end - current_start <= max_chunk:
                current_end = seg_end
            else:
                chunks.append((current_start, current_end))
                current_start, current_end = seg_start, seg_end
        chunks.append((current_start, current_end))
        if len(chunks) < 2:
            return ""

        texts: list[str] = []
        for start, end in chunks:
            if end - start < 6:
                continue
            margin = max(2, int((end - start) * 0.04))
            sub = crop.crop((max(0, start - margin), 0, min(width, end + margin), height))
            sub_pad = max(8, int(height * 0.4))
            parts = self.read_crop(_padded_canvas(sub, sub_pad, sub_pad), use_det=True)
            texts.append("".join(line.text for line in parts).strip())
        return "".join(texts).strip()

    def _read_as_line(self, image) -> list[OcrLine]:
        """Recognise a tightly cropped text line.

        The detector needs padding around glyphs, so a small canvas of the
        last-resort background colour is added before running the full
        detect+recognise pipeline (which also merges kana into words).
        """
        width, height = image.size
        pad_y = max(10, int(height * 0.45))
        pad_x = max(6, int(height * 0.25))
        canvas = _padded_canvas(image, pad_x, pad_y)
        return self.read_crop(canvas, use_det=True, offset_x=-pad_x, offset_y=-pad_y)



# ---------------------------------------------------------------------------
# Frame sampling
# ---------------------------------------------------------------------------
def extract_frames(
    ffmpeg_exe: str,
    video: Path,
    out_dir: Path,
    *,
    fps: float,
    max_frames: int,
    scale_width: int,
    start: float = 0.0,
    end: float | None = None,
) -> list[tuple[float, Path]]:
    """Extract frames at ``fps`` (capped at ``max_frames``) and downsample them.

    Returns ``[(timestamp_seconds, png_path), ...]`` sorted by time.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.png"):
        old.unlink()
    cmd = [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-y"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(video)]
    if end is not None and end > (start or 0):
        cmd += ["-t", f"{end - (start or 0):.3f}"]
    filters = f"fps={fps:.4f}"
    if scale_width > 0:
        filters += f",scale={scale_width}:-2"
    cmd += [
        "-vf",
        filters,
        "-frames:v",
        str(max_frames),
        str(out_dir / "f_%05d.png"),
    ]
    run(cmd, check=False)
    frames = sorted(out_dir.glob("f_*.png"))
    if not frames:
        return []
    sampled: list[tuple[float, Path]] = []
    for index, path in enumerate(frames):
        timestamp = start + index / fps
        sampled.append((timestamp, path))
    return sampled


def _spread(items: list, count: int) -> list:
    """Take at most ``count`` items evenly spread over ``items``."""
    if len(items) <= count:
        return items
    step = len(items) / count
    return [items[min(len(items) - 1, int(i * step))] for i in range(count)]


# ---------------------------------------------------------------------------
# Caption classification
# ---------------------------------------------------------------------------
@dataclass
class CaptionRules:
    """Geometry based heuristics derived from the video size."""

    frame_width: int
    frame_height: int

    @property
    def min_height(self) -> float:
        return max(11.0, self.frame_height * 0.020)

    @property
    def max_height(self) -> float:
        return self.frame_height * 0.22

    @property
    def max_aspect(self) -> float:
        return 14.0

    def is_vertical_side(self, line: OcrLine) -> bool:
        if line.w <= 0 or line.h <= 0:
            return False
        return line.h / line.w > 1.8

    def mostly_upper(self, line: OcrLine) -> bool:
        """Headers, watermarks and UI chrome usually sit in the top 18%."""
        return line.cy < self.frame_height * 0.18 and line.h < self.frame_height * 0.05


def score_line(line: OcrLine, rules: CaptionRules) -> float:
    """Heuristic 0..1 score for 'this is a burned-in Japanese subtitle'."""
    if line.w <= 0 or line.h <= 0:
        return 0.0
    if rules.is_vertical_side(line):
        return 0.0
    if not (rules.min_height <= line.h <= rules.max_height):
        return 0.0
    aspect = line.w / line.h
    if aspect < 1.1 or aspect > rules.max_aspect:
        return 0.0
    if len(line.text) < 2:
        return 0.0
    score = 0.0
    if has_japanese(line.text):
        score += 0.45 + 0.35 * line.japanese
    else:
        # Latin-only captions (rare on RedNote, but possible) are still worth
        # hiding if they form a wide line; give them a small score.
        score += 0.05
    if aspect >= 2.5:
        score += 0.13
    elif aspect >= 1.8:
        score += 0.06
    if 0.03 <= line.h / rules.frame_height <= 0.12:
        score += 0.06
    if line.cy > rules.frame_height * 0.25:
        score += 0.04
    if line.score >= 0.75:
        score += 0.04
    if rules.mostly_upper(line):
        score -= 0.10
    return max(0.0, min(1.0, score))


def select_caption_lines(
    lines: list[OcrLine], rules: CaptionRules, threshold: float = 0.5
) -> list[OcrLine]:
    scored = [(score_line(line, rules), line) for line in lines]
    keep = [line for score, line in scored if score >= threshold]
    if keep:
        return keep
    # Nothing crossed the bar: fall back to the best single wide Japanese line,
    # which is typical for tiny/dim captions.
    ranked = sorted(scored, key=lambda item: item[0], reverse=True)
    if ranked and ranked[0][0] >= 0.35:
        return [ranked[0][1]]
    return []


def merge_into_region(lines: list[OcrLine], rules: CaptionRules, *, pad: float = 0.35) -> CaptionRegion:
    """Union of caption boxes -> a rectangle, padded and snapped to frame."""
    x0 = min(line.x for line in lines)
    y0 = min(line.y for line in lines)
    x1 = max(line.right for line in lines)
    y1 = max(line.bottom for line in lines)
    height = y1 - y0
    pad_x = max(8, int(height * 0.8))
    pad_y = max(6, int(height * pad))
    x0 = max(0, x0 - pad_x)
    y0 = max(0, y0 - pad_y)
    x1 = min(rules.frame_width, x1 + pad_x)
    y1 = min(rules.frame_height, y1 + pad_y)
    return CaptionRegion(
        x=x0,
        y=y0,
        w=max(1, x1 - x0),
        h=max(1, y1 - y0),
        confidence=0.6,
    )


# ---------------------------------------------------------------------------
# Visual-only fallback detector
# ---------------------------------------------------------------------------
def detect_region_visually(
    ffmpeg_exe: str,
    video: Path,
    info: MediaInfo,
    workdir: Path,
    *,
    probe_seconds: float = 12.0,
) -> CaptionRegion | None:
    """Find the most text-like horizontal band using edge + contrast statistics.

    Used when OCR is missing or returns nothing.  Japanese burned-in captions
    are high-contrast bands with many edges; a global blur would destroy the
    video, so this only accepts a band that is clearly different from the rest.
    """
    from PIL import Image

    out_dir = workdir / "frames" / "visual"
    frames = extract_frames(
        ffmpeg_exe,
        video,
        out_dir,
        fps=1.0,
        max_frames=12,
        scale_width=360,
        start=0.0,
        end=min(info.duration, probe_seconds),
    )
    if not frames:
        return None

    import numpy as _np

    accumulator = None
    for _, path in frames:
        with Image.open(path) as handle:
            gray = _np.asarray(handle.convert("L"), dtype=_np.float32)
        # Sobel-lite edge magnitude
        gx = _np.abs(_np.diff(gray, axis=1))
        gy = _np.abs(_np.diff(gray, axis=0))
        rows = _np.zeros(gray.shape[0], dtype=_np.float32)
        rows[:-1] += gy.mean(axis=1)
        rows += gx.mean(axis=1)
        accumulator = rows if accumulator is None else accumulator + rows
    profile = accumulator / len(frames)
    height = profile.shape[0]
    # Ignore the outer 8% (letterboxing / platform logo).
    lo, hi = int(height * 0.08), int(height * 0.95)
    band = profile[lo:hi]
    if band.size < 10:
        return None
    threshold = band.mean() + band.std()
    peaks = _np.where(band > threshold)[0]
    if peaks.size < 3:
        return None
    top = int(peaks.min()) + lo
    bottom = int(peaks.max()) + lo
    if (bottom - top) < height * 0.02:
        return None
    scale_y = info.height / height
    return CaptionRegion(
        x=int(info.width * 0.06),
        y=int(top * scale_y),
        w=int(info.width * 0.88),
        h=int((bottom - top) * scale_y),
        confidence=0.25,
        source="visual",
    )


# ---------------------------------------------------------------------------
# Full detection
# ---------------------------------------------------------------------------
@dataclass
class OcrResult:
    region: CaptionRegion | None
    events: list[CaptionEvent]
    ocr_available: bool
    frame_width: int
    frame_height: int
    stats: dict = field(default_factory=dict)


def _dedupe_text(text: str) -> str:
    return normalise_spaces(normalise_ja(text))


def _combine_frame_text(lines: list[OcrLine]) -> str:
    """Infer reading order: rows first, then columns for stacked captions."""
    if not lines:
        return ""
    tallest = max(line.h for line in lines)
    stacked = (
        len(lines) > 2
        and len({round(line.cx / max(1, tallest)) for line in lines}) > 1
        and sum(1 for line in lines if line.h / max(1, line.w) > 0.6) >= len(lines) * 0.6
    )
    if stacked:
        ordered = sorted(lines, key=lambda line: line.cx)
        return "".join(line.text for line in ordered)
    ordered = sorted(lines, key=lambda line: (round(line.cy / max(1, line.h * 1.2)), line.x))
    return join_caption_lines([line.text for line in ordered])


def detect_subtitles(
    ffmpeg_exe: str,
    video: Path,
    info: MediaInfo,
    workdir: Path,
    *,
    max_frames: int | None = None,
    sample_fps: float | None = None,
    models_dir: Path | None = None,
) -> OcrResult:
    """Run OCR based caption detection, returning the region and transcript."""
    engine = OcrEngine(
        workdir,
        coverage_dir=workdir / "ocr" / "coverage",
        models_dir=models_dir or workdir / "models",
    )
    rules = CaptionRules(frame_width=info.width, frame_height=info.height)

    budget = max_frames or int(os.environ.get("OCR_MAX_FRAMES", "140"))
    if sample_fps is None:
        # Aim for a sample every ~1.2s, but never more than the frame budget.
        sample_fps = min(2.0, max(0.25, budget / max(1.0, info.duration)))
    LOG.info(
        "Sampling frames for caption detection (fps=%.2f, budget=%d, video=%.1fs)",
        sample_fps,
        budget,
        info.duration,
    )
    frames = extract_frames(
        ffmpeg_exe,
        video,
        workdir / "frames" / "warmup",
        fps=sample_fps,
        max_frames=budget,
        scale_width=min(1280, max(480, info.width)),
    )
    if not frames:
        raise PipelineError("Could not extract any frames from the video")

    inspected = _spread(frames, WARMUP_FRAMES)
    results: list[OcrFrame] = []
    for timestamp, path in inspected:
        lines = engine.read(path)
        kept = select_caption_lines(lines, rules)
        results.append(OcrFrame(time=timestamp, lines=kept))

    all_kept = [line for frame in results for line in frame.lines]
    region: CaptionRegion | None = None
    if all_kept:
        # Weight the region by the lines with the strongest Japanese signal.
        strong = [line for line in all_kept if has_japanese(line.text)] or all_kept
        region = merge_into_region(strong, rules)
        region.confidence = min(0.95, 0.5 + 0.02 * min(20, len(strong)))
        frames_with_text = sum(1 for frame in results if frame.lines)
        LOG.info(
            "Caption zone from OCR: x=%d y=%d w=%d h=%d (%d/%d frames had text)",
            region.x,
            region.y,
            region.w,
            region.h,
            frames_with_text,
            len(results),
        )
    else:
        LOG.warning("OCR found no Japanese captions; trying the visual detector")
        region = detect_region_visually(ffmpeg_exe, video, info, workdir)
        if region:
            LOG.info(
                "Visual detector suggests a caption band: y=%d h=%d (confidence %.2f)",
                region.y,
                region.h,
                region.confidence,
            )

    events: list[CaptionEvent] = []
    stats: dict = {
        "recogniser": type(engine.recogniser).__name__ if engine.recogniser else "ppocr-chinese",
        "sampled_frames": len(results),
        "frames_with_captions": sum(1 for frame in results if frame.lines),
        "ocr_available": engine.available,
        "sample_fps": round(sample_fps, 3),
    }

    if region and engine.available:
        events = _fine_pass(ffmpeg_exe, video, info, workdir, engine, region, rules, stats)
    elif region:
        # No OCR: emit one blur-only window spanning the whole video so the
        # Japanese text is hidden, with no translation.
        events = [
            CaptionEvent(
                start=0.0,
                end=info.duration,
                text="",
                region=region,
            )
        ]
        stats["caption_source"] = "visual-only"

    if events:
        covered = sum(event.end - event.start for event in events)
        stats["caption_seconds"] = round(covered, 2)
        stats["caption_coverage"] = round(covered / max(1.0, info.duration), 3)
        with_text = [e for e in events if e.text]
        stats["caption_events"] = len(events)
        stats["captions_with_text"] = len(with_text)

    return OcrResult(
        region=region,
        events=events,
        ocr_available=engine.available,
        frame_width=info.width,
        frame_height=info.height,
        stats=stats,
    )


def _fine_pass(
    ffmpeg_exe: str,
    video: Path,
    info: MediaInfo,
    workdir: Path,
    engine: OcrEngine,
    region: CaptionRegion,
    rules: CaptionRules,
    stats: dict,
) -> list[CaptionEvent]:
    """Read the caption text over time with a sample inside every window."""
    fps = 2.0
    max_frames = min(FINE_WINDOWS, max(30, int(info.duration * fps)))
    sample_width = min(1280, max(640, info.width))
    factor = sample_width / info.width if info.width else 1.0
    LOG.info("Reading captions with OCR (%d samples over %.0fs)", max_frames, info.duration)
    frames = extract_frames(
        ffmpeg_exe,
        video,
        workdir / "frames" / "fine",
        fps=fps,
        max_frames=max_frames,
        scale_width=sample_width,
    )

    keep_top = region.y - int(region.h * 0.4)
    keep_bottom = region.bottom + int(region.h * 0.6)
    # Fallback crop: the caption band with generous vertical padding - the
    # detector needs white space around CJK glyphs to separate them.
    pad = max(30, int(region.h * 1.4))
    crop_box = (
        max(0, int(region.x * factor) - 20),
        max(0, int((region.y - pad) * factor)),
        int((region.right + 20) * factor),
        int((region.bottom + pad) * factor),
    )

    readings: list[tuple[float, str, CaptionRegion]] = []
    last_known: CaptionRegion | None = None
    for timestamp, path in frames:
        lines = engine.read(path, scale=1.0 / factor if factor != 1.0 else 1.0)
        local = [
            line
            for line in lines
            if has_japanese(line.text) and keep_top <= line.cy <= keep_bottom
        ]
        if not local:
            local = [line for line in lines if keep_top <= line.cy <= keep_bottom]
        boxes: list[tuple[int, int, int, int]] = [
            (line.x, line.y, line.right, line.bottom) for line in local
        ]
        if not boxes and last_known is not None:
            boxes = [(last_known.x, last_known.y, last_known.right, last_known.bottom)]
        if not boxes:
            boxes = [(region.x, region.y, region.right, region.bottom)]

        text = ""
        best_box: CaptionRegion | None = None
        for (left, top, right, bottom) in boxes:
            pad_y = int((bottom - top) * 0.45) + 6
            x0 = max(0, int(left * factor) - 8)
            x1 = min(int(info.width * factor), int(right * factor) + 8)
            y0 = max(0, int((top - pad_y) * factor))
            y1 = min(int(info.height * factor), int((bottom + pad_y) * factor))
            if x1 - x0 < 12 or y1 - y0 < 12:
                continue
            from PIL import Image

            with Image.open(path) as handle:
                crop = handle.convert("RGB").crop((x0, y0, x1, y1))
            piece = engine.recogniser.read(crop) if engine.recogniser else ""
            if not piece:
                # No Japanese recogniser: use the built-in PP-OCR reading.
                piece = next(
                    (
                        line.text
                        for line in local
                        if abs(line.x - left) < 3
                    ),
                    "",
                )
            piece = _dedupe_text(piece)
            if len(piece) > len(text):
                text = piece
                best_box = CaptionRegion(
                    x=int(x0 / factor),
                    y=int(y0 / factor),
                    w=int((x1 - x0) / factor),
                    h=int((y1 - y0) / factor),
                    confidence=0.75,
                )
        if not text or len(text) < 2:
            continue
        box = best_box or merge_into_region(local, rules)
        last_known = box
        readings.append((timestamp, text, box))

    stats["ocr_readings"] = len(readings)
    if not readings:
        LOG.info("No readable caption text found in the caption band")
        return []

    # Group consecutive identical readings into events.
    events: list[CaptionEvent] = []
    current = None
    for timestamp, text, box in readings:
        key = text.strip("。、!！?？… ")
        if current and key and current.text.strip("。、!！?？… ") == key:
            current.end = timestamp
            if len(text) > len(current.text):
                current.text = text  # keep the most complete reading
            continue
        if current:
            events.append(current)
        current = CaptionEvent(start=timestamp, end=timestamp, text=text, region=box)
    if current:
        events.append(current)

    # A caption is visible from the moment its window starts until it changes.
    for index, event in enumerate(events):
        limit = events[index + 1].start if index + 1 < len(events) else info.duration
        if event.end <= event.start:
            event.end = min(limit, event.start + 2.6)
        else:
            event.end = min(limit, event.end + 0.5)
        event.end = max(event.end, event.start + 0.45)
    LOG.info(
        "Detected %d caption events (%d unique strings)",
        len(events),
        len({e.text for e in events}),
    )
    return events


def _padded_canvas(image, pad_x: int, pad_y: int):
    """Put a cropped line on a padded canvas (shared border colour)."""
    from PIL import Image, ImageOps

    width, height = image.size
    canvas = Image.new("RGB", (width + 2 * pad_x, height + 2 * pad_y), (0, 0, 0))
    canvas.paste(image, (pad_x, pad_y))
    # Fill the border with the median colour of the row just outside the text
    # so the detector sees a natural background.
    try:
        strip = image.crop((0, 0, width, max(1, height // 8)))
        stats = ImageOps.grayscale(strip).resize((1, 1)).getpixel((0, 0))
        shade = int(stats)
        canvas = Image.new("RGB", (width + 2 * pad_x, height + 2 * pad_y), (shade, shade, shade))
        canvas.paste(image, (pad_x, pad_y))
    except Exception:  # noqa: BLE001 - cosmetic only
        pass
    return canvas


def np_ceil(value: float) -> float:
    import math

    return math.ceil(value)


def merge_ocr_chunks(parts: list[str]) -> str:
    """Stitch overlapping chunk transcriptions back into one line."""
    out = ""
    for part in parts:
        if not out:
            out = part
            continue
        overlap = 0
        for size in range(min(len(out), len(part)), 0, -1):
            if out[-size:] == part[:size]:
                overlap = size
                break
        if overlap:
            out += part[overlap:]
        elif part in out:
            continue
        else:
            out += part
    return out


def _cjk(text: str) -> int:
    return sum(1 for c in text if is_kana(c) or is_kanji(c))


def _suspicious(text: str) -> int:
    """Count characters that usually mean the recogniser is hallucinating."""
    digits = sum(1 for c in text if c.isdigit())
    latin = sum(1 for c in text if c.isascii() and c.isalpha())
    symbols = sum(1 for c in text if c in "|~<>[]{}\\/:;=+*")
    return digits * 2 + latin + symbols


def _is_better(candidate: str, base: str) -> bool:
    """Only replace a reading when the new one is clearly more plausible."""
    if not base:
        return True
    if _suspicious(candidate) > _suspicious(base):
        return False
    if _cjk(candidate) < _cjk(base):
        return False
    # A reading that recovers clearly more characters (without extra noise) wins.
    if _cjk(candidate) > _cjk(base) and _suspicious(candidate) <= _suspicious(base):
        return True
    if len(candidate) > max(len(base) + 3, int(len(base) * 2.2)):
        return False
    return _cjk(candidate) > _cjk(base) or (
        _cjk(candidate) == _cjk(base) and _suspicious(candidate) < _suspicious(base)
    )


def _text_quality(text: str) -> float:
    """Rank OCR candidates: prefer CJK content, length and plausible kana."""
    if not text:
        return -1.0
    score = float(len(text))
    score += 1.5 * sum(1 for c in text if is_kana(c) or is_kanji(c))
    score -= 2.0 * sum(1 for c in text if c.isascii() and c.isalnum())
    score -= 0.5 * text.count("|") + 0.5 * text.count("~")
    return score


def _remove_fragments(lines: list[OcrLine]) -> list[OcrLine]:
    """Drop boxes whose text is already contained in a longer box on the line."""
    if len(lines) < 2:
        return lines
    ordered = sorted(lines, key=lambda line: (round(line.cy / max(1, line.h / 2)), -line.w))
    kept: list[OcrLine] = []
    for line in ordered:
        duplicate = False
        for other in kept:
            same_row = abs(other.cy - line.cy) < max(other.h, line.h) * 0.9
            if same_row and (line.text in other.text or other.text in line.text):
                duplicate = True
                if len(line.text) > len(other.text):
                    kept.remove(other)
                    kept.append(line)
                break
        if not duplicate:
            kept.append(line)
    return kept


def _crop(path: Path, x: int, y: int, w: int, h: int, scale: float = 2.0):
    """Crop + upscale a frame for OCR (returns a temp PNG path)."""
    from PIL import Image

    out = path.with_name(path.stem + "_crop.png")
    try:
        with Image.open(path) as handle:
            image = handle.convert("RGB")
            box = (x, y, min(image.width, x + w), min(image.height, y + h))
            if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                return None
            crop = image.crop(box)
            if scale != 1.0:
                crop = crop.resize(
                    (int(crop.width * scale), int(crop.height * scale)),
                    Image.LANCZOS,
                )
            crop.save(out)
        return out
    except Exception as exc:  # noqa: BLE001
        LOG.debug("Crop failed: %s", exc)
        return None
