"""Download model weights and fonts during a workflow run (no API keys).

Everything used by the pipeline is fetched from GitHub Releases/CDN at run time
and cached with ``actions/cache``: an ONNX OCR model, Whisper weights
(CTranslate2 format), a Marian ja->en translation model, Piper voices and fonts.
"""

from __future__ import annotations

import json
import os
import shutil
import tarfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from .utils import LOG, PipelineError, retry

USER_AGENT = "Mozilla/5.0 (compatible; rednote-translator/1.0; +github-actions)"

# --------------------------------------------------------------------------
# Model catalogue.  All hard-coded URLs point at public files that need no
# authentication.  Override any of them with environment variables.
# --------------------------------------------------------------------------
CATALOGUE: dict[str, dict[str, str]] = {
    # Whisper weights in CTranslate2 format (used by faster-whisper, CPU).
    "whisper-small": {
        "url": "https://huggingface.co/Systran/faster-whisper-small/resolve/main/model.bin",
        "fallback": "https://hf-mirror.com/Systran/faster-whisper-small/resolve/main/model.bin",
    },
    # MarianMT Japanese -> English (Helsinki-NLP). Tokenizer files auto-download.
    "marian-ja-en": {
        "url": "https://huggingface.co/Helsinki-NLP/opus-mt-ja-en/resolve/main/pytorch_model.bin",
        "fallback": "https://hf-mirror.com/Helsinki-NLP/opus-mt-ja-en/resolve/main/pytorch_model.bin",
    },
    # Piper neural TTS voices (MIT licensed, rhasspy/piper-voices).
    "piper-en": {
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx",
        "fallback": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/medium/en_US-ryan-medium.onnx",
    },
    "piper-ja": {
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/ja/ja_JP/",
        "fallback": "",
    },
}

# --------------------------------------------------------------------------
# Subtitle fonts (OFL licensed, shipped in the repository).
# --------------------------------------------------------------------------
FONTS: dict[str, str] = {
    "NotoSansJP-Regular.ttf": "Japanese glyph coverage for OCR sanity checks",
    "Inter-SemiBold.ttf": "Latin captions",
    "Inter-Bold.ttf": "Latin captions (emphasis)",
}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _request(url: str, *, headers: dict[str, str] | None = None) -> urllib.request.Request:
    merged = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        merged.update(headers)
    return urllib.request.Request(url, headers=merged)


@retry(times=3, delay=5.0, what="download")
def download_file(url: str, dest: Path, *, min_bytes: int = 1024) -> Path:
    """Download ``url`` to ``dest`` atomically, verifying the size looks sane."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    LOG.info("Downloading %s -> %s", url.split("?")[0], dest.name)
    try:
        with urllib.request.urlopen(_request(url), timeout=120) as response:
            total = int(response.headers.get("Content-Length") or 0)
            seen = 0
            with open(tmp, "wb") as handle:
                while True:
                    chunk = response.read(1 << 20)
                    if not chunk:
                        break
                    handle.write(chunk)
                    seen += len(chunk)
                    if total and seen % (16 << 20) < (1 << 20):
                        LOG.debug("%s: %d/%d MB", dest.name, seen // (1 << 20), total // (1 << 20))
            if total and seen < total:
                raise IOError(f"truncated download: {seen}/{total} bytes")
    except (urllib.error.URLError, IOError, TimeoutError):
        tmp.unlink(missing_ok=True)
        raise
    size = tmp.stat().st_size
    if size < min_bytes:
        tmp.unlink(missing_ok=True)
        raise IOError(f"{url} returned only {size} bytes")
    tmp.replace(dest)
    LOG.info("Saved %s (%.1f MB)", dest.name, size / (1 << 20))
    return dest


def download_with_fallback(url: str, fallback: str, dest: Path, min_bytes: int = 1024) -> Path:
    try:
        return download_file(url, dest, min_bytes=min_bytes)
    except Exception as exc:  # noqa: BLE001 - try the mirror
        if not fallback:
            raise PipelineError(f"Could not download {url}: {exc}") from exc
        LOG.warning("Primary download failed (%s); trying mirror", str(exc)[:160])
        return download_file(fallback, dest, min_bytes=min_bytes)


def ensure_whisper_weights(dest_dir: Path, size: str = "small") -> Path:
    """Return a CTranslate2 Whisper model directory for faster-whisper."""
    explicit = _env("WHISPER_MODEL_DIR")
    if explicit:
        path = Path(explicit)
        if not (path / "model.bin").exists():
            raise PipelineError(f"WHISPER_MODEL_DIR={path} has no model.bin")
        LOG.info("Using Whisper model from %s", path)
        return path

    size = size if size in {"tiny", "base", "small", "medium"} else "small"
    target = dest_dir / f"faster-whisper-{size}"
    if (target / "model.bin").exists():
        LOG.info("Whisper weights already cached: %s", target)
        return target

    repo = f"Systran/faster-whisper-{size}"
    primary = _env("WHISPER_MODEL_URL") or (
        f"https://huggingface.co/{repo}/resolve/main/model.bin?download=true"
    )
    mirror = f"https://hf-mirror.com/{repo}/resolve/main/model.bin?download=true"
    download_with_fallback(primary, mirror, target / "model.bin", min_bytes=1 << 20)

    # tokenizer + config metadata (optional: faster-whisper tolerates absence
    # of vocabulary.txt, but shipping it avoids a surprise download).
    for name in ("config.json", "tokenizer.json", "vocabulary.txt"):
        extra = _env("WHISPER_MODEL_BASE_URL")
        url = (
            f"{extra.rstrip('/')}/{name}"
            if extra
            else f"https://huggingface.co/{repo}/resolve/main/{name}?download=true"
        )
        try:
            download_file(url, target / name, min_bytes=10)
        except Exception as exc:  # noqa: BLE001 - non fatal
            LOG.debug("Optional file %s unavailable (%s)", name, exc)
    return target


def ensure_marian_translation(dest_dir: Path) -> Path | None:
    """Return a directory containing the ja->en MarianMT weights, if possible."""
    explicit = _env("MARIAN_MODEL_DIR")
    if explicit:
        path = Path(explicit)
        if (path / "pytorch_model.bin").exists() or (path / "model.safetensors").exists():
            LOG.info("Using MarianMT model from %s", path)
            return path
        raise PipelineError(f"MARIAN_MODEL_DIR={path} has no weights")

    target = dest_dir / "opus-mt-ja-en"
    if not (target / "pytorch_model.bin").exists():
        url = _env("MARIAN_MODEL_URL") or CATALOGUE["marian-ja-en"]["url"]
        fallback = CATALOGUE["marian-ja-en"]["fallback"]
        try:
            download_with_fallback(url, fallback, target / "pytorch_model.bin", min_bytes=1 << 20)
        except Exception as exc:  # noqa: BLE001 - neural MT is optional
            LOG.warning(
                "MarianMT weights unavailable (%s). Falling back to a smaller "
                "neural model or the built-in phrasebook translator.",
                str(exc)[:200],
            )
            return None
    for name in ("config.json", "source.spm", "target.spm", "vocab.json", "generation_config.json"):
        if (target / name).exists():
            continue
        base = _env("MARIAN_MODEL_BASE_URL") or "https://huggingface.co/Helsinki-NLP/opus-mt-ja-en/resolve/main"
        try:
            download_file(f"{base.rstrip('/')}/{name}", target / name, min_bytes=10)
        except Exception as exc:  # noqa: BLE001 - handled by transformers
            LOG.debug("Optional Marian file %s unavailable (%s)", name, exc)
    return target


def ensure_translation_model(dest_dir: Path, kind: str = "marian") -> Path | None:
    """Make the chosen offline translation stack available locally."""
    kind = kind.lower()
    if kind in {"phrasebook", "none", "off"}:
        return None
    if kind in {"ct2-int8", "ct2", "marian-int8", "int8"}:
        explicit = _env("MARIAN_INT8_DIR")
        target = Path(explicit) if explicit else dest_dir / "opus-mt-ja-en-int8"
        if (target / "model.bin").exists():
            LOG.info("Using local int8 translation model: %s", target)
            return target
        tar_url = _env("MARIAN_INT8_URL")
        if not tar_url:
            LOG.warning("No MARIAN_INT8_URL configured; using full precision MarianMT")
            return ensure_marian_translation(dest_dir)
        archive = dest_dir / "opus-mt-ja-en-int8.tar"
        download_with_fallback(tar_url, "", archive, min_bytes=1 << 20)
        target.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive) as tar:
            tar.extractall(target)
        archive.unlink(missing_ok=True)
        LOG.info("Unpacked int8 translation model into %s", target)
        return target
    return ensure_marian_translation(dest_dir)


def ensure_piper_voice(voice: str, dest_dir: Path) -> tuple[Path, Path]:
    """Download a Piper voice (.onnx + .onnx.json) or return cached files."""
    explicit = _env("PIPER_VOICE_DIR")
    if explicit:
        base = Path(explicit) / voice
        model, config = base.with_suffix(".onnx"), Path(str(base) + ".onnx.json")
        if model.exists() and config.exists():
            return model, config

    stem = voice
    if "/" in stem:  # full "en/en_US/lessac/medium/en_US-lessac-medium"
        lang_code, voice_name, quality = (
            stem.split("/")[-1].split("-")[0],
            stem.split("-")[1],
            stem.split("-")[-1],
        )
        lang_family, lang_code = lang_code.split("_")[0], lang_code
        path = f"{lang_family}/{lang_code}/{voice_name}/{quality}"
        filename = stem.split("/")[-1]
    else:
        lang_code, voice_name, quality = stem.split("-")
        lang_family = lang_code.split("_")[0]
        path = f"{lang_family}/{lang_code}/{voice_name}/{quality}"
        filename = stem

    model = dest_dir / f"{filename}.onnx"
    config = dest_dir / f"{filename}.onnx.json"
    if not (model.exists() and config.exists()):
        base_url = _env("PIPER_BASE_URL") or "https://huggingface.co/rhasspy/piper-voices/resolve/main"
        mirror = "https://hf-mirror.com/rhasspy/piper-voices/resolve/main"
        for suffix, min_bytes in ((".onnx", 1 << 20), (".onnx.json", 100)):
            try:
                download_file(f"{base_url}/{path}/{filename}{suffix}", dest_dir / f"{filename}{suffix}", min_bytes=min_bytes)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("Primary Piper download failed (%s); trying mirror", str(exc)[:160])
                download_file(f"{mirror}/{path}/{filename}{suffix}", dest_dir / f"{filename}{suffix}", min_bytes=min_bytes)
    return model, config


def ensure_fonts(dest_dir: Path, repo_root: Path | None = None) -> Path:
    """Copy bundled fonts (or download them) into ``dest_dir``."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    sources: list[Path] = []
    if repo_root:
        sources.append(repo_root / "assets" / "fonts")
    sources.append(Path(__file__).resolve().parent.parent.parent / "assets" / "fonts")
    for source in sources:
        if source.is_dir():
            for font in source.glob("*.ttf"):
                shutil.copy2(font, dest_dir / font.name)
            if any(dest_dir.glob("*.ttf")):
                LOG.info("Fonts staged in %s", dest_dir)
                return dest_dir
    LOG.warning("No bundled fonts found; captions will use system fonts")
    return dest_dir


def ensure_ocr_models(dest_dir: Path) -> dict[str, str]:
    """Japanese OCR recogniser weights (manga-ocr and/or PP-OCR ja)."""
    from .ocr_backends import ensure_japanese_ocr

    try:
        return ensure_japanese_ocr(dest_dir)
    except Exception as exc:  # noqa: BLE001 - OCR is degraded but not fatal
        LOG.warning("Could not stage Japanese OCR models: %s", str(exc)[:200])
        return {}


def stage_all(dest_dir: Path, *, whisper_size: str, piper_voice: str, translator: str) -> dict[str, str]:
    """Download every model the pipeline needs and return a manifest."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, str] = {}
    ocr = ensure_ocr_models(dest_dir)
    if ocr:
        manifest["ocr"] = json.dumps(ocr, ensure_ascii=False)
    whisper = ensure_whisper_weights(dest_dir, whisper_size)
    manifest["whisper"] = str(whisper)
    translator_dir = ensure_translation_model(dest_dir, translator)
    if translator_dir:
        manifest["translator"] = str(translator_dir)
    model, config = ensure_piper_voice(piper_voice, dest_dir)
    manifest["tts_model"] = str(model)
    manifest["tts_config"] = str(config)
    fonts = ensure_fonts(dest_dir)
    manifest["fonts"] = str(fonts)
    return manifest
