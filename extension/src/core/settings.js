/* RedNote Lens — settings schema, defaults and sanitising.
 *
 * Settings are persisted per origin in chrome.storage.local (full layout) and
 * mirrored to chrome.storage.sync for small things (popup preferences). Every
 * value that reaches the DOM goes through `normalizeSettings`, so a corrupted
 * or hand-edited storage entry can never produce a 4000px blur or NaN styles.
 */
(function (root) {
  'use strict';

  var RNL = (root.RNL = root.RNL || {});
  var geo = RNL.geometry;

  var SCHEMA_VERSION = 3;

  var ANCHORS = [
    'top-left',
    'top-center',
    'top-right',
    'middle-left',
    'middle-center',
    'middle-right',
    'bottom-left',
    'bottom-center',
    'bottom-right'
  ];

  var CAPTION_MODES = ['live', 'cues', 'manual'];

  function defaultSettings() {
    return {
      version: SCHEMA_VERSION,
      enabled: true,
      panelOpen: false,
      editMode: false,
      blur: {
        enabled: true,
        zones: [
          {
            id: 'band',
            name: 'Caption band',
            enabled: true,
            rect: { x: 0.06, y: 0.775, w: 0.88, h: 0.13 },
            radius: 20,
            feather: 10,
            opacity: 1,
            dim: 0.15,
            shape: 'rect'
          }
        ],
        selectedId: 'band'
      },
      captions: {
        enabled: true,
        mode: 'live',
        text: 'Captions appear here — open the panel to change the text.',
        srt: '',
        translate: true,
        sourceLang: 'ja',
        targetLang: 'en',
        box: { x: 0.06, y: 0.755, w: 0.88 },
        anchor: 'bottom-center',
        align: 'center',
        grow: 'up',
        size: 28,
        weight: 600,
        color: '#ffffff',
        background: true,
        bgColor: '#000000',
        bgOpacity: 0.55,
        outline: 3,
        radius: 12,
        lineHeight: 1.34,
        letterSpacing: 0,
        uppercase: false,
        maxChars: 38,
        maxLines: 3,
        holdMs: 2600,
        badge: true
      },
      live: {
        bridgeUrl: 'http://127.0.0.1:8765',
        bridgeToken: '',
        fps: 1.2,
        region: 'blur', // 'blur' = OCR the selected blur band, 'full' = whole frame
        autoTranslate: true,
        showOriginal: false,
        minConfidence: 0,
        cropPadding: 0.15,
        autoHide: true
      },
      export: {
        crf: 20,
        preset: 'medium',
        audioMode: 'mix',
        burnBlur: true,
        burnCaptions: true
      },
      hints: {
        dismissedWelcome: false
      }
    };
  }

  function isObject(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
  }

  function pick(value, fallback) {
    return value === undefined || value === null ? fallback : value;
  }

  function clampNumber(value, fallback, lo, hi) {
    var n = Number(value);
    if (!Number.isFinite(n)) return fallback;
    return Math.min(hi, Math.max(lo, n));
  }

  function oneOf(value, options, fallback) {
    return options.indexOf(value) === -1 ? fallback : value;
  }

  function colour(value, fallback) {
    if (typeof value !== 'string') return fallback;
    var text = value.trim();
    if (/^#[0-9a-f]{3,8}$/i.test(text)) return text;
    if (/^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*(,\s*(0|1|0?\.\d+)\s*)?\)$/i.test(text)) {
      return text;
    }
    return fallback;
  }

  function makeZone(raw, index, fallbackRect) {
    var zone = isObject(raw) ? raw : {};
    var id = typeof zone.id === 'string' && /^[\w-]{1,40}$/.test(zone.id) ? zone.id : 'zone-' + index;
    var shape = oneOf(zone.shape, ['rect', 'ellipse'], 'rect');
    return {
      id: id,
      name: typeof zone.name === 'string' ? zone.name.slice(0, 48) : 'Zone ' + (index + 1),
      enabled: zone.enabled !== false,
      rect: geo.toRect(zone.rect, fallbackRect || { x: 0.06, y: 0.77, w: 0.88, h: 0.13 }),
      radius: clampNumber(zone.radius, 20, 0, 80),
      feather: clampNumber(zone.feather, 10, 0, 60),
      opacity: clampNumber(zone.opacity, 1, 0, 1),
      dim: clampNumber(zone.dim, 0.15, 0, 0.85),
      shape: shape
    };
  }

  function normalizeSettings(raw, base) {
    var source = isObject(raw) ? raw : {};
    var defaults = base || defaultSettings();
    var out = defaultSettings();

    out.version = SCHEMA_VERSION;
    out.enabled = source.enabled !== false;
    out.panelOpen = !!source.panelOpen;
    out.editMode = !!source.editMode;

    var blur = isObject(source.blur) ? source.blur : {};
    out.blur.enabled = blur.enabled !== false;
    var zones = Array.isArray(blur.zones) ? blur.zones.slice(0, 8) : null;
    if (zones) {
      out.blur.zones = zones.map(function (zone, index) {
        return makeZone(zone, index);
      });
      if (!out.blur.zones.length) out.blur.zones = defaults.blur.zones.slice();
    } else {
      out.blur.zones = defaults.blur.zones.slice();
    }
    var ids = out.blur.zones.map(function (zone) {
      return zone.id;
    });
    out.blur.selectedId = ids.indexOf(blur.selectedId) === -1 ? ids[0] : blur.selectedId;

    var captions = isObject(source.captions) ? source.captions : {};
    var c = out.captions;
    c.enabled = captions.enabled !== false;
    c.mode = oneOf(captions.mode, CAPTION_MODES, 'live');
    c.text = typeof captions.text === 'string' ? captions.text.slice(0, 4000) : c.text;
    c.srt = typeof captions.srt === 'string' ? captions.srt.slice(0, 400000) : '';
    c.translate = captions.translate !== false;
    c.sourceLang = typeof captions.sourceLang === 'string' ? captions.sourceLang.slice(0, 12) : 'ja';
    c.targetLang = typeof captions.targetLang === 'string' ? captions.targetLang.slice(0, 12) : 'en';

    var box = isObject(captions.box) ? captions.box : {};
    c.box = {
      x: clampNumber(box.x, defaults.captions.box.x, 0, 1),
      y: clampNumber(box.y, defaults.captions.box.y, 0, 1),
      w: clampNumber(box.w, defaults.captions.box.w, 0.15, 1)
    };
    c.anchor = oneOf(captions.anchor, ANCHORS, 'bottom-center');
    c.align = oneOf(captions.align, ['left', 'center', 'right'], 'center');
    c.grow = oneOf(captions.grow, ['up', 'down'], 'up');
    c.size = clampNumber(captions.size, 28, 10, 120);
    c.weight = clampNumber(captions.weight, 600, 300, 900);
    c.color = colour(captions.color, '#ffffff');
    c.background = captions.background !== false;
    c.bgColor = colour(captions.bgColor, '#000000');
    c.bgOpacity = clampNumber(captions.bgOpacity, 0.55, 0, 1);
    c.outline = clampNumber(captions.outline, 3, 0, 10);
    c.radius = clampNumber(captions.radius, 12, 0, 40);
    c.lineHeight = clampNumber(captions.lineHeight, 1.34, 1, 2);
    c.letterSpacing = clampNumber(captions.letterSpacing, 0, -2, 6);
    c.uppercase = !!captions.uppercase;
    c.maxChars = clampNumber(captions.maxChars, 38, 12, 90);
    c.maxLines = clampNumber(captions.maxLines, 3, 1, 6);
    c.holdMs = clampNumber(captions.holdMs, 2600, 400, 12000);
    c.badge = captions.badge !== false;

    var live = isObject(source.live) ? source.live : {};
    out.live.bridgeUrl = typeof live.bridgeUrl === 'string' && /^https?:\/\//.test(live.bridgeUrl)
      ? live.bridgeUrl.replace(/\/+$/, '').slice(0, 200)
      : 'http://127.0.0.1:8765';
    out.live.bridgeToken = typeof live.bridgeToken === 'string'
      ? live.bridgeToken.trim().slice(0, 120)
      : '';
    out.live.fps = clampNumber(live.fps, 1.2, 0.2, 6);
    out.live.region = oneOf(live.region, ['blur', 'full'], 'blur');
    out.live.autoTranslate = live.autoTranslate !== false;
    out.live.showOriginal = !!live.showOriginal;
    out.live.minConfidence = clampNumber(live.minConfidence, 0, 0, 1);
    out.live.cropPadding = clampNumber(live.cropPadding, 0.15, 0, 0.5);
    out.live.autoHide = live.autoHide !== false;

    var exp = isObject(source.export) ? source.export : {};
    out.export.crf = clampNumber(exp.crf, 20, 12, 32);
    out.export.preset = oneOf(exp.preset, ['veryfast', 'fast', 'medium', 'slow'], 'medium');
    out.export.audioMode = oneOf(exp.audioMode, ['mix', 'replace'], 'mix');
    out.export.burnBlur = exp.burnBlur !== false;
    out.export.burnCaptions = exp.burnCaptions !== false;

    var hints = isObject(source.hints) ? source.hints : {};
    out.hints.dismissedWelcome = !!hints.dismissedWelcome;

    return out;
  }

  /** Deep merge used for per-site overrides (objects merge, arrays replace). */
  function mergeSettings(base, patch) {
    var out = {};
    Object.keys(base || {}).forEach(function (key) {
      out[key] = base[key];
    });
    if (!isObject(patch)) return out;
    Object.keys(patch).forEach(function (key) {
      var value = patch[key];
      if (isObject(value) && isObject(out[key])) {
        out[key] = mergeSettings(out[key], value);
      } else if (value !== undefined) {
        out[key] = value;
      }
    });
    return out;
  }

  function newZone(id, rect) {
    var zone = makeZone({ id: id, name: 'Zone', rect: rect }, 0);
    return zone;
  }

  /**
   * Settings that only describe the overlay for this tab. The export hand-off
   * and the bridge never need UI state, so strip it.
   */
  function toOverlayPlan(settings, meta) {
    var info = meta || {};
    return {
      kind: 'rednote-lens/overlay-plan',
      version: 1,
      createdAt: new Date().toISOString(),
      source: {
        url: info.url || '',
        videoSrc: info.videoSrc || '',
        width: info.width || 0,
        height: info.height || 0,
        title: info.title || ''
      },
      blur: {
        enabled: settings.blur.enabled,
        zones: settings.blur.zones.map(function (zone) {
          return {
            id: zone.id,
            name: zone.name,
            enabled: zone.enabled,
            rect: zone.rect,
            radius: zone.radius,
            feather: zone.feather,
            opacity: zone.opacity,
            dim: zone.dim,
            shape: zone.shape
          };
        })
      },
      captions: {
        enabled: settings.captions.enabled,
        mode: settings.captions.mode,
        box: settings.captions.box,
        anchor: settings.captions.anchor,
        align: settings.captions.align,
        grow: settings.captions.grow,
        size: settings.captions.size,
        color: settings.captions.color,
        bgColor: settings.captions.bgColor,
        bgOpacity: settings.captions.background ? settings.captions.bgOpacity : 0,
        outline: settings.captions.outline,
        radius: settings.captions.radius,
        maxChars: settings.captions.maxChars,
        uppercase: settings.captions.uppercase,
        targetLang: settings.captions.targetLang
      },
      export: {
        crf: settings.export.crf,
        preset: settings.export.preset,
        audioMode: settings.export.audioMode,
        burnBlur: settings.export.burnBlur,
        burnCaptions: settings.export.burnCaptions
      },
      transcript: settings.captions.srt ? settings.captions.srt.slice(0, 200000) : ''
    };
  }

  RNL.settings = {
    SCHEMA_VERSION: SCHEMA_VERSION,
    ANCHORS: ANCHORS,
    CAPTION_MODES: CAPTION_MODES,
    defaultSettings: defaultSettings,
    normalizeSettings: normalizeSettings,
    mergeSettings: mergeSettings,
    newZone: newZone,
    toOverlayPlan: toOverlayPlan
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);
