"""Millisecond-precision tests for the voice-over timeline and subtitle timers.

The contract: every dubbed line starts at *exactly* the millisecond where its
source speech segment starts - the placed offset in samples is derived from
integer milliseconds, and an overrunning tail is trimmed at the next line's
exact start instead of pushing the next line late.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rednote_translator import audio, render  # noqa: E402
from rednote_translator.quality import QualityReport, check_lip_sync  # noqa: E402
from rednote_translator.utils import ms_to_seconds, to_ms  # noqa: E402

RATE = 48000


class Clip:
    def __init__(self, path, start, duration, text="hello", source_start_ms=None):
        self.path = path
        self.start = start
        self.duration = duration
        self.end = start + duration
        self.text = text
        self.source_start_ms = (
            source_start_ms if source_start_ms is not None else to_ms(start)
        )
        self.source_end_ms = to_ms(start + duration)
        self.placed_start_ms = -1
        self.trimmed_ms = 0


@pytest.fixture()
def clip_factory(tmp_path):
    soundfile = pytest.importorskip("soundfile")
    numpy = pytest.importorskip("numpy")

    def make(name, start, seconds, tone=440.0, source_start_ms=None):
        t = numpy.arange(int(seconds * RATE)) / RATE
        data = 0.3 * numpy.sin(2 * numpy.pi * tone * t).astype("float32")
        path = tmp_path / f"{name}.wav"
        soundfile.write(str(path), data, RATE)
        return Clip(path, start, seconds, text=name, source_start_ms=source_start_ms)

    return make


# ---------------------------------------------------------------- timing math
def test_to_ms_rounds_half_up():
    assert to_ms(0.0) == 0
    assert to_ms(1.234) == 1234
    assert to_ms(1.2345) == 1235  # half rounds up
    assert to_ms(0.0005) == 1
    assert to_ms(-0.0) == 0


def test_ms_to_seconds_is_exact():
    for ms in (0, 1, 999, 123456):
        assert to_ms(ms_to_seconds(ms)) == ms


# ------------------------------------------------------- placement precision
def test_clip_lands_on_exact_millisecond(clip_factory, tmp_path):
    soundfile = pytest.importorskip("soundfile")
    numpy = pytest.importorskip("numpy")
    # 1.234567s must be placed at 1.235s = 59280 samples at 48 kHz.
    clip = clip_factory("a", 1.234567, 0.6)
    audio.build_voiceover([clip], duration=3.0, dest=tmp_path / "vo.wav")
    assert clip.placed_start_ms == 1235
    assert clip.placed_start_ms == clip.source_start_ms

    data, rate = soundfile.read(str(tmp_path / "vo.wav"))
    expected = 1235 * rate // 1000
    window = numpy.abs(data[expected : expected + rate // 100])
    onset = expected + int(numpy.argmax(window > 0.05))
    assert window.max() > 0.05
    assert abs(onset - expected) <= rate // 1000  # within one millisecond


def test_next_line_is_never_pushed_late(clip_factory, tmp_path):
    soundfile = pytest.importorskip("soundfile")
    numpy = pytest.importorskip("numpy")
    # A runs 1.0s but B must still start at exactly 1.500s.
    a = clip_factory("a", 1.0, 1.0, tone=440.0)
    b = clip_factory("b", 1.5, 0.5, tone=880.0)
    audio.build_voiceover([a, b], duration=4.0, dest=tmp_path / "vo.wav")
    assert a.placed_start_ms == 1000
    assert b.placed_start_ms == 1500  # exact: never nudged past A
    assert a.trimmed_ms > 0  # A's tail was trimmed at B's exact start

    data, rate = soundfile.read(str(tmp_path / "vo.wav"))
    expected = 1500 * rate // 1000
    window = numpy.abs(data[expected : expected + rate // 50])
    assert window.max() > 0.05


def test_non_integer_starts_quantise_to_whole_ms(clip_factory, tmp_path):
    clip1 = clip_factory("a", 0.9996, 0.4)
    clip2 = clip_factory("b", 2.0004, 0.4)
    audio.build_voiceover([clip1, clip2], duration=3.0, dest=tmp_path / "vo.wav")
    assert clip1.placed_start_ms == 1000
    assert clip2.placed_start_ms == 2000
    assert clip1.placed_start_ms == clip1.source_start_ms
    assert clip2.placed_start_ms == clip2.source_start_ms


# ------------------------------------------------------- quality gate (ms)
def test_check_lip_sync_passes_only_on_exact_ms():
    class C:
        def __init__(self, source, placed, duration=1.0):
            self.source_start_ms = source
            self.placed_start_ms = placed
            self.start = source / 1000.0
            self.duration = duration
            self.trimmed_ms = 0

    class S:
        def __init__(self, start):
            self.start = start

    report = QualityReport()
    check_lip_sync([S(1.0), S(2.0)], [C(1000, 1000), C(2000, 2000)], report)
    assert report.checks[-2]["ok"] is True
    assert "0 ms" in report.checks[-2]["detail"]

    report = QualityReport()
    check_lip_sync([S(1.0)], [C(1000, 1040)], report)
    assert report.checks[-2]["ok"] is False


# ------------------------------------------------- subtitle timer precision
def test_srt_time_rounds_ms_with_carry():
    assert render._srt_time(0) == "00:00:00,000"
    assert render._srt_time(61.5) == "00:01:01,500"
    assert render._srt_time(12.9996) == "00:00:13,000"
    assert render._srt_time(59.9996) == "00:01:00,000"
    assert render._srt_time(3599.9996) == "01:00:00,000"
    assert render._srt_time(0.0005) == "00:00:00,001"


def test_ass_time_rounds_cs_with_carry():
    assert render._ass_time(0) == "0:00:00.00"
    assert render._ass_time(65.25) == "0:01:05.25"
    assert render._ass_time(3725.5) == "1:02:05.50"
    assert render._ass_time(59.999) == "0:01:00.00"  # carries, never 0:00:60.00
