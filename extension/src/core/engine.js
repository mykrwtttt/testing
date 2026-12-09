/* RedNote Lens — the caption engine.
 *
 * One place that decides *what* text is on screen: manual text, an imported
 * subtitle file, or live OCR of the video pixels through the bridge. The
 * content script, the popup-driven toggles and the demo page all drive this
 * same object, which is why the demo is a truthful preview instead of a mock.
 */
(function (root) {
  'use strict';

  var RNL = (root.RNL = root.RNL || {});
  var cues = RNL.cues;

  function noop() {}

  function createEngine(options) {
    var opts = options || {};
    var overlay = opts.overlay;
    if (!overlay) throw new Error('createEngine needs an overlay');
    var getVideo = opts.getVideo || function () {
      return overlay.video;
    };
    var getBridge = opts.getBridge || function () {
      return null;
    };
    var onStatus = typeof opts.onStatus === 'function' ? opts.onStatus : noop;
    var onLog = typeof opts.onLog === 'function' ? opts.onLog : noop;
    var onMetrics = typeof opts.onMetrics === 'function' ? opts.onMetrics : noop;
    var onFrame = typeof opts.onFrame === 'function' ? opts.onFrame : noop;

    var state = {
      mode: '',
      liveTimer: null,
      cueRaf: 0,
      inFlight: false,
      serial: 0,
      cueSerial: 0,
      lastCueId: '',
      lastOcrText: '',
      holder: null,
      scanTimes: [],
      captions: 0,
      latency: 0,
      bridgeReady: false,
      taintedWarned: false,
      healthTimer: null,
      translator: null,
      translatorLang: '',
      cueList: null,
      cueKey: ''
    };

    function settings() {
      return overlay.settings;
    }

    function video() {
      return getVideo();
    }

    /* ------------------------------------------------------------ state */
    function metrics() {
      var now = Date.now();
      state.scanTimes = state.scanTimes.filter(function (stamp) {
        return now - stamp < 60000;
      });
      return {
        scansPerMinute: state.scanTimes.length,
        latency: Math.round(state.latency),
        captions: state.captions
      };
    }

    function emitMetrics() {
      onMetrics(metrics());
    }

    function setStatus(label, tone, extra) {
      onStatus(Object.assign({ label: label, tone: tone || 'muted' }, extra || {}));
    }

    function holder() {
      if (!state.holder) {
        state.holder = cues.createCaptionHolder({ holdMs: settings().captions.holdMs });
      }
      return state.holder;
    }

    function show(text, original, badge, stale) {
      if (!text) {
        overlay.clearCaption();
        return;
      }
      overlay.setCaption({ text: text, original: original || '', badge: badge, stale: !!stale });
    }

    /* --------------------------------------------------------- translator */
    function translator() {
      var conf = settings().captions;
      var key = conf.sourceLang + '>' + conf.targetLang;
      if (state.translator && state.translatorLang === key) return state.translator;
      state.translator = RNL.translate.createTranslator({
        bridge: getBridge(),
        sourceLang: conf.sourceLang,
        targetLang: conf.targetLang,
        onStatus: function (status) {
          if (status && status.label) onLog(status.label);
        }
      });
      state.translatorLang = key;
      return state.translator;
    }

    function hasCjk(text) {
      return /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9faf\uff66-\uff9f]/.test(String(text || ''));
    }

    /* --------------------------------------------------------------- cues */
    function loadCues() {
      var srt = settings().captions.srt || '';
      var conf = settings().captions;
      var key = conf.sourceLang + '>' + conf.targetLang + ':' + srt.length + ':' + srt.slice(0, 32);
      if (key !== state.cueKey) {
        state.cueKey = key;
        state.cueList = cues.parseSubtitles(srt);
      }
      return state.cueList || [];
    }

    function startCues() {
      stopCues();
      var list = loadCues();
      if (!list.length) {
        overlay.clearCaption();
        if (settings().captions.srt) onLog('No valid cues found in the subtitle text');
        return;
      }
      var tick = function () {
        var element = video();
        if (!element) return;
        var time = element.currentTime || 0;
        var cue = cues.cueAt(list, time);
        var id = cue ? cue.start + ':' + cue.end + ':' + cue.text : '';
        if (id !== state.lastCueId) {
          state.lastCueId = id;
          if (!cue) overlay.clearCaption();
          else showCue(cue);
        }
        state.cueRaf = requestAnimationFrame(tick);
      };
      state.cueRaf = requestAnimationFrame(tick);
    }

    function stopCues() {
      if (state.cueRaf) cancelAnimationFrame(state.cueRaf);
      state.cueRaf = 0;
      state.lastCueId = '';
    }

    function showCue(cue) {
      var conf = settings().captions;
      var badge = conf.translate ? 'SUBS' : 'SUBS · JA';
      var needsTranslation = conf.translate && hasCjk(cue.text);
      if (!needsTranslation) {
        show(cue.text, '', badge);
        return;
      }
      show(cue.text, '', badge, true);
      var serial = (state.cueSerial += 1);
      translator()
        .translate([cue.text])
        .then(
          function (results) {
            if (serial !== state.cueSerial) return;
            var translation = results && results[0] && results[0].translation;
            if (translation) show(translation, cue.text, 'SUBS');
            else show(cue.text, '', 'SUBS · JA');
          },
          function () {
            if (serial === state.cueSerial) show(cue.text, '', 'SUBS · JA');
          }
        );
    }

    /* --------------------------------------------------------------- live */
    /** Sync canvas first; fall back to stream capture for CORS-tainted media. */
    function grabFrame(element, rect, options) {
      try {
        return Promise.resolve(RNL.bridge.captureFrame(element, rect, options));
      } catch (error) {
        if (
          error &&
          error.code === 'tainted-canvas' &&
          typeof RNL.bridge.captureFrameAsync === 'function'
        ) {
          onLog('Direct capture blocked (CDN video) — using the player stream');
          return RNL.bridge.captureFrameAsync(element, rect, options);
        }
        return Promise.reject(error);
      }
    }

    function cropRect() {
      var conf = settings();
      if (conf.live.region === 'full') return null;
      var zones = conf.blur.zones.filter(function (zone) {
        return zone.enabled;
      });
      if (!zones.length) return null;
      var zone =
        zones.filter(function (item) {
          return item.id === conf.blur.selectedId;
        })[0] || zones[0];
      var pad = conf.live.cropPadding;
      return RNL.geometry.padRect(zone.rect, pad * zone.rect.w, pad * zone.rect.h);
    }

    function startLive() {
      stopLive();
      var interval = Math.max(250, 1000 / Math.max(0.2, settings().live.fps));
      state.liveTimer = setInterval(liveTick, interval);
    }

    function stopLive() {
      if (state.liveTimer) clearInterval(state.liveTimer);
      state.liveTimer = null;
    }

    function liveTick() {
      var conf = settings();
      var bridge = getBridge();
      var element = video();
      if (!conf.enabled || !conf.captions.enabled || conf.captions.mode !== 'live') return;
      if (!element || element.paused || element.ended) return;
      if (state.inFlight || !bridge || !state.bridgeReady) return;

      var serial = (state.serial += 1);
      state.inFlight = true;
      var started = (root.performance || Date).now();
      setStatus('Reading captions…', 'ok');
      var capture = null;

      grabFrame(element, cropRect(), {
        maxWidth: conf.live.region === 'full' ? 960 : 900,
        quality: 0.72
      })
        .then(function (frame) {
          capture = frame;
          onFrame(capture.dataUrl);
          return bridge.ocr({
            image: capture.dataUrl,
            source: conf.captions.sourceLang,
            target: conf.captions.targetLang,
            translate: conf.live.autoTranslate && conf.captions.translate,
            width: capture.width,
            height: capture.height
          });
        })
        .then(function (result) {
          if (serial !== state.serial) return;
          state.latency = (root.performance || Date).now() - started;
          state.scanTimes.push(Date.now());

          var source = String((result && result.text) || '').trim();
          var translation = String((result && result.translation) || '').trim();
          var confidence = result && typeof result.confidence === 'number' ? result.confidence : 1;
          if (confidence < conf.live.minConfidence) return;

          var wantsEnglish = conf.live.autoTranslate && conf.captions.translate;
          var display = holder().update(wantsEnglish ? translation || source : source, Date.now());

          if (!display.text) {
            if (conf.live.autoHide) overlay.clearCaption();
            state.lastOcrText = '';
            setStatus('Watching for captions', 'ok');
            emitMetrics();
            return;
          }
          if (display.text !== state.lastOcrText) {
            state.lastOcrText = display.text;
            state.captions += 1;
          }
          show(
            display.text,
            source,
            'LIVE · ' + (translation ? 'EN' : 'OCR'),
            display.stale
          );
          if (source) {
            onLog(
              'OCR “' + source.slice(0, 46) + '”' +
                (translation ? ' → “' + translation.slice(0, 46) + '”' : '')
            );
          }
          setStatus('Bridge ready · live OCR', 'ok');
          emitMetrics();
        })
        .catch(function (error) {
          if (serial !== state.serial) return;
          state.latency = 0;
          if (error && error.code === 'tainted-canvas') {
            state.bridgeReady = state.bridgeReady;
            if (!state.taintedWarned) {
              state.taintedWarned = true;
              setStatus('This video blocks frame capture — use subtitles', 'bad');
              onLog(error.message);
            }
            stopLive();
            return;
          }
          state.bridgeReady = false;
          setStatus((error && error.message) || 'OCR failed', 'bad');
          onLog((error && error.message) || 'OCR failed');
        })
        .finally(function () {
          state.inFlight = false;
        });
    }

    /* --------------------------------------------------------------- modes */
    function applyMode() {
      stopLive();
      stopCues();
      var conf = settings();
      state.mode = conf.captions.mode;
      state.holder = null;

      if (!conf.enabled || !conf.captions.enabled) {
        overlay.clearCaption();
        return;
      }
      if (state.mode === 'manual') {
        show(conf.captions.text, '', 'MANUAL');
        return;
      }
      if (state.mode === 'cues') {
        startCues();
        return;
      }
      overlay.clearCaption();
      state.lastOcrText = '';
      startLive();
      if (!state.bridgeReady && getBridge()) connect(false);
    }

    /* ------------------------------------------------------------- bridge */
    function connect(force) {
      var bridge = getBridge();
      if (!bridge) {
        setStatus('Browser-only mode', 'muted');
        return Promise.resolve(null);
      }
      setStatus('Checking bridge…', 'muted');
      return bridge.health(!!force).then(function (health) {
        if (!health || !health.ok) {
          state.bridgeReady = false;
          setStatus(
            health && health.error
              ? 'Bridge offline — load a subtitle file'
              : 'Bridge offline',
            'bad'
          );
          onLog((health && health.error) || 'Bridge is not running');
          return health;
        }
        state.bridgeReady = true;
        setStatus('Bridge ready · ' + (health.translator || 'ocr'), 'ok');
        onLog('Bridge connected · OCR ' + (health.ocr ? 'on' : 'off') + ' · ' + health.translator);
        if (settings().captions.mode === 'live' && !state.liveTimer) startLive();
        return health;
      });
    }

    function startHealthPolling() {
      if (state.healthTimer) return;
      state.healthTimer = setInterval(function () {
        if (root.document && root.document.hidden) return;
        if (settings().captions.mode !== 'live') return;
        if (!state.bridgeReady) connect(false);
      }, 20000);
    }

    /* ------------------------------------------------------------ actions */
    function testFrame() {
      var bridge = getBridge();
      var element = video();
      if (!bridge || !element) return Promise.reject(new Error('No video or bridge available'));
      var started = (root.performance || Date).now();
      return grabFrame(element, cropRect(), { maxWidth: 960, quality: 0.75 })
        .then(function (capture) {
          onFrame(capture.dataUrl);
          return bridge.ocr({
            image: capture.dataUrl,
            source: settings().captions.sourceLang,
            target: settings().captions.targetLang,
            translate: true,
            width: capture.width,
            height: capture.height
          });
        })
        .then(function (result) {
          var ms = Math.round((root.performance || Date).now() - started);
          state.latency = ms;
          emitMetrics();
          onLog(
            'Test frame ' + capture.width + '×' + capture.height + ' in ' + ms + ' ms: ' +
              JSON.stringify((result && result.text) || '')
          );
          if (result && result.text) {
            onLog('→ ' + (result.translation || '(no translation)'));
            show(
              settings().live.autoTranslate ? result.translation || result.text : result.text,
              result.text,
              'TEST'
            );
          }
          return result;
        });
    }

    function detectBand() {
      var bridge = getBridge();
      var element = video();
      if (!bridge || !element) return Promise.reject(new Error('No video or bridge available'));
      return bridge.health(true).then(function (health) {
        if (!health || !health.ok) throw new Error('Start the bridge to auto-find the band');
        return grabFrame(element, null, { maxWidth: 960, quality: 0.75 })
          .then(function (capture) {
            onFrame(capture.dataUrl);
            return bridge.detect({
              image: capture.dataUrl,
              width: capture.source.width,
              height: capture.source.height
            });
          })
          .then(function (result) {
            if (!result || !result.region) throw new Error('No caption band found in this frame');
            overlay.mutate(function (draft) {
              var zone =
                draft.blur.zones.filter(function (item) {
                  return item.id === draft.blur.selectedId;
                })[0] || draft.blur.zones[0];
              if (!zone) return;
              zone.rect = RNL.geometry.toRect(result.region, result.region);
              zone.enabled = true;
              draft.blur.selectedId = zone.id;
            }, 'auto-band');
            overlay.setEditMode(true);
            overlay.toast('Found the band — adjust it if needed');
            onLog('Detected band ' + JSON.stringify(result.region));
            return result;
          });
      });
    }

    function translateSubtitles() {
      var list = loadCues();
      if (!list.length) return Promise.reject(new Error('Load an SRT/VTT file first'));
      var unique = new Map();
      list.forEach(function (cue) {
        if (cue.text && !unique.has(cue.text)) unique.set(cue.text, '');
      });
      var texts = Array.from(unique.keys());
      if (!texts.length) return Promise.reject(new Error('The subtitle file is empty'));
      onLog('Translating ' + texts.length + ' subtitle lines…');
      return translator()
        .translate(texts)
        .then(function (results) {
          var translated = 0;
          results.forEach(function (result) {
            if (result.translation) {
              unique.set(result.source, result.translation);
              translated += 1;
            }
          });
          if (!translated) throw new Error('No translations came back (bridge offline?)');
          var output = list
            .map(function (cue, index) {
              return (
                index +
                1 +
                '\n' +
                cues.formatTimestamp(cue.start, true) +
                ' --> ' +
                cues.formatTimestamp(cue.end, true) +
                '\n' +
                (unique.get(cue.text) || cue.text)
              );
            })
            .join('\n\n');
          overlay.mutate(function (draft) {
            draft.captions.srt = output + '\n';
            draft.captions.mode = 'cues';
          }, 'subtitle-translate');
          overlay.toast('Translated ' + translated + ' / ' + texts.length + ' lines');
          onLog('Subtitle translation finished (' + translated + '/' + texts.length + ')');
          return output;
        });
    }

    /* --------------------------------------------------------------- api */
    return {
      start: function () {
        startHealthPolling();
        applyMode();
        if (settings().captions.mode === 'live') connect(false);
      },
      stop: function () {
        stopLive();
        stopCues();
      },
      refresh: applyMode,
      connect: connect,
      setSettings: function (next) {
        overlay.setSettings(next);
        applyMode();
      },
      testFrame: testFrame,
      detectBand: detectBand,
      translateSubtitles: translateSubtitles,
      cropRect: cropRect,
      metrics: metrics,
      hasCues: function () {
        return loadCues().length > 0;
      },
      get bridgeReady() {
        return state.bridgeReady;
      },
      destroy: function () {
        stopLive();
        stopCues();
        if (state.healthTimer) clearInterval(state.healthTimer);
        state.healthTimer = null;
        state.translator = null;
      }
    };
  }

  RNL.createEngine = createEngine;
})(typeof globalThis !== 'undefined' ? globalThis : this);
