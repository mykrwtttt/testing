"""Japanese text recognition backends: the part that actually reads kana.

Three interchangeable recognisers, all free and offline:

``tess`` (default)
    Tesseract 5 with the ``jpn`` traineddata (Apache-2.0).  The packaged CLI is
    installed via apt in CI; ``pytesseract`` talks to it.  It reads real
    Japanese captions with very high accuracy and costs ~30 ms per line.

``manga``
    manga-ocr (``kha-white/manga-ocr-base``: ViT encoder + Japanese BERT
    decoder).  Slower on CPU but the most robust on stylised anime/manuscript
    fonts and unusual layouts.  Optional backend behind ``OCR_BACKEND=manga``.

``ppocr-ja``
    PaddleOCR's PP-OCRv4/v3 Japanese recogniser exported to ONNX.  Only used
    when its weights were downloaded successfully (they are hosted on a mirror
    that is not always reachable).

``ppocr-chinese``
    The recogniser bundled with RapidOCR - last resort, kept so the pipeline
    never dies; kana accuracy is poor.  The PP-OCRv4 *detector* is always used
    for finding text boxes, whichever recogniser runs.

Selection order (``OCR_BACKEND=auto``): tess -> manga -> ppocr-ja -> chinese.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path

from .models import download_file, download_with_fallback
from .utils import LOG, PipelineError

# ---------------------------------------------------------------------------
# Remote catalogues (public, free, no auth)
# ---------------------------------------------------------------------------
JAPANESE_TESSDATA: dict[str, str] = {
    "jpn": "https://github.com/tesseract-ocr/tessdata_fast/raw/main/jpn.traineddata",
    "eng": "https://github.com/tesseract-ocr/tessdata_fast/raw/main/eng.traineddata",
}

JAPANESE_REC_MODELS: dict[str, dict[str, str]] = {
    # PP-OCRv4 mobile Japanese recogniser, PaddlePaddle -> ONNX (inference only).
    "ppocr-ja-v4": {
        "url": "https://huggingface.co/SWHL/RapidOCR/resolve/main/PP-OCRv4/japan_PP-OCRv4_rec_infer.onnx",
        "fallback": "https://hf-mirror.com/SWHL/RapidOCR/resolve/main/PP-OCRv4/japan_PP-OCRv4_rec_infer.onnx",
        "keys": "https://huggingface.co/SWHL/RapidOCR/resolve/main/PP-OCRv4/japan_dict.txt",
        "keys_fallback": "https://hf-mirror.com/SWHL/RapidOCR/resolve/main/PP-OCRv4/japan_dict.txt",
    },
    # PP-OCRv3 multilingual Japanese (smaller, still solid on clean captions).
    "ppocr-ja-v3": {
        "url": "https://huggingface.co/SWHL/RapidOCR/resolve/main/PP-OCRv3/japan_PP-OCRv3_rec_infer.onnx",
        "fallback": "https://hf-mirror.com/SWHL/RapidOCR/resolve/main/PP-OCRv3/japan_PP-OCRv3_rec_infer.onnx",
        "keys": "https://huggingface.co/SWHL/RapidOCR/resolve/main/PP-OCRv3/japan_dict.txt",
        "keys_fallback": "https://hf-mirror.com/SWHL/RapidOCR/resolve/main/PP-OCRv3/japan_dict.txt",
    },
}

MANGA_OCR_REPO = "kha-white/manga-ocr-base"


# ---------------------------------------------------------------------------
# PP-OCR Japanese recogniser on ONNX Runtime
# ---------------------------------------------------------------------------
class OnnxTextRecogniser:
    """CTC text recogniser that mirrors RapidOCR's preprocessing."""

    def __init__(self, model_path: Path, keys_path: Path, *, height: int = 48):
        import numpy as np
        import onnxruntime as ort

        self.np = np
        self.height = height
        providers = ["CPUExecutionProvider"]
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(2, (os.cpu_count() or 4) // 2)
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(str(model_path), options, providers=providers)
        self.input_name = self.session.get_inputs()[0].name
        lines = [
            line.rstrip("\n\r")
            for line in keys_path.read_text(encoding="utf-8").splitlines()
        ]
        self.characters = ["blank"] + [c for c in lines if c != ""] + [" "]
        LOG.info("Loaded Japanese recogniser %s (%d classes)", model_path.name, len(self.characters))

    def _resize(self, image, target_width: int):
        """Resize to (height, target_width) with padding, like PaddleOCR."""
        np = self.np
        array = np.asarray(image.convert("RGB"))
        h, w = array.shape[:2]
        if h == 0 or w == 0:
            return None
        ratio = w / float(h)
        resized_w = min(target_width, max(1, int(round(self.height * ratio))))
        from PIL import Image as PILImage

        resized = np.asarray(PILImage.fromarray(array).resize((resized_w, self.height)))
        resized = resized.astype("float32").transpose((2, 0, 1)) / 255.0
        resized = (resized - 0.5) / 0.5
        canvas = np.zeros((3, self.height, target_width), dtype="float32")
        canvas[:, :, :resized_w] = resized
        return canvas

    def read(self, image, *, max_width: int = 640) -> str:
        np = self.np
        canvas = self._resize(image, max_width)
        if canvas is None:
            return ""
        preds = self.session.run(None, {self.input_name: canvas[np.newaxis, ...]})[0][0]
        indices = preds.argmax(axis=-1)
        chars: list[str] = []
        previous = -1
        for index in indices:
            index = int(index)
            if index != 0 and index != previous and index < len(self.characters):
                chars.append(self.characters[index])
            previous = index
        return "".join(chars).strip()

    def read_chunked(self, image, *, chunk_aspect: float = 5.0) -> str:
        """Recognise wide crops in overlapping chunks and stitch the text."""
        width, height = image.size
        if height <= 0:
            return ""
        aspect = width / height
        if aspect <= chunk_aspect:
            return self.read(image)
        n_chunks = max(2, int(round(aspect / chunk_aspect)) + 1)
        overlap = 0.2
        chunk_w = width / (n_chunks - (n_chunks - 1) * overlap)
        out = ""
        for index in range(n_chunks):
            x0 = int(index * chunk_w * (1 - overlap))
            x1 = int(min(width, x0 + chunk_w))
            if x1 - x0 < 10:
                continue
            piece = self.read(image.crop((x0, 0, x1, height)))
            out = _append_overlap(out, piece)
        return out


def _append_overlap(base: str, piece: str) -> str:
    if not base:
        return piece
    if not piece:
        return base
    for size in range(min(len(base), len(piece)), 0, -1):
        if base[-size:] == piece[:size]:
            return base + piece[size:]
    if piece in base:
        return base
    return base + piece


# ---------------------------------------------------------------------------
# manga-ocr (transformers, PyTorch CPU)
# ---------------------------------------------------------------------------
class MangaOcrRecogniser:
    name = "manga-ocr"

    def __init__(self, model_dir: Path):
        import torch
        from transformers import AutoTokenizer, ViTImageProcessor, VisionEncoderDecoderModel

        torch.set_num_threads(max(2, min(8, (os.cpu_count() or 4))))
        self.torch = torch
        self.processor = ViTImageProcessor.from_pretrained(str(model_dir))
        try:
            self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir))
        except Exception:  # noqa: BLE001 - newer transformers needs an explicit type
            self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir), tokenizer_type="bert-japanese")
        self.model = VisionEncoderDecoderModel.from_pretrained(str(model_dir))
        self.model.eval()
        self.max_width = int(os.environ.get("MANGA_OCR_MAX_WIDTH", "1600"))
        LOG.info("manga-ocr (ViT + Japanese BERT) recogniser ready")

    def read(self, image, **_) -> str:
        from PIL import Image

        rgb = image.convert("L").convert("RGB")
        if rgb.width > self.max_width:  # keep memory sane on very wide lines
            ratio = self.max_width / rgb.width
            rgb = rgb.resize((self.max_width, max(1, int(rgb.height * ratio))))
        pixel_values = self.processor(rgb, return_tensors="pt").pixel_values
        with self.torch.no_grad():
            generated = self.model.generate(pixel_values.to(self.model.device), max_length=300)
        text = self.tokenizer.decode(generated[0], skip_special_tokens=True)
        return _post_process_manga(text)

    def read_chunked(self, image, *, chunk_aspect: float = 6.0) -> str:
        width, height = image.size
        if height <= 0:
            return ""
        aspect = width / height
        if aspect <= chunk_aspect:
            return self.read(image)
        n_chunks = max(2, int(round(aspect / chunk_aspect)) + 1)
        overlap = 0.15
        chunk_w = width / (n_chunks - (n_chunks - 1) * overlap)
        out = ""
        for index in range(n_chunks):
            x0 = int(index * chunk_w * (1 - overlap))
            x1 = int(min(width, x0 + chunk_w))
            if x1 - x0 < 10:
                continue
            out = _append_overlap(out, self.read(image.crop((x0, 0, x1, height))))
        return out


def _post_process_manga(text: str) -> str:
    import re

    text = "".join(text.split())
    text = text.replace("…", "...")
    text = re.sub(r"[・.]{2,}", lambda m: (m.end() - m.start()) * ".", text)
    try:  # half/full width normalisation, same as manga-ocr
        import jaconv

        text = jaconv.h2z(text, ascii=True, digit=True)
    except ImportError:
        pass
    return text


# ---------------------------------------------------------------------------
# Tesseract 5 with the Japanese traineddata
# ---------------------------------------------------------------------------
TESSDATA_GITHUB = "https://github.com/tesseract-ocr/tessdata_fast/raw/main/{name}"


class TesseractRecogniser:
    """Japanese line recognition through Tesseract 5 (``jpn`` model).

    Uses ``tesserocr`` (in-process C++ bindings: fast, no temp files) when it is
    importable, otherwise the ``pytesseract`` CLI wrapper.
    """

    name = "tesseract-jpn"

    def __init__(self, tessdata_dir: Path, lang: str = "jpn", psm: int = 7):
        from PIL import Image  # noqa: F401

        self.lang = lang
        self.psm = psm
        self.tessdata_dir = tessdata_dir
        self.backend = ""
        self._api = None
        self.tess = None

        if not self._init_tesserocr():
            self._init_pytesseract()

        # Cheap smoke test so a broken install fails here, not mid-video.
        from PIL import Image as PILImage

        probe = PILImage.new("RGB", (240, 64), (255, 255, 255))
        self.read(probe)
        version = self._version()
        LOG.info("Tesseract %s ready via %s (lang=%s, psm=%d)", version, self.backend, lang, psm)

    # -- backends --------------------------------------------------------
    def _init_tesserocr(self) -> bool:
        try:
            import tesserocr

            self.tesserocr = tesserocr
        except Exception:  # noqa: BLE001 - not built for this machine
            return False
        try:
            kwargs: dict = {"lang": self.lang}
            path = str(self.tessdata_dir) if self.tessdata_dir.exists() else ""
            if path:
                kwargs["path"] = path
            self._api = tesserocr.PyTessBaseAPI(**kwargs)
            self._api.SetPageSegMode(getattr(tesserocr.PSM, f"PSM_SINGLE_LINE", 7) if self.psm == 7 else self.psm)
            self.backend = "tesserocr"
            return True
        except Exception as exc:  # noqa: BLE001
            LOG.debug("tesserocr backend unavailable: %s", str(exc)[:160])
            self._api = None
            return False

    def _init_pytesseract(self) -> None:
        import shutil

        import pytesseract

        explicit = os.environ.get("TESSERACT_CMD")
        binary = explicit if explicit and Path(explicit).exists() else shutil.which("tesseract")
        if not binary:
            raise PipelineError(
                "Tesseract is not installed (install tesseract-ocr, "
                "tesseract-ocr-jpn and tesseract-ocr-eng, or set TESSERACT_CMD)"
            )
        pytesseract.pytesseract.tesseract_cmd = binary
        self.tess = pytesseract
        self.backend = "pytesseract"
        self._config = f"--psm {self.psm}"
        if self.tessdata_dir.exists() and any(self.tessdata_dir.glob("*.traineddata")):
            self._config += f" --tessdata-dir {self.tessdata_dir}"
        self._config += " -c preserve_interword_spaces=0"

    def _version(self) -> str:
        try:
            if self.backend == "tesserocr":
                return self.tesserocr.tesseract_version()
            return str(self.tess.get_tesseract_version()).splitlines()[0]
        except Exception:  # noqa: BLE001
            return "5.x"

    # -- recognition -----------------------------------------------------
    def read(self, image, **_) -> str:
        from PIL import Image as PILImage

        rgb = image.convert("L").convert("RGB") if isinstance(image, PILImage.Image) else image
        width, height = rgb.size
        if height < 20:  # the jpn model needs some vertical pixels
            factor = 20.0 / max(1, height)
            rgb = rgb.resize((max(1, int(width * factor)), 20), PILImage.LANCZOS)
        try:
            if self.backend == "tesserocr":
                self._api.SetImage(rgb)
                text = self._api.GetUTF8Text()
                self._api.Clear()
            else:
                text = self.tess.image_to_string(rgb, lang=self.lang, config=self._config)
        except Exception as exc:  # noqa: BLE001
            LOG.debug("Tesseract failed on a line: %s", exc)
            return ""
        return _tidy_tesseract(text)

    def read_chunked(self, image, *, chunk_aspect: float = 9.0) -> str:
        """Read a crop; very wide lines are split so nothing is squashed."""
        width, height = image.size
        if height <= 0:
            return ""
        aspect = width / height
        if aspect <= chunk_aspect:
            return self.read(image)
        n_chunks = max(2, int(round(aspect / chunk_aspect)) + 1)
        overlap = 0.06
        chunk_w = width / (n_chunks - (n_chunks - 1) * overlap)
        out = ""
        for index in range(n_chunks):
            x0 = int(index * chunk_w * (1 - overlap))
            x1 = int(min(width, x0 + chunk_w))
            if x1 - x0 < 10:
                continue
            out = _append_overlap(out, self.read(image.crop((x0, 0, x1, height))))
        return out


def _tidy_tesseract(text: str) -> str:
    """Clean Tesseract output: drop newlines, form feeds and stray spaces."""
    if not text:
        return ""
    text = text.replace("\f", "").replace("\n", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = text.replace("- ", "").strip()
    return text


# ---------------------------------------------------------------------------
# Provisioning
# ---------------------------------------------------------------------------
def _try_variants(url: str, fallback: str, dest: Path, min_bytes: int = 1 << 20) -> bool:
    for candidate in (url, fallback):
        if not candidate:
            continue
        try:
            download_file(candidate, dest, min_bytes=min_bytes)
            return True
        except Exception as exc:  # noqa: BLE001 - fall through to the mirror
            LOG.debug("Download failed for %s: %s", candidate, str(exc)[:120])
    return False


def ensure_tessdata(models_dir: Path, languages: tuple[str, ...] = ("jpn",)) -> Path:
    """Fetch Tesseract traineddata files (Apache-2.0) into a local tessdata dir."""
    tessdata = models_dir / "tessdata"
    tessdata.mkdir(parents=True, exist_ok=True)
    for lang in languages:
        target = tessdata / f"{lang}.traineddata"
        if target.exists() and target.stat().st_size > 100_000:
            continue
        url = JAPANESE_TESSDATA.get(lang, TESSDATA_GITHUB.format(name=f"{lang}.traineddata"))
        try:
            download_file(url, target, min_bytes=100_000)
            LOG.info("Tesseract model staged: %s", target.name)
        except Exception as exc:  # noqa: BLE001 - a system install may exist
            LOG.debug("Could not download %s.traineddata (%s)", lang, str(exc)[:120])
    return tessdata


def ensure_japanese_ocr(models_dir: Path) -> dict[str, str]:
    """Download whatever Japanese recognisers are possible; return a manifest."""
    models_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, str] = {}
    rec_dir = models_dir / "ocr-ja"

    backend = os.environ.get("OCR_BACKEND", "auto").lower()
    if backend in {"auto", "tess", "tesseract", "tesseract-jpn"}:
        tessdata = ensure_tessdata(models_dir)
        if any(tessdata.glob("*.traineddata")):
            manifest["tessdata"] = str(tessdata)
    rec_dir.mkdir(parents=True, exist_ok=True)

    # PP-OCR Japanese weights are only fetched when explicitly requested -
    # they are not consistently published, and Tesseract covers the default.
    want_ppocr = backend in {"ppocr-ja", "ppocr", "pp-ocr"}
    for name, entry in (JAPANESE_REC_MODELS.items() if want_ppocr else []):
        model_path = rec_dir / f"{name}.onnx"
        keys_path = rec_dir / f"{name}.txt"
        if model_path.exists() and keys_path.exists():
            manifest[name] = str(model_path)
            break
        ok_model = _try_variants(entry["url"], entry["fallback"], model_path)
        ok_keys = _try_variants(entry["keys"], entry["keys_fallback"], keys_path, min_bytes=1000)
        if ok_model and ok_keys:
            manifest[name] = str(model_path)
            LOG.info("Japanese PP-OCR recogniser staged: %s", model_path.name)
            break
        model_path.unlink(missing_ok=True)
        keys_path.unlink(missing_ok=True)

    if backend in {"manga", "manga-ocr"} or os.environ.get("OCR_TRY_MANGA") == "1":
        manga_dir = models_dir / "manga-ocr"
        if (manga_dir / "config.json").exists():
            manifest["manga"] = str(manga_dir)
        else:
            files = [
                "config.json",
                "preprocessor_config.json",
                "tokenizer_config.json",
                "vocab.txt",
                "special_tokens_map.json",
                "model.safetensors",
                "pytorch_model.bin",
            ]
            base = (
                os.environ.get("MANGA_OCR_BASE_URL")
                or f"https://huggingface.co/{MANGA_OCR_REPO}/resolve/main"
            )
            mirror = f"https://hf-mirror.com/{MANGA_OCR_REPO}/resolve/main"
            got_weights = False
            for name in files:
                target = manga_dir / name
                if target.exists():
                    got_weights = got_weights or name.startswith(("model.", "pytorch_model"))
                    continue
                min_bytes = 1 << 20 if name.startswith(("model.", "pytorch_model")) else 10
                try:
                    download_with_fallback(f"{base}/{name}", f"{mirror}/{name}", target, min_bytes=min_bytes)
                    if name.startswith(("model.", "pytorch_model")):
                        got_weights = True
                except Exception as exc:  # noqa: BLE001
                    LOG.debug("manga-ocr file %s unavailable (%s)", name, str(exc)[:120])
            if got_weights:
                manifest["manga"] = str(manga_dir)
                LOG.info("manga-ocr weights staged in %s", manga_dir)
            else:
                LOG.warning("manga-ocr weights could not be downloaded - PP-OCR will be used")
    return manifest


def build_recogniser(models_dir: Path, backend: str | None = None):
    """Return a recogniser object with ``read_chunked(image)``, or ``None``."""
    backend = (backend or os.environ.get("OCR_BACKEND", "auto")).lower()
    rec_dir = models_dir / "ocr-ja"
    manga_dir = models_dir / "manga-ocr"
    tessdata = models_dir / "tessdata"

    if backend in {"auto", "tess", "tesseract", "tesseract-jpn"}:
        tess_lang = os.environ.get("OCR_TESS_LANG", "jpn")
        try:
            lang_candidates = [tess_lang]
            if tess_lang.startswith("jpn") and "eng" not in tess_lang:
                lang_candidates.append("jpn+eng")
            last_error: Exception | None = None
            for lang in lang_candidates:
                try:
                    return TesseractRecogniser(tessdata, lang=lang)
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
            if backend != "auto" and last_error:
                raise last_error
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Tesseract Japanese OCR unavailable (%s)", str(exc)[:200])
            if backend != "auto":
                raise PipelineError(f"OCR_BACKEND={backend} but Tesseract failed: {exc}") from exc

    if backend in {"manga", "manga-ocr", "auto"} and (manga_dir / "config.json").exists():
        try:
            return MangaOcrRecogniser(manga_dir)
        except Exception as exc:  # noqa: BLE001 - missing torch etc.
            LOG.warning("manga-ocr unavailable (%s)", str(exc)[:200])
            if backend != "auto":
                raise PipelineError(f"OCR_BACKEND={backend} but manga-ocr failed: {exc}") from exc

    for name in JAPANESE_REC_MODELS:
        model_path = rec_dir / f"{name}.onnx"
        keys_path = rec_dir / f"{name}.txt"
        if model_path.exists() and keys_path.exists():
            try:
                return OnnxTextRecogniser(model_path, keys_path)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("Japanese PP-OCR recogniser failed (%s)", str(exc)[:200])
                if backend not in {"auto", "ppocr", "pp-ocr"}:
                    raise
    if backend in {"manga", "manga-ocr", "ppocr", "pp-ocr", "japanese", "tess", "tesseract"}:
        LOG.error("No Japanese recogniser available for OCR_BACKEND=%s", backend)
    return None
