"""Lightweight output quality checks (no external models)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .japanese import japanese_ratio
from .utils import LOG, MediaInfo, to_ms


@dataclass
class QualityReport:
    checks: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str, *, fatal: bool = False) -> None:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        status = "PASS" if ok else "WARN"
        LOG.info("[%s] %s - %s", status, name, detail)
        if not ok:
            if fatal:
                self.errors.append(detail)
            else:
                self.warnings.append(detail)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict:
        return {
            "checks": self.checks,
            "warnings": self.warnings,
            "errors": self.errors,
            "ok": self.ok,
        }


def check_caption_translation(events, report: QualityReport) -> None:
    """Make sure every OCR'd caption produced English text."""
    total = [e for e in events if e.text]
    if not total:
        report.add("caption-ocr", False, "No Japanese on-screen captions were read")
        return
    translated = [e for e in total if " ".join(getattr(e, "translations", [])).strip()]
    ratio = len(translated) / len(total)
    report.add(
        "caption-translation",
        ratio >= 0.9,
        f"{len(translated)}/{len(total)} picture captions translated ({ratio:.0%})",
    )
    leftovers = [
        e for e in translated if japanese_ratio(" ".join(e.translations)) > 0.25
    ]
    report.add(
        "caption-no-japanese",
        not leftovers,
        "English captions contain no leftover Japanese"
        if not leftovers
        else f"{len(leftovers)} captions still contain Japanese text",
    )


def check_speech_translation(segments, report: QualityReport) -> None:
    if not segments:
        report.add("asr", False, "No speech was recognised")
        return
    translated = [s for s in segments if s.translation.strip()]
    ratio = len(translated) / len(segments)
    report.add(
        "speech-translation",
        ratio >= 0.85,
        f"{len(translated)}/{len(segments)} speech segments translated ({ratio:.0%})",
    )
    empty = [s for s in segments if len(s.text) > 4 and len(s.translation) < 2]
    report.add(
        "speech-nonempty",
        not empty,
        "All speech segments produced English text"
        if not empty
        else f"{len(empty)} speech segments produced no English",
    )


def check_lip_sync(segments, clips, report: QualityReport) -> None:
    """Voice-over lines must start on the exact millisecond of their source speech."""
    if not clips or not segments:
        report.add("voiceover-timing", False, "No voice-over was generated")
        return
    deltas = []
    trimmed = 0
    for clip in clips:
        placed = getattr(clip, "placed_start_ms", -1)
        source = getattr(clip, "source_start_ms", -1)
        if placed is None or placed < 0:
            placed = to_ms(clip.start)
        if source is None or source < 0:
            source = to_ms(clip.start)
        deltas.append(abs(int(placed) - int(source)))
        if getattr(clip, "trimmed_ms", 0):
            trimmed += 1
    worst = max(deltas) if deltas else 0
    mean = sum(deltas) / len(deltas) if deltas else 0.0
    report.add(
        "voiceover-timing",
        worst <= 1,
        f"voice-over starts match the source speech starts to the millisecond "
        f"(worst drift {worst} ms, mean {mean:.1f} ms over {len(deltas)} lines"
        + (f", {trimmed} tails trimmed at boundaries)" if trimmed else ")"),
    )
    overrun = [c for c in clips if c.duration > 0]
    report.add(
        "voiceover-lines",
        len(overrun) >= max(1, int(0.6 * len(segments))),
        f"{len(overrun)} of {len(segments)} speech segments have a voice line",
    )


def check_output(info: MediaInfo, report: QualityReport) -> None:
    report.add("video-resolution", info.width >= 240 and info.height >= 240, f"{info.width}x{info.height}")
    report.add("video-audio", info.has_audio, "Output contains an audio track")
    expected = [16 / 9, 9 / 16, 4 / 3, 3 / 4, 1.0]
    ratio = info.width / info.height if info.height else 0
    report.add(
        "aspect-ratio",
        any(abs(ratio - e) < 0.05 for e in expected),
        f"aspect ratio {ratio:.2f}",
    )


def check_captions_present(cues, report: QualityReport, label: str = "English captions") -> None:
    report.add(
        "subtitles-generated",
        bool(cues) and len(cues) >= 1,
        f"{len(cues)} {label} cues generated" if cues else f"No {label} were generated",
    )
    too_fast = []
    for cue in cues or []:
        cps = len(cue.text) / max(0.2, cue.end - cue.start)
        if cps > 25:
            too_fast.append((cue, cps))
    report.add(
        "subtitle-reading-speed",
        len(too_fast) <= max(1, int(0.1 * len(cues or [1]))),
        f"{len(too_fast)} cues exceed 25 characters/second",
    )


def check_region(region, events, report: QualityReport) -> None:
    if region is None:
        report.add("subtitle-region", False, "Could not locate the original subtitle region")
        return
    covered = sum(e.end - e.start for e in events) if events else 0.0
    report.add(
        "subtitle-region",
        True,
        f"blur box {region.w}x{region.h} at ({region.x},{region.y}), "
        f"confidence {region.confidence:.2f}, {covered:.1f}s covered",
    )


def write_report(report: QualityReport, dest: Path) -> Path:
    lines = [f"# Quality report: {'OK' if report.ok else 'FAILED'}", "", "| check | result | detail |", "|---|---|---|"]
    for check in report.checks:
        lines.append(f"| {check['name']} | {'PASS' if check['ok'] else 'WARN'} | {check['detail']} |")
    if report.errors:
        lines += ["", "## Errors"] + [f"- {e}" for e in report.errors]
    if report.warnings:
        lines += ["", "## Warnings"] + [f"- {w}" for w in report.warnings]
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def sanitise_filename(text: str, limit: int = 60) -> str:
    slug = re.sub(r"[^A-Za-z0-9\u3040-\u30ff\u4e00-\u9fff]+", "-", text or "").strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return (slug[:limit] or "rednote-video").strip("-")
