# RedNote Video Translator

Paste a RedNote / Xiaohongshu (小红书) video URL into GitHub Actions and get back
an English version of that video: the burned-in Japanese captions are blurred,
accurate English captions are placed just above them, the spoken Japanese is
transcribed, translated, and re-voiced with a natural English neural voice over
the original background music.

**100% free, 100% GitHub Actions.** No paid APIs, no API keys, no subscriptions,
no external AI services, no manual editing. Every model runs on the runner's CPU
and is downloaded *during the run*.

There is also a **browser extension** that does the same job live while you
watch: draw the blur band anywhere, set its strength, drag the captions where
you want them, and — if you like it — render the finished MP4 with that exact
layout. See [`extension/README.md`](extension/README.md) or try the
[self-contained demo](extension/demo/index.html).

---

## Quick start

**Just give me the link.** Paste a RedNote / Xiaohongshu URL to your assistant
(or run the one-command helper) and collect the rendered video:

```bash
python3 tools/dispatch_run.py "https://www.xiaohongshu.com/explore/..."
# -> dispatches the workflow, waits, fetches the finished video + subtitles
python3 tools/dispatch_run.py --demo          # synthetic end-to-end proof
python3 tools/dispatch_run.py --fetch-only    # re-fetch the last delivery
```

Or drive it by hand:

1. Open **Actions → Translate RedNote video → Run workflow**.
2. Paste the video URL into **video_url** (either
   `https://www.rednote.com/discovery/item/...` or
   `https://www.xiaohongshu.com/explore/...`, share links from the app work too).
3. Leave the defaults and press **Run workflow**.
4. When the run finishes, download the **translated-video** artifact:
   `*-en.mp4` plus `*.en.srt`, `*.en.ass`, `*.sync.json` and `*.transcript.json`.

The first run downloads model weights (~1 GB, 5–10 min). Later runs restore them
from the Actions cache and only do the actual work.

## Real-time mode (browser extension)

```
extension/            Chrome MV3 extension: live blur + captions on any video
  demo/               demo page that runs the real overlay engine
src/rednote_translator/bridge.py      local HTTP bridge (OCR / translate / render)
src/rednote_translator/overlay_plan.py the layout contract shared with the extension
```

1. `chrome://extensions` → Developer mode → **Load unpacked** → `extension/`.
2. Open a video, press <kbd>Alt</kbd>+<kbd>P</kbd>. Drag the blur band, resize it,
   shape it, then place the caption box. Everything is saved per site.
3. For captions read from the video itself, start the bridge:

   ```bash
   pip install -r requirements.txt
   PYTHONPATH=src python -m rednote_translator serve
   ```

4. *Export → Save plan* writes `rednote-lens-plan.json`; either render it locally
   (`python -m rednote_translator run --url … --overlay-plan …`) or paste its
   base64 into the `overlay_plan_b64` workflow input.

The extension's overlay uses normalised coordinates and `object-fit`-aware
geometry, so the same layout survives resizing, fullscreen and letterboxing —
and it is the layout the renderer receives. Full details, endpoints and
troubleshooting: [`extension/README.md`](extension/README.md).

## What the pipeline does

| # | Step | Tool (all free / offline) |
|---|------|---------------------------|
| 1 | Download the video | `yt-dlp` (rewrites `rednote.com` → `xiaohongshu.com`), plus a built-in page scraper fallback |
| 2 | Sample frames, find the burned-in Japanese captions | RapidOCR **PP-OCRv4 detector** (ONNX Runtime, CPU) |
| 3 | Read the caption text (kana-accurate) | **Tesseract 5 `jpn`**, optional `manga-ocr`, optional PP-OCR Japanese |
| 4 | Locate the subtitle band and size the blur | union of caption boxes over time, padded + snapped to even pixels |
| 5 | Translate the captions | MarianMT `opus-mt-ja-en` (CTranslate2 int8 / PyTorch CPU) |
| 6 | Transcribe the spoken Japanese | faster-whisper (CTranslate2, `small` int8) + Silero VAD |
| 7 | Translate the speech | same MarianMT model |
| 8 | English voice over | **Piper** neural TTS (`en_US-lessac-medium`), length-adapted per line |
| 9 | Mix audio | original track ducked under the voice over via `sidechaincompress` |
| 10 | Render | FFmpeg `ass` + `gblur` + `overlay` + `amix`, single H.264/AAC pass |

The English captions are positioned **above** the blurred Japanese band: the
bottom margin is computed from the detected subtitle region, so the two never
overlap. The platform watermark (top of frame) is deliberately left untouched.

## Workflow inputs

| Input | Default | Notes |
|---|---|---|
| `video_url` | – | required, RedNote / Xiaohongshu URL |
| `ocr_backend` | `auto` | `auto` → Tesseract if present; `tess`, `manga`, `ppocr-ja`, `chinese` force one |
| `whisper_size` | `small` | `tiny`/`base`/`small`/`medium` (bigger = better, slower) |
| `translator` | `marian` | `marian` (neural) or `phrasebook` (tiny offline fallback) |
| `audio_mode` | `mix` | `mix` keeps the original softly ducked; `replace` keeps only a music bed |
| `original_gain` | `0.35` | original audio level in `mix` mode |
| `blur_original` | `true` | set `false` to leave the Japanese on screen |
| `watermark` | `true` | keep the source watermark visible |
| `crf` / `preset` | `20` / `medium` | x264 quality and speed |
| `output_name` | `<title>-en` | output file stem |
| `use_cache` | `true` | reuse cached models/transcript |
| `overlay_plan_b64` | – | optional base64 of a layout exported by the extension; overrides the detected band and caption placement |

### If RedNote refuses the download

Public notes are frequently rate-limited from datacenter IPs. Export a
`cookies.txt` from a logged-in browser, base64-encode it, and add it as the
repository secret **`XHS_COOKIES_B64`**. The workflow passes it to yt-dlp at run
time; it is never written to the repository. (This is a cookie, not an API key —
no AI service is involved.)

```bash
base64 -w0 cookies.txt   # paste the result as the secret value
```

## Outputs

* `results/<name>.mp4` – the translated video
* `results/<name>.en.srt`, `.en.ass` – soft subtitles (ASS carries the styling)
* `results/<name>.sync.json` – per-line voice-over sync table (source/placed ms)
* `results/<name>.transcript.json` – OCR captions + speech segments with timings
* `work/output/quality-report.md` – automated checks (translation coverage,
  leftover Japanese, voice-over timing, reading speed, resolution)
* `deliveries/latest.*` – the same deliverables committed to the run's branch,
  so API-only clients (or `tools/dispatch_run.py`) can fetch them over git
* The job summary shows the step timings, the quality report and a
  caption/voice-over timeline.

## Running locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
sudo apt-get install -y ffmpeg tesseract-ocr tesseract-ocr-jpn

export PYTHONPATH=src
python -m rednote_translator models --dir models          # download weights
python -m rednote_translator run --url "<video url>"       # full pipeline
python -m rednote_translator run --demo --workdir work     # synthetic self-test
python -m rednote_translator info --video clip.mp4         # inspect a file
python -m rednote_translator ocr  --video clip.mp4         # OCR only
python -m rednote_translator serve                         # bridge for the extension
python -m rednote_translator run --url "…" --overlay-plan plan.json
```

Tests: `python -m pytest tests -q` (93 tests, no models required) and
`npm ci && npm test` (50 JS tests: overlay engine, panel, demo page).

## How the hard parts work

**Live layout → final render.** The extension stores every band and caption
box as a fraction of the displayed picture and exports a
`rednote-lens/overlay-plan` JSON. `overlay_plan.py` validates it, unions the
enabled bands into an even-pixel region, converts the caption box into ASS
alignment/margins/colours and maps the CSS blur radius onto an FFmpeg `gblur`
sigma. The pipeline then uses that geometry instead of the OCR heuristic, so the
MP4 matches the preview.


**Caption region detection.** Captions are found by scoring every OCR box for
"Japanese-ness": kana/kanji ratio, width/height aspect (captions are wide),
glyph height relative to the frame, vertical position, and OCR confidence.
Top-of-frame watermarks and UI chrome are penalised. The region is the union of
the surviving boxes across the video, padded by a few percent and snapped to
even pixel coordinates. Blur is applied with `gblur` to a cropped copy of just
that band and then `overlay`ed back with a time-windowed `enable` expression, so
nothing outside the subtitle band is ever touched.

**OCR that reads kana.** PP-OCR's Chinese recogniser mangles kana (it reads
`今日はカフェ` as `今日力行`). The recogniser is therefore pluggable and defaults
to Tesseract 5's `jpn` model, which reads real captions exactly; `manga-ocr` is
available for stylised anime fonts. The PP-OCRv4 detector is still used to find
the boxes — only recognition changes.

**Voice-over timing (millisecond-exact).** Silero VAD gives exact speech
windows. Each translated line is synthesised separately, sped up (Piper
`length_scale` or `atempo`) when it would overrun its window, and placed at the
*exact* millisecond its source sentence started - timings are quantised to
whole milliseconds and converted to whole samples, so every line lands with
0 ms drift. If a line would run into the next one its tail is faded and trimmed
at the boundary; the next line is never pushed late. The per-line proof ships
as `*.sync.json` (source ms, placed ms, delta ms) and the quality gate fails
loudly on any drift. The original track is ducked under the voice with
`sidechaincompress` instead of being muted, so music and room tone survive.

## Repository layout

```
.github/workflows/translate.yml   the workflow you dispatch
.github/workflows/selftest.yml    unit tests + end-to-end run on a synthetic clip
src/rednote_translator/
  pipeline.py      orchestration + job summary
  download.py      RedNote resolution and download
  ocr.py           caption detection, region geometry, fine-grained pass
  ocr_backends.py  Tesseract / manga-ocr / PP-OCR Japanese recognisers
  models.py        model weight downloads
  transcribe.py    audio extraction, VAD, Whisper
  translate.py     MarianMT + phrasebook fallback
  tts.py           Piper synthesis and fitting
  audio.py         voice-over track assembly
  captions.py      cue building, reading-speed rules
  render.py        ASS/SRT, blur graph, audio graph, encode
  quality.py       automated output checks
  overlay_plan.py  validated layout exported by the browser extension
  bridge.py        local HTTP bridge (OCR / translate / render jobs)
extension/         Chrome MV3 extension: live blur + captions + export hand-off
tests-js/          Node tests for the overlay engine, panel and demo page
assets/fonts/      Inter (OFL) + IPAexGothic (IPA Font License)
tools/make_demo_clip.py        synthetic Japanese test clip generator
tools/make_extension_icons.py  reproducible toolbar icons
```

## Limitations

* CPU-only runners: a 1-minute 720p video takes roughly 8–15 minutes end to end.
* RedNote changes its web API regularly — keep `yt-dlp` current (the workflow
  installs the latest).
* OCR of very stylised caption fonts can still be imperfect; switch
  `ocr_backend` to `manga` for the most difficult videos.
* The extension is Chrome/Edge only (MV3 + `backdrop-filter`); live OCR is a
  ~1 Hz view of the captions, not frame-accurate — use the offline render for
  the final result.
* Please respect the original creators' rights when re-publishing translations.
