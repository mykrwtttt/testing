/* RedNote Lens — toolbar popup.
 *
 * Edits the same per-site settings record the overlay uses, so a toggle here is
 * applied live by the content script's storage listener (no tab reload).
 */
(function () {
  'use strict';

  var RNL = window.RNL;
  var HOST_KEY_PREFIX = 'rnl:site:';
  var GLOBAL_KEY = 'rnl:defaults';

  var ui = {};
  var state = {
    tab: null,
    host: '',
    settings: RNL.settings.defaultSettings(),
    global: null,
    bridge: null,
    saveTimer: null
  };

  function $(id) {
    return document.getElementById(id);
  }

  function cacheUi() {
    [
      'enabled', 'site', 'blur', 'radius', 'radius-out', 'captions', 'size', 'size-out',
      'modes', 'translate', 'bridge-url', 'bridge-token', 'fps', 'mode-note', 'bridge-status', 'bridge-dot',
      'bridge-label', 'bridge-detail', 'connect', 'open-panel', 'edit', 'captions-tab',
      'demo', 'reset'
    ].forEach(function (id) {
      ui[id] = $(id);
    });
  }

  function queryTab() {
    return new Promise(function (resolve) {
      chrome.tabs.query({ active: true, currentWindow: true }, function (tabs) {
        resolve((tabs && tabs[0]) || null);
      });
    });
  }

  function storageGet(keys) {
    return new Promise(function (resolve) {
      chrome.storage.local.get(keys, function (items) {
        resolve(items || {});
      });
    });
  }

  function storageSet(items) {
    return new Promise(function (resolve) {
      chrome.storage.local.set(items, resolve);
    });
  }

  function hostFromUrl(url) {
    try {
      return new URL(url).hostname;
    } catch (err) {
      return '';
    }
  }

  function siteKey() {
    return HOST_KEY_PREFIX + state.host;
  }

  function persist() {
    if (!state.host) return;
    clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(function () {
      var items = {};
      items[siteKey()] = {
        site: state.host,
        url: state.tab ? state.tab.url : '',
        updatedAt: Date.now(),
        reason: 'popup',
        settings: state.settings
      };
      storageSet(items);
    }, 180);
  }

  function setSettings(next, persistNow) {
    state.settings = RNL.settings.normalizeSettings(next);
    render();
    if (persistNow !== false) persist();
  }

  function mutate(fn) {
    var draft = JSON.parse(JSON.stringify(state.settings));
    fn(draft);
    setSettings(draft);
  }

  function render() {
    var s = state.settings;
    ui.enabled.checked = s.enabled;
    ui.blur.checked = s.blur.enabled;
    ui.captions.checked = s.captions.enabled;
    ui.translate.checked = s.captions.translate;

    var zone = s.blur.zones.filter(function (item) {
      return item.id === s.blur.selectedId;
    })[0] || s.blur.zones[0];
    ui.radius.value = String(zone ? zone.radius : 20);
    ui['radius-out'].textContent = Math.round(ui.radius.value) + 'px';
    ui.size.value = String(s.captions.size);
    ui['size-out'].textContent = Math.round(s.captions.size) + 'px';
    ui['bridge-url'].value = s.live.bridgeUrl;
    ui['bridge-token'].value = s.live.bridgeToken;
    ui.fps.value = String(s.live.fps);

    var chips = ui.modes.querySelectorAll('button');
    for (var i = 0; i < chips.length; i += 1) {
      chips[i].classList.toggle('active', chips[i].dataset.mode === s.captions.mode);
    }

    ui['mode-note'].textContent =
      s.captions.mode === 'live'
        ? 'Live OCR reads the video pixels through the local bridge.'
        : s.captions.mode === 'cues'
          ? 'Captions follow the subtitle file you loaded in the panel.'
          : 'Captions show the text you typed in the panel.';
  }

  function sendCommand(command) {
    if (!state.tab || !state.tab.id) return Promise.resolve(false);
    return new Promise(function (resolve) {
      chrome.tabs.sendMessage(state.tab.id, { type: 'rnl:command', command: command }, function (reply) {
        resolve(!!(reply && reply.ok) || !chrome.runtime.lastError);
      });
    });
  }

  function setBridgeStatus(ok, label, detail) {
    ui['bridge-dot'].className = 'dot ' + (ok ? 'ok' : 'bad');
    ui['bridge-label'].textContent = label;
    ui['bridge-detail'].textContent = detail || '';
  }

  function checkBridge() {
    var client = new RNL.bridge.BridgeClient({
      url: state.settings.live.bridgeUrl,
      token: state.settings.live.bridgeToken,
      timeoutMs: 2000
    });
    state.bridge = client;
    setBridgeStatus(false, 'Checking bridge…', client.baseUrl);
    return client.health(true).then(function (health) {
      if (health.ok) {
        setBridgeStatus(true, 'Bridge connected', (health.engine || 'OCR') + ' · ' + health.translator);
      } else {
        setBridgeStatus(
          false,
          'Bridge offline',
          'python -m rednote_translator serve'
        );
      }
      return health;
    });
  }

  function bind() {
    ui.enabled.addEventListener('change', function () {
      mutate(function (draft) {
        draft.enabled = ui.enabled.checked;
      });
    });
    ui.blur.addEventListener('change', function () {
      mutate(function (draft) {
        draft.blur.enabled = ui.blur.checked;
      });
    });
    ui.captions.addEventListener('change', function () {
      mutate(function (draft) {
        draft.captions.enabled = ui.captions.checked;
      });
    });
    ui.translate.addEventListener('change', function () {
      mutate(function (draft) {
        draft.captions.translate = ui.translate.checked;
        draft.live.autoTranslate = ui.translate.checked;
      });
    });
    ui.radius.addEventListener('input', function () {
      var value = Number(ui.radius.value);
      ui['radius-out'].textContent = Math.round(value) + 'px';
      mutate(function (draft) {
        var selected = draft.blur.selectedId;
        draft.blur.zones.forEach(function (zone) {
          if (zone.id === selected) zone.radius = value;
        });
      });
    });
    ui.size.addEventListener('input', function () {
      var value = Number(ui.size.value);
      ui['size-out'].textContent = Math.round(value) + 'px';
      mutate(function (draft) {
        draft.captions.size = value;
      });
    });
    ui.modes.addEventListener('click', function (event) {
      var button = event.target.closest('button[data-mode]');
      if (!button) return;
      mutate(function (draft) {
        draft.captions.mode = button.dataset.mode;
      });
    });
    ui['bridge-url'].addEventListener('change', function () {
      mutate(function (draft) {
        draft.live.bridgeUrl = ui['bridge-url'].value.trim();
      });
      checkBridge();
    });
    ui['bridge-token'].addEventListener('change', function () {
      mutate(function (draft) {
        draft.live.bridgeToken = ui['bridge-token'].value.trim();
      });
      checkBridge();
    });
    ui.fps.addEventListener('change', function () {
      mutate(function (draft) {
        draft.live.fps = Number(ui.fps.value);
      });
    });
    ui.connect.addEventListener('click', function () {
      checkBridge();
    });
    ui['open-panel'].addEventListener('click', function () {
      sendCommand('toggle-panel');
      window.close();
    });
    ui.edit.addEventListener('click', function () {
      sendCommand('toggle-edit');
      window.close();
    });
    ui['captions-tab'].addEventListener('click', function () {
      chrome.tabs.sendMessage(state.tab.id, { type: 'rnl:command', command: 'toggle-panel' });
      window.close();
    });
    ui.demo.addEventListener('click', function () {
      chrome.tabs.create({ url: chrome.runtime.getURL('demo/index.html') });
      window.close();
    });
    ui.reset.addEventListener('click', function () {
      if (!state.host) return;
      var items = {};
      items[siteKey()] = null;
      chrome.storage.local.remove(siteKey(), function () {
        var base = state.global && state.global.settings
          ? state.global.settings
          : RNL.settings.defaultSettings();
        state.settings = RNL.settings.normalizeSettings(base);
        render();
      });
      void items;
    });
  }

  function boot() {
    cacheUi();
    bind();
    queryTab().then(function (tab) {
      state.tab = tab;
      state.host = hostFromUrl(tab && tab.url ? tab.url : '');
      ui.site.textContent = state.host
        ? state.host + (tab.title ? ' · ' + tab.title.slice(0, 26) : '')
        : 'This page cannot be modified';
      if (!state.host) {
        ui['open-panel'].disabled = true;
        return;
      }
      return storageGet([siteKey(), GLOBAL_KEY]).then(function (items) {
        state.global = items[GLOBAL_KEY] || null;
        var site = items[siteKey()];
        var base = state.global && state.global.settings
          ? state.global.settings
          : RNL.settings.defaultSettings();
        state.settings = RNL.settings.normalizeSettings(
          site && site.settings ? RNL.settings.mergeSettings(base, site.settings) : base
        );
        render();
        checkBridge();
      });
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
})();
