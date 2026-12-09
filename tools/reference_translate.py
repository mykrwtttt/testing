#!/usr/bin/env python3
"""Use Hadi990op/rednote-translate's transcription and translation in CI.

The source app is checked out separately at the pinned revision by the workflow.
The finished MP4 has a selectable English subtitle track and original audio.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path


def srt_time(seconds):
    millis = round(max(0, seconds) * 1000)
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    secs, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def write_srt(segments, path, field):
    with path.open("w", encoding="utf-8") as out:
        for i, seg in enumerate(segments, 1):
            text = " ".join(seg[field].split())
            out.write(f"{i}\n{srt_time(seg['start'])} --> {srt_time(seg['end'])}\n{text}\n\n")


def log(step, message, progress):
    print(f"[{step}] {message}", flush=True)


def run(video, output, model):
    import web_app as reference

    output.mkdir(parents=True, exist_ok=True)
    transcript = reference.transcribe_video(str(video), model, log)
    segments = transcript.get("segments", [])
    if not segments:
        raise RuntimeError("Whisper detected no speech; no translated video can be produced")
    (output / "chinese-transcript.json").write_text(
        json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_srt(segments, output / "chinese.srt", "text")
    # Translate individually for exact alignment with Whisper's timestamps.
    for index, segment in enumerate(segments):
        for attempt in range(3):
            try:
                translated = reference.translate_text(segment["text"], "en")
                if not translated or not translated.strip():
                    raise ValueError("empty translation")
                segment["translated"] = translated.strip()
                break
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(2 ** (attempt + 1))
        if (index + 1) % 25 == 0 or index + 1 == len(segments):
            print(f"[translate] {index + 1}/{len(segments)} segments", flush=True)
            (output / "translation-progress.json").write_text(
                json.dumps(segments[:index + 1], ensure_ascii=False, indent=2), encoding="utf-8"
            )
    write_srt(segments, output / "english.srt", "translated")
    (output / "translation-progress.json").replace(output / "english-segments.json")
    # Do not use -shortest: the subtitle track can end before the actual video.
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-i", str(video), "-i", str(output / "english.srt"),
        "-map", "0:v:0", "-map", "0:a?", "-map", "1:0", "-c:v", "copy", "-c:a", "copy",
        "-c:s", "mov_text", "-metadata:s:s:0", "language=eng", "-disposition:s:0", "default",
        "-movflags", "+faststart", str(output / "translated-english.mp4"),
    ], check=True)
    print("[complete] English subtitles and subtitled video ready", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", default="base")
    args = parser.parse_args()
    run(args.video, args.output, args.model)


if __name__ == "__main__":
    main()
