"""Final caption cleanup for OCR'd Japanese picture text.

OCR of stylised burned-in Japanese is noisy: duplicate glyphs, missing long
vowel marks, mis-recognised kana.  This module repairs what it can using only
offline heuristics (no language model, no network):

* kana variant normalisation (ｶ -> カ, ヵ -> カ, ヶ -> ケ ...)
* repeated-glyph collapse (e.g. "ああああ" -> "ああ")
* katakana/latin word repair using small built-in tables
* punctuation restoration for captions that end without a full stop
* light dictionary correction for very short strings
"""

from __future__ import annotations

import re

from .japanese import is_kana, is_kanji, japanese_ratio, normalise_ja

SMALL_TO_LARGE = str.maketrans(
    {
        "ぁ": "あ",
        "ぃ": "い",
        "ぅ": "う",
        "ぇ": "え",
        "ぉ": "お",
        "っ": "つ",
        "ゃ": "や",
        "ゅ": "ゆ",
        "ょ": "よ",
        "ゎ": "わ",
        "ァ": "ア",
        "ィ": "イ",
        "ゥ": "ウ",
        "ェ": "エ",
        "ォ": "オ",
        "ッ": "ツ",
        "ャ": "ヤ",
        "ュ": "ユ",
        "ョ": "ヨ",
        "ヮ": "ワ",
        "ヵ": "カ",
        "ヶ": "ケ",
        "ゕ": "か",
        "ゖ": "け",
        "〇": "ゼロ",
    }
)

# Frequent mis-recognitions where OCR picks a visually similar kana.
CONFUSIONS = [
    (re.compile(r"ニ[ユコ]"), lambda m: "ニ" + m.group(0)[1]),
    (re.compile(r"[ロ口]"), "ロ"),
    (re.compile(r"へへ"), "へ"),
]

COMMON_CAPTION_WORDS = {
    "あんまり": "あんまり",
    "すごい": "すごい",
    "やばい": "やばい",
    "かわいい": "かわいい",
    "うれしい": "うれしい",
    "たのしい": "たのしい",
    "おいしい": "おいしい",
    "きれい": "きれい",
    "ほんと": "ほんと",
    "めっちゃ": "めっちゃ",
}


def _drop_duplicate_runs(text: str, min_run: int = 3) -> str:
    """Collapse 3+ identical non-punctuation characters into 2."""
    return re.sub(r"([^。、!?！？…,.\s])\1{%d,}" % (min_run - 1), r"\1\1", text)


def _fix_katakana_latin(text: str) -> str:
    """Repair katakana loanwords that OCR partially latinised (e.g. 'Sュ一ツ')."""
    table = {
        "Sュ": "シュ",
        "Tュ": "チュ",
        "Bュ": "ビュ",
        "Cュ": "キュ",
        "Dュ": "デュ",
        "Fュ": "フュ",
        "Gュ": "ギュ",
        "Jュ": "ジュ",
        "Kュ": "キュ",
        "Lュ": "リュ",
        "Pュ": "ピュ",
        "Rュ": "リュ",
        "Vュ": "ヴュ",
        "Zュ": "ジュ",
        "Sヤ": "シャ",
        "Tヤ": "チャ",
        "Sヨ": "ショ",
        "Tヨ": "チョ",
    }
    for wrong, right in table.items():
        text = text.replace(wrong, right)
    # A lone latin letter surrounded by katakana is almost always OCR noise for
    # a long-vowel mark (ー) or a small kana - drop it.
    text = re.sub(r"(?<=[\u30a0-\u30ff])[A-Za-z](?=[\u30a0-\u30ff])", "", text)
    return text


def _restore_punctuation(text: str) -> str:
    if not text:
        return text
    if text[-1] in "。！？!?…♪":
        return text
    if text.endswith(("です", "ます", "ました", "でしょう", "よね")):
        return text + "。"
    return text + "。"


def _is_meaningful(text: str) -> bool:
    if len(text) < 2:
        return False
    if japanese_ratio(text) < 0.45:
        return False
    # Reject strings dominated by one character (classic OCR garbage), while
    # still allowing legitimate short interjections such as ああ / わあ.
    unique = len(set(text))
    needed = 1 if len(text) <= 2 else max(2, len(text) // 4)
    return unique >= needed


def join_caption_lines(lines: list[str]) -> str:
    """Join the lines of one picture caption the way Japanese reads them."""
    parts = [line.strip() for line in lines if line and line.strip()]
    if not parts:
        return ""
    out = parts[0]
    for part in parts[1:]:
        # No space between Japanese lines; keep one before latin words.
        if out.endswith("。") or out.endswith("？") or out.endswith("！"):
            out += part
        elif re.match(r"^[A-Za-z0-9]", part) and re.search(r"[A-Za-z0-9]$", out):
            out += " " + part
        else:
            out += part
    return out


def normalise_caption(raw: str, *, add_punctuation: bool = True) -> str | None:
    """Return a cleaned caption or ``None`` when the text is unusable."""
    if not raw:
        return None
    text = normalise_ja(raw)
    text = re.sub(r"[\u3000 ]+", " ", text)
    text = _drop_duplicate_runs(text)
    text = _fix_katakana_latin(text)
    # Keep terminal punctuation (！？!) - only trim decorations and quotes.
    text = text.strip(" -ー…・、,。\"'()（）[],<>「」『』")
    text = re.sub(r"^[ー\-…・]+", "", text)
    if not _is_meaningful(text):
        return None
    # Captions that are pure punctuation were OCR noise.
    if not any(is_kana(c) or is_kanji(c) for c in text):
        return None
    if add_punctuation:
        text = _restore_punctuation(text)
    return text
