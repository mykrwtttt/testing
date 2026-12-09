import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { loadLens, fakeVideo, fakeCanvasFactory, json } from './helpers.mjs';

/* ------------------------------------------------------------- geometry */
test('toRect clamps a rect inside the frame and keeps a minimum size', () => {
  const { RNL } = loadLens();
  const rect = RNL.geometry.toRect({ x: -0.5, y: 0.95, w: 2, h: 0 });
  assert.equal(rect.x, 0);
  assert.equal(rect.w, 1);
  assert.equal(rect.h, 0.02);
  assert.ok(rect.y <= 0.98);
  assert.ok(rect.y + rect.h <= 1.0000001);
});

test('videoContentRect handles letterboxed "contain" video', () => {
  const { RNL, sandbox } = loadLens([], {
    getComputedStyle: () => ({ objectFit: 'contain' })
  });
  // A 9:16 picture inside a 1000x1000 box leaves bars left/right.
  const video = fakeVideo({ width: 1000, height: 1000, natural: { width: 720, height: 1280 } });
  const content = RNL.geometry.videoContentRect(video);
  assert.equal(Math.round(content.height), 1000);
  assert.equal(Math.round(content.width), 563);
  assert.ok(content.left > 200);
  assert.equal(content.letterboxed, true);
  assert.ok(sandbox);
});

test('videoContentRect handles "cover" (picture larger than the element)', () => {
  const { RNL } = loadLens([], { getComputedStyle: () => ({ objectFit: 'cover' }) });
  const video = fakeVideo({ width: 400, height: 400, natural: { width: 720, height: 1280 } });
  const content = RNL.geometry.videoContentRect(video);
  // 9:16 source in a square box: cover scales to the narrower side, so the
  // picture is taller than the box and is cropped top/bottom.
  assert.equal(Math.round(content.width), 400);
  assert.ok(content.height > 400, 'cover crops: the picture is taller than the box');
  assert.ok(content.top < 0);
});

test('normalised <-> pixel conversion round-trips', () => {
  const { RNL } = loadLens();
  const content = { left: 10, top: 20, width: 720, height: 1280 };
  const rect = { x: 0.1, y: 0.75, w: 0.8, h: 0.12 };
  const px = RNL.geometry.rectToPixels(rect, content);
  const back = RNL.geometry.pixelsToRect(px, content);
  assert.ok(Math.abs(back.x - rect.x) < 1e-9);
  assert.ok(Math.abs(back.y - rect.y) < 1e-9);
  assert.ok(Math.abs(back.w - rect.w) < 1e-9);
  assert.ok(Math.abs(back.h - rect.h) < 1e-9);
});

test('applyDrag moves and resizes without leaving the frame', () => {
  const { RNL } = loadLens();
  const geo = RNL.geometry;
  const start = { x: 0.2, y: 0.2, w: 0.4, h: 0.2 };
  const moved = geo.applyDrag(start, { x: 0.9, y: -0.9 }, 'move');
  assert.equal(moved.x, 0.6);
  assert.equal(moved.y, 0);
  assert.equal(moved.w, 0.4);

  const resized = geo.applyDrag(start, { x: 0.1, y: 0.05 }, 'se');
  assert.equal(+resized.w.toFixed(3), 0.5);
  assert.equal(+resized.h.toFixed(3), 0.25);
  assert.equal(resized.x, 0.2);

  const shrink = geo.applyDrag(start, { x: -5, y: -5 }, 'se');
  assert.ok(shrink.w >= 0.03);
  assert.ok(shrink.h >= 0.02);
});

test('unionRects and padRect cover every zone', () => {
  const { RNL } = loadLens();
  const union = RNL.geometry.unionRects([
    { x: 0.1, y: 0.7, w: 0.3, h: 0.1 },
    { x: 0.5, y: 0.75, w: 0.4, h: 0.1 }
  ]);
  assert.equal(union.x, 0.1);
  assert.equal(union.w, 0.8);
  assert.equal(union.y, 0.7);
  assert.equal(+union.h.toFixed(3), 0.15);

  const padded = RNL.geometry.padRect({ x: 0.1, y: 0.1, w: 0.2, h: 0.2 }, 0.05, 0.02);
  assert.equal(+padded.x.toFixed(2), 0.05);
  assert.equal(+padded.y.toFixed(2), 0.08);
  assert.equal(+padded.w.toFixed(2), 0.3);
});

/* ----------------------------------------------------------------- cues */
test('parseSrt tolerates BOM, CRLF, missing counters and tags', () => {
  const { RNL } = loadLens();
  const srt =
    '\uFEFF1\r\n00:00:01,000 --> 00:00:03,500\r\n<i>こんにちは</i>\r\n\r\n' +
    '00:00:04,000 --> 00:00:06,000\r\n今日はカフェに行きました\r\n二行目\r\n';
  const cues = RNL.cues.parseSrt(srt);
  assert.equal(cues.length, 2);
  assert.equal(cues[0].start, 1);
  assert.equal(cues[0].end, 3.5);
  assert.equal(cues[0].text, 'こんにちは');
  assert.equal(cues[1].text.split('\n').length, 2);
});

test('parseVtt ignores the header, cue settings and inline timings', () => {
  const { RNL } = loadLens();
  const vtt = [
    'WEBVTT - demo',
    '',
    'NOTE this is a comment',
    '',
    'intro',
    '00:01.000 --> 00:04.250 align:middle line:80%',
    '<c.yellow>Hello</c> <00:02.000>world',
    '',
    '00:05.000 --> 00:06.000',
    'Second line'
  ].join('\n');
  const cues = RNL.cues.parseVtt(vtt);
  assert.equal(cues.length, 2);
  assert.equal(cues[0].start, 1);
  assert.equal(cues[0].end, 4.25);
  assert.equal(cues[0].text, 'Hello world');
  assert.equal(cues[1].text, 'Second line');
});

test('parseSubtitles auto-detects the format and sorts cues', () => {
  const { RNL } = loadLens();
  const srt = '2\n00:00:05,000 --> 00:00:06,000\nB\n\n1\n00:00:01,000 --> 00:00:02,000\nA\n';
  const cues = RNL.cues.parseSubtitles(srt);
  assert.deepEqual(json(cues.map((c) => c.text)), ['A', 'B']);
});

test('cueAt finds the active cue at exact boundaries', () => {
  const { RNL } = loadLens();
  const cues = [
    { start: 0, end: 2, text: 'a' },
    { start: 2, end: 4, text: 'b' }
  ];
  assert.equal(RNL.cues.cueAt(cues, 0).text, 'a');
  assert.equal(RNL.cues.cueAt(cues, 1.999).text, 'a');
  assert.equal(RNL.cues.cueAt(cues, 2).text, 'b');
  assert.equal(RNL.cues.cueAt(cues, 4), null);
  assert.equal(RNL.cues.cueAt([], 1), null);
});

test('wrapText never loses words and respects explicit breaks', () => {
  const { RNL } = loadLens();
  const lines = RNL.cues.wrapText('one two three four five six seven', 12);
  assert.deepEqual(json(lines), ['one two', 'three four', 'five six', 'seven']);
  assert.deepEqual(json(RNL.cues.wrapText('a\nb', 20)), ['a', 'b']);
  assert.deepEqual(json(RNL.cues.wrapText('supercalifragilistic', 5)), ['supercalifragilistic']);
});

test('caption holder keeps text on screen for the hold window', () => {
  const { RNL } = loadLens();
  const holder = RNL.cues.createCaptionHolder({ holdMs: 2000 });
  assert.equal(holder.update('Hello', 1000).text, 'Hello');
  assert.equal(holder.update('', 2500).text, 'Hello');
  assert.equal(holder.update('', 2500).stale, true);
  assert.equal(holder.update('', 3200).text, '');
  assert.equal(holder.update('Again', 4000).text, 'Again');
});

test('timestamps format and parse symmetrically', () => {
  const { RNL } = loadLens();
  assert.equal(RNL.cues.formatTimestamp(65.25, true), '00:01:05,250');
  assert.equal(RNL.cues.formatTimestamp(3725.5), '01:02:05.500');
  assert.equal(RNL.cues.parseTimestamp('01:02:05.500'), 3725.5);
  assert.equal(RNL.cues.parseTimestamp('00:01:05,250'), 65.25);
  assert.equal(RNL.cues.parseTimestamp('nope'), null);
});

/* ------------------------------------------------------------- settings */
test('defaults survive a normalisation round-trip', () => {
  const { RNL } = loadLens();
  const defaults = RNL.settings.defaultSettings();
  const normalised = RNL.settings.normalizeSettings(defaults);
  assert.deepEqual(json(normalised), json(defaults));
  assert.equal(RNL.settings.SCHEMA_VERSION, normalised.version);
});

test('normalizeSettings clamps hostile values', () => {
  const { RNL } = loadLens();
  const settings = RNL.settings.normalizeSettings({
    enabled: 'yes',
    blur: {
      zones: [
        { id: 'bad id!', rect: { x: 5, y: -2, w: 0, h: 99 }, radius: 999, feather: -10, opacity: 42, dim: -1, shape: 'triangle' }
      ],
      selectedId: 'missing'
    },
    captions: { mode: 'nonsense', size: 9999, bgOpacity: -4, color: 'javascript:alert(1)', maxChars: 2 },
    live: { bridgeUrl: 'file:///etc/passwd', fps: 999 },
    export: { crf: 99, preset: 'ultra', audioMode: 'mute' }
  });
  assert.equal(settings.enabled, true);
  const zone = settings.blur.zones[0];
  assert.equal(zone.id, 'zone-0');
  assert.equal(zone.radius, 80);
  assert.equal(zone.feather, 0);
  assert.equal(zone.opacity, 1);
  assert.equal(zone.dim, 0);
  assert.equal(zone.shape, 'rect');
  assert.equal(zone.rect.x, 0.98);
  assert.equal(zone.rect.h, 1);
  assert.equal(settings.blur.selectedId, 'zone-0');
  assert.equal(settings.captions.mode, 'live');
  assert.equal(settings.captions.size, 120);
  assert.equal(settings.captions.bgOpacity, 0);
  assert.equal(settings.captions.color, '#ffffff');
  assert.equal(settings.captions.maxChars, 12);
  assert.equal(settings.live.bridgeUrl, 'http://127.0.0.1:8765');
  assert.equal(settings.live.fps, 6);
  assert.equal(settings.export.crf, 32);
  assert.equal(settings.export.preset, 'medium');
  assert.equal(settings.export.audioMode, 'mix');
});

test('at most eight zones are kept and ids stay unique per index', () => {
  const { RNL } = loadLens();
  const zones = [];
  for (let i = 0; i < 20; i += 1) zones.push({ rect: { x: 0, y: 0, w: 0.1, h: 0.1 } });
  const settings = RNL.settings.normalizeSettings({ blur: { zones } });
  assert.equal(settings.blur.zones.length, 8);
  const ids = settings.blur.zones.map((z) => z.id);
  assert.equal(new Set(ids).size, 8);
});

test('an empty zone list falls back to the default band', () => {
  const { RNL } = loadLens();
  const settings = RNL.settings.normalizeSettings({ blur: { zones: [] } });
  assert.equal(settings.blur.zones.length, 1);
  assert.equal(settings.blur.zones[0].id, 'band');
});

test('per-site override merges deeply without dropping defaults', () => {
  const { RNL } = loadLens();
  const base = RNL.settings.defaultSettings();
  const merged = RNL.settings.mergeSettings(base, {
    captions: { size: 40 },
    blur: { zones: [{ id: 'x', rect: { x: 0.1, y: 0.5, w: 0.8, h: 0.1 } }] }
  });
  assert.equal(merged.captions.size, 40);
  assert.equal(merged.captions.color, '#ffffff');
  assert.equal(merged.blur.zones.length, 1);
  assert.equal(merged.blur.enabled, true);
});

test('toOverlayPlan is a serialisable render plan', () => {
  const { RNL } = loadLens();
  const settings = RNL.settings.normalizeSettings({
    captions: { srt: '1\n00:00:01,000 --> 00:00:02,000\nHi\n', box: { x: 0.1, y: 0.6, w: 0.8 } }
  });
  const plan = RNL.settings.toOverlayPlan(settings, {
    url: 'https://www.xiaohongshu.com/explore/abc',
    width: 720,
    height: 1280
  });
  assert.equal(plan.kind, 'rednote-lens/overlay-plan');
  assert.equal(plan.version, 1);
  assert.equal(plan.blur.zones.length, 1);
  assert.equal(plan.captions.box.y, 0.6);
  assert.match(plan.transcript, /Hi/);
  assert.deepEqual(Object.keys(plan.export).sort(), ['audioMode', 'burnBlur', 'burnCaptions', 'crf', 'preset']);
  assert.doesNotThrow(() => JSON.stringify(plan));
});

/* --------------------------------------------------------------- bridge */
test('bridge health surfaces offline without throwing', async () => {
  const { RNL } = loadLens([], {
    fetch: () => Promise.reject(new Error('ECONNREFUSED'))
  });
  const client = new RNL.bridge.BridgeClient({ url: 'http://127.0.0.1:8765/' });
  const health = await client.health(true);
  assert.equal(health.ok, false);
  assert.equal(health.code, 'offline');
  assert.equal(client.baseUrl, 'http://127.0.0.1:8765');
});

test('bridge ocr posts JSON and returns the parsed payload', async () => {
  const calls = [];
  const { RNL } = loadLens([], {
    fetch: (url, init) => {
      calls.push({ url, init });
      return Promise.resolve({
        ok: true,
        status: 200,
        text: () => Promise.resolve(JSON.stringify({ text: 'こんにちは', translation: 'Hello', confidence: 0.9 }))
      });
    }
  });
  const client = new RNL.bridge.BridgeClient({ url: 'http://127.0.0.1:8765', token: 'secret' });
  const result = await client.ocr({ image: 'data:image/jpeg;base64,x', translate: true });
  assert.equal(result.translation, 'Hello');
  assert.equal(calls[0].url, 'http://127.0.0.1:8765/ocr');
  assert.equal(calls[0].init.method, 'POST');
  assert.equal(calls[0].init.headers['X-RNL-Token'], 'secret');
  assert.equal(JSON.parse(calls[0].init.body).translate, true);
});

test('bridge errors carry status and message', async () => {
  const { RNL } = loadLens([], {
    fetch: () =>
      Promise.resolve({
        ok: false,
        status: 503,
        text: () => Promise.resolve(JSON.stringify({ error: 'models are still loading', code: 'warming' }))
      })
  });
  const client = new RNL.bridge.BridgeClient({ url: 'http://127.0.0.1:8765' });
  await assert.rejects(
    () => client.ocr({ image: 'x' }),
    (error) => error.status === 503 && /warming|loading/.test(error.message)
  );
});

test('captureFrame crops in natural video pixels and caps the width', () => {
  const recorded = [];
  const { RNL } = loadLens([], { document: fakeCanvasFactory(recorded) });
  const video = fakeVideo({ natural: { width: 1440, height: 2560 } });
  const capture = RNL.bridge.captureFrame(video, { x: 0.1, y: 0.5, w: 0.8, h: 0.1 }, { maxWidth: 720 });
  assert.equal(capture.source.width, 1440);
  assert.equal(capture.width, 720);
  assert.equal(capture.height, 160);
  assert.equal(recorded[0].sx, 144);
  assert.equal(recorded[0].sy, 1280);
  assert.equal(recorded[0].sw, 1152);
  assert.equal(recorded[0].sh, 256);
  assert.match(capture.dataUrl, /^data:image\/jpeg/);
});

test('captureFrame explains a tainted canvas instead of crashing', () => {
  const { RNL } = loadLens([], {
    document: {
      createElement: () => ({
        width: 0,
        height: 0,
        getContext: () => ({
          drawImage() {
            throw new Error('SecurityError');
          }
        }),
        toDataURL: () => ''
      })
    }
  });
  const video = fakeVideo();
  assert.throws(
    () => RNL.bridge.captureFrame(video, null),
    (error) => error.code === 'tainted-canvas'
  );
});

/* ------------------------------------------------------------ translate */
test('translator uses the bridge once per unique line and caches', async () => {
  const posted = [];
  const { RNL } = loadLens([], {
    fetch: (url, init) => {
      posted.push({ url, body: init.body ? JSON.parse(init.body) : null });
      if (url.endsWith('/health')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          text: () => Promise.resolve(JSON.stringify({ ok: true, ocr: true, translator: 'marian' }))
        });
      }
      const texts = JSON.parse(init.body).texts;
      return Promise.resolve({
        ok: true,
        status: 200,
        text: () => Promise.resolve(JSON.stringify({ translations: texts.map((t) => 'EN:' + t) }))
      });
    }
  });
  const bridge = new RNL.bridge.BridgeClient({ url: 'http://127.0.0.1:8765' });
  const translator = RNL.translate.createTranslator({ bridge, sourceLang: 'ja', targetLang: 'en' });
  const first = await translator.translate(['はい', 'はい', 'いいえ']);
  assert.deepEqual(json(first.map((r) => r.translation)), ['EN:はい', 'EN:はい', 'EN:いいえ']);
  const translateCalls = posted.filter((call) => call.url.endsWith('/translate'));
  assert.equal(translateCalls.length, 1);
  assert.equal(translateCalls[0].body.texts.length, 2);

  const second = await translator.translate(['はい']);
  assert.equal(second[0].via, 'bridge');
  assert.equal(posted.filter((call) => call.url.endsWith('/translate')).length, 1);
});

test('translator degrades to source text when nothing is available', async () => {
  const { RNL } = loadLens([], { fetch: () => Promise.reject(new Error('offline')) });
  const bridge = new RNL.bridge.BridgeClient({ url: 'http://127.0.0.1:8765' });
  const translator = RNL.translate.createTranslator({ bridge, sourceLang: 'ja', targetLang: 'en' });
  const results = await translator.translate(['おはよう']);
  assert.equal(results[0].translation, '');
  assert.equal(results[0].via, 'none');
  assert.equal(results[0].source, 'おはよう');
});

test('the exported plan matches the fixture the Python renderer parses', () => {
  const { RNL } = loadLens();
  const settings = RNL.settings.normalizeSettings({
    captions: {
      mode: 'cues',
      srt: '1\n00:00:01,000 --> 00:00:03,000\nWe went to a café today.\n',
      box: { x: 0.07, y: 0.745, w: 0.86 },
      size: 30,
      color: '#ffffff',
      bgColor: '#101010',
      bgOpacity: 0.62
    },
    blur: {
      zones: [
        {
          id: 'band',
          name: 'Caption band',
          rect: { x: 0.06, y: 0.775, w: 0.88, h: 0.135 },
          radius: 24,
          feather: 9
        }
      ]
    }
  });
  const plan = RNL.settings.toOverlayPlan(settings, {
    url: 'https://www.xiaohongshu.com/explore/64f0c0ffee',
    width: 720,
    height: 1280,
    title: 'demo clip'
  });
  plan.createdAt = '2026-01-01T00:00:00.000Z';
  const fixture = JSON.parse(
    fs.readFileSync(new URL('../tests/fixtures/overlay-plan.example.json', import.meta.url), 'utf8')
  );
  assert.deepEqual(JSON.parse(JSON.stringify(plan)), fixture);
});

test('captureFrameAsync replays the element stream when the canvas is tainted', async () => {
  const recorded = [];
  let stopped = false;
  const helper = {
    style: {},
    paused: true,
    play() {
      this.paused = false;
      return Promise.resolve();
    },
    pause() {
      this.paused = true;
    }
  };
  const body = {
    appendChild(node) {
      node.parentNode = body;
      return node;
    },
    removeChild(node) {
      node.parentNode = null;
      return node;
    }
  };
  const canvasFactory = fakeCanvasFactory(recorded);
  const document = {
    body,
    documentElement: body,
    createElement(tag) {
      if (tag === 'video') return helper;
      return canvasFactory.createElement(tag);
    }
  };
  const { RNL } = loadLens([], { document });
  const video = fakeVideo({ natural: { width: 1440, height: 2560 } });
  video.captureStream = () => ({
    getVideoTracks: () => [
      {
        stop() {
          stopped = true;
        }
      }
    ]
  });

  const capture = await RNL.bridge.captureFrameAsync(video, { x: 0.1, y: 0.5, w: 0.8, h: 0.1 }, {
    maxWidth: 720
  });
  assert.match(capture.dataUrl, /^data:image\/jpeg/);
  assert.equal(capture.width, 720);
  assert.equal(capture.height, 160);
  assert.equal(recorded.length, 1);
  assert.equal(recorded[0].sx, 144);
  assert.equal(stopped, true, 'the capture track is stopped afterwards');
  assert.equal(helper.parentNode, null, 'the helper video is removed');
});

test('captureFrameAsync reports a video that refuses its stream', async () => {
  const { RNL } = loadLens();
  const video = fakeVideo();
  video.captureStream = () => {
    throw new Error('SecurityError');
  };
  await assert.rejects(
    () => RNL.bridge.captureFrameAsync(video, null),
    (error) => error.code === 'tainted-canvas'
  );
});

test('settings keep a trimmed bridge token and reject other types', () => {
  const { RNL } = loadLens();
  const token = RNL.settings.normalizeSettings({ live: { bridgeToken: '  secret-token  ' } });
  assert.equal(token.live.bridgeToken, 'secret-token');
  const blank = RNL.settings.normalizeSettings({ live: { bridgeToken: 42 } });
  assert.equal(blank.live.bridgeToken, '');
  const long = RNL.settings.normalizeSettings({ live: { bridgeToken: 'x'.repeat(400) } });
  assert.equal(long.live.bridgeToken.length, 120);
});
