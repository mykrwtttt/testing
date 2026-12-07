"""Assemble translated text into readable English caption cues."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .utils import clamp, word_count, wrap_text

# Caption comfort limits (Netflix/YouTube style guidance).
MAX_CPS = 20.0  # characters per second
MAX_CHARS = 42  # characters per line
MAX_LINES = 2
MIN_DURATION = 0.85
MAX_DURATION = 7.0


@dataclass
class Cue:
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return max(0.001, self.end - self.start)


def split_sentences(text: str) -> list[str]:
    """Split English text into sentences, keeping closing quotes attached."""
    if not text:
        return []
    body = re.sub(r"\s+", " ", text.strip())
    parts = re.split(r"(?<=[.!?…])\s+(?=[A-Z0-9\"'“(\[])", body)
    out: list[str] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if word_count(part) == 0:
            continue
        if not part.endswith((".", "!", "?", "…")):
            part += "."
        out.append(part)
    return out


def chunk_sentences(sentences: list[str], start: float, end: float) -> list[Cue]:
    """Lay sentences over a time span proportionally to their length."""
    if not sentences:
        return []
    total = max(0.6, end - start)
    weights = [max(1, len(s)) for s in sentences]
    weight_sum = sum(weights)
    cues: list[Cue] = []
    cursor = start
    for sentence, weight in zip(sentences, weights):
        span = total * weight / weight_sum
        cue_end = min(end, cursor + span)
        cues.append(Cue(start=cursor, end=max(cue_end, cursor + 0.6), text=sentence))
        cursor = cue_end
    cues[-1].end = max(cues[-1].start + 0.6, end)
    return cues


def enforce_reading_speed(cue: Cue) -> list[Cue]:
    """Break cues that are too long or too fast into several cues."""
    text = cue.text.strip()
    if not text:
        return []
    lines = wrap_text(text, MAX_CHARS, MAX_LINES)
    fits = len(lines) <= MAX_LINES and len(" ".join(lines)) <= MAX_CHARS * MAX_LINES
    target_min = max(MIN_DURATION, len(text) / MAX_CPS)
    if fits and cue.duration >= target_min * 0.7:
        return [Cue(cue.start, max(cue.end, cue.start + target_min), " ".join(lines))]

    # Split on commas first, then on phrases, then on words.
    pieces = [p.strip() for p in re.split(r"(?<=[,;:])\s+", text) if p.strip()]
    if len(pieces) < 2:
        words = text.split()
        mid = max(1, len(words) // 2)
        pieces = [" ".join(words[:mid]), " ".join(words[mid:])]
    if len(pieces) > 3:
        pieces = [
            " ".join(pieces[: len(pieces) // 2]),
            " ".join(pieces[len(pieces) // 2 :]),
        ]
    total_chars = sum(len(p) for p in pieces) or 1
    span = max(cue.duration, len(text) / MAX_CPS)
    span = min(span, MAX_DURATION)
    cues: list[Cue] = []
    cursor = cue.start
    for piece in pieces:
        share = span * len(piece) / total_chars
        wrapped = " ".join(wrap_text(piece, MAX_CHARS, MAX_LINES))
        cues.append(Cue(cursor, cursor + max(share, MIN_DURATION * 0.8), wrapped))
        cursor += share
    return cues


def fit_cues(cues: list[Cue], *, start: float, end: float, min_ms: int = 700) -> list[Cue]:
    """Clamp cue timings into [start, end], remove overlaps and slivers."""
    out: list[Cue] = []
    for cue in sorted(cues, key=lambda c: c.start):
        cue.start = max(start, cue.start)
        cue.end = min(end, max(cue.end, cue.start + 0.25))
        if cue.end - cue.start < min_ms / 1000 and out:
            out[-1].end = max(out[-1].end, min(end, out[-1].end + 0.3))
            continue
        if out and cue.start < out[-1].end:
            cue.start = out[-1].end
            if cue.end - cue.start < 0.3:
                out[-1].end = cue.end
                continue
        if not cue.text.strip():
            continue
        out.append(cue)
    return out


def group_for_caption(events, translator, *, gap: float = 0.5) -> list[Cue]:
    """Turn caption events (with translations) into caption cues.

    Consecutive pictures showing the same Japanese text are one caption; new
    text gets its own cue.  When two adjacent pictures carry different text
    they are shown back to back without overlap.
    """
    cues: list[Cue] = []
    last_key = None
    for event in events:
        english = " ".join(t for t in getattr(event, "translations", []) if t).strip()
        if not english:
            continue
        key = re.sub(r"[^a-z0-9]+", "", english.lower())
        if key and key == last_key:
            # Same text again: extend the previous cue instead of duplicating.
            if cues:
                cues[-1].end = max(cues[-1].end, event.end)
            continue
        last_key = key
        sentences = split_sentences(english)
        for cue in chunk_sentences(sentences, event.start, event.end):
            cues.extend(enforce_reading_speed(cue))
    # Enforce minimum gaps and monotonic order.
    cleaned: list[Cue] = []
    for cue in sorted(cues, key=lambda c: c.start):
        if cleaned and cue.start < cleaned[-1].end:
            cleaned[-1].end = max(cleaned[-1].start + 0.4, cue.start - 0.04)
            if cleaned[-1].end <= cleaned[-1].start:
                cleaned[-1].end = cue.start
        cleaned.append(cue)
    return [c for c in cleaned if c.end > c.start and c.text.strip()]


def transcript_blocks(text_blocks: list[str], duration: float) -> list[Cue]:
    """Fallback: distribute translated transcript blocks over the timeline."""
    joined = " ".join(block for block in text_blocks if block).strip()
    sentences = split_sentences(joined)
    if not sentences:
        return []
    return chunk_sentences(sentences, 0.0, max(1.0, duration))


def clamp_duration(cue: Cue, lo: float = MIN_DURATION, hi: float = MAX_DURATION) -> Cue:
    cue.end = cue.start + clamp(cue.duration, lo, hi)
    return cue
