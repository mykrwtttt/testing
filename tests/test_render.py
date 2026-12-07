"""Tests for the FFmpeg layer: ASS/SRT output, blur geometry, filter graphs."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rednote_translator import render  # noqa: E402
from rednote_translator.captions import Cue  # noqa: E402
from rednote_translator.ocr import CaptionEvent, CaptionRegion  # noqa: E402
from rednote_translator.utils import MediaInfo  # noqa: E402


def info(width=720, height=1280, duration=12.0):
    return MediaInfo(
        path=Path("x.mp4"), duration=duration, width=width, height=height,
        fps=30.0, has_audio=True,
    )


def test_ass_time_format():
    assert render._ass_time(0) == "0:00:00.00"
    assert render._ass_time(65.25) == "0:01:05.25"
    assert render._ass_time(3725.5) == "1:02:05.50"


def test_srt_time_format():
    assert render._srt_time(0) == "00:00:00,000"
    assert render._srt_time(61.5) == "00:01:01,500"


def test_write_ass_and_srt(tmp_path):
    cues = [Cue(0.0, 2.0, "Hello there."), Cue(2.5, 4.0, "This is a much longer caption that needs wrapping on two lines.")]
    style = render.compute_style(info(), 1018)
    ass = render.write_ass(cues, style, info(), tmp_path / "en.ass")
    srt = render.write_srt(cues, tmp_path / "en.srt")

    ass_text = ass.read_text(encoding="utf-8")
    assert "PlayResX: 720" in ass_text
    assert ass_text.count("Dialogue:") == 2
    assert "Hello there." in ass_text
    assert "\\N" in ass_text  # the long cue wraps
    assert "Style: EN,Inter SemiBold" in ass_text

    srt_text = srt.read_text(encoding="utf-8")
    assert "1\n00:00:00,000 --> 00:00:02,000" in srt_text
    assert srt_text.strip().endswith("lines.")


def test_compute_style_places_captions_above_the_band():
    style = render.compute_style(info(), region_y=1018)
    # margin measured from the bottom: must clear the 1018px caption band
    assert style.margin_v > 1280 - 1018
    assert 18 <= style.font_size <= int(1280 * 0.075)


def test_compute_style_without_region_is_reasonable():
    style = render.compute_style(info(), None)
    assert 0 < style.margin_v < 1280


def test_blur_geometry_snaps_to_even_and_pads():
    region = CaptionRegion(x=55, y=1019, w=611, h=73, confidence=0.9)
    x, y, w, h = render.blur_geometry(info(), region, [])
    assert x % 2 == 0 and y % 2 == 0 and w % 2 == 0 and h % 2 == 0
    assert x <= 55 and y <= 1019
    assert x + w <= 720 and y + h <= 1280
    assert w > 611 and h > 73  # bleed applied


def test_blur_graph_contains_crop_and_overlay():
    region = CaptionRegion(x=54, y=1018, w=613, h=74, confidence=0.9)
    events = [CaptionEvent(0.0, 4.0, "あ", region), CaptionEvent(6.0, 8.0, "い", region)]
    graph = render.build_blur_graph(info(), region, events, label_in="0:v", label_out="vblur")
    assert "split=2" in graph and "crop=" in graph and "gblur=sigma=" in graph
    assert "overlay=" in graph and "[vblur]" in graph
    # two well-separated windows -> one enable expression per window
    assert "between(t,0.00,4.00)" in graph.replace("\\", "")
    assert "between(t,6.00,8.00)" in graph.replace("\\", "")
    # commas inside the filter argument must be escaped or FFmpeg splits them
    assert "\\," in graph


def test_blur_graph_full_coverage_skips_enable():
    region = CaptionRegion(x=54, y=1018, w=613, h=74, confidence=0.9)
    events = [CaptionEvent(0.0, 12.0, "", region)]
    graph = render.build_blur_graph(info(), region, events, label_in="0:v", label_out="vblur")
    assert "enable=" not in graph


def test_audio_graph_modes():
    replace = render.build_audio_graph(has_original=True, has_voice=True, mode="replace")
    assert "sidechaincompress" not in replace and "amix" in replace
    mix = render.build_audio_graph(has_original=True, has_voice=True, mode="mix")
    assert "sidechaincompress" in mix and "amix" in mix
    mute = render.build_audio_graph(has_original=True, has_voice=False, mode="mix")
    assert mute == "[0:a]anull[aout]"
    assert render.build_audio_graph(has_original=False, has_voice=False, mode="mix") == ""


def test_escape_filter_path():
    escaped = render.escape_filter_path("/home/run/work/output/english.ass")
    assert escaped == "/home/run/work/output/english.ass"
    tricky = render.escape_filter_path("/tmp/a:b/c[d].ass")
    assert "\\:" in tricky and "\\[" in tricky


def test_merge_intervals():
    merged = render._merge_intervals([(0, 1), (1.2, 2), (5, 6)])
    assert merged == [(0, 2), (5, 6)]
