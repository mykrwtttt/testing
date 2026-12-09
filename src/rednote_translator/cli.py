"""Command line entry points used by the GitHub Actions workflow."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .models import (
    ensure_piper_voice,
    ensure_translation_model,
    ensure_whisper_weights,
    stage_all,
)
from .ocr import detect_subtitles, OcrEngine, CaptionRules
from .pipeline import DEFAULTS, Pipeline, Settings
from .transcribe import extract_audio, detect_speech, _load_mono
from .utils import (
    LOG,
    MediaInfo,
    PipelineError,
    find_ffmpeg,
    probe_media,
    read_json,
    setup_logging,
    write_json,
)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(f"INPUT_{name}", os.environ.get(name, default))


def cmd_models(args: argparse.Namespace) -> int:
    """Download every model weight and print a manifest (used by CI)."""
    dest = Path(args.dir)
    dest.mkdir(parents=True, exist_ok=True)
    manifest = stage_all(
        dest,
        whisper_size=_env("WHISPER_SIZE", DEFAULTS["WHISPER_SIZE"]),
        piper_voice=_env("PIPER_VOICE", DEFAULTS["PIPER_VOICE"]),
        translator=_env("TRANSLATOR", DEFAULTS["TRANSLATOR"]),
    )
    write_json(dest / "manifest.json", manifest)
    LOG.info("Model manifest written to %s", dest / "manifest.json")
    print(json.dumps(manifest, indent=2))
    return 0


def cmd_preload(args: argparse.Namespace) -> int:
    """Warm up heavy libraries so missing wheels fail before the long job."""
    report: dict[str, str] = {}
    checks = 0
    try:
        import yt_dlp

        report["yt-dlp"] = yt_dlp.version.__version__
        checks += 1
    except Exception as exc:  # noqa: BLE001
        report["yt-dlp"] = f"ERROR: {exc}"
    try:
        import rapidocr_onnxruntime

        report["rapidocr"] = getattr(rapidocr_onnxruntime, "__version__", "ok")
        checks += 1
    except Exception as exc:  # noqa: BLE001
        report["rapidocr"] = f"ERROR: {exc}"
    try:
        from faster_whisper import WhisperModel  # noqa: F401

        report["faster-whisper"] = "ok"
        checks += 1
    except Exception as exc:  # noqa: BLE001
        report["faster-whisper"] = f"ERROR: {exc}"
    try:
        from piper import PiperVoice  # noqa: F401

        report["piper"] = "ok"
        checks += 1
    except Exception as exc:  # noqa: BLE001
        report["piper"] = f"ERROR: {exc}"
    try:
        import torch

        report["torch"] = torch.__version__
        checks += 1
    except Exception as exc:  # noqa: BLE001
        report["torch"] = f"ERROR: {exc}"
    try:
        import transformers

        report["transformers"] = transformers.__version__
        checks += 1
    except Exception as exc:  # noqa: BLE001
        report["transformers"] = f"ERROR: {exc}"
    try:
        import soundfile

        report["soundfile"] = soundfile.__version__
        checks += 1
    except Exception as exc:  # noqa: BLE001
        report["soundfile"] = f"ERROR: {exc}"
    try:
        exe = find_ffmpeg()

        report["ffmpeg"] = exe
        checks += 1
    except Exception as exc:  # noqa: BLE001
        report["ffmpeg"] = f"ERROR: {exc}"
    print(json.dumps(report, indent=2))
    failures = [k for k, v in report.items() if str(v).startswith("ERROR")]
    if not args.allow_partial and "ffmpeg" in failures:
        LOG.error("FFmpeg is required and was not found")
        return 2
    if failures:
        LOG.warning("Optional components unavailable: %s", ", ".join(failures))
    return 0


def cmd_ocr(args: argparse.Namespace) -> int:
    """Debug helper: run caption detection alone on a local file."""
    ffmpeg = find_ffmpeg()
    path = Path(args.video)
    info = probe_media(ffmpeg, path)
    work = Path(args.workdir)
    result = detect_subtitles(ffmpeg, path, info, work, max_frames=args.frames)
    payload = {
        "region": result.region.as_dict() if result.region else None,
        "stats": result.stats,
        "events": [event.as_dict() for event in result.events],
    }
    write_json(work / "ocr.json", payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _dump_failure(workdir: Path, exc: BaseException) -> None:
    """Write a traceback next to the artefacts so CI can publish it."""
    import traceback

    out = workdir / "output"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "error.log", "w", encoding="utf-8") as handle:
        handle.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
    LOG.error("Failure details written to %s", out / "error.log")


def cmd_render(args: argparse.Namespace) -> int:
    """Translate and render using an already prepared work directory."""
    setup_logging(args.verbose)
    settings = Settings.from_env(Path(args.workdir))
    if args.url:
        settings.url = args.url
    if args.demo:
        settings.demo = True
    if args.results:
        settings.results_dir = Path(args.results)
    if getattr(args, "overlay_plan", None):
        settings.overlay_plan = args.overlay_plan
    try:
        result = Pipeline(settings).run()
    except PipelineError as exc:
        LOG.error("Pipeline stopped: %s", exc)
        _dump_failure(Path(args.workdir), exc)
        return 2
    except Exception as exc:  # noqa: BLE001 - unexpected: keep the traceback
        LOG.exception("Unexpected failure")
        _dump_failure(Path(args.workdir), exc)
        return 3
    print(json.dumps(result.metadata, indent=2, ensure_ascii=False))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """Run the local HTTP bridge used by the browser extension."""
    from .bridge import serve

    return serve(
        Path(args.workdir),
        host=args.host,
        port=args.port,
        models_dir=Path(args.models) if args.models else None,
        translator=args.translator,
        token=args.token or os.environ.get("RNL_BRIDGE_TOKEN", ""),
        stub=args.stub,
    )


def cmd_info(args: argparse.Namespace) -> int:
    ffmpeg = find_ffmpeg()
    info = probe_media(ffmpeg, Path(args.video))
    print(
        f"{info.path.name}: {info.width}x{info.height} @ {info.fps:.2f}fps, "
        f"{info.duration:.2f}s, audio={'yes' if info.has_audio else 'no'}"
    )
    return 0


def cmd_vad(args: argparse.Namespace) -> int:
    """Debug helper: show detected speech windows."""
    ffmpeg = find_ffmpeg()
    audio = extract_audio(ffmpeg, Path(args.video), Path(args.workdir) / "audio" / "speech.wav")
    samples = _load_mono(audio)
    windows, kind = detect_speech(samples)
    print(json.dumps({"kind": kind, "windows": windows}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rednote-translator", description=__doc__)
    parser.add_argument("--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p_models = sub.add_parser("models", help="download model weights")
    p_models.add_argument("--dir", default="models")
    p_models.set_defaults(func=cmd_models)

    p_preload = sub.add_parser("preload", help="check that all libraries import")
    p_preload.add_argument("--allow-partial", action="store_true")
    p_preload.set_defaults(func=cmd_preload)

    p_run = sub.add_parser("run", help="translate a video (main entry point)")
    p_run.add_argument("--url")
    p_run.add_argument("--demo", action="store_true")
    p_run.add_argument("--workdir", default="work")
    p_run.add_argument("--results")
    p_run.add_argument(
        "--overlay-plan",
        help="JSON layout exported by the RedNote Lens extension",
    )
    p_run.set_defaults(func=cmd_render)

    p_serve = sub.add_parser("serve", help="local HTTP bridge for the browser extension")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--workdir", default="work")
    p_serve.add_argument("--models")
    p_serve.add_argument("--translator", default="marian")
    p_serve.add_argument("--token", default="")
    p_serve.add_argument("--stub", action="store_true", help="no models (UI development)")
    p_serve.set_defaults(func=cmd_serve)

    p_ocr = sub.add_parser("ocr", help="debug: detect captions only")
    p_ocr.add_argument("--video", required=True)
    p_ocr.add_argument("--workdir", default="work")
    p_ocr.add_argument("--frames", type=int, default=60)
    p_ocr.set_defaults(func=cmd_ocr)

    p_info = sub.add_parser("info", help="debug: print media information")
    p_info.add_argument("--video", required=True)
    p_info.set_defaults(func=cmd_info)

    p_vad = sub.add_parser("vad", help="debug: print speech windows")
    p_vad.add_argument("--video", required=True)
    p_vad.add_argument("--workdir", default="work")
    p_vad.set_defaults(func=cmd_vad)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(getattr(args, "verbose", False))
    try:
        return int(args.func(args) or 0)
    except PipelineError as exc:
        LOG.error("%s", exc)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
