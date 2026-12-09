// The extension must load from disk without missing files or remote code.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const EXT = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'extension');
const manifest = JSON.parse(fs.readFileSync(path.join(EXT, 'manifest.json'), 'utf8'));

function exists(relative) {
  return fs.existsSync(path.join(EXT, relative));
}

test('manifest is MV3 with the expected permissions', () => {
  assert.equal(manifest.manifest_version, 3);
  assert.ok(manifest.name.includes('RedNote'));
  assert.ok(manifest.permissions.includes('storage'));
  assert.ok(manifest.host_permissions.some((host) => host.includes('127.0.0.1')));
  assert.ok(manifest.content_scripts[0].matches.includes('<all_urls>'));
});

test('every script and asset referenced by the manifest exists', () => {
  const referenced = [
    manifest.background.service_worker,
    manifest.action.default_popup,
    ...manifest.content_scripts[0].js,
    ...Object.values(manifest.icons),
    ...Object.values(manifest.action.default_icon)
  ];
  for (const relative of referenced) {
    assert.ok(exists(relative), `missing ${relative}`);
  }
});

test('content scripts load the shared core before the overlay and controller', () => {
  const files = manifest.content_scripts[0].js;
  const index = (name) => files.findIndex((file) => file.endsWith(name));
  assert.ok(index('geometry.js') < index('overlay.js'));
  assert.ok(index('cues.js') < index('settings.js'));
  assert.ok(index('settings.js') < index('bridge.js'));
  assert.ok(index('engine.js') < index('main.js'));
  assert.ok(index('overlay.js') < index('panel.js'));
  assert.ok(index('panel.js') < index('main.js'));
  assert.equal(index('main.js'), files.length - 1);
});

test('popup and demo pages only reference files that exist', () => {
  const popup = fs.readFileSync(path.join(EXT, 'src/popup/popup.html'), 'utf8');
  for (const match of popup.matchAll(/(?:src|href)="([^"]+)"/g)) {
    const relative = path.normalize(path.join('src/popup', match[1]));
    assert.ok(exists(relative), `popup is missing ${relative}`);
  }
  const demo = fs.readFileSync(path.join(EXT, 'demo/index.html'), 'utf8');
  for (const match of demo.matchAll(/(?:src|href)="([^"]+)"/g)) {
    if (match[1].startsWith('http')) continue;
    const relative = path.normalize(path.join('demo', match[1]));
    assert.ok(exists(relative), `demo is missing ${relative}`);
  }
});

test('no remote code is loaded by the extension', () => {
  const files = [
    'src/background.js',
    'src/popup/popup.js',
    'src/content/main.js',
    ...manifest.content_scripts[0].js
  ];
  for (const relative of files) {
    const source = fs.readFileSync(path.join(EXT, relative), 'utf8');
    assert.ok(
      !/<script|document\.write|eval\(\s*['"]http/i.test(source),
      `${relative} loads remote code`
    );
  }
});
