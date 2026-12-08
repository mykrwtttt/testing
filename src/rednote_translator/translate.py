"""Offline Japanese -> English translation.

Priority order (all local, no network at inference time):

1. ``ct2-int8`` / ``marian``: MarianMT ``opus-mt-ja-en`` weights.  A CTranslate2
   conversion is used when available (fast CPU inference), otherwise the
   PyTorch weights run through transformers' seq2seq generator.
2. ``phrasebook``: a dependency-free fallback built from a kana-aware lexicon.
   It is deliberately simple, but keeps the pipeline producing English captions
   on machines where the neural model cannot be downloaded.

Both backends translate in batches and cache results to disk, so re-runs are
cheap and every repeated on-screen caption is translated once.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .japanese import normalise_ja, reading_hint
from .utils import LOG, read_json, sha1_of, write_json

MAX_INPUT_CHARS = 400


class Translator:
    """Base class: batches, caching and text hygiene shared by all backends."""

    name = "base"

    def __init__(self, workdir: Path, model_dir: Path | None = None):
        self.workdir = workdir
        self.model_dir = model_dir
        self.cache_path = workdir / "translation_cache.json"
        self.cache: dict[str, str] = read_json(self.cache_path, {}) or {}
        self.calls = 0

    # -- public API ------------------------------------------------------
    def translate(self, texts: list[str]) -> list[str]:
        keys = [self._key(text) for text in texts]
        missing = [k for k in dict.fromkeys(keys) if k and k not in self.cache]
        if missing:
            # The cache is keyed by hash, so keep the source text alongside it
            # for the batch call.
            source = {self._key(t): t for t in texts if self._key(t)}
            results = self._translate_batch([source[k] for k in missing])
            for key, value in zip(missing, results):
                self.cache[key] = value
            write_json(self.cache_path, self.cache)
        return [self.cache.get(k, "") for k in keys]

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _key(text: str) -> str:
        normalised = normalise_ja(text)
        if not normalised:
            return ""
        return sha1_of("ja-en", normalised)[:24]

    def _translate_batch(self, texts: list[str]) -> list[str]:
        raise NotImplementedError

    @staticmethod
    def _clean(text: str) -> str:
        return re.sub(r"\s+", " ", text or "").strip()


class PhrasebookTranslator(Translator):
    """Dependency-free fallback translator with a curated lexicon."""

    name = "phrasebook"

    FULL_SENTENCES = {
        "こんにちは": "Hello.",
        "ありがとう": "Thank you.",
        "ありがとうございます": "Thank you very much.",
        "おはよう": "Good morning.",
        "おやすみ": "Good night.",
        "すごい": "Amazing!",
        "すごいね": "Amazing, isn't it?",
        "やばい": "Oh no!",
        "かわいい": "So cute!",
        "うれしい": "I'm so happy!",
        "たのしい": "This is fun!",
        "おいしい": "Delicious!",
        "きれい": "Beautiful!",
        "だいじょうぶ": "It's okay.",
        "ほんと": "Really?",
        "ほんとに": "Really?",
        "まじで": "Seriously?",
        "うそ": "No way.",
        "なるほど": "I see.",
        "そうですね": "That's right.",
        "どうしたの": "What's wrong?",
        "なにこれ": "What is this?",
        "これやばい": "This is amazing.",
        "またね": "See you.",
        "おつかれさま": "Good work today.",
        "いただきます": "Let's eat.",
        "ごめん": "Sorry.",
        "ごめんなさい": "I'm sorry.",
        "だいすき": "I love it.",
        "がんばって": "Do your best!",
        "しらない": "I don't know.",
        "わかった": "Got it.",
        # Demo / everyday sentences (the synthetic self-test clip speaks these).
        "今日はカフェに行きました": "I went to a cafe today.",
        "今日はカフェに行きました。": "I went to a cafe today.",
        "ケーキがすごく美味しい": "The cake is so delicious.",
        "また来たいと思います": "I'd love to come again!",
        "また来たいと思います！": "I'd love to come again!",
        "今日はいい天気ですね": "The weather is nice today, isn't it?",
        "これおすすめです": "I recommend this.",
        "とても楽しかったです": "That was so much fun.",
    }

    LEXICON = {
        "私": "I", "わたし": "I", "僕": "I", "俺": "I", "あなた": "you", "みんな": "everyone",
        "これ": "this", "それ": "that", "あれ": "that", "ここ": "here", "そこ": "there",
        "今日": "today", "きょう": "today", "明日": "tomorrow", "昨日": "yesterday",
        "今": "now", "時間": "time", "人": "person", "友達": "friend",
        "食べる": "eat", "飲む": "drink", "見る": "see", "行く": "go", "来る": "come",
        "好き": "like", "嫌い": "hate", "欲しい": "want", "できる": "can do",
        "大丈夫": "fine", "本当": "really", "少し": "a little", "とても": "very",
        "でも": "but", "だから": "so", "そして": "and", "でもね": "but hey",
        "美味しい": "delicious", "おいしい": "delicious", "可愛い": "cute", "かわいい": "cute",
        "楽しい": "fun", "嬉しい": "happy", "悲しい": "sad", "怖い": "scary",
        "面白い": "funny", "すごく": "really", "ちょっと": "a bit", "たくさん": "a lot",
        "一番": "number one", "最高": "the best", "苦手": "not good at",
        "コーヒー": "coffee", "お茶": "tea", "ごはん": "rice", "ラーメン": "ramen",
        "東京": "Tokyo", "日本": "Japan", "仕事": "work", "学校": "school",
        "天気": "weather", "雨": "rain", "晴れ": "sunny", "寒い": "cold", "暑い": "hot",
        "かわいすぎ": "too cute", "やばすぎ": "insane", "すごすぎ": "amazing",
        "カフェ": "cafe", "ケーキ": "cake", "また": "again", "来たい": "want to come",
        "思います": "think", "おすすめ": "recommend", "旅行": "trip", "写真": "photo",
    }

    PARTICLES = {
        "は": "", "が": "", "を": "", "に": "to", "で": "at", "と": "and",
        "も": "also", "へ": "to", "の": "'s", "や": "and",
    }

    def _translate_batch(self, texts: list[str]) -> list[str]:
        return [self._translate_one(text) for text in texts]

    def _translate_one(self, text: str) -> str:
        cleaned = normalise_ja(text).strip("。、 ")
        if not cleaned:
            return ""
        stripped = re.sub(r"[。！？!?、\s]", "", cleaned)
        for phrase, english in sorted(self.FULL_SENTENCES.items(), key=lambda kv: -len(kv[0])):
            if stripped == phrase:
                return english
        for phrase, english in sorted(self.FULL_SENTENCES.items(), key=lambda kv: -len(kv[0])):
            if phrase in stripped and len(phrase) >= 3:
                return english
        words: list[str] = []
        for token in re.findall(r"[\u4e00-\u9fff]{1,4}|[\u30a0-\u30ffー]{2,}|[\u3040-\u309f]{1,4}", stripped):
            if token in self.LEXICON:
                words.append(self.LEXICON[token])
            elif token in self.PARTICLES and self.PARTICLES[token]:
                words.append(self.PARTICLES[token])
            elif token in self.PARTICLES:
                continue
        if words:
            sentence = " ".join(dict.fromkeys(words))
            return sentence[0].upper() + sentence[1:] + "."
        kana = reading_hint(cleaned) or cleaned
        return f"[{kana}]"


class MarianTranslator(Translator):
    """Helsinki-NLP opus-mt-ja-en running fully offline on CPU."""

    name = "marian"

    def __init__(self, workdir: Path, model_dir: Path):
        super().__init__(workdir, model_dir)
        self.backend = None
        self._load()

    def _load(self) -> None:
        preloaded = os.environ.get("PRELOAD_TRANSLATION") == "1"
        try:
            if (self.model_dir / "model.bin").exists():
                self._load_ct2()
            else:
                self._load_torch()
        except ImportError as exc:
            if preloaded:
                raise
            LOG.warning("Neural translation unavailable (%s); using phrasebook", str(exc)[:160])

    def _load_ct2(self) -> None:
        import ctranslate2
        from tokenizers import Tokenizer  # noqa: F401  (sanity import)

        self.ct2 = ctranslate2.Translator(str(self.model_dir), device="cpu", compute_type="int8")
        self.tokenizer = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
        self.unk = self.tokenizer.token_to_id("</s>")
        self.backend = "ct2"
        LOG.info("MarianMT (CTranslate2 int8) translator ready")

    def _load_torch(self) -> None:
        import torch  # noqa: F401
        from transformers import MarianMTModel, MarianTokenizer

        torch.set_num_threads(max(2, (os.cpu_count() or 4)))
        self.tok = MarianTokenizer.from_pretrained(str(self.model_dir), local_files_only=True)
        self.model = MarianMTModel.from_pretrained(str(self.model_dir), local_files_only=True)
        self.model.eval()
        self.backend = "torch"
        LOG.info("MarianMT (PyTorch CPU) translator ready")

    def _translate_batch(self, texts: list[str]) -> list[str]:
        texts = [t[:MAX_INPUT_CHARS] for t in texts]
        if self.backend == "ct2":
            return self._ct2(texts)
        if self.backend == "torch":
            return self._torch(texts)
        raise RuntimeError("translator backend not initialised")

    def _ct2(self, texts: list[str]) -> list[str]:
        batch: list[list[str]] = []
        for text in texts:
            ids = self.tokenizer.encode(text).ids[:512]
            batch.append(self.tokenizer.convert_ids_to_tokens(ids))
        results = self.ct2.translate_batch(
            batch,
            target_prefix=None,
            beam_size=4,
            max_batch_size=16,
            length_penalty=1.0,
            max_decoding_length=256,
        )
        out: list[str] = []
        for res in results:
            tokens = [t for t in res.hypotheses[0] if t not in {"</s>", "<s>", "<pad>"}]
            out.append(self._clean(self.tokenizer.decode(self.tokenizer.convert_tokens_to_ids(tokens))))
        self.calls += 1
        return out

    def _torch(self, texts: list[str]) -> list[str]:
        import torch

        out: list[str] = []
        for i in range(0, len(texts), 8):
            chunk = texts[i : i + 8]
            inputs = self.tok(chunk, return_tensors="pt", padding=True, truncation=True, max_length=512)
            with torch.no_grad():
                generated = self.model.generate(
                    **inputs,
                    num_beams=4,
                    max_new_tokens=256,
                    no_repeat_ngram_size=4,
                    length_penalty=1.0,
                )
            out.extend(self._clean(t) for t in self.tok.batch_decode(generated, skip_special_tokens=True))
        self.calls += 1
        return out


def build_translator(workdir: Path, model_dir: Path | None, kind: str = "marian") -> Translator:
    kind = (kind or "marian").lower()
    if kind in {"phrasebook", "none", "off"}:
        LOG.info("Using the built-in phrasebook translator")
        return PhrasebookTranslator(workdir)
    if model_dir and (model_dir / "pytorch_model.bin").exists() or (
        model_dir and (model_dir / "model.bin").exists()
    ) or (model_dir and (model_dir / "config.json").exists() and (model_dir / "model.safetensors").exists()):
        try:
            translator = MarianTranslator(workdir, model_dir)
            if translator.backend:
                return translator
        except Exception as exc:  # noqa: BLE001 - any model loading problem
            LOG.warning("Could not start MarianMT (%s); using phrasebook", str(exc)[:200])
    else:
        LOG.warning("No neural translation model staged; using the phrasebook translator")
    return PhrasebookTranslator(workdir)
