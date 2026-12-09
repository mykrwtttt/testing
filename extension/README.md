# RedNote Lens

A Chrome extension (Manifest V3) that puts the controls from this repo on top of
any video **while it is playing**:

- **Blur** the burned-in Japanese captions with one or more draggable bands —
  choose where, how strong, how soft the edge is, how much to dim.
- **Place** English captions anywhere, at any size, with the colours, outline
  and background you want; drag them directly on the video.
- **Feed** those captions from live OCR of the frame (through the local bridge),
  from an SRT/VTT file (including the `.en.srt` this repo already produces), or
  from text you type.
- **Render** the exact same layout into a finished MP4 (blur + captions +
  voice-over) through the repo's pipeline — one click when the bridge is
  running, or by pasting the exported plan into GitHub Actions.

Everything is real-time and local. No accounts, no API keys, no uploads.

---

## Install

1. Open `chrome://extensions` and turn on **Developer mode**.
2. **Load unpacked** → select this `extension/` folder.
3. Open any page with a video (RedNote, Xiaohongshu, YouTube, a local file…).
   The overlay attaches automatically; press <kbd>Alt</kbd>+<kbd>P</kbd>.

The CI self-test packages the same folder as
`rednote-lens-extension.zip` (see the workflow artifact) if you prefer to
download it.

**Try before installing:** open `extension/demo/index.html` in a browser served
from the repo root
(`python3 -m http.server 8000`, then
<http://localhost:8000/extension/demo/>). The demo runs the *same* overlay,
panel and engine files, on a synthetic clip with Japanese captions.

---

## The panel

| Tab | What you can set |
|---|---|
| **Blur** | enable, multiple bands, strength (0–60 px), soft edge, dim, opacity, rectangle/ellipse, add/delete, auto-find band via OCR |
| **Captions** | source (live OCR / subtitles / manual), 3×3 anchor, horizontal/vertical/width, text size, outline, box opacity, radius, chars per line, colours, alignment, translate, uppercase, show source, badge, SRT/VTT paste & file load, translate subtitles |
| **Live** | bridge URL, connect, scan rate (0.3–4 Hz), OCR area (band or full frame), crop padding, auto-translate, auto-hide, test frame with preview, metrics and log |
| **Export** | quality/speed/audio, burn blur/captions, save plan JSON, render with the bridge (progress + MP4 download), copyable CLI command |

Direct manipulation: <kbd>Alt</kbd>+<kbd>E</kbd> shows handles on the bands and
the caption box. Drag to move, corners/edges to resize, <kbd>Alt</kbd>+arrows to
nudge (hold <kbd>Shift</kbd> for 2% steps, <kbd>Alt</kbd> while dragging for
fine control). Double-click a band to jump to its sliders.

### Keyboard

| Shortcut | Action |
|---|---|
| <kbd>Alt</kbd>+<kbd>P</kbd> | open/close panel |
| <kbd>Alt</kbd>+<kbd>E</kbd> | edit mode |
| <kbd>Alt</kbd>+<kbd>B</kbd> | blur on/off |
| <kbd>Alt</kbd>+<kbd>C</kbd> | captions on/off |
| <kbd>Alt</kbd>+<kbd>L</kbd> | connect bridge + live tab |
| <kbd>Esc</kbd> | leave edit mode |

Browser-level commands (<kbd>Alt</kbd>+<kbd>Shift</kbd>+P/E/B/C) work even
when the page has focus traps; they are registered in `manifest.json`.

---

## The vision bridge (live OCR + rendering)

Blur and subtitles work entirely in the browser. Reading the Japanese *out of
the pixels* needs the OCR/translation models from this repository, so the
extension talks to a local HTTP server:

```bash
pip install -r requirements.txt         # once
PYTHONPATH=src python -m rednote_translator serve
# RedNote Lens bridge ready: http://127.0.0.1:8765
```

Defaults: `--host 127.0.0.1 --port 8765 --workdir work`; models are loaded on
the first frame, so the first OCR request is the slow one (a few seconds).

Options worth knowing:

```bash
# no models, useful for UI work
python -m rednote_translator serve --stub

# protect the port with a token (header X-RNL-Token or ?token=)
RNL_BRIDGE_TOKEN=secret python -m rednote_translator serve
```

The bridge is a **local tool**: it binds to loopback by default and executes
`yt-dlp`/FFmpeg for exports. It sends `Access-Control-Allow-Origin: *` because a
content script's origin is `chrome-extension://…` and cannot be listed ahead of
time; the token is the real access control. Do not expose it to a network you do
not trust.

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | capabilities, engine, translator, job count |
| POST | `/ocr` | `{image: dataURL, translate, source, target}` → text + translation + confidence |
| POST | `/detect` | full frame → normalised caption band |
| POST | `/translate` | `{texts: [...], source, target}` → translations |
| POST | `/export` | overlay plan → background render job (`202`) |
| GET | `/export/<id>` | state, stage, progress, log tail, output name |
| GET | `/export/<id>/file/<name>` | download the rendered MP4/SRT/ASS |
| DELETE | `/export/<id>` | cancel |

Successful OCR of a cropped band returns in roughly 150–400 ms on a modern
laptop (PP-OCR detector + Tesseract `jpn`), which is why the default scan rate
is 1.2 Hz — captions change far slower than that.

---

## How it works

**Geometry is normalised.** Bands and the caption box are stored as fractions
of the *displayed picture*, never pixels. `RNL.geometry.videoContentRect()`
accounts for `object-fit: contain/cover/fill/none`, letterboxing and fullscreen,
so a layout made on a laptop lines up on a desktop. That same normalised form
is what the renderer consumes, which is why the exported MP4 matches the
preview.

**Blur is a real-time backdrop filter.** Each band is a `backdrop-filter:
blur()` element clipped to the band, with a mask gradient for the soft edge and
an optional dim layer — the video outside the band is untouched, no re-encode,
no canvas per frame. Editing handles are the same element, switched to
`pointer-events: auto`.

**The overlay lives in a shadow root.** Page CSS cannot leak in, and the
overlay cannot break the page. It is re-parented into the fullscreen element on
`fullscreenchange`, and hidden in Picture-in-Picture (where it cannot be drawn).

**One engine, three sources.** `RNL.createEngine()` owns the caption clock: it
follows `video.currentTime` for cue files, polls the bridge for live OCR, or
shows manual text. The extension and the demo page instantiate this same
object, so the demo is a faithful preview rather than a mock.

**The plan is the contract.** `Save plan` writes
`rednote-lens/overlay-plan` JSON (see
`tests/fixtures/overlay-plan.example.json`). The Python side validates it
(`rednote_translator/overlay_plan.py`), converts the union band to even pixel
coordinates, maps the caption box to ASS alignment/margins/colours, maps the
CSS blur radius to an FFmpeg `gblur` sigma, and feeds it to the existing
pipeline:

```bash
python -m rednote_translator run --url "<page url>" --overlay-plan plan.json
```

The same base64 blob can be pasted into the GitHub Actions workflow input
`overlay_plan_b64`, so you can render without running anything locally.

---

## Files

```
manifest.json              MV3 manifest (content scripts, commands, icons)
src/core/geometry.js       normalised rects, object-fit-aware video geometry, drag maths
src/core/cues.js           SRT/VTT parsing, cue lookup, wrapping, hold-to-avoid-flicker
src/core/settings.js       defaults, validation/clamping, per-site merge, plan export
src/core/bridge.js         bridge HTTP client + frame capture (crop, JPEG, taint handling)
src/core/translate.js      bridge → Chrome on-device Translator → source text, with cache
src/core/engine.js         the caption clock: manual / cues / live OCR + actions
src/overlay/overlay.js     shadow-DOM overlay, bands, caption box, direct manipulation
src/overlay/panel.js       the control panel (tabs, sliders, lists, job status)
src/overlay/styles.js      all CSS as a string (same source for extension and demo)
src/content/main.js        video discovery, per-site storage, shortcuts, export polling
src/popup/*                toolbar popup
src/background.js          commands, badge, onboarding
demo/                      self-contained demo page (uses the same src/ files)
icons/                     generated by tools/make_extension_icons.py
```

## Permissions

| Permission | Why |
|---|---|
| `storage` | per-site layout and preferences |
| `activeTab`, `tabs` | open the panel / show the badge on the current tab only |
| `host_permissions: 127.0.0.1, localhost` | talk to the local bridge |
| content script `<all_urls>` | "any video" is the point; nothing is sent anywhere unless you start the bridge |

The extension never makes a network request on its own: the only fetch targets
are the bridge URL you configure.

## Tests

```bash
npm ci
npm test                  # 50 tests: core logic + jsdom DOM/engine + demo page
python -m pytest tests -q # pipeline, overlay-plan contract, bridge HTTP surface
```

The JS suite covers rect maths, `object-fit` geometry, SRT/VTT edge cases,
settings clamping, bridge client errors/retries, frame cropping, translation
caching, the panel and drag interactions, and loads `demo/index.html` end to end
in jsdom. The Python suite checks the bridge endpoints (including CORS, tokens,
job lifecycle, path traversal) and that a plan rendered by the pipeline produces
the expected ASS style, margins and blur sigma.

## Troubleshooting

**“This video blocks frame capture.”** The video is fetched from another origin
without CORS, so the direct canvas is tainted. RedNote Lens then retries through
the player's own `captureStream()` (that is the *“using the player stream”* log
line) and live OCR normally keeps working. If both paths are refused, use a
subtitle file instead (or the export path, which downloads the video
server-side).

**Blur band looks offset.** The page may be scaling the video with CSS
transforms we cannot measure. Switch the video to `object-fit: contain` (or use
the demo's “contain” check) and nudge the band; the preview is WYSIWYG for the
render.

**Bridge offline.** Check `curl http://127.0.0.1:8765/health`. If the port is
taken, start with `--port 8766` and update *Live → Bridge URL*. If you set a
token, paste the same value into *Bridge token* in the popup (stored per site,
sent as `X-RNL-Token`).

**Live captions lag or miss.** Increase *Live → Scan rate* modestly, keep
*OCR area* on **Blur band** (much cheaper than the whole frame), and make sure
the band actually covers the captions — the band is what gets OCR'd.

**Nothing appears on a site.** Some players render into their own closed shadow
root or an `<iframe>`; the content script only attaches to `<video>` elements in
the top frame. Press <kbd>Alt</kbd>+<kbd>P</kbd> once the video is playing.

## Limits

- Chrome/Edge only (MV3, `backdrop-filter`, shadow DOM).
- Live OCR is per-frame; it cannot be frame-accurate the way the offline ASR
  path is. It is meant to make a video *watchable now*, not to replace the
  burned-in export.
- Multi-band blur is applied as the **union** band when rendering an MP4; the
  live overlay honours each band's own radius/feather.
- OCR quality depends on the recogniser available to the bridge (Tesseract
  `jpn` by default; `--ocr-backend manga` helps with stylised fonts).
