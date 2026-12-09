// DOM smoke tests: build the real overlay, panel and engine in jsdom and drive
// them the way the content script does. jsdom has no layout, so geometry is
// stubbed, but every wiring mistake (missing method, bad selector, broken
// control) fails here instead of silently in someone's browser.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
let JSDOM = null;
try {
  ({ JSDOM } = require('jsdom'));
} catch (error) {
  JSDOM = null;
}

const skip = JSDOM ? false : 'jsdom is not installed (npm install)';

const SRT = '1\n00:00:00,000 --> 00:00:04,000\nこんにちは\n\n2\n00:00:04,000 --> 00:00:08,000\nさようなら\n';

function makeEnv({ mode = 'manual', text = 'Hello there', srt = '' } = {}) {
  const dom = new JSDOM(
    '<!doctype html><html><body><div id="app"><video id="v" muted playsinline></video></div></body></html>',
    { pretendToBeVisual: true, runScripts: 'outside-only', url: 'https://www.xiaohongshu.com/explore/abc' }
  );
  const { window } = dom;
  window.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  const video = window.document.getElementById('v');
  Object.defineProperty(video, 'videoWidth', { value: 720, configurable: true });
  Object.defineProperty(video, 'videoHeight', { value: 1280, configurable: true });
  Object.defineProperty(video, 'paused', { value: false, writable: true });
  Object.defineProperty(video, 'readyState', { value: 4, writable: true });
  video.getBoundingClientRect = () => ({
    left: 40,
    top: 20,
    width: 390,
    height: 694,
    right: 430,
    bottom: 714,
    x: 40,
    y: 20
  });

  const sandbox = window;
  const files = [
    'src/core/geometry.js',
    'src/core/cues.js',
    'src/core/settings.js',
    'src/core/bridge.js',
    'src/core/translate.js',
    'src/core/engine.js',
    'src/overlay/styles.js',
    'src/overlay/overlay.js',
    'src/overlay/panel.js'
  ];
  for (const file of files) {
    const source = require('node:fs').readFileSync(
      new URL(`../extension/${file}`, import.meta.url),
      'utf8'
    );
    window.eval(source);
  }
  const RNL = window.RNL;
  const settings = RNL.settings.defaultSettings();
  settings.captions.mode = mode;
  settings.captions.text = text;
  settings.captions.srt = srt;
  settings.captions.translate = false;
  settings.hints.dismissedWelcome = true;
  const overlay = new RNL.Overlay(video, { settings });
  return { dom, window, RNL, video, overlay, shadow: overlay.shadow, settings: overlay.settings };
}

function buttonByText(root, text) {
  return Array.from(root.querySelectorAll('button')).find((button) =>
    (button.textContent || '').includes(text)
  );
}

async function waitFor(predicate, timeout = 1500) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (predicate()) return true;
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  return predicate();
}

/* ------------------------------------------------------------------ dom */
test('overlay builds a blur band and a caption box in a shadow root', { skip }, () => {
  const { overlay } = makeEnv();
  assert.ok(overlay.host.isConnected, 'host is attached to the page');
  const shadow = overlay.shadow;
  const zone = shadow.querySelector('.rnl-zone');
  assert.ok(zone, 'one default band is rendered');
  assert.equal(zone.style.width, '88%');
  assert.equal(zone.style.height, '13%');
  assert.equal(shadow.querySelectorAll('.rnl-handle').length, 8);
  assert.ok(shadow.querySelector('.rnl-panel'), 'panel exists in the same shadow root');
  assert.ok(shadow.querySelector('.rnl-panel').hidden, 'panel starts closed');
});

test('setCaption renders wrapped text and the live badge', { skip }, () => {
  const { overlay, shadow } = makeEnv();
  overlay.setCaption({
    text: 'This is a fairly long caption that should wrap onto several lines in a narrow box',
    original: 'これは長い字幕です',
    badge: 'LIVE · EN'
  });
  const wrap = shadow.querySelector('.rnl-caption-wrap');
  assert.notEqual(wrap.style.display, 'none');
  const text = shadow.querySelector('.rnl-caption-text').textContent;
  assert.ok(text.split('\n').length >= 2, 'long text wraps');
  assert.equal(shadow.querySelector('.rnl-caption-badge .txt').textContent, 'LIVE · EN');
  assert.ok(shadow.querySelector('.rnl-caption-badge').classList.contains('is-on'));

  overlay.setCaption({ text: 'Second', badge: 'LIVE' });
  assert.match(shadow.querySelector('.rnl-caption-text').textContent, /Second/);

  overlay.clearCaption();
  assert.equal(shadow.querySelector('.rnl-caption-wrap').style.display, 'none');
});

test('mutate clamps values, repaints and notifies the panel', { skip }, () => {
  const { overlay, shadow } = makeEnv();
  overlay.mutate((draft) => {
    draft.blur.zones[0].radius = 999;
    draft.blur.zones[0].rect = { x: 0.2, y: 0.5, w: 0.5, h: 0.2 };
  }, 'test');
  assert.equal(overlay.settings.blur.zones[0].radius, 80);
  const zone = shadow.querySelector('.rnl-zone');
  assert.equal(zone.style.left, '20%');
  assert.equal(zone.style.top, '50%');
  // 80px at 720p reference scaled to the 694px-tall demo box.
  assert.match(zone.style.getPropertyValue('--z-blur'), /px$/);
});

test('panel adds a band, selects it and deletes it', { skip }, () => {
  const { overlay, shadow } = makeEnv();
  overlay.setPanelOpen(true, 'blur');
  const panel = shadow.querySelector('.rnl-panel');
  assert.equal(panel.hidden, false);

  const add = buttonByText(panel, 'Add band');
  assert.ok(add);
  add.click();
  assert.equal(overlay.settings.blur.zones.length, 2);
  const newId = overlay.settings.blur.selectedId;
  assert.notEqual(newId, 'band');

  const del = buttonByText(panel, 'Delete');
  del.click();
  assert.equal(overlay.settings.blur.zones.length, 1);
});

test('panel anchor grid and caption mode chips drive the overlay', { skip }, () => {
  const { overlay, shadow } = makeEnv();
  overlay.setPanelOpen(true, 'captions');
  const panel = shadow.querySelector('.rnl-panel');

  const topLeft = panel.querySelector('.rnl-grid9 button[data-anchor="top-left"]');
  topLeft.click();
  assert.equal(overlay.settings.captions.anchor, 'top-left');
  assert.equal(overlay.settings.captions.align, 'left');
  assert.ok(overlay.settings.captions.box.x < 0.2);

  const cuesChip = Array.from(panel.querySelectorAll('.rnl-chip')).find(
    (chip) => chip.textContent === 'Subtitles'
  );
  cuesChip.click();
  assert.equal(overlay.settings.captions.mode, 'cues');

  const above = buttonByText(panel, 'Above blur');
  above.click();
  const zone = overlay.settings.blur.zones[0];
  assert.ok(overlay.settings.captions.box.y < zone.rect.y, 'captions sit above the band');
});

test('panel subtitle box reports parsed cues', { skip }, async () => {
  const { overlay, shadow } = makeEnv();
  overlay.setPanelOpen(true, 'captions');
  const panel = shadow.querySelector('.rnl-panel');
  const area = Array.from(panel.querySelectorAll('textarea')).find((node) =>
    node.placeholder.includes('こんにちは')
  );
  assert.ok(area, 'subtitle textarea exists');
  area.value = SRT;
  area.dispatchEvent(new overlay.video.ownerDocument.defaultView.Event('input'));
  assert.equal(overlay.settings.captions.srt, SRT);
  assert.ok(
    await waitFor(() => /2 captions/.test(panel.textContent)),
    'cue count updates'
  );
});

test('drag maths keeps a band inside the frame', { skip }, () => {
  const { overlay, RNL } = makeEnv();
  const start = { x: 0.6, y: 0.6, w: 0.3, h: 0.2 };
  const moved = RNL.geometry.applyDrag(start, { x: 0.5, y: 0.5 }, 'move');
  assert.ok(moved.x <= 1 - moved.w + 1e-9);
  assert.ok(moved.y <= 1 - moved.h + 1e-9);
  assert.ok(overlay);
});

/* --------------------------------------------------------------- engine */
function fakeBridge(RNL, overrides = {}) {
  return Object.assign(
    {
      health: async () => ({ ok: true, ocr: true, translator: 'stub', engine: 'stub' }),
      ocr: async () => ({ text: 'こんにちは', translation: 'Hello', confidence: 0.95 }),
      detect: async () => ({ region: { x: 0.1, y: 0.8, w: 0.8, h: 0.1 } }),
      translate: async (texts) => ({ translations: texts.map((text) => 'EN ' + text) }),
      translateCalls: 0
    },
    overrides
  );
}

function makeEngineEnv(options = {}) {
  const env = makeEnv(options);
  env.RNL.bridge.captureFrame = () => ({
    dataUrl: 'data:image/jpeg;base64,TEST',
    width: 640,
    height: 100,
    source: { width: 720, height: 1280 }
  });
  const bridge = fakeBridge(env.RNL, options.bridge);
  const statuses = [];
  const logs = [];
  const engine = env.RNL.createEngine({
    overlay: env.overlay,
    getVideo: () => env.video,
    getBridge: () => bridge,
    onStatus: (status) => statuses.push(status),
    onLog: (line) => logs.push(line),
    onMetrics: () => {},
    onFrame: () => {}
  });
  return Object.assign(env, { bridge, engine, statuses, logs });
}

test('engine manual mode shows the typed caption immediately', { skip }, async () => {
  const { engine, overlay } = makeEngineEnv({ mode: 'manual', text: 'Typed by hand' });
  engine.start();
  assert.match(overlay.shadow.querySelector('.rnl-caption-text').textContent, /Typed by hand/);
  engine.destroy();
});

test('engine cues mode follows video.currentTime', { skip }, async () => {
  const env = makeEngineEnv({ mode: 'cues', srt: SRT });
  env.video.currentTime = 5.5;
  env.engine.start();
  assert.ok(
    await waitFor(() =>
      /さようなら/.test(env.overlay.shadow.querySelector('.rnl-caption-text').textContent)
    ),
    'second cue shown at 5.5s'
  );
  env.video.currentTime = 0.5;
  assert.ok(
    await waitFor(() =>
      /こんにちは/.test(env.overlay.shadow.querySelector('.rnl-caption-text').textContent)
    ),
    'first cue shown when seeking back'
  );
  env.video.currentTime = 100;
  assert.ok(
    await waitFor(
      () => env.overlay.shadow.querySelector('.rnl-caption-wrap').style.display === 'none'
    ),
    'caption hides after the last cue'
  );
  env.engine.destroy();
});

test('engine live mode OCRs frames through the bridge', { skip }, async () => {
  const env = makeEngineEnv({ mode: 'live' });
  env.settings = env.overlay.settings;
  env.overlay.mutate((draft) => {
    draft.live.fps = 4;
    draft.live.autoTranslate = true;
    draft.captions.translate = true;
  }, 'test');
  await env.engine.connect(true);
  assert.equal(env.engine.bridgeReady, true);
  env.engine.start();
  env.overlay.mutate((draft) => {
    draft.captions.mode = 'live';
  }, 'test');
  env.engine.refresh();
  assert.ok(
    await waitFor(() =>
      /Hello/.test(env.overlay.shadow.querySelector('.rnl-caption-text').textContent)
    ),
    'translated live caption is shown'
  );
  assert.ok(env.logs.some((line) => /OCR/.test(line)));
  assert.ok(env.statuses.some((status) => status.tone === 'ok'));
  env.engine.destroy();
});

test('engine detectBand moves the selected band to the bridge region', { skip }, async () => {
  const env = makeEngineEnv({ mode: 'manual' });
  await env.engine.detectBand();
  const zone = env.overlay.settings.blur.zones[0];
  assert.equal(zone.rect.x, 0.1);
  assert.equal(zone.rect.y, 0.8);
  assert.equal(zone.rect.w, 0.8);
  assert.equal(env.overlay.settings.editMode, true);
  env.engine.destroy();
});

test('engine translates a subtitle file in place', { skip }, async () => {
  const env = makeEngineEnv({ mode: 'cues', srt: SRT });
  await env.engine.translateSubtitles();
  const srt = env.overlay.settings.captions.srt;
  assert.match(srt, /EN こんにちは/);
  assert.match(srt, /EN さようなら/);
  assert.equal(env.overlay.settings.captions.mode, 'cues');
  env.engine.destroy();
});

test('engine reports a tainted canvas once instead of looping', { skip }, async () => {
  const env = makeEngineEnv({ mode: 'live' });
  env.RNL.bridge.captureFrame = () => {
    const error = new Error('blocked');
    error.code = 'tainted-canvas';
    throw error;
  };
  await env.engine.connect(true);
  env.engine.start();
  env.overlay.mutate((draft) => {
    draft.captions.mode = 'live';
    draft.live.fps = 6;
  }, 'test');
  env.engine.refresh();
  assert.ok(
    await waitFor(() => env.statuses.some((status) => /blocks frame capture/.test(status.label))),
    'tainted canvas is surfaced'
  );
  env.engine.destroy();
});

test('engine falls back to stream capture for CDN videos', { skip }, async () => {
  const env = makeEngineEnv({ mode: 'live' });
  env.RNL.bridge.captureFrame = () => {
    const error = new Error('tainted');
    error.code = 'tainted-canvas';
    throw error;
  };
  let asyncCalls = 0;
  env.RNL.bridge.captureFrameAsync = async () => {
    asyncCalls += 1;
    return {
      dataUrl: 'data:image/jpeg;base64,STREAM',
      width: 640,
      height: 100,
      source: { width: 720, height: 1280 }
    };
  };
  await env.engine.connect(true);
  env.engine.start();
  env.overlay.mutate((draft) => {
    draft.captions.mode = 'live';
    draft.live.fps = 6;
    draft.captions.translate = true;
    draft.live.autoTranslate = true;
  }, 'test');
  env.engine.refresh();
  assert.ok(
    await waitFor(() =>
      /Hello/.test(env.overlay.shadow.querySelector('.rnl-caption-text').textContent)
    ),
    'OCR still runs through the stream fallback'
  );
  assert.ok(asyncCalls > 0);
  assert.ok(env.logs.some((line) => /CDN video/.test(line)));
  env.engine.destroy();
});
