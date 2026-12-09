"""End-to-end orchestration of the RedNote video translation pipeline."""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import captions as caption_mod
from .audio import build_voiceover, timeline_preview
from .download import fetch_video
from .models import (
    ensure_fonts,
    ensure_ocr_models,
    ensure_piper_voice,
    ensure_translation_model,
    ensure_whisper_weights,
)
from .ocr import CaptionEvent, CaptionRegion, detect_subtitles
from .quality import (
    QualityReport,
    check_caption_translation,
    check_captions_present,
    check_lip_sync,
    check_output,
    check_region,
    check_speech_translation,
    sanitise_filename,
    write_report,
)
from .overlay_plan import OverlayPlanError, load_overlay_plan
from .render import compute_style, render_video, verify_output, write_ass, write_srt
from .transcribe import run_transcription
from .translate import build_translator, Translator
from .tts import PiperEngine, resample_clips, stretch_to_fit, synthesize_segments
from .utils import (
    LOG,
    PipelineError,
    find_ffmpeg,
    probe_media,
    read_json,
    run,
    setup_logging,
    write_json,
)

DEFAULTS = {
    "WATERMARK": "1",
    "AUDIO_MODE": "mix",
    "ORIGINAL_GAIN": "0.35",
    "BLUR_ORIGINAL": "1",
    "CRF": "20",
    "PRESET": "medium",
    "WHISPER_SIZE": "small",
    "WHISPER_COMPUTE_TYPE": "int8",
    "TRANSLATOR": "marian",
    "PIPER_VOICE": "en_US-lessac-medium",
    "OCR_MAX_FRAMES": "140",
    "OUTPUT_NAME": "",
    "USE_CACHE": "1",
    "FORCE_OCR": "0",
}

# The synthetic demo clip plays tone bursts at these windows instead of real
# speech, so Whisper (correctly) finds nothing.  The demo falls back to this
# canned transcript so translation, TTS and the millisecond-exact voice-over
# placement are still exercised end to end.
DEMO_TRANSCRIPT = [
    (1.0, 4.3, "今日はカフェに行きました"),
    (6.0, 8.2, "ケーキがすごく美味しい"),
    (8.2, 10.5, "また来たいと思います！"),
]


@dataclass
class Settings:
    workdir: Path
    url: str = ""
    demo: bool = False
    watermark: bool = True
    audio_mode: str = "mix"
    original_gain: float = 0.35
    blur_original: bool = True
    crf: int = 20
    preset: str = "medium"
    whisper_size: str = "small"
    whisper_compute: str = "int8"
    translator: str = "marian"
    piper_voice: str = "en_US-lessac-medium"
    output_name: str = ""
    demo_path: str = "assets/demo/sample.mp4"
    use_cache: bool = True
    results_dir: Path = Path("results")
    fonts_dir: Path | None = None
    overlay_plan: str = ""

    @classmethod
    def from_env(cls, workdir: Path) -> "Settings":
        def env(name: str) -> str:
            return os.environ.get(f"INPUT_{name}", os.environ.get(name, DEFAULTS.get(name, "")))

        results = Path(env("RESULTS_DIR") or "results")
        fonts = Path(env("FONT_DIR")) if env("FONT_DIR") else None
        return cls(
            workdir=workdir,
            url=env("VIDEO_URL").strip(),
            demo=(env("DEMO_VIDEO") or "0").lower() in {"1", "true", "yes", "on"},
            watermark=(env("WATERMARK") or "1").lower() in {"1", "true", "yes", "on"},
            audio_mode=(env("AUDIO_MODE") or "mix").lower(),
            original_gain=float(env("ORIGINAL_GAIN") or 0.35),
            blur_original=(env("BLUR_ORIGINAL") or "1").lower() in {"1", "true", "yes", "on"},
            crf=int(env("CRF") or 20),
            preset=env("PRESET") or "medium",
            whisper_size=env("WHISPER_SIZE") or "small",
            whisper_compute=env("WHISPER_COMPUTE_TYPE") or "int8",
            translator=env("TRANSLATOR") or "marian",
            piper_voice=env("PIPER_VOICE") or "en_US-lessac-medium",
            output_name=env("OUTPUT_NAME") or "",
            use_cache=(env("USE_CACHE") or "1").lower() in {"1", "true", "yes", "on"},
            results_dir=results,
            fonts_dir=fonts,
            overlay_plan=env("OVERLAY_PLAN"),
        )


@dataclass
class PipelineResult:
    output: Path
    srt: Path | None
    ass: Path | None
    report: QualityReport
    metadata: dict = field(default_factory=dict)


class Pipeline:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.work = settings.workdir
        self.work.mkdir(parents=True, exist_ok=True)
        self.ffmpeg = find_ffmpeg()
        self.report = QualityReport()
        self.meta: dict = {"steps": []}

    # -- helpers ---------------------------------------------------------
    def step(self, name: str, **fields) -> float:
        LOG.info("=== %s ===", name)
        entry = {"step": name, "at": time.strftime("%H:%M:%S"), **fields}
        self.meta["steps"].append(entry)
        return time.time()

    def _prepare_models(self) -> dict:
        started = self.step("Download model weights")
        models_dir = self.work / "models"
        ocr_models = ensure_ocr_models(models_dir)
        whisper = ensure_whisper_weights(models_dir, self.settings.whisper_size)
        translator_dir = ensure_translation_model(models_dir, self.settings.translator)
        tts_model, tts_config = ensure_piper_voice(self.settings.piper_voice, models_dir / "piper")
        fonts = ensure_fonts(self.work / "fonts")
        self.meta["steps"][-1]["seconds"] = round(time.time() - started, 1)
        return {
            "ocr": ocr_models,
            "whisper": whisper,
            "translator": translator_dir,
            "tts_model": tts_model,
            "tts_config": tts_config,
            "fonts": fonts,
        }

    # -- main ------------------------------------------------------------
    def run(self) -> PipelineResult:
        settings = self.settings
        start = time.time()
        models = self._prepare_models()

        # 1) Download ----------------------------------------------------
        started = self.step("Download source video")
        preset = os.environ.get("INPUT_VIDEO_FILE") or os.environ.get("VIDEO_FILE") or ""
        if settings.demo:
            source_path = Path(settings.demo_path or "assets/demo/sample.mp4")
            if not source_path.exists():
                raise PipelineError(
                    "Demo mode was requested but assets/demo/sample.mp4 is missing"
                )
            title, duration, webpage, video_path = "demo", 0.0, "local", source_path
        elif preset and Path(preset).exists():
            LOG.info("Using pre-fetched source video: %s", preset)
            video_path = Path(preset)
            meta_file = video_path.with_suffix(".meta.json")
            title = video_path.stem
            if meta_file.exists():
                try:
                    title = json.loads(meta_file.read_text(encoding="utf-8")).get("title") or title
                except (OSError, json.JSONDecodeError):
                    pass
            title, duration, webpage = title or "rednote-video", 0.0, settings.url or "local"
        else:
            if not settings.url:
                raise PipelineError("INPUT_VIDEO_URL is empty - paste a RedNote video URL")
            source = fetch_video(settings.url, self.work, self.ffmpeg)
            title, duration, webpage, video_path = (
                source.title,
                source.duration,
                source.webpage_url,
                source.path,
            )
        info = probe_media(self.ffmpeg, Path(video_path))
        if info.duration <= 0:
            info.duration = duration
        if not info.width or not info.height:
            raise PipelineError("Could not read the video dimensions")
        self.meta.update(
            {
                "title": title,
                "source_url": settings.url or webpage,
                "source_duration": round(info.duration, 2),
                "source_resolution": f"{info.width}x{info.height}",
                "fps": round(info.fps, 2),
            }
        )
        self.meta["steps"][-1]["seconds"] = round(time.time() - started, 1)
        LOG.info("Source: %s (%dx%d, %.1fs)", title[:80], info.width, info.height, info.duration)

        # 2) OCR the burned-in Japanese captions -------------------------
        started = self.step("Detect Japanese captions (OCR)")
        ocr = detect_subtitles(
            self.ffmpeg,
            Path(video_path),
            info,
            self.work,
            models_dir=self.work / "models",
        )
        events = ocr.events
        region = ocr.region
        self.meta["ocr"] = ocr.stats
        self.meta["ocr"]["region"] = region.as_dict() if region else None

        # An overlay plan from the browser extension overrides the auto-detected
        # band and caption placement, so the download matches the live preview.
        plan = None
        if settings.overlay_plan:
            try:
                plan = load_overlay_plan(settings.overlay_plan)
            except OverlayPlanError as exc:
                raise PipelineError(f"Overlay plan is invalid: {exc}") from exc
            planned = plan.region(info.width, info.height)
            if planned is not None:
                region = planned
                self.meta["ocr"]["region"] = region.as_dict()
                self.meta["ocr"]["region_source"] = "overlay-plan"
                LOG.info(
                    "Using overlay plan band %dx%d+%d+%d (sigma %.1f)",
                    region.w,
                    region.h,
                    region.x,
                    region.y,
                    plan.blur_sigma(info.height),
                )
            self.meta["overlay_plan"] = {
                "version": plan.version,
                "zones": len(plan.zones),
                "captions": plan.captions.enabled,
                "burn_blur": plan.burn_blur,
                "burn_captions": plan.burn_captions,
                "source": plan.source.get("url") or "",
                "transcript_chars": len(plan.transcript),
            }
        check_region(region, events, self.report)
        self.meta["steps"][-1]["seconds"] = round(time.time() - started, 1)

        # 3) Translate the captions --------------------------------------
        translator: Translator = build_translator(self.work, models["translator"], settings.translator)
        started = self.step("Translate Japanese captions", engine=translator.name)
        texted = [event for event in events if event.text]
        if texted:
            english = translator.translate([event.text for event in texted])
            for event, translation in zip(texted, english):
                event.translations = caption_mod.split_sentences(translation) or (
                    [translation] if translation else []
                )
        check_caption_translation(events, self.report)
        self.meta["steps"][-1]["seconds"] = round(time.time() - started, 1)

        # 4) Speech recognition ------------------------------------------
        started = self.step("Transcribe Japanese speech (Whisper)")
        transcript = run_transcription(
            self.ffmpeg,
            Path(video_path),
            self.work,
            models["whisper"],
            info=info,
            compute_type=settings.whisper_compute,
        )
        if settings.demo and not transcript.segments:
            from .transcribe import SpeechSegment

            LOG.info(
                "Demo clip: ASR found no words in the synthetic tone track - "
                "using the canned demo transcript so the voice-over path runs"
            )
            transcript.segments = [
                SpeechSegment(start=a, end=b, text=t) for a, b, t in DEMO_TRANSCRIPT
            ]
            transcript.speech_windows = [(a, b) for a, b, _ in DEMO_TRANSCRIPT]
            transcript.stats["demo_fallback"] = True
        self.meta["asr"] = transcript.stats
        self.meta["steps"][-1]["seconds"] = round(time.time() - started, 1)

        # 5) Translate the speech ----------------------------------------
        started = self.step("Translate speech", engine=translator.name)
        if transcript.segments:
            english_speech = translator.translate([seg.text for seg in transcript.segments])
            for segment, translation in zip(transcript.segments, english_speech):
                segment.translation = translation
        check_speech_translation(transcript.segments, self.report)
        self.meta["steps"][-1]["seconds"] = round(time.time() - started, 1)

        # 6) Voice-over ---------------------------------------------------
        started = self.step("Synthesise English voice-over (Piper)")
        voice_path: Path | None = None
        clips = []
        sync_rows: list[dict] = []
        try:
            engine = PiperEngine(models["tts_model"], models["tts_config"])
            items = [
                (seg.start, seg.end, seg.translation)
                for seg in transcript.segments
                if seg.translation.strip()
            ]
            raw_clips = synthesize_segments(engine, items, self.work / "voice" / "raw")
            raw_clips = resample_clips(raw_clips, engine.rate, 48000, self.work / "voice" / "48k")
            clips = stretch_to_fit(raw_clips, transcript.speech_windows, self.work / "voice" / "fit")
            if clips:
                voice_path = build_voiceover(clips, info.duration, self.work / "voice" / "voiceover.wav")
        except Exception as exc:  # noqa: BLE001 - voice-over is best effort
            LOG.error("Voice-over failed: %s", str(exc)[:300])
            self.report.add("voiceover", False, f"Voice-over failed: {str(exc)[:160]}")
        check_lip_sync(transcript.segments, clips, self.report)
        for index, clip in enumerate(clips):
            source = int(getattr(clip, "source_start_ms", -1))
            placed = int(getattr(clip, "placed_start_ms", source))
            sync_rows.append(
                {
                    "index": index,
                    "text": clip.text[:120],
                    "source_start_ms": source,
                    "placed_start_ms": placed,
                    "delta_ms": placed - source,
                    "duration_ms": int(round(clip.duration * 1000)),
                    "trimmed_ms": int(getattr(clip, "trimmed_ms", 0)),
                }
            )
        if sync_rows:
            self.meta["voiceover_sync"] = {
                "lines": len(sync_rows),
                "worst_delta_ms": max(abs(r["delta_ms"]) for r in sync_rows),
                "trimmed_lines": sum(1 for r in sync_rows if r["trimmed_ms"]),
            }
        self.meta["steps"][-1]["seconds"] = round(time.time() - started, 1)

        # 7) English captions --------------------------------------------
        started = self.step("Build English subtitles")
        cues = caption_mod.group_for_caption(events, translator)
        if not cues and transcript.segments:
            LOG.info("No picture captions to show - using the spoken transcript as captions")
            cues = caption_mod.transcript_blocks(
                [seg.translation for seg in transcript.segments], info.duration
            )
        check_captions_present(cues, self.report)
        style = compute_style(info, region.y if region else None, plan=plan)
        out_dir = self.work / "output"
        ass_path = write_ass(cues, style, info, out_dir / "english.ass")
        srt_path = write_srt(cues, out_dir / "english.srt")
        sync_path = out_dir / "voiceover_sync.json"
        if sync_rows:
            write_json(sync_path, sync_rows)
        self.meta["captions"] = {
            "cues": len(cues),
            "font_size": style.font_size,
            "margin_v": style.margin_v,
            "alignment": style.alignment,
            "from_plan": plan is not None and plan.captions.enabled,
            "above_caption_region": bool(region),
        }
        self.meta["steps"][-1]["seconds"] = round(time.time() - started, 1)

        # 8) Render -------------------------------------------------------
        started = self.step("Render final video (FFmpeg)")
        fonts_dir = models["fonts"] if Path(models["fonts"]).exists() else None
        if settings.fonts_dir:
            fonts_dir = settings.fonts_dir
        elif fonts_dir is None and Path("assets/fonts").is_dir():
            fonts_dir = Path("assets/fonts")
        final = out_dir / "translated.mp4"
        render_video(
            self.ffmpeg,
            Path(video_path),
            final,
            info,
            subtitles=ass_path if (plan is None or plan.burn_captions) else None,
            fonts_dir=fonts_dir,
            region=region if settings.blur_original else None,
            events=events if settings.blur_original else [],
            voice_path=voice_path,
            audio_mode=plan.audio_mode if plan else settings.audio_mode,
            blur_caption_band=settings.blur_original and region is not None,
            blur_sigma=plan.blur_sigma(info.height) if plan else None,
            crf=plan.crf if plan else settings.crf,
            preset=plan.preset if plan else settings.preset,
        )
        verify_output(self.ffmpeg, final)
        out_info = probe_media(self.ffmpeg, final)
        check_output(out_info, self.report)
        self.meta["steps"][-1]["seconds"] = round(time.time() - started, 1)

        # 9) Publish artefacts -------------------------------------------
        self.meta["output"] = {
            "duration": round(out_info.duration or info.duration, 2),
            "resolution": f"{out_info.width}x{out_info.height}",
            "size_mb": round(final.stat().st_size / (1 << 20), 2),
        }
        result = self._publish(final, srt_path, ass_path, title, transcript, events)
        self.meta["elapsed_seconds"] = round(time.time() - start, 1)
        timeline_preview(events, clips, self.work / "output" / "timeline.md")
        write_json(self.work / "output" / "run.json", self.meta)
        write_report(self.report, self.work / "output" / "quality-report.md")
        return result

    def _publish(self, final: Path, srt: Path, ass: Path, title: str, transcript, events) -> PipelineResult:
        settings = self.settings
        target_dir = settings.results_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        base = settings.output_name.strip()
        if not base:
            base = sanitise_filename(title) + "-en"
        if not base.endswith("-en"):
            base = base if base.endswith("-en") else base
        video = target_dir / f"{base}.mp4"
        shutil.copy2(final, video)
        srt_out = target_dir / f"{base}.en.srt"
        shutil.copy2(srt, srt_out)
        ass_out = target_dir / f"{base}.en.ass"
        shutil.copy2(ass, ass_out)
        transcript_out = target_dir / f"{base}.transcript.json"
        write_json(
            transcript_out,
            {
                "source": self.meta.get("source_url"),
                "title": title,
                "asr": [seg.as_dict() for seg in transcript.segments],
                "captions": [event.as_dict() for event in events],
            },
        )
        sync_src = self.work / "output" / "voiceover_sync.json"
        if sync_src.exists():
            shutil.copy2(sync_src, target_dir / f"{base}.sync.json")
        # Machines (and people) reading the job summary get the metadata too.
        write_json(target_dir / "metadata.json", self.meta)
        summary_path = Path(os.environ.get("GITHUB_STEP_SUMMARY", ""))
        if summary_path.parent.exists():
            write_summary(summary_path, self.meta, self.report, video.name)
        LOG.info("Deliverables written to %s", target_dir)
        return PipelineResult(output=video, srt=srt_out, ass=ass_out, report=self.report, metadata=self.meta)


def write_summary(path: Path, meta: dict, report: QualityReport, output_name: str) -> None:
    lines = [
        "## RedNote video translated to English",
        "",
        f"- **Source**: {meta.get('title', '')}",
        f"- **URL**: {meta.get('source_url', '')}",
        f"- **Video**: `{output_name}` "
        f"({meta.get('output', {}).get('resolution', '?')}, "
        f"{meta.get('output', {}).get('duration', '?')}s, "
        f"{meta.get('output', {}).get('size_mb', '?')} MB)",
        f"- **Picture captions**: {meta.get('captions', {}).get('cues', 0)} English cues",
        f"- **Speech segments**: {meta.get('asr', {}).get('segments', 0)}",
        f"- **Quality**: {'OK' if report.ok else 'with warnings'}",
        "",
        "| step | seconds |",
        "|---|---|",
    ]
    for step in meta.get("steps", []):
        lines.append(f"| {step['step']} | {step.get('seconds', '')} |")
    lines += ["", "| check | result | detail |", "|---|---|---|"]
    for check in report.checks:
        lines.append(f"| {check['name']} | {'PASS' if check['ok'] else 'WARN'} | {check['detail']} |")
    if report.warnings:
        lines += ["", "### Warnings"] + [f"- {w}" for w in report.warnings]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Translate a RedNote video into English")
    parser.add_argument("--url", dest="url", help="RedNote / Xiaohongshu video URL")
    parser.add_argument("--demo", action="store_true", help="Use the bundled demo clip")
    parser.add_argument("--workdir", default="work")
    parser.add_argument("--results", default=None)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    if args.url:
        os.environ["INPUT_VIDEO_URL"] = args.url
    if args.demo:
        os.environ["INPUT_DEMO_VIDEO"] = "1"
    if args.results:
        os.environ["INPUT_RESULTS_DIR"] = args.results

    settings = Settings.from_env(Path(args.workdir))
    try:
        result = Pipeline(settings).run()
    except PipelineError as exc:
        LOG.error("Pipeline stopped: %s", exc)
        return 2
    LOG.info("Done: %s", result.output)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
