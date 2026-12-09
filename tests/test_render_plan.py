"""Rendering must honour the layout the user placed in the extension."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rednote_translator import render  # noqa: E402
from rednote_translator.captions import Cue  # noqa: E402
from rednote_translator.ocr import CaptionEvent, CaptionRegion  # noqa: E402
from rednote_translator.overlay_plan import OverlayPlan  # noqa: E402
from rednote_translator.utils import MediaInfo  # noqa: E402


def info(width=720, height=1280, duration=12.0):
    return MediaInfo(
        path=Path("x.mp4"),
        duration=duration,
        width=width,
        height=height,
        fps=30.0,
        has_audio=True,
    )


def plan(**caption_overrides):
    captions = {
        "enabled": True,
        "box": {"x": 0.15, "y": 0.72, "w": 0.7},
        "align": "center",
        "grow": "up",
        "size": 34,
        "outline": 2,
        "bgOpacity": 0.7,
        "maxChars": 30,
        "uppercase": False,
    }
    captions.update(caption_overrides)
    return OverlayPlan.from_dict(
        {
            "source": {"url": "https://www.xiaohongshu.com/explore/abc"},
            "blur": {"zones": [{"rect": {"x": 0.05, "y": 0.8, "w": 0.9, "h": 0.12}, "radius": 30}]},
            "captions": captions,
        }
    )


def test_compute_style_uses_the_plan_instead_of_the_heuristic():
    media = info()
    auto = render.compute_style(media, 1024)
    planned = render.compute_style(media, 1024, plan=plan())
    assert planned.font_size == round(34 * 1280 / 720)
    assert planned.font_size != auto.font_size
    assert planned.margin_v == pytest_approx(1280 * (1 - 0.72))
    assert planned.margin_l == pytest_approx(0.15 * 720)
    assert planned.margin_r == pytest_approx(0.15 * 720)
    assert planned.alignment == 2
    assert planned.border_style == 3
    assert planned.max_chars <= 90
    assert planned.primary_colour.startswith("&H")


def pytest_approx(value):
    return __import__("pytest").approx(value, abs=2)


def test_compute_style_respects_left_and_top_placement():
    media = info()
    style = render.compute_style(
        media,
        1024,
        plan=plan(align="left", grow="down", box={"x": 0.05, "y": 0.18, "w": 0.5}, bgOpacity=0),
    )
    assert style.alignment == 7
    assert style.margin_v == pytest_approx(0.18 * 1280)
    assert style.margin_l == pytest_approx(0.05 * 720)
    assert style.border_style == 1  # outline only, no box


def test_write_ass_uses_plan_alignment_colours_and_uppercase(tmp_path):
    media = info()
    style = render.compute_style(media, 1024, plan=plan(uppercase=True, color="#ffe066", bgColor="#101010"))
    cues = [Cue(0.0, 2.0, "Hello there.")]
    ass = render.write_ass(cues, style, media, tmp_path / "en.ass")
    text = ass.read_text(encoding="utf-8")
    assert "HELLO THERE." in text
    # Style line keeps the documented column order and carries the box style.
    style_line = next(line for line in text.splitlines() if line.startswith("Style: EN,"))
    columns = style_line.split(",")
    assert columns[1] == "Inter SemiBold"
    assert columns[3] == style.primary_colour
    assert columns[6] == style.back_colour
    assert columns[15] == "3"
    assert columns[18] == "2"
    assert columns[21] == str(style.margin_v)
    assert "PlayResX: 720" in text


def test_blur_graph_accepts_a_plan_sigma():
    media = info()
    region = CaptionRegion(x=36, y=1024, w=648, h=154, confidence=1.0, source="overlay-plan")
    events = [CaptionEvent(start=0.0, end=12.0, text="x", region=region)]
    graph = render.build_blur_graph(media, region, events, label_in="0:v", label_out="vblur", sigma=30)
    assert "gblur=sigma=30.00" in graph
    assert "crop=" in graph
    default = render.build_blur_graph(media, region, events, label_in="0:v", label_out="vblur")
    assert "gblur=sigma=30.00" not in default


def test_plan_region_lines_up_with_blur_geometry():
    media = info()
    overlay = plan()
    region = overlay.region(media.width, media.height)
    assert region is not None
    x, y, w, h = render.blur_geometry(media, region, [])
    # blur_geometry adds anti-alias bleed on top of the plan, never inside it.
    assert x <= region.x and y <= region.y
    assert x + w >= media.width * 0.94
