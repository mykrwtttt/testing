// End-to-end smoke test for the demo page: serve the extension folder over
// localhost, let jsdom fetch and execute the real HTML/CSS/JS, then poke the
// panel. Catches wiring errors in demo.js that unit tests cannot see.
import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
let JSDOM = null;
try {
  ({ JSDOM } = require('jsdom'));
} catch (error) {
  JSDOM = null;
}

const skip = JSDOM ? false : 'jsdom is not installed (npm install)';
const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'extension');

const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.mp4': 'video/mp4',
  '.png': 'image/png'
};

async function until(predicate, timeout = 8000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (predicate()) return true;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  return false;
}

function startServer() {
  const server = http.createServer((request, response) => {
    const url = new URL(request.url, 'http://127.0.0.1');
    const relative = decodeURIComponent(url.pathname).replace(/^\/+/, '');
    const target = path.resolve(root, relative || 'demo/index.html');
    if (!target.startsWith(root) || !fs.existsSync(target) || fs.statSync(target).isDirectory()) {
      response.writeHead(404);
      response.end('not found');
      return;
    }
    // jsdom has no media pipeline; answer the video request without a body so
    // the page does not wait on it.
    if (path.extname(target) === '.mp4') {
      response.writeHead(200, { 'Content-Type': 'video/mp4', 'Content-Length': '0' });
      response.end();
      return;
    }
    response.writeHead(200, { 'Content-Type': TYPES[path.extname(target)] || 'application/octet-stream' });
    fs.createReadStream(target).pipe(response);
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

test('the demo page loads the real overlay and opens the panel', { skip, timeout: 30000 }, async (t) => {
  const server = await startServer();
  t.after(() => server.close());
  const port = server.address().port;
  const url = `http://127.0.0.1:${port}/demo/index.html`;
  const errors = [];
  const dom = await JSDOM.fromURL(url, {
      runScripts: 'dangerously',
      resources: 'usable',
      pretendToBeVisual: true,
      console: {
        log() {},
        info() {},
        warn() {},
        error(message) {
          errors.push(String(message));
        }
      },
      beforeParse(window) {
        window.ResizeObserver = class {
          observe() {}
          unobserve() {}
          disconnect() {}
        };
        window.HTMLMediaElement.prototype.play = function () {
          this.paused = false;
          return Promise.resolve();
        };
        window.HTMLMediaElement.prototype.pause = function () {
          this.paused = true;
        };
        window.HTMLMediaElement.prototype.load = function () {};
        window.HTMLCanvasElement.prototype.getContext = function () {
          return null;
        };
      }
    });

  const { window } = dom;
  t.after(() => window.close());
  await until(
    () => window.RNL && window.document.querySelector('[data-rednote-lens="overlay"]'),
    10000
  );
  await new Promise((resolve) => setTimeout(resolve, 100));

  assert.ok(window.RNL, 'shared core scripts loaded');
  assert.ok(window.RNL.Overlay && window.RNL.createEngine && window.RNL.Panel);
  const host = window.document.querySelector('[data-rednote-lens="overlay"]');
  assert.ok(host, 'overlay host was attached to the demo video');
  const shadow = host.shadowRoot;
  assert.ok(shadow, 'overlay uses a shadow root');

  // jsdom has no layout: give the video a real box and let the demo's resize
  // handler re-run the overlay layout pass.
  const video = window.document.getElementById('video');
  Object.defineProperty(video, 'videoWidth', { value: 720, configurable: true });
  Object.defineProperty(video, 'videoHeight', { value: 1280, configurable: true });
  video.getBoundingClientRect = () => ({
    left: 40, top: 20, width: 390, height: 694, right: 430, bottom: 714, x: 40, y: 20
  });
  window.dispatchEvent(new window.Event('resize'));
  await new Promise((resolve) => setTimeout(resolve, 80));

  assert.ok(shadow.querySelector('.rnl-zone'), 'a blur band is drawn over the clip');
  assert.ok(shadow.querySelector('.rnl-caption-wrap'), 'a caption box is drawn');

  const open = window.document.getElementById('open-panel');
  open.click();
  const panel = shadow.querySelector('.rnl-panel');
  assert.equal(panel.hidden, false, 'panel opens from the demo toolbar');
  assert.match(panel.textContent, /Blur strength/);
  assert.match(panel.textContent, /Auto-find/);

  const edit = window.document.getElementById('edit');
  edit.click();
  assert.ok(shadow.querySelector('.rnl-zone.is-editing'), 'edit mode shows handles');

  const peek = window.document.getElementById('peek');
  peek.dispatchEvent(new window.MouseEvent('pointerdown', { bubbles: true }));
  assert.equal(shadow.querySelector('.rnl-zone').style.display, 'none', 'peek hides the blur');
  peek.dispatchEvent(new window.MouseEvent('pointerup', { bubbles: true }));
  assert.notEqual(shadow.querySelector('.rnl-zone').style.display, 'none', 'peek restores the blur');

  const realErrors = errors.filter(
    (message) =>
      !/Not implemented: HTMLMediaElement|Could not parse CSS|Error: Not implemented/i.test(message)
  );
  assert.deepEqual(realErrors, [], 'no uncaught page errors');
});
