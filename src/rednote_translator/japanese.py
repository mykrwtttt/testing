"""Japanese text helpers: normalisation, kana/kanji classification and cleanup."""

from __future__ import annotations

import re
import unicodedata

HIRAGANA = (0x3041, 0x309F)
KATAKANA = (0x30A1, 0x30FF)
KANA_EXT = (0x31F0, 0x31FF)
KANJI = (0x4E00, 0x9FFF)
KANJI_EXT_A = (0x3400, 0x4DBF)
CJK_SYMBOLS = (0x3000, 0x303F)
FULLWIDTH_FORMS = (0xFF00, 0xFFEF)
HANGUL = (0xAC00, 0xD7AF)

# Common kana bigrams/words - used to sanity-check OCR recogniser choices.
KANA_ONLY_RE = re.compile(r"^[\u3040-\u30ff\u31f0-\u31ffーー゛゜・、。！？…]+$")
JP_PARTICLE_RE = re.compile(r"(は|が|を|に|で|と|も|へ|や|の|ね|よ|だ|です|ます)")
KANJI_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")


def in_range(code: int, bounds: tuple[int, int]) -> bool:
    return bounds[0] <= code <= bounds[1]


def is_kana(ch: str) -> bool:
    code = ord(ch)
    return in_range(code, HIRAGANA) or in_range(code, KATAKANA) or in_range(code, KANA_EXT)


def is_kanji(ch: str) -> bool:
    code = ord(ch)
    return in_range(code, KANJI) or in_range(code, KANJI_EXT_A)


def is_japanese_char(ch: str) -> bool:
    return is_kana(ch) or is_kanji(ch) or ch in "ー゛゜、。！？「」『』（）…・"


def japanese_ratio(text: str) -> float:
    """Fraction of meaningful characters that are kana/kanji."""
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return 0.0
    jp = sum(1 for c in chars if is_japanese_char(c))
    return jp / len(chars)


def has_japanese(text: str) -> bool:
    return any(is_japanese_char(c) for c in text)


def normalise_ja(text: str) -> str:
    """NFKC-normalise, unify dashes/tildes, drop zero-width junk."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    # NFKC turns ！？ into !? - restore the full-width forms Japanese uses.
    text = text.replace("!", "！").replace("?", "？")
    text = (
        text.replace("\u200b", "")
        .replace("\ufeff", "")
        .replace("〜", "ー")
        .replace("～", "ー")
        .replace("\u30fb\u30fb", "・")
    )
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def clean_caption(text: str) -> str:
    """Clean OCR caption text: strip emoji, decorations and stray latin noise."""
    text = normalise_ja(text)
    # Strip pictographic emoji and symbols that OCR sometimes picks up.
    text = "".join(
        c
        for c in text
        if not (
            unicodedata.category(c) in {"So", "Sk", "Cc", "Cf"}
            or 0x1F000 <= ord(c) <= 0x1FAFF
            or 0x2600 <= ord(c) <= 0x27BF
        )
    )
    text = text.replace("|", "ー").replace("l", "ー") if len(text) <= 2 else text
    text = re.sub(r"[~〜]+$", "", text)
    return text.strip(" 　・、,.\u3000")


def reading_hint(text: str) -> str:
    """Best-effort kana reading used by the fallback translator.

    Uses pyopenjtalk (open source, offline) when available, else MeCab-free
    heuristics.  This is only used for the dictionary translator, never for
    neural MT output.
    """
    try:
        import pyopenjtalk  # type: ignore

        kana = pyopenjtalk.g2p(text, kana=True)
        return kana.replace(" ", "")
    except Exception:  # noqa: BLE001 - optional dependency
        return ""
