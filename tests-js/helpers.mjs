// Load the extension's classic scripts into a fresh VM context, exactly the way
// a content script / the demo page would. Keeps the tests dependency-free.
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
export const EXT = path.join(here, '..', 'extension');

const CORE = [
  'src/core/geometry.js',
  'src/core/cues.js',
  'src/core/settings.js',
  'src/core/bridge.js',
  'src/core/translate.js'
];

export function loadLens(extra = [], globals = {}) {
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    performance,
    Promise,
    Map,
    Set,
    Date,
    JSON,
    Math,
    URL,
    URLSearchParams,
    AbortController,
    TextEncoder,
    TextDecoder,
    ...globals
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  for (const file of [...CORE, ...extra]) {
    const full = path.join(EXT, file);
    vm.runInContext(fs.readFileSync(full, 'utf8'), sandbox, { filename: full });
  }
  if (!sandbox.RNL) throw new Error('RNL namespace was not created');
  return { RNL: sandbox.RNL, sandbox };
}

export function fakeVideo({ left = 0, top = 0, width = 720, height = 1280, natural = { width: 720, height: 1280 }, fit = 'fill' } = {}) {
  const box = {
    left,
    top,
    width,
    height,
    right: left + width,
    bottom: top + height,
    x: left,
    y: top
  };
  return {
    videoWidth: natural.width,
    videoHeight: natural.height,
    style: {},
    paused: false,
    ended: false,
    currentTime: 0,
    getBoundingClientRect() {
      return box;
    },
    _box: box
  };
}

export function fakeCanvasFactory(recorded) {
  const doc = {
    createElement(tag) {
      if (tag !== 'canvas') throw new Error('unexpected element ' + tag);
      const canvas = {
        width: 0,
        height: 0,
        getContext() {
          return {
            drawImage(video, sx, sy, sw, sh, dx, dy, dw, dh) {
              recorded.push({ sx, sy, sw, sh, dx, dy, dw, dh });
            }
          };
        },
        toDataURL() {
          return 'data:image/jpeg;base64,TEST';
        }
      };
      return canvas;
    }
  };
  return doc;
}

export function json(value) {
  return JSON.parse(JSON.stringify(value));
}
