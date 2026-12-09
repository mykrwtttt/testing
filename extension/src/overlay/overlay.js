/* RedNote Lens — the live overlay.
 *
 * Renders blur bands and captions on top of a <video>, with direct
 * manipulation (drag / resize) in edit mode. It knows nothing about OCR,
 * translation or storage: it takes settings in, emits changes out. That is why
 * the demo page and the extension can share it byte for byte.
 */
(function (root) {
  'use strict';

  var RNL = (root.RNL = root.RNL || {});
  var geo = RNL.geometry;
  var cueTools = RNL.cues;
  var settingsTools = RNL.settings;

  var SNAP = 0.005;

  function hexToRgb(hex) {
    var text = String(hex || '#000000').replace('#', '');
    if (text.length === 3) {
      text = text[0] + text[0] + text[1] + text[1] + text[2] + text[2];
    }
    var value = parseInt(text.slice(0, 6), 16);
    if (!Number.isFinite(value)) return { r: 0, g: 0, b: 0 };
    return { r: (value >> 16) & 255, g: (value >> 8) & 255, b: value & 255 };
  }

  function rgba(hex, alpha) {
    var rgb = hexToRgb(hex);
    return 'rgba(' + rgb.r + ', ' + rgb.g + ', ' + rgb.b + ', ' + alpha + ')';
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /**
   * @param {HTMLVideoElement} video
   * @param {object} options {settings, onChange, onSelectZone, onPanelToggle, onLog}
   */
  function Overlay(video, options) {
    var opts = options || {};
    this.video = video;
    this.settings = settingsTools.normalizeSettings(opts.settings || {});
    this.onChange = typeof opts.onChange === 'function' ? opts.onChange : function () {};
    this.onSelectZone = typeof opts.onSelectZone === 'function' ? opts.onSelectZone : function () {};
    this.onPanelToggle = typeof opts.onPanelToggle === 'function' ? opts.onPanelToggle : function () {};
    this.onLog = typeof opts.onLog === 'function' ? opts.onLog : function () {};
    this.bridge = opts.bridge || null;
    this.actions = opts.actions || {};

    this._zoneEls = new Map();
    this._lastCaption = { text: '', original: '', stale: false, badge: '' };
    this._captionEls = null;
    this._drag = null;
    this._frame = 0;
    this._destroyed = false;
    this._status = { state: 'idle', label: 'Ready', tone: 'muted' };
    this._metrics = { fps: 0, latency: 0, requests: 0 };
    this._listeners = [];
    this._build();
    if (RNL.createPanel) this.panel = RNL.createPanel(this, this.actions);
    this._boundPaint = this._paint.bind(this);
    this._bindEvents();
    this._paint();
  }

  /* --------------------------------------------------------------- build */
  Overlay.prototype._build = function () {
    var host = document.createElement('div');
    host.className = 'rnl-host';
    host.setAttribute('data-rednote-lens', 'overlay');
    host.style.cssText =
      'position:fixed;inset:0;pointer-events:none;z-index:2147483000;' +
      'contain:layout style;';
    var shadow = host.attachShadow({ mode: 'open' });
    var style = document.createElement('style');
    style.textContent = RNL.OVERLAY_CSS || '';
    shadow.appendChild(style);

    var rootEl = el('div', 'rnl-root');
    var layer = el('div', 'rnl-layer');
    var content = el('div', 'rnl-content');
    layer.appendChild(content);

    // centre guides (only visible while dragging)
    var guideV = el('div', 'rnl-guide v');
    var guideH = el('div', 'rnl-guide h');
    content.appendChild(guideV);
    content.appendChild(guideH);

    rootEl.appendChild(layer);
    shadow.appendChild(rootEl);

    this.host = host;
    this.shadow = shadow;
    this.rootEl = rootEl;
    this.layerEl = layer;
    this.contentEl = content;
    this.guideV = guideV;
    this.guideH = guideH;
    this._mount();
  };

  Overlay.prototype._mount = function () {
    var fullscreen = document.fullscreenElement;
    var parent = fullscreen && fullscreen !== this.video ? fullscreen : document.body || document.documentElement;
    if (parent && this.host.parentNode !== parent) {
      try {
        parent.appendChild(this.host);
      } catch (err) {
        (document.body || document.documentElement).appendChild(this.host);
      }
    }
  };

  /* --------------------------------------------------------------- events */
  Overlay.prototype._on = function (target, type, handler, options) {
    target.addEventListener(type, handler, options);
    this._listeners.push([target, type, handler, options]);
  };

  Overlay.prototype._bindEvents = function () {
    var self = this;
    this._on(window, 'resize', this._boundPaint);
    this._on(window, 'scroll', this._boundPaint, { passive: true, capture: true });
    this._on(document, 'fullscreenchange', function () {
      self._mount();
      self._boundPaint();
      if (document.fullscreenElement === self.video) {
        self.toast('This player fullscreens the <video> itself — overlays cannot draw over it');
      }
    });
    this._on(document, 'pointerdown', function (event) {
      if (!self.settings.editMode) return;
      var path = event.composedPath ? event.composedPath() : [];
      var tag = path[0] && path[0].dataset ? path[0].dataset : null;
      if (tag && (tag.zoneId || tag.handle || tag.caption)) return;
      // Clicking the page while editing deselects nothing; edit mode stays on.
    });
    if (typeof ResizeObserver === 'function') {
      this._resizeObserver = new ResizeObserver(function () {
        self._boundPaint();
      });
      this._resizeObserver.observe(this.video);
    }
    this._on(this.video, 'loadedmetadata', this._boundPaint);
    this._on(this.video, 'enterpictureinpicture', function () {
      self.host.style.display = 'none';
    });
    this._on(this.video, 'leavepictureinpicture', function () {
      self.host.style.display = '';
      self._boundPaint();
    });

    // Drag / resize on the shadow root, delegated.
    this._on(this.shadow, 'pointerdown', function (event) {
      self._onPointerDown(event);
    });
    this._on(window, 'pointermove', function (event) {
      self._onPointerMove(event);
    });
    this._on(window, 'pointerup', function (event) {
      self._onPointerUp(event);
    });
    this._on(window, 'pointercancel', function (event) {
      self._onPointerUp(event, true);
    });

    this._on(this.shadow, 'dblclick', function (event) {
      var path = event.composedPath ? event.composedPath() : [];
      for (var i = 0; i < path.length; i += 1) {
        var node = path[i];
        if (node && node.dataset && node.dataset.zoneId) {
          self.setPanelOpen(true, 'blur');
          self.selectZone(node.dataset.zoneId);
          return;
        }
        if (node && node.classList && node.classList.contains('rnl-caption-wrap')) {
          self.setPanelOpen(true, 'captions');
          return;
        }
      }
    });

    this._on(window, 'keydown', function (event) {
      if (!self.settings.editMode) return;
      if (!event.altKey || event.metaKey || event.ctrlKey) return;
      var step = event.shiftKey ? 0.02 : 0.005;
      var dx = 0;
      var dy = 0;
      if (event.key === 'ArrowLeft') dx = -step;
      else if (event.key === 'ArrowRight') dx = step;
      else if (event.key === 'ArrowUp') dy = -step;
      else if (event.key === 'ArrowDown') dy = step;
      else return;
      event.preventDefault();
      self._nudge(dx, dy);
    });
  };

  Overlay.prototype._nudge = function (dx, dy) {
    var self = this;
    var id = this.settings.blur.selectedId;
    var captionSelected = this._captionSelected;
    if (captionSelected) {
      this.mutate(function (draft) {
        draft.captions.box.x = geo.clamp(draft.captions.box.x + dx, 0, 1 - draft.captions.box.w);
        draft.captions.box.y = geo.clamp(draft.captions.box.y + dy, 0, 1);
      }, 'nudge');
      return;
    }
    var zone = this._zoneById(id);
    if (!zone) return;
    this.mutate(function (draft) {
      var target = self._zoneByIdIn(draft, id);
      if (!target) return;
      target.rect.x = geo.clamp(target.rect.x + dx, 0, 1 - target.rect.w);
      target.rect.y = geo.clamp(target.rect.y + dy, 0, 1 - target.rect.h);
    }, 'nudge');
  };

  /* --------------------------------------------------------------- paint */
  Overlay.prototype._paint = function () {
    if (this._destroyed) return;
    var content = geo.videoContentRect(this.video);
    if (!content.box || !content.box.width) return;
    var box = content.box;
    var pad = 2;
    this.layerEl.style.left = box.left - pad + 'px';
    this.layerEl.style.top = box.top - pad + 'px';
    this.layerEl.style.width = Math.max(0, box.width + pad * 2) + 'px';
    this.layerEl.style.height = Math.max(0, box.height + pad * 2) + 'px';
    this.contentEl.style.left = content.left - box.left + pad + 'px';
    this.contentEl.style.top = content.top - box.top + pad + 'px';
    this.contentEl.style.width = Math.max(1, content.width) + 'px';
    this.contentEl.style.height = Math.max(1, content.height) + 'px';

    this._content = content;
    this._scale = Math.max(0.2, content.height / 720);
    this._paintZones(content);
    this._paintCaption(content);
    if (this.panel) this.panel.scheduleRefresh();
  };

  Overlay.prototype._zoneById = function (id) {
    return this._zoneByIdIn(this.settings, id);
  };

  Overlay.prototype._zoneByIdIn = function (settings, id) {
    var zones = (settings.blur && settings.blur.zones) || [];
    for (var i = 0; i < zones.length; i += 1) {
      if (zones[i].id === id) return zones[i];
    }
    return null;
  };

  Overlay.prototype._paintZones = function (content) {
    var self = this;
    var zones = this.settings.blur.zones;
    var active = this.settings.enabled && this.settings.blur.enabled;
    var seen = new Set();

    zones.forEach(function (zone, index) {
      seen.add(zone.id);
      var node = self._zoneEls.get(zone.id);
      if (!node) {
        node = el('div', 'rnl-zone');
        node.dataset.zoneId = zone.id;
        node.appendChild(el('div', 'rnl-zone-fill'));
        node.appendChild(el('div', 'rnl-zone-dim'));
        node.appendChild(el('div', 'rnl-zone-tag', zone.name || 'Zone ' + (index + 1)));
        var handles = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];
        handles.forEach(function (name) {
          var handle = el('div', 'rnl-handle');
          handle.dataset.handle = name;
          handle.dataset.zoneId = zone.id;
          node.appendChild(handle);
        });
        self.contentEl.appendChild(node);
        self._zoneEls.set(zone.id, node);
      }
      node.style.left = zone.rect.x * 100 + '%';
      node.style.top = zone.rect.y * 100 + '%';
      node.style.width = zone.rect.w * 100 + '%';
      node.style.height = zone.rect.h * 100 + '%';
      node.style.borderRadius = zone.shape === 'ellipse' ? '50%' : '8px';
      node.style.display = active && zone.enabled ? '' : 'none';
      node.style.setProperty('--z-blur', Math.max(0, zone.radius * self._scale).toFixed(2) + 'px');
      node.style.setProperty('--z-opacity', String(zone.opacity));
      node.style.setProperty('--z-dim', String(zone.dim));
      var pxW = zone.rect.w * content.width;
      var pxH = zone.rect.h * content.height;
      var featherPx = zone.feather * self._scale;
      var featherPct = pxW > 0 && pxH > 0
        ? geo.clamp(Math.min(featherPx / Math.min(pxW, pxH), 0.49), 0, 0.49) * 100
        : 0;
      node.style.setProperty('--z-feather', featherPct.toFixed(1) + '%');
      node.classList.toggle('is-editing', self.settings.editMode);
      node.classList.toggle('is-selected', self.settings.editMode && zone.id === self.settings.blur.selectedId);
      var tag = node.querySelector('.rnl-zone-tag');
      if (tag) tag.textContent = (zone.name || 'Zone') + ' · ' + Math.round(zone.radius) + 'px';
    });

    // remove stale nodes
    this._zoneEls.forEach(function (node, id) {
      if (!seen.has(id)) {
        node.remove();
        self._zoneEls.delete(id);
      }
    });
  };

  Overlay.prototype._captionNodes = function () {
    if (this._captionEls) return this._captionEls;
    var wrap = el('div', 'rnl-caption-wrap');
    var badge = el('span', 'rnl-caption-badge');
    badge.appendChild(el('i', 'dot'));
    var badgeText = el('span', 'txt', 'LIVE');
    badge.appendChild(badgeText);
    var caption = el('div', 'rnl-caption');
    var text = el('span', 'rnl-caption-text');
    var original = el('span', 'rnl-caption-orig');
    caption.appendChild(text);
    caption.appendChild(original);
    wrap.appendChild(badge);
    wrap.appendChild(caption);
    this.contentEl.appendChild(wrap);
    this._captionEls = {
      wrap: wrap,
      badge: badge,
      badgeText: badgeText,
      caption: caption,
      text: text,
      original: original
    };
    return this._captionEls;
  };

  Overlay.prototype._paintCaption = function (content) {
    var nodes = this._captionNodes();
    var settings = this.settings;
    var captions = settings.captions;
    var active = settings.enabled && captions.enabled;
    var scale = this._scale;
    var box = captions.box;

    nodes.wrap.style.left = box.x * 100 + '%';
    nodes.wrap.style.width = box.w * 100 + '%';
    if (captions.grow === 'up') {
      nodes.wrap.style.bottom = (1 - box.y) * 100 + '%';
      nodes.wrap.style.top = '';
    } else {
      nodes.wrap.style.top = box.y * 100 + '%';
      nodes.wrap.style.bottom = '';
    }
    nodes.wrap.dataset.grow = captions.grow;
    nodes.wrap.style.display = active && (this._lastCaption.text || settings.editMode) ? '' : 'none';
    nodes.wrap.classList.toggle('is-editing', settings.editMode);
    nodes.wrap.classList.toggle('is-selected', settings.editMode && !!this._captionSelected);

    var fontSize = Math.max(9, captions.size * scale);
    nodes.caption.style.fontSize = fontSize.toFixed(2) + 'px';
    nodes.caption.style.fontWeight = String(captions.weight);
    nodes.caption.style.color = captions.color;
    nodes.caption.style.setProperty('--c-weight', String(captions.weight));
    nodes.caption.style.setProperty('--c-line-height', String(captions.lineHeight));
    nodes.caption.style.setProperty('--c-tracking', captions.letterSpacing + 'px');
    nodes.caption.style.setProperty('--c-radius', Math.round(captions.radius * scale) + 'px');
    nodes.caption.style.textAlign = captions.align;
    nodes.caption.style.setProperty(
      '--c-bg-opacity',
      captions.background ? String(captions.bgOpacity) : '0'
    );
    nodes.caption.style.background = captions.background
      ? rgba(captions.bgColor, captions.bgOpacity)
      : 'transparent';
    nodes.caption.dataset.bg = captions.background ? 'on' : 'off';
    nodes.caption.classList.toggle('is-upper', !!captions.uppercase);
    nodes.caption.classList.toggle('is-stale', !!this._lastCaption.stale);
    if (nodes.text) {
      // In edit mode an empty caption box still needs a size to drag.
      nodes.text.textContent = this._lastCaption.text || (settings.editMode ? 'Caption preview' : '');
    }

    var outline = captions.outline * scale;
    var shadows = [];
    if (outline > 0.4) {
      for (var angle = 0; angle < 360; angle += 45) {
        var rad = (angle * Math.PI) / 180;
        shadows.push(
          (Math.cos(rad) * outline).toFixed(2) +
            'px ' +
            (Math.sin(rad) * outline).toFixed(2) +
            'px 0 rgba(0,0,0,0.92)'
        );
      }
      shadows.push('0 ' + (outline * 1.2).toFixed(2) + 'px ' + (outline * 2).toFixed(2) + 'px rgba(0,0,0,0.55)');
    } else {
      shadows.push('0 2px 6px rgba(0,0,0,0.65)');
    }
    nodes.caption.style.setProperty('--c-shadow', shadows.join(', '));

    nodes.badge.style.display = captions.badge && this._lastCaption.badge ? '' : 'none';
    nodes.badge.classList.toggle('is-on', !!this._lastCaption.badge);
    nodes.badgeText.textContent = this._lastCaption.badge || 'LIVE';
  };

  /* ------------------------------------------------------------ captions */
  Overlay.prototype.setCaption = function (payload) {
    var data = payload || {};
    var text = String(data.text || '');
    var original = String(data.original || '');
    var wrapWidth = Math.max(12, Math.round(this.settings.captions.maxChars));
    var lines = cueTools.wrapText(text, wrapWidth);
    if (this.settings.captions.maxLines && lines.length > this.settings.captions.maxLines) {
      lines = lines.slice(0, this.settings.captions.maxLines);
      lines[lines.length - 1] = lines[lines.length - 1].replace(/[.,;:!?]?$/, '…');
    }
    this._lastCaption = {
      text: lines.join('\n').trim(),
      original: original,
      stale: !!data.stale,
      badge: data.badge === false ? '' : String(data.badge || 'LIVE')
    };
    var nodes = this._captionNodes();
    nodes.text.textContent = this._lastCaption.text;
    nodes.original.textContent = this.settings.live.showOriginal ? original : '';
    nodes.original.style.display = this.settings.live.showOriginal && original ? '' : 'none';
    this._paint();
  };

  Overlay.prototype.clearCaption = function () {
    this._lastCaption = { text: '', original: '', stale: false, badge: '' };
    this._paint();
  };

  Overlay.prototype.captionVisible = function () {
    return this.settings.enabled && this.settings.captions.enabled && !!this._lastCaption.text;
  };

  /* -------------------------------------------------------------- editing */
  Overlay.prototype._normalisePointer = function (event) {
    var content = this._content || geo.videoContentRect(this.video);
    var rect = this.contentEl.getBoundingClientRect();
    return {
      x: (event.clientX - rect.left) / Math.max(1, rect.width),
      y: (event.clientY - rect.top) / Math.max(1, rect.height),
      content: content
    };
  };

  Overlay.prototype._onPointerDown = function (event) {
    if (!this.settings.editMode || event.button !== 0) return;
    var path = event.composedPath ? event.composedPath() : [event.target];
    var zoneId = null;
    var handle = 'move';
    var isCaption = false;
    for (var i = 0; i < path.length; i += 1) {
      var node = path[i];
      if (!node || !node.dataset) continue;
      if (node.dataset.handle) handle = node.dataset.handle;
      if (node.dataset.zoneId) {
        zoneId = node.dataset.zoneId;
        break;
      }
      if (node.classList && node.classList.contains('rnl-caption-wrap')) {
        isCaption = true;
        break;
      }
    }
    if (!zoneId && !isCaption) return;
    event.preventDefault();
    event.stopPropagation();

    var point = this._normalisePointer(event);
    if (isCaption) {
      this._captionSelected = true;
      this.settings.blur.selectedId = '';
      this._drag = {
        kind: 'caption',
        handle: 'move',
        startX: point.x,
        startY: point.y,
        startBox: Object.assign({}, this.settings.captions.box)
      };
      this._emitChange('drag-start');
      this._paint();
      return;
    }

    this._captionSelected = false;
    this.settings.blur.selectedId = zoneId;
    var zone = this._zoneById(zoneId);
    this._drag = {
      kind: 'zone',
      id: zoneId,
      handle: handle,
      startX: point.x,
      startY: point.y,
      startRect: Object.assign({}, zone.rect)
    };
    this.selectZone(zoneId);
    this._paint();
  };

  Overlay.prototype._onPointerMove = function (event) {
    if (!this._drag) return;
    var point = this._normalisePointer(event);
    var dx = point.x - this._drag.startX;
    var dy = point.y - this._drag.startY;
    var fine = event.altKey;
    if (this._drag.kind === 'zone') {
      var next = geo.applyDrag(this._drag.startRect, { x: dx, y: dy }, this._drag.handle, {
        minW: 0.03,
        minH: 0.02
      });
      if (!fine) {
        next.x = geo.snap(next.x, SNAP);
        next.y = geo.snap(next.y, SNAP);
        next.w = geo.snap(next.w, SNAP);
        next.h = geo.snap(next.h, SNAP);
      }
      next = geo.toRect(next, next);
      var self = this;
      var id = this._drag.id;
      this.mutate(
        function (draft) {
          var target = self._zoneByIdIn(draft, id);
          if (target) target.rect = next;
        },
        'drag',
        { silent: true }
      );
      this._showGuides(next);
    } else if (this._drag.kind === 'caption') {
      var box = this.settings.captions.box;
      var start = this._drag.startBox;
      var x = geo.clamp(start.x + dx, 0, 1 - start.w);
      var y = geo.clamp(start.y + dy, 0, 1);
      if (!fine) {
        x = geo.snap(x, SNAP);
        y = geo.snap(y, SNAP);
      }
      this.mutate(
        function (draft) {
          draft.captions.box.x = x;
          draft.captions.box.y = y;
        },
        'drag',
        { silent: true }
      );
      this._showGuides({ x: x, y: y, w: box.w, h: 0 });
    }
  };

  Overlay.prototype._onPointerUp = function (event, cancelled) {
    if (!this._drag) return;
    var kind = this._drag.kind;
    this._drag = null;
    this._hideGuides();
    this._emitChange(cancelled ? 'drag-cancel' : 'drag-end', { kind: kind });
  };

  Overlay.prototype._showGuides = function (rect) {
    var centerX = rect.x + rect.w / 2;
    var centerY = rect.y + (rect.h || 0) / 2;
    this.guideV.classList.toggle('is-on', Math.abs(centerX - 0.5) < 0.01);
    this.guideH.classList.toggle('is-on', !!rect.h && Math.abs(centerY - 0.5) < 0.01);
  };

  Overlay.prototype._hideGuides = function () {
    this.guideV.classList.remove('is-on');
    this.guideH.classList.remove('is-on');
  };

  Overlay.prototype.selectZone = function (id) {
    this._captionSelected = false;
    this.settings.blur.selectedId = id;
    this._paintZones(this._content || geo.videoContentRect(this.video));
    this._paintCaption(this._content || geo.videoContentRect(this.video));
    this.onSelectZone(id);
  };

  Overlay.prototype.selectCaption = function () {
    this._captionSelected = true;
    this.settings.blur.selectedId = '';
    this._paint();
    this.onSelectZone('');
  };

  /* --------------------------------------------------------------- state */
  Overlay.prototype._emitChange = function (reason, extra) {
    this.onChange(this.settings, reason || 'update', extra || {});
  };

  Overlay.prototype.setSettings = function (settings) {
    this.settings = settingsTools.normalizeSettings(settings);
    this._paint();
  };

  Overlay.prototype.mutate = function (fn, reason, options) {
    var opts = options || {};
    var draft = JSON.parse(JSON.stringify(this.settings));
    try {
      fn(draft);
    } catch (err) {
      this.onLog('settings error: ' + (err && err.message));
      return;
    }
    this.settings = settingsTools.normalizeSettings(draft);
    this._paint();
    if (!opts.silent) this._emitChange(reason || 'mutate');
  };

  Overlay.prototype.setEditMode = function (on) {
    this.settings.editMode = !!on;
    if (!on) {
      this._captionSelected = false;
      this._hideGuides();
    }
    this._paint();
  };

  Overlay.prototype.setPanelOpen = function (open, tab) {
    this.settings.panelOpen = !!open;
    if (this.panel) {
      if (open) this.panel.open(tab);
      else this.panel.close();
    }
    this.onPanelToggle(!!open);
  };

  Overlay.prototype.toast = function (message, tone) {
    if (!this._toastEl) {
      this._toastEl = el('div', 'rnl-toast');
      this.rootEl.appendChild(this._toastEl);
    }
    this._toastEl.textContent = String(message || '');
    this._toastEl.classList.toggle('is-bad', tone === 'bad');
    this._toastEl.classList.add('is-on');
    var self = this;
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(function () {
      if (self._toastEl) self._toastEl.classList.remove('is-on');
    }, 2600);
  };

  Overlay.prototype.setStatus = function (status) {
    this._status = Object.assign({}, this._status, status || {});
    if (this.panel) this.panel.updateStatus(this._status, this._metrics);
  };

  Overlay.prototype.setMetrics = function (metrics) {
    this._metrics = Object.assign({}, this._metrics, metrics || {});
    if (this.panel) this.panel.updateStatus(this._status, this._metrics);
  };

  Overlay.prototype.setBridge = function (bridge) {
    this.bridge = bridge;
  };

  Overlay.prototype.destroy = function () {
    this._destroyed = true;
    this._listeners.forEach(function (entry) {
      try {
        entry[0].removeEventListener(entry[1], entry[2], entry[3]);
      } catch (err) {
        /* ignore */
      }
    });
    this._listeners = [];
    if (this._resizeObserver) this._resizeObserver.disconnect();
    if (this.panel) this.panel.destroy();
    if (this.host && this.host.parentNode) this.host.parentNode.removeChild(this.host);
  };

  /** Force a layout pass (used by the demo after changing the video's box). */
  Overlay.prototype.repaint = function () {
    this._paint();
    return this;
  };

  Overlay.prototype.snapshot = function () {
    var content = this._content || geo.videoContentRect(this.video);
    return {
      width: content.natural && content.natural.width,
      height: content.natural && content.natural.height,
      scale: this._scale || 1
    };
  };

  RNL.Overlay = Overlay;
  RNL.overlayHelpers = { hexToRgb: hexToRgb, rgba: rgba, el: el };
})(typeof globalThis !== 'undefined' ? globalThis : this);
