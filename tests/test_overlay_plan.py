"""The overlay plan is the contract with the browser extension: validate it hard."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rednote_translator.overlay_plan import (  # noqa: E402
    BlurZone,
    CaptionPlan,
    OverlayPlan,
    OverlayPlanError,
    Rect,
    ass_colour,
    load_overlay_plan,
)


def plan_payload(**overrides):
    payload = {
        "kind": "rednote-lens/overlay-plan",
        "version": 1,
        "source": {"url": "https://www.xiaohongshu.com/explore/abc", "width": 720, "height": 1280},
        "blur": {
            "enabled": True,
            "zones": [
                {
                    "id": "band",
                    "name": "Caption band",
                    "enabled": True,
                    "rect": {"x": 0.06, "y": 0.775, "w": 0.88, "h": 0.13},
                    "radius": 20,
                    "feather": 10,
                    "opacity": 1,
                    "dim": 0.15,
                    "shape": "rect",
                }
            ],
        },
        "captions": {
            "enabled": True,
            "box": {"x": 0.1, "y": 0.68, "w": 0.8},
            "anchor": "bottom-center",
            "align": "center",
            "grow": "up",
            "size": 28,
            "color": "#ffe066",
            "bgColor": "#101010",
            "bgOpacity": 0.6,
            "outline": 3,
            "radius": 12,
            "maxChars": 38,
            "uppercase": False,
        },
        "export": {"crf": 18, "preset": "fast", "audioMode": "replace", "burnBlur": True, "burnCaptions": True},
        "transcript": "1\n00:00:01,000 --> 00:00:02,000\nHi\n",
    }
    payload.update(overrides)
    return payload


def test_plan_round_trips_through_json(tmp_path):
    plan = OverlayPlan.from_dict(plan_payload())
    assert plan.crf == 18
    assert plan.preset == "fast"
    assert plan.audio_mode == "replace"
    assert plan.captions.colour == "#ffe066"
    assert len(plan.zones) == 1
    assert plan.transcript.startswith("1\n")

    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
    again = load_overlay_plan(path)
    assert again is not None
    assert again.zones[0].rect == plan.zones[0].rect
    assert again.captions.box == plan.captions.box
    assert again.crf == plan.crf


def test_clamps_hostile_numbers_and_rejects_bad_kind():
    payload = plan_payload()
    payload["blur"]["zones"][0].update({"radius": 999, "feather": -5, "opacity": 3, "dim": -1})
    payload["blur"]["zones"][0]["rect"] = {"x": 5, "y": -2, "w": 0, "h": 9}
    payload["captions"].update({"size": 5000, "bgOpacity": -3, "maxChars": 1})
    plan = OverlayPlan.from_dict(payload)
    zone = plan.zones[0]
    assert zone.radius == 80
    assert zone.feather == 0
    assert zone.opacity == 1
    assert zone.dim == 0
    assert zone.rect.x == pytest.approx(0.98)
    assert zone.rect.h == 1
    assert plan.captions.size == 120
    assert plan.captions.bg_opacity == 0
    assert plan.captions.max_chars == 12

    with pytest.raises(OverlayPlanError):
        OverlayPlan.from_dict(plan_payload(kind="something-else"))


def test_plan_rejects_non_http_source_and_only_keeps_eight_zones():
    with pytest.raises(OverlayPlanError):
        OverlayPlan.from_dict(plan_payload(source={"url": "file:///etc/passwd"}))
    zones = [{"rect": {"x": 0, "y": i / 20, "w": 0.5, "h": 0.05}} for i in range(20)]
    plan = OverlayPlan.from_dict(plan_payload(blur={"enabled": True, "zones": zones}))
    assert len(plan.zones) == 8
    assert len({zone.id for zone in plan.zones}) == 8


def test_bad_json_and_missing_file_raise_plan_errors(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(OverlayPlanError):
        load_overlay_plan(broken)
    with pytest.raises(OverlayPlanError):
        load_overlay_plan(tmp_path / "missing.json")
    assert load_overlay_plan(None) is None
    assert load_overlay_plan("") is None


def test_region_is_union_of_enabled_zones_snapped_to_even_pixels():
    plan = OverlayPlan.from_dict(
        plan_payload(
            blur={
                "enabled": True,
                "zones": [
                    {"id": "a", "rect": {"x": 0.1, "y": 0.7, "w": 0.3, "h": 0.1}},
                    {"id": "b", "rect": {"x": 0.5, "y": 0.75, "w": 0.4, "h": 0.1}},
                    {"id": "c", "enabled": False, "rect": {"x": 0.0, "y": 0.0, "w": 0.1, "h": 0.1}},
                ],
            }
        )
    )
    region = plan.region(720, 1280)
    assert region is not None
    assert region.source == "overlay-plan"
    assert region.confidence == 1.0
    assert region.x % 2 == 0 and region.y % 2 == 0
    assert region.w % 2 == 0 and region.h % 2 == 0
    assert region.x == 72
    assert region.w == pytest.approx(576, abs=2)
    assert region.y == pytest.approx(896, abs=2)
    assert region.h == pytest.approx(192, abs=2)

    assert plan.region(720, 1280) == plan.region(720, 1280)


def test_disabled_blur_returns_no_region_and_zero_sigma():
    plan = OverlayPlan.from_dict(plan_payload(blur={"enabled": False, "zones": []}))
    assert plan.region(720, 1280) is None
    assert plan.blur_sigma(1280) == 0.0
    assert plan.active_zones == []


def test_blur_sigma_scales_with_resolution_and_radius():
    plan = OverlayPlan.from_dict(
        plan_payload(blur={"enabled": True, "zones": [{"rect": {"x": 0, "y": 0.7, "w": 1, "h": 0.1}, "radius": 20}]})
    )
    small = plan.blur_sigma(720)
    large = plan.blur_sigma(1440)
    assert small == pytest.approx(10, abs=0.5)
    assert large == pytest.approx(20, abs=0.5)
    assert small < large


def test_caption_metrics_follow_the_box_and_growth_direction():
    plan = OverlayPlan.from_dict(
        plan_payload(
            captions={
                "enabled": True,
                "box": {"x": 0.2, "y": 0.75, "w": 0.6},
                "align": "center",
                "grow": "up",
                "size": 30,
                "bgOpacity": 0.6,
            }
        )
    )
    metrics = plan.caption_metrics(720, 1280)
    assert metrics["font_size"] == pytest.approx(round(30 * 1280 / 720), abs=1)
    assert metrics["alignment"] == 2
    assert metrics["margin_l"] == 144
    assert metrics["margin_r"] == 144
    assert metrics["margin_v"] == pytest.approx(1280 - 0.75 * 1280, abs=1)
    assert metrics["border_style"] == 3  # translucent box
    assert metrics["back_colour"].startswith("&H")
    assert 12 <= metrics["max_chars"] <= 90

    down = OverlayPlan.from_dict(plan_payload(captions={"box": {"x": 0.2, "y": 0.2, "w": 0.6}, "grow": "down", "align": "left", "bgOpacity": 0}))
    down_metrics = down.caption_metrics(720, 1280)
    assert down_metrics["alignment"] == 7
    assert down_metrics["margin_v"] == pytest.approx(0.2 * 1280, abs=1)
    assert down_metrics["border_style"] == 1  # outline only


def test_ass_colour_conversion():
    assert ass_colour("#ffffff") == "&H00FFFFFF"
    assert ass_colour("#ff0000") == "&H000000FF"
    # ASS alpha: 00 is fully opaque, FF fully transparent.
    assert ass_colour("#000000", 1.0) == "&H00000000"
    assert ass_colour("#000000", 0.0) == "&HFF000000"
    assert ass_colour("#000000", 0.5) == "&H80000000"
    assert ass_colour("nonsense") == "&H00FFFFFF"


def test_plan_with_only_a_blur_zone_still_renders_caption_defaults():
    plan = OverlayPlan.from_dict({"blur": {"zones": [{"rect": {"x": 0, "y": 0.8, "w": 1, "h": 0.1}}]}})
    assert plan.captions.enabled is True
    assert isinstance(plan.captions, CaptionPlan)
    assert isinstance(plan.zones[0], BlurZone)
    assert plan.source["url"] == ""
    assert plan.region(720, 1280) is not None


def test_tiny_band_is_rejected_before_ffmpeg_sees_it():
    plan = OverlayPlan.from_dict(
        plan_payload(blur={"zones": [{"rect": {"x": 0.5, "y": 0.5, "w": 0.02, "h": 0.02}}]})
    )
    with pytest.raises(OverlayPlanError):
        plan.region(720, 1280)
    assert Rect.from_dict({"x": -1, "y": -1, "w": 2, "h": 2}) == Rect(0, 0, 1, 1)


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "overlay-plan.example.json"


def test_checked_in_plan_fixture_parses_the_way_the_extension_writes_it():
    """Cross-language contract: JS writes this fixture, Python must read it."""
    assert FIXTURE.exists(), "tests/fixtures/overlay-plan.example.json is missing"
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    plan = OverlayPlan.from_dict(payload)
    assert plan.source["url"] == "https://www.xiaohongshu.com/explore/64f0c0ffee"
    assert plan.zones[0].radius == 24
    assert plan.zones[0].feather == 9
    assert plan.captions.size == 30
    assert plan.captions.bg_opacity == pytest.approx(0.62)
    region = plan.region(720, 1280)
    assert region is not None
    assert region.x == pytest.approx(43, abs=2)
    assert region.y == pytest.approx(992, abs=2)
    metrics = plan.caption_metrics(720, 1280)
    assert metrics["font_size"] == pytest.approx(round(30 * 1280 / 720), abs=1)
    assert metrics["border_style"] == 3
    assert plan.to_dict()["kind"] == "rednote-lens/overlay-plan"
