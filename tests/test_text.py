"""Tests for Japanese text handling, OCR cleanup and caption formatting."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rednote_translator import captions, japanese, textfix  # noqa: E402


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("今日はカフェに行きました", "今日はカフェに行きました。"),
        ("ケーキがすごく美味しい!!!", "ケーキがすごく美味しい！！！"),
        (" また来たいと思います！ ", "また来たいと思います！"),
        ("ｶﾌｪ", "カフェ。"),
    ],
)
def test_normalise_caption(raw, expected):
    assert textfix.normalise_caption(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "|~", "。。", "A1", "~~~"])
def test_normalise_caption_rejects_noise(raw):
    assert textfix.normalise_caption(raw) is None


def test_repeated_glyph_collapse():
    assert textfix.normalise_caption("あああああ") == "ああ。"
    assert "すごーーい" in textfix.normalise_caption("すごーーーーい")


def test_join_caption_lines():
    assert textfix.join_caption_lines(["今日は", "カフェ"]) == "今日はカフェ"
    assert textfix.join_caption_lines(["CAFE", "open"]) == "CAFE open"


def test_japanese_ratio_and_detection():
    assert japanese.japanese_ratio("こんにちは") == 1.0
    assert japanese.japanese_ratio("Hello") < 0.1
    assert japanese.has_japanese("これはペンです")
    assert not japanese.has_japanese("plain english")
    assert japanese.is_kana("カ") and not japanese.is_kana("漢")
    assert japanese.is_kanji("漢") and not japanese.is_kanji("あ")


def test_split_sentences():
    assert captions.split_sentences("Hello there. How are you?") == [
        "Hello there.",
        "How are you?",
    ]
    assert captions.split_sentences("no punctuation") == ["no punctuation."]
    assert captions.split_sentences("") == []


def test_wrap_text_limits():
    lines = captions.wrap_text(
        "This is a long English sentence that should wrap onto more than one line", 30, 2
    )
    assert len(lines) <= 2


def test_enforce_reading_speed_splits_long_text():
    from rednote_translator.captions import Cue, enforce_reading_speed

    long_text = (
        "This is a very long caption that cannot possibly be read inside one "
        "second of video, so it must be split into several smaller cues."
    )
    cues = enforce_reading_speed(Cue(start=0.0, end=1.0, text=long_text))
    assert len(cues) > 1
    assert all(c.end > c.start for c in cues)
    joined = " ".join(c.text for c in cues)
    assert "long caption" in joined


def test_group_for_caption_deduplicates_and_orders():
    from rednote_translator.captions import group_for_caption
    from rednote_translator.ocr import CaptionEvent, CaptionRegion

    region = CaptionRegion(x=0, y=0, w=10, h=10, confidence=1.0)
    events = [
        CaptionEvent(0.0, 2.0, "こんにちは", region, ["Hello."]),
        CaptionEvent(2.0, 4.0, "こんにちは", region, ["Hello."]),
        CaptionEvent(4.0, 6.0, "ありがとう", region, ["Thank you."]),
    ]
    cues = group_for_caption(events, None)
    assert len(cues) == 2
    assert cues[0].text == "Hello."
    assert cues[1].text == "Thank you."
    assert cues[0].start < cues[1].start


def test_fit_cues_removes_overlap():
    from rednote_translator.captions import Cue, fit_cues

    cues = [Cue(0.0, 3.0, "one"), Cue(2.0, 5.0, "two")]
    fitted = fit_cues(cues, start=0.0, end=10.0)
    assert fitted[0].end <= fitted[1].start


def test_phrasebook_covers_demo_and_staple_sentences(tmp_path):
    """Regression: the demo clip's captions must translate, or the self-test
    renders with an empty .en.srt and the verify step fails."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from rednote_translator.translate import PhrasebookTranslator

    translator = PhrasebookTranslator(tmp_path)
    out = translator.translate(
        ["今日はカフェに行きました", "ケーキがすごく美味しい", "また来たいと思います！"]
    )
    assert out[0] == "I went to a cafe today."
    assert "delicious" in out[1].lower()
    assert "again" in out[2].lower()
    assert all(text.strip() for text in out)
