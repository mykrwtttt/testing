"""Tests for caption-region heuristics and OCR post-processing (no models)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rednote_translator import ocr  # noqa: E402


def line(text, x, y, w, h, score=0.9):
    return ocr.OcrLine(text=text, x=x, y=y, w=w, h=h, score=score,
                       japanese=ocr.japanese_ratio(text))


def rules(width=720, height=1280):
    return ocr.CaptionRules(frame_width=width, frame_height=height)


def test_caption_line_is_kept():
    candidate = line("今日はカフェに行きました", 89, 1035, 543, 39)
    assert ocr.score_line(candidate, rules()) >= 0.5


def test_top_watermark_is_rejected():
    watermark = line("RedNote", 25, 60, 143, 37)
    assert ocr.score_line(watermark, rules()) < 0.5


def test_vertical_and_tiny_boxes_are_rejected():
    assert ocr.score_line(line("縦書き", 20, 400, 30, 200), rules()) == 0.0
    assert ocr.score_line(line("あ", 20, 1000, 10, 8), rules()) == 0.0


def test_merge_into_region_is_padded_and_clamped():
    lines = [line("あああ", 100, 1000, 300, 40), line("いいい", 120, 1050, 260, 40)]
    region = ocr.merge_into_region(lines, rules())
    assert region.x <= 100 and region.y <= 1000
    assert region.right >= 420 and region.bottom >= 1090
    assert region.right <= 720 and region.bottom <= 1280


def test_select_caption_lines_prefers_japanese():
    lines = [
        line("RedNote", 25, 60, 143, 37),
        line("今日はカフェに行きました", 89, 1035, 543, 39),
        line("ケーキがすごく美味しい", 111, 1035, 495, 39),
    ]
    kept = ocr.select_caption_lines(lines, rules())
    assert {k.text for k in kept} == {"今日はカフェに行きました", "ケーキがすごく美味しい"}


def test_combine_frame_text_reading_order():
    two_rows = [line("二行目", 100, 1090, 200, 40), line("一行目", 100, 1030, 200, 40)]
    assert ocr._combine_frame_text(two_rows) == "一行目二行目"

    stacked = [
        line("あ", 300, 900, 40, 40),
        line("い", 300, 950, 40, 40),
        line("う", 300, 1000, 40, 40),
        line("え", 300, 1050, 40, 40),
    ]
    assert ocr._combine_frame_text(stacked) == "あいうえ"


def test_remove_fragments_keeps_longest():
    lines = [
        line("今日はカフェ", 100, 1035, 400, 40),
        line("今日", 100, 1035, 100, 40),
        line("カフェ", 300, 1035, 120, 40),
    ]
    kept = ocr._remove_fragments(lines)
    assert [k.text for k in kept] == ["今日はカフェ"]


def test_text_quality_prefers_cjk():
    assert ocr._text_quality("今日はカフェ") > ocr._text_quality("Hello")
    # recovering several characters wins over a short garbage reading
    assert ocr._is_better("今日はカフェに行きました", "今日力行")
    # a shorter reading never replaces a longer one
    assert not ocr._is_better("今日力", "今日力行")
    # similar length + no new information -> keep the original
    assert not ocr._is_better("今日力行", "今日力行")


def test_fractional_parse():
    from rednote_translator.utils import parse_fraction

    assert parse_fraction("30000/1001") == pytest.approx(29.97, abs=0.01)
    assert parse_fraction("25") == 25.0
    assert parse_fraction(None) is None


def test_merge_ocr_chunks_stitches_overlap():
    assert ocr.merge_ocr_chunks(["今日はカ", "カフェに行き"]) == "今日はカフェに行き"
    assert ocr.merge_ocr_chunks(["abc", "def"]) == "abcdef"
    assert ocr.merge_ocr_chunks(["abc", "abc"]) == "abc"
