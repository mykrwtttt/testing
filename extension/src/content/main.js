/* RedNote Lens — content script.
 *
 * Owns everything site-specific: finding the video, per-site storage, the
 * bridge connection, keyboard shortcuts and the render plan hand-off. The
 * caption logic itself lives in RNL.createEngine so the demo page runs the
 * same code path.
 */
(function () {
  'use strict';

  var RNL = globalThis.RNL;
  if (!RNL || !RNL.Overlay || !RNL.bridge) return;

  var HOST_KEY = 'rnl:site:' + location.hostname;
  var GLOBAL_KEY = 'rnl:defaults';
  var STORAGE_KEY_PATTERN = /^rnl:/;
  var IS_EXTENSION = typeof chrome !== 'undefined' && !!(chrome.runtime && chrome.runtime.id);

  var state = {
    settings: RNL.settings.defaultSettings(),
    video: null,
    overlay: null,
    engine: null,
    bridge: null,
    exportTimer: null,
    exportJobId: '',
    persistTimer: null,
    videoCheckTimer: null,
    observer: null,
    booted: false,
    modeSignature: ''
  };

  /* ------------------------------------------------------------- storage */
  function storageGet(keys) {
    if (!IS_EXTENSION || !chrome.storage) return Promise.resolve({});
    return new Promise(function (resolve) {
      chrome.storage.local.get(keys, function (items) {
        resolve(chrome.runtime.lastError ? {} : items || {});
      });
    });
  }

  function storageSet(items) {
    if (!IS_EXTENSION || !chrome.storage) return;
    try {
      chrome.storage.local.set(items);
    } catch (err) {
      /* quota is not fatal */
    }
  }

  function loadSettings() {
    return storageGet([HOST_KEY, GLOBAL_KEY]).then(function (items) {
      var global = items[GLOBAL_KEY];
      var site = items[HOST_KEY];
      var base = global && global.settings ? global.settings : RNL.settings.defaultSettings();
      var merged = site && site.settings ? RNL.settings.mergeSettings(base, site.settings) : base;
      state.settings = RNL.settings.normalizeSettings(merged);
      return state.settings;
    });
  }

  function persistSettings(reason) {
    if (!IS_EXTENSION || !state.overlay) return;
    clearTimeout(state.persistTimer);
    state.persistTimer = setTimeout(function () {
      var items = {};
      items[HOST_KEY] = {
        site: location.hostname,
        url: location.href,
        updatedAt: Date.now(),
        reason: reason || 'update',
        settings: state.overlay.settings
      };
      storageSet(items);
      try {
        chrome.runtime.sendMessage({ type: 'rnl:settings-changed', host: location.hostname });
      } catch (err) {
        /* no receiver */
      }
    }, 220);
  }

  /* ------------------------------------------------------------- overlay */
  function isVisibleVideo(video) {
    if (!video || !video.isConnected) return false;
    var rect = video.getBoundingClientRect();
    if (rect.width < 160 || rect.height < 120) return false;
    var style = globalThis.getComputedStyle(video);
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) < 0.05) {
      return false;
    }
    return true;
  }

  function findVideo() {
    var videos = Array.prototype.slice.call(document.querySelectorAll('video'));
    var candidates = videos.filter(isVisibleVideo);
    if (!candidates.length) return null;
    candidates.sort(function (a, b) {
      var ra = a.getBoundingClientRect();
      var rb = b.getBoundingClientRect();
      var playingA = !a.paused && a.readyState > 2 ? 1.5 : 1;
      var playingB = !b.paused && b.readyState > 2 ? 1.5 : 1;
      return rb.width * rb.height * playingB - ra.width * ra.height * playingA;
    });
    return candidates[0];
  }

  function buildActions() {
    return {
      connectBridge: function () {
        return state.engine.connect(true).then(function (health) {
          if (!health || !health.ok) {
            throw new Error((health && health.error) || 'Bridge is not running');
          }
          state.overlay.toast('Bridge connected · ' + (health.engine || 'OCR'));
          return health;
        });
      },
      detectBand: function () {
        return state.engine.detectBand();
      },
      testFrame: function () {
        return state.engine.testFrame();
      },
      translateSubtitles: function () {
        return state.engine.translateSubtitles();
      },
      startExport: startExport,
      savePlan: savePlan,
      rateChanged: function () {
        state.engine.refresh();
      }
    };
  }

  function modeSignature(settings) {
    return [
      settings.enabled,
      settings.captions.enabled,
      settings.captions.mode,
      settings.captions.srt.length,
      settings.captions.holdMs,
      settings.live.fps,
      settings.live.region,
      settings.live.autoTranslate,
      settings.live.autoHide,
      settings.blur.selectedId
    ].join('|');
  }

  function attach(video) {
    if (state.engine) state.engine.destroy();
    if (state.overlay) state.overlay.destroy();
    state.video = video;
    state.modeSignature = '';

    state.bridge = new RNL.bridge.BridgeClient({
      url: state.settings.live.bridgeUrl,
      token: state.settings.live.bridgeToken
    });

    state.overlay = new RNL.Overlay(video, {
      settings: state.settings,
      bridge: state.bridge,
      actions: buildActions(),
      onChange: function (settings, reason) {
        state.settings = settings;
        persistSettings(reason);
        updateCli();
        var signature = modeSignature(settings);
        if (signature !== state.modeSignature) {
          state.modeSignature = signature;
          state.engine.refresh();
        }
      },
      onPanelToggle: function (open) {
        state.settings.panelOpen = open;
        persistSettings('panel');
      }
    });
    state.settings = state.overlay.settings;
    state.modeSignature = modeSignature(state.settings);

    state.engine = RNL.createEngine({
      overlay: state.overlay,
      getVideo: function () {
        return state.video;
      },
      getBridge: function () {
        return state.bridge;
      },
      onStatus: function (status) {
        state.overlay.setStatus(status);
      },
      onLog: function (message) {
        if (state.overlay.panel) state.overlay.panel.log(message);
      },
      onMetrics: function (metrics) {
        state.overlay.setMetrics(metrics);
      },
      onFrame: function (dataUrl) {
        if (state.overlay.panel) state.overlay.panel.showPreview(dataUrl);
      }
    });
    state.engine.start();

    if (state.settings.panelOpen) state.overlay.setPanelOpen(true);
    if (!state.settings.hints.dismissedWelcome) {
      state.settings.hints.dismissedWelcome = true;
      persistSettings('welcome');
      state.overlay.toast('RedNote Lens ready — Alt+P opens the panel');
    }
    updateCli();
  }

  function ensureVideo() {
    var video = findVideo();
    if (!video) return;
    if (video !== state.video || !state.overlay || !state.overlay.host.isConnected) {
      attach(video);
    }
  }

  function scheduleVideoCheck() {
    clearTimeout(state.videoCheckTimer);
    state.videoCheckTimer = setTimeout(ensureVideo, 450);
  }

  /* -------------------------------------------------------------- export */
  function log(message) {
    if (state.overlay && state.overlay.panel) state.overlay.panel.log(String(message));
  }

  function overlayPlan() {
    var source = null;
    try {
      source = RNL.bridge.captureFrame(state.video, null, { maxWidth: 320, quality: 0.5 });
    } catch (err) {
      source = null;
    }
    return RNL.settings.toOverlayPlan(state.settings, {
      url: location.href,
      videoSrc: (state.video && (state.video.currentSrc || state.video.src)) || '',
      width: source && source.source.width,
      height: source && source.source.height,
      title: document.title
    });
  }

  function updateCli() {
    if (!state.overlay || !state.overlay.panel) return;
    var plan = overlayPlan();
    var command =
      'python -m rednote_translator run --url "' + (plan.source.url || '<video url>') + '"' +
      ' --overlay-plan rednote-lens-plan.json';
    state.overlay.panel.setCli(command);
  }

  function downloadBlob(name, text, type) {
    var blob = new Blob([text], { type: type || 'application/json' });
    var url = URL.createObjectURL(blob);
    var anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = name;
    anchor.style.display = 'none';
    (document.body || document.documentElement).appendChild(anchor);
    anchor.click();
    setTimeout(function () {
      anchor.remove();
      URL.revokeObjectURL(url);
    }, 500);
  }

  function savePlan() {
    var plan = overlayPlan();
    downloadBlob('rednote-lens-plan.json', JSON.stringify(plan, null, 2));
    state.overlay.toast('Render plan saved');
    updateCli();
    return plan;
  }

  function exportLabel(job) {
    if (job.state === 'done') return 'Done · ' + (job.output || 'output.mp4');
    if (job.state === 'failed') return 'Failed';
    if (job.state === 'queued') return 'Queued';
    var percent = job.progress ? Math.round(job.progress * 100) + '% · ' : '';
    return percent + (job.stage || 'Rendering…');
  }

  function startExport() {
    var bridge = state.bridge;
    return bridge.health(true).then(function (health) {
      if (!health || !health.ok) throw new Error('Start the local bridge to render');
      var plan = overlayPlan();
      state.overlay.panel.setJob({ state: 'running', label: 'Starting render…' });
      return bridge.startExport(plan).then(function (job) {
        state.exportJobId = job.id;
        state.overlay.toast('Render started · ' + job.id);
        log('Render job ' + job.id + ' started');
        pollExport(job.id);
        return job;
      });
    });
  }

  function pollExport(id) {
    clearInterval(state.exportTimer);
    var failures = 0;
    state.exportTimer = setInterval(function () {
      state.bridge.exportStatus(id).then(
        function (job) {
          failures = 0;
          state.overlay.panel.setJob({
            state: job.state,
            label: exportLabel(job),
            log: (job.log || '').slice(-4000),
            downloadUrl: job.output ? state.bridge.artifactUrl(id, job.output) : ''
          });
          if (job.state === 'done') {
            clearInterval(state.exportTimer);
            state.overlay.toast('Render finished — download ready');
          } else if (job.state === 'failed') {
            clearInterval(state.exportTimer);
            state.overlay.toast('Render failed — check the job log', 'bad');
          }
        },
        function (error) {
          failures += 1;
          if (failures > 5) {
            clearInterval(state.exportTimer);
            state.overlay.panel.setJob({ state: 'failed', label: error.message || 'Lost the bridge' });
          }
        }
      );
    }, 2000);
  }

  /* ------------------------------------------------------------ shortcuts */
  function isTyping(event) {
    var target = event.target;
    if (!target || !target.tagName) return false;
    var tag = target.tagName.toLowerCase();
    return tag === 'input' || tag === 'textarea' || tag === 'select' || target.isContentEditable;
  }

  function onKeyDown(event) {
    if (!state.overlay) return;
    if (event.key === 'Escape' && state.overlay.settings.editMode) {
      state.overlay.setEditMode(false);
      persistSettings('edit');
      return;
    }
    if (!event.altKey || event.ctrlKey || event.metaKey) return;
    if (isTyping(event)) return;
    var key = event.key.toLowerCase();
    if (key === 'b') {
      event.preventDefault();
      state.overlay.mutate(function (draft) {
        draft.blur.enabled = !draft.blur.enabled;
      }, 'shortcut-blur');
      state.overlay.toast(state.overlay.settings.blur.enabled ? 'Blur on' : 'Blur off');
    } else if (key === 'c') {
      event.preventDefault();
      state.overlay.mutate(function (draft) {
        draft.captions.enabled = !draft.captions.enabled;
      }, 'shortcut-captions');
      state.overlay.toast(state.overlay.settings.captions.enabled ? 'Captions on' : 'Captions off');
    } else if (key === 'e') {
      event.preventDefault();
      state.overlay.setEditMode(!state.overlay.settings.editMode);
      persistSettings('edit');
      state.overlay.toast(
        state.overlay.settings.editMode ? 'Edit mode — drag the bands' : 'Edit mode off'
      );
    } else if (key === 'p') {
      event.preventDefault();
      state.overlay.setPanelOpen(!state.overlay.settings.panelOpen);
    } else if (key === 'l') {
      event.preventDefault();
      state.overlay.setPanelOpen(true, 'live');
      state.engine.connect(true).catch(function (error) {
        state.overlay.toast(error.message, 'bad');
      });
    }
  }

  /* ------------------------------------------------------------- messages */
  function onMessage(message) {
    if (!message || !state.overlay) return;
    if (message.type !== 'rnl:command') return;
    var command = message.command;
    if (command === 'toggle-panel') state.overlay.setPanelOpen(!state.overlay.settings.panelOpen);
    else if (command === 'toggle-edit') {
      state.overlay.setEditMode(!state.overlay.settings.editMode);
      state.overlay.setPanelOpen(true, 'blur');
    } else if (command === 'toggle-blur') {
      state.overlay.mutate(function (draft) {
        draft.blur.enabled = !draft.blur.enabled;
      }, 'command-blur');
    } else if (command === 'toggle-captions') {
      state.overlay.mutate(function (draft) {
        draft.captions.enabled = !draft.captions.enabled;
      }, 'command-captions');
    } else if (command === 'detect-band') {
      state.engine.detectBand().catch(function () {});
    }
  }

  function onStorageChanged(changes, area) {
    if (area !== 'local' || !state.overlay) return;
    var relevant = Object.keys(changes).some(function (key) {
      return key === HOST_KEY || key === GLOBAL_KEY;
    });
    if (!relevant) return;
    loadSettings().then(function (settings) {
      settings.panelOpen = state.overlay.settings.panelOpen;
      settings.editMode = state.overlay.settings.editMode;
      state.settings = RNL.settings.normalizeSettings(settings);
      state.bridge.setUrl(state.settings.live.bridgeUrl);
      state.engine.setSettings(state.settings);
      state.modeSignature = modeSignature(state.settings);
    });
  }

  /* ----------------------------------------------------------------- boot */
  function boot() {
    if (state.booted) return;
    state.booted = true;
    loadSettings()
      .then(function () {
        ensureVideo();
        state.observer = new MutationObserver(function (mutations) {
          for (var i = 0; i < mutations.length; i += 1) {
            if (mutations[i].addedNodes && mutations[i].addedNodes.length) {
              scheduleVideoCheck();
              return;
            }
          }
        });
        if (document.body) state.observer.observe(document.body, { childList: true, subtree: true });
        setInterval(scheduleVideoCheck, 4000);
      })
      .catch(function (error) {
        console.warn('[RedNote Lens] boot failed', error);
      });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }

  window.addEventListener('keydown', onKeyDown, true);
  if (IS_EXTENSION && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener(function (message) {
      onMessage(message);
    });
  }
  if (IS_EXTENSION && chrome.storage && chrome.storage.onChanged) {
    chrome.storage.onChanged.addListener(onStorageChanged);
  }
})();
