/* RedNote Lens — demo page.
 *
 * Runs the real overlay + engine against a local clip with burned-in Japanese
 * captions, so the layout tooling can be tried before installing anything.
 * Captions here come from a transcript fixture; switching to live OCR uses the
 * local bridge exactly like the extension does.
 */
(function () {
  'use strict';

  var RNL = window.RNL;
  if (!RNL) return;

  var DEMO_SRT = [
    '1',
    '00:00:00,000 --> 00:00:04,000',
    'We went to a café today.',
    '',
    '2',
    '00:00:04,000 --> 00:00:08,000',
    'The cake is really delicious.',
    '',
    '3',
    '00:00:08,000 --> 00:00:12,000',
    'I want to come back again!',
    ''
  ].join('\n');

  var STORAGE_KEY = 'rnl:demo:settings';
  var video = document.getElementById('video');
  var stage = document.getElementById('stage');
  var ui = {
    play: document.getElementById('play'),
    seek: document.getElementById('seek'),
    time: document.getElementById('time'),
    pill: document.getElementById('engine-pill'),
    engineLabel: document.getElementById('engine-label'),
    bridgeUrl: document.getElementById('bridge-url'),
    bridgeStatus: document.getElementById('bridge-status'),
    log: document.getElementById('log'),
    preview: document.getElementById('preview'),
    previewImg: document.getElementById('preview-img'),
    empty: document.getElementById('stage-empty')
  };

  var settings = loadSettings();
  var bridge = new RNL.bridge.BridgeClient({
    url: settings.live.bridgeUrl,
    token: settings.live.bridgeToken
  });
  var saveTimer = 0;

  function loadSettings() {
    var base = RNL.settings.defaultSettings();
    base.captions.mode = 'cues';
    base.captions.srt = DEMO_SRT;
    base.captions.translate = false;
    base.captions.size = 26;
    base.captions.box = { x: 0.07, y: 0.755, w: 0.86 };
    base.captions.badge = true;
    base.blur.zones[0].rect = { x: 0.06, y: 0.775, w: 0.88, h: 0.135 };
    base.blur.zones[0].radius = 22;
    base.blur.zones[0].feather = 8;
    base.live.bridgeUrl = 'http://127.0.0.1:8765';
    try {
      var stored = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null');
      if (stored) return RNL.settings.normalizeSettings(RNL.settings.mergeSettings(base, stored));
    } catch (err) {
      /* ignore */
    }
    return RNL.settings.normalizeSettings(base);
  }

  function save() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(function () {
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(overlay.settings));
      } catch (err) {
        /* private mode */
      }
    }, 250);
  }

  function log(message) {
    var stamp = new Date().toLocaleTimeString([], {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit'
    });
    var empty = ui.log.textContent === 'Waiting for the engine…';
    ui.log.textContent = (empty ? '' : ui.log.textContent + '\n') + '[' + stamp + '] ' + message;
    ui.log.scrollTop = ui.log.scrollHeight;
  }

  function status(label, tone) {
    // In transcript mode the bridge being offline is expected, not an error.
    if (overlay && overlay.settings.captions.mode !== 'live' && /bridge offline/i.test(label || '')) {
      label = 'Demo transcript';
      tone = '';
    }
    ui.pill.className = 'pill ' + (tone || '');
    ui.engineLabel.textContent = label;
  }

  function safePlay() {
    var result;
    try {
      result = video.play();
    } catch (err) {
      return Promise.resolve();
    }
    return result && typeof result.catch === 'function' ? result.catch(function () {}) : Promise.resolve();
  }

  var overlay = new RNL.Overlay(video, {
    settings: settings,
    bridge: bridge,
    actions: {
      connectBridge: connectBridge,
      detectBand: function () {
        return engine.detectBand();
      },
      testFrame: function () {
        return engine.testFrame();
      },
      translateSubtitles: function () {
        return engine.translateSubtitles();
      },
      startExport: function () {
        overlay.toast('Install the extension to render your current tab', 'bad');
        return Promise.resolve();
      },
      savePlan: savePlan,
      rateChanged: function () {
        engine.refresh();
      }
    },
    onChange: function (next, reason) {
      save();
      updateToolbar();
      if (reason === 'drag-end' || reason === 'zone-edit' || reason === 'auto-band') {
        log('Layout updated (' + reason + ')');
      }
    },
    onPanelToggle: function (open) {
      if (!open) return;
    }
  });

  var engine = RNL.createEngine({
    overlay: overlay,
    getVideo: function () {
      return video;
    },
    getBridge: function () {
      return bridge;
    },
    onStatus: function (payload) {
      status(payload.label || 'Ready', payload.tone || '');
    },
    onLog: log,
    onMetrics: function (metrics) {
      overlay.setMetrics(metrics);
    },
    onFrame: function (dataUrl) {
      ui.previewImg.src = dataUrl;
      ui.preview.classList.add('on');
    }
  });

  /* --------------------------------------------------------------- bridge */
  function connectBridge() {
    bridge.setUrl(overlay.settings.live.bridgeUrl);
    ui.bridgeUrl.value = overlay.settings.live.bridgeUrl;
    ui.bridgeStatus.textContent = 'Checking ' + bridge.baseUrl + ' …';
    ui.bridgeStatus.className = 'bridge-status';
    return engine.connect(true).then(function (health) {
      if (health && health.ok) {
        ui.bridgeStatus.textContent =
          'Connected · ' + (health.engine || 'OCR') + ' · ' + (health.translator || 'no translator');
        ui.bridgeStatus.className = 'bridge-status ok';
        overlay.toast('Bridge connected');
        log('Bridge connected (' + bridge.baseUrl + ')');
      } else {
        ui.bridgeStatus.textContent =
          'Offline. Run: python -m rednote_translator serve';
        ui.bridgeStatus.className = 'bridge-status bad';
        throw new Error('Bridge is not running');
      }
      return health;
    });
  }

  function setMode(mode) {
    overlay.mutate(function (draft) {
      draft.captions.mode = mode;
      if (mode === 'live') draft.captions.translate = true;
    }, 'demo-mode');
    engine.refresh();
    updateToolbar();
  }

  /* -------------------------------------------------------------- actions */
  function savePlan() {
    var plan = RNL.settings.toOverlayPlan(overlay.settings, {
      url: 'https://www.xiaohongshu.com/explore/REPLACE_ME',
      width: video.videoWidth || 720,
      height: video.videoHeight || 1280,
      title: document.title
    });
    var blob = new Blob([JSON.stringify(plan, null, 2)], { type: 'application/json' });
    var url = URL.createObjectURL(blob);
    var anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = 'rednote-lens-plan.json';
    document.body.appendChild(anchor);
    anchor.click();
    setTimeout(function () {
      anchor.remove();
      URL.revokeObjectURL(url);
    }, 400);
    overlay.toast('Plan saved');
    log('Overlay plan saved (' + plan.blur.zones.length + ' band)');
  }

  function updateToolbar() {
    var s = overlay.settings;
    document.getElementById('blur-toggle').textContent = s.blur.enabled ? 'Blur on' : 'Blur off';
    document.getElementById('blur-toggle').classList.toggle('is-on', s.blur.enabled);
    document.getElementById('edit').classList.toggle('is-on', !!s.editMode);
    var liveBtn = document.getElementById('live-mode');
    liveBtn.textContent = s.captions.mode === 'live' ? 'Back to demo transcript' : 'Switch to live OCR';
  }

  function syncTransport() {
    var duration = video.duration || 12;
    ui.seek.value = String(Math.round(((video.currentTime || 0) / duration) * 1000));
    ui.play.textContent = video.paused ? '▶' : '❚❚';
    var format = function (value) {
      var total = Math.max(0, Math.floor(value || 0));
      return Math.floor(total / 60) + ':' + String(total % 60).padStart(2, '0');
    };
    ui.time.textContent = format(video.currentTime) + ' / ' + format(duration);
  }

  /* ----------------------------------------------------------------- wire */
  document.getElementById('open-panel').addEventListener('click', function () {
    overlay.setPanelOpen(true);
  });
  document.getElementById('edit').addEventListener('click', function () {
    overlay.setEditMode(!overlay.settings.editMode);
    if (overlay.settings.editMode) overlay.setPanelOpen(true, 'blur');
    updateToolbar();
  });
  document.getElementById('blur-toggle').addEventListener('click', function () {
    overlay.mutate(function (draft) {
      draft.blur.enabled = !draft.blur.enabled;
    }, 'demo-blur');
    save();
    updateToolbar();
  });
  var peek = document.getElementById('peek');
  var peekState = null;
  function startPeek() {
    if (peekState !== null) return;
    peekState = overlay.settings.blur.enabled;
    overlay.settings.blur.enabled = false;
    overlay.repaint();
    peek.classList.add('is-on');
  }
  function stopPeek() {
    if (peekState === null) return;
    overlay.settings.blur.enabled = peekState;
    peekState = null;
    overlay.repaint();
    peek.classList.remove('is-on');
  }
  peek.addEventListener('pointerdown', startPeek);
  peek.addEventListener('pointerup', stopPeek);
  peek.addEventListener('pointerleave', stopPeek);

  document.getElementById('reset').addEventListener('click', function () {
    localStorage.removeItem(STORAGE_KEY);
    try {
      localStorage.removeItem('rnl:demo:settings');
    } catch (err) {
      /* ignore */
    }
    overlay.setSettings(loadSettings());
    engine.refresh();
    overlay.toast('Layout reset');
    updateToolbar();
    log('Layout reset to defaults');
  });

  var videoFile = document.getElementById('video-file');
  document.getElementById('load-video').addEventListener('click', function () {
    videoFile.click();
  });
  videoFile.addEventListener('change', function () {
    var file = videoFile.files && videoFile.files[0];
    if (!file) return;
    var url = URL.createObjectURL(file);
    video.src = url;
    video.loop = true;
    video.load();
    safePlay();
    ui.empty.hidden = true;
    overlay.repaint();
    log('Loaded ' + file.name);
  });

  var subsFile = document.getElementById('subs-file');
  document.getElementById('load-subs').addEventListener('click', function () {
    subsFile.click();
  });
  subsFile.addEventListener('change', function () {
    var file = subsFile.files && subsFile.files[0];
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      overlay.mutate(function (draft) {
        draft.captions.srt = String(reader.result || '');
        draft.captions.mode = 'cues';
      }, 'demo-subs');
      engine.refresh();
      updateToolbar();
      overlay.toast('Loaded ' + file.name);
      log('Subtitles loaded: ' + file.name);
    };
    reader.readAsText(file);
  });

  document.getElementById('connect').addEventListener('click', function () {
    connectBridge().catch(function (error) {
      overlay.toast(error.message, 'bad');
    });
  });
  document.getElementById('bridge-connect').addEventListener('click', function () {
    connectBridge().catch(function (error) {
      overlay.toast(error.message, 'bad');
    });
  });
  ui.bridgeUrl.addEventListener('change', function () {
    overlay.mutate(function (draft) {
      draft.live.bridgeUrl = ui.bridgeUrl.value.trim();
    }, 'demo-bridge-url');
    bridge.setUrl(overlay.settings.live.bridgeUrl);
    save();
  });
  document.getElementById('live-mode').addEventListener('click', function () {
    if (overlay.settings.captions.mode === 'live') {
      setMode('cues');
      return;
    }
    connectBridge()
      .then(function () {
        setMode('live');
        safePlay();
        log('Live OCR on — reading the burned-in captions through the bridge');
      })
      .catch(function (error) {
        overlay.toast(error.message, 'bad');
      });
  });

  ui.play.addEventListener('click', function () {
    if (video.paused) safePlay();
    else video.pause();
    syncTransport();
  });
  ui.seek.addEventListener('input', function () {
    var duration = video.duration || 12;
    video.currentTime = (Number(ui.seek.value) / 1000) * duration;
  });
  video.addEventListener('timeupdate', syncTransport);
  video.addEventListener('play', syncTransport);
  video.addEventListener('pause', syncTransport);
  video.addEventListener('loadedmetadata', function () {
    syncTransport();
    overlay.repaint();
  });
  window.addEventListener('resize', function () {
    overlay.repaint();
  });

  // Same shortcuts as the content script, plus Alt+Shift+A to test a wide box.
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && overlay.settings.editMode) {
      overlay.setEditMode(false);
      updateToolbar();
      return;
    }
    if (!event.altKey || event.ctrlKey || event.metaKey) return;
    var key = event.key.toLowerCase();
    if (key === 'p') {
      event.preventDefault();
      overlay.setPanelOpen(!overlay.settings.panelOpen);
    } else if (key === 'e') {
      event.preventDefault();
      overlay.setEditMode(!overlay.settings.editMode);
      if (overlay.settings.editMode) overlay.setPanelOpen(true, 'blur');
      updateToolbar();
    } else if (key === 'b') {
      event.preventDefault();
      overlay.mutate(function (draft) {
        draft.blur.enabled = !draft.blur.enabled;
      }, 'demo-blur');
      updateToolbar();
    } else if (key === 'c') {
      event.preventDefault();
      overlay.mutate(function (draft) {
        draft.captions.enabled = !draft.captions.enabled;
      }, 'demo-captions');
    } else if (key === 'l') {
      event.preventDefault();
      connectBridge()
        .then(function () {
          setMode('live');
        })
        .catch(function (error) {
          overlay.toast(error.message, 'bad');
        });
    } else if (key === 'a' && event.shiftKey) {
      event.preventDefault();
      stage.classList.toggle('landscape');
      setTimeout(function () {
        overlay.repaint();
      }, 60);
    }
  });

  /* ----------------------------------------------------------------- boot */
  settings = overlay.settings;
  ui.bridgeUrl.value = settings.live.bridgeUrl;
  updateToolbar();
  syncTransport();
  engine.start();
  safePlay().then(function () {
    if (video.paused) status('Press play to start', 'warn');
  });

  video.addEventListener('error', function () {
    ui.empty.hidden = false;
    log('Demo clip could not be loaded — use “Load video”.');
  });

  log('Overlay engine loaded. Transcript captions are on; bridge is optional.');
  status('Demo transcript', '');
  engine.connect(false).then(function (health) {
    if (health && health.ok) {
      ui.bridgeStatus.textContent = 'Bridge available · ' + (health.translator || 'OCR');
      ui.bridgeStatus.className = 'bridge-status ok';
    } else {
      ui.bridgeStatus.textContent = 'Offline — captions use the demo transcript.';
      ui.bridgeStatus.className = 'bridge-status';
    }
  });
})();
