/* RedNote Lens — the control panel (inside the overlay's shadow root).
 *
 * Pure UI: every control reads from overlay.settings and writes through
 * overlay.mutate(). Anything that needs the bridge, storage or a download is
 * delegated to `actions` supplied by the content script.
 */
(function (root) {
  'use strict';

  var RNL = (root.RNL = root.RNL || {});
  var el = function (tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  var LOGO_SVG =
    '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">' +
    '<path d="M12 4.5C7 4.5 2.7 8.2 1.2 12c1.5 3.8 5.8 7.5 10.8 7.5S21.3 15.8 22.8 12C21.3 8.2 17 4.5 12 4.5Z" stroke="white" stroke-width="1.7"/>' +
    '<circle cx="12" cy="12" r="3.1" fill="white"/></svg>';

  var TABS = [
    { id: 'blur', label: 'Blur' },
    { id: 'captions', label: 'Captions' },
    { id: 'live', label: 'Live' },
    { id: 'export', label: 'Export' }
  ];

  function createPanel(overlay, actions) {
    return new Panel(overlay, actions || {});
  }

  function Panel(overlay, actions) {
    this.overlay = overlay;
    this.actions = actions;
    this.tab = 'blur';
    this.controls = [];
    this._zoneSignature = '';
    this._refreshQueued = false;
    this._build();
  }

  /* --------------------------------------------------------------- shell */
  Panel.prototype._build = function () {
    var self = this;
    var panel = el('div', 'rnl-panel');
    panel.hidden = true;

    var head = el('div', 'rnl-panel-head');
    var logo = el('div', 'rnl-logo');
    logo.innerHTML = LOGO_SVG;
    var titles = el('div', '');
    titles.appendChild(el('div', 'rnl-title', 'RedNote Lens'));
    titles.appendChild(el('div', 'rnl-subtitle', 'live blur · captions · export'));
    var headActions = el('div', 'rnl-head-actions');
    var masterLabel = el('label', 'rnl-switch');
    masterLabel.title = 'Enable RedNote Lens on this video';
    var master = el('input', '');
    master.type = 'checkbox';
    masterLabel.appendChild(master);
    masterLabel.appendChild(el('span', ''));
    master.addEventListener('change', function () {
      self.overlay.mutate(function (draft) {
        draft.enabled = master.checked;
      }, 'master-toggle');
    });
    headActions.appendChild(masterLabel);
    var close = el('button', 'rnl-btn is-icon', '✕');
    close.type = 'button';
    close.title = 'Close panel (Alt+P)';
    close.addEventListener('click', function () {
      self.overlay.setPanelOpen(false);
    });
    headActions.appendChild(close);
    head.appendChild(logo);
    head.appendChild(titles);
    head.appendChild(headActions);

    var tabs = el('div', 'rnl-tabs');
    TABS.forEach(function (tab) {
      var button = el('button', 'rnl-tab', tab.label);
      button.type = 'button';
      button.dataset.tab = tab.id;
      button.addEventListener('click', function () {
        self.showTab(tab.id);
      });
      tabs.appendChild(button);
    });

    var body = el('div', 'rnl-body');
    this.panes = {};
    TABS.forEach(function (tab) {
      var pane = el('div', '');
      pane.dataset.pane = tab.id;
      body.appendChild(pane);
      self.panes[tab.id] = pane;
    });

    var footer = el('div', 'rnl-footer');
    [
      ['Alt', 'B'],
      ['Alt', 'C'],
      ['Alt', 'E'],
      ['Alt', 'P']
    ].forEach(function (keys, index) {
      var label = ['blur', 'captions', 'edit', 'panel'][index];
      var wrap = el('span', '');
      wrap.appendChild(el('span', 'rnl-kbd', keys[0] + '+' + keys[1]));
      wrap.appendChild(document.createTextNode(' ' + label));
      footer.appendChild(wrap);
    });
    footer.appendChild(el('span', '', 'v0.3'));

    panel.appendChild(head);
    panel.appendChild(tabs);
    panel.appendChild(body);
    panel.appendChild(footer);
    this.overlay.rootEl.appendChild(panel);

    this.panelEl = panel;
    this.bodyEl = body;
    this.masterEl = master;
    this.closeEl = close;

    this._buildBlur(this.panes.blur);
    this._buildCaptions(this.panes.captions);
    this._buildLive(this.panes.live);
    this._buildExport(this.panes.export);

    this._makeDraggable(panel, head);
    this.showTab('blur');
    this.refresh();
  };

  Panel.prototype._makeDraggable = function (panel, handle) {
    var self = this;
    var state = null;
    handle.addEventListener('pointerdown', function (event) {
      if (event.target.closest('.rnl-switch, .rnl-btn, input, button')) return;
      var rect = panel.getBoundingClientRect();
      state = { dx: event.clientX - rect.left, dy: event.clientY - rect.top, moved: false };
      handle.setPointerCapture(event.pointerId);
    });
    handle.addEventListener('pointermove', function (event) {
      if (!state) return;
      var width = panel.offsetWidth;
      var height = panel.offsetHeight;
      var left = Math.min(Math.max(4, event.clientX - state.dx), window.innerWidth - width - 4);
      var top = Math.min(Math.max(4, event.clientY - state.dy), window.innerHeight - height - 4);
      panel.style.left = left + 'px';
      panel.style.top = top + 'px';
      panel.style.right = 'auto';
      panel.style.bottom = 'auto';
      state.moved = true;
      panel.classList.add('dragging');
    });
    handle.addEventListener('pointerup', function () {
      state = null;
      panel.classList.remove('dragging');
    });
    handle.addEventListener('dblclick', function () {
      panel.style.left = '';
      panel.style.top = '';
      panel.style.right = '';
      panel.style.bottom = '';
    });
  };

  /* ------------------------------------------------------------ primitives */
  Panel.prototype._register = function (control) {
    this.controls.push(control);
    return control;
  };

  Panel.prototype._row = function (parent, label, control, extraClass) {
    var row = el('div', 'rnl-row' + (extraClass ? ' ' + extraClass : ''));
    row.appendChild(el('label', '', label));
    if (control) row.appendChild(control);
    parent.appendChild(row);
    return row;
  };

  Panel.prototype._switch = function (parent, label, getter, setter) {
    var wrap = el('label', 'rnl-switch');
    var input = el('input', '');
    input.type = 'checkbox';
    wrap.appendChild(input);
    wrap.appendChild(el('span', ''));
    input.addEventListener('change', function () {
      setter(input.checked);
    });
    this._row(parent, label, wrap);
    return this._register({
      sync: function (settings) {
        if (document.activeElement !== input) input.checked = !!getter(settings);
      }
    });
  };

  Panel.prototype._range = function (parent, label, options) {
    var wrap = el('div', '');
    wrap.style.flex = '1';
    var input = el('input', 'rnl-range');
    input.type = 'range';
    input.min = String(options.min);
    input.max = String(options.max);
    input.step = String(options.step);
    var valueEl = el('span', 'rnl-value');
    var row = el('div', 'rnl-row');
    row.appendChild(el('label', '', label));
    row.appendChild(valueEl);
    wrap.appendChild(input);
    parent.appendChild(row);
    parent.appendChild(wrap);

    function show(value) {
      var fraction = (value - options.min) / (options.max - options.min || 1);
      input.style.setProperty('--fill', Math.round(fraction * 100) + '%');
      valueEl.textContent = options.format ? options.format(value) : String(value);
    }
    input.addEventListener('input', function () {
      var value = Number(input.value);
      show(value);
      options.set(value);
    });
    return this._register({
      sync: function (settings) {
        var value = Number(options.get(settings));
        if (document.activeElement !== input) input.value = String(value);
        show(value);
      }
    });
  };

  Panel.prototype._select = function (parent, label, options, getter, setter) {
    var select = el('select', 'rnl-select');
    select.style.width = '126px';
    options.forEach(function (option) {
      var node = el('option', '', option.label);
      node.value = option.value;
      select.appendChild(node);
    });
    select.addEventListener('change', function () {
      setter(select.value);
    });
    this._row(parent, label, select);
    return this._register({
      sync: function (settings) {
        if (document.activeElement !== select) select.value = String(getter(settings));
      }
    });
  };

  Panel.prototype._chips = function (parent, label, options, getter, setter) {
    var self = this;
    var row = el('div', 'rnl-row is-stacked');
    if (label) row.appendChild(el('label', '', label));
    var group = el('div', 'rnl-chip-row');
    row.appendChild(group);
    parent.appendChild(row);
    var buttons = options.map(function (option) {
      var button = el('button', 'rnl-chip', option.label);
      button.type = 'button';
      button.addEventListener('click', function () {
        setter(option.value);
        self.refresh();
      });
      group.appendChild(button);
      return { button: button, value: option.value };
    });
    return this._register({
      sync: function (settings) {
        var current = String(getter(settings));
        buttons.forEach(function (entry) {
          entry.button.classList.toggle('is-active', entry.value === current);
        });
      }
    });
  };

  Panel.prototype._text = function (parent, label, getter, setter, options) {
    var opts = options || {};
    var input = el('input', 'rnl-input');
    input.type = opts.type || 'text';
    input.placeholder = opts.placeholder || '';
    input.addEventListener('change', function () {
      setter(input.value);
    });
    this._row(parent, label, input);
    this._register({
      sync: function (settings) {
        if (document.activeElement !== input) input.value = String(getter(settings));
      }
    });
    return input;
  };

  Panel.prototype._textarea = function (parent, label, getter, setter, options) {
    var self = this;
    var opts = options || {};
    var row = el('div', 'rnl-row is-stacked');
    if (label) row.appendChild(el('label', '', label));
    var area = el('textarea', 'rnl-textarea');
    area.rows = opts.rows || 3;
    area.placeholder = opts.placeholder || '';
    area.addEventListener('input', function () {
      setter(area.value);
      self.refresh();
    });
    row.appendChild(area);
    parent.appendChild(row);
    this._register({
      sync: function (settings) {
        if (document.activeElement !== area) area.value = String(getter(settings) || '');
      }
    });
    return area;
  };

  Panel.prototype._button = function (parent, label, onClick, options) {
    var opts = options || {};
    var button = el('button', 'rnl-btn' + (opts.primary ? ' is-primary' : '') + (opts.ghost ? ' is-ghost' : ''), label);
    button.type = 'button';
    if (opts.title) button.title = opts.title;
    button.addEventListener('click', function (event) {
      event.preventDefault();
      onClick(button);
    });
    if (opts.row) {
      parent.appendChild(button);
    } else {
      parent.appendChild(button);
    }
    return button;
  };

  Panel.prototype._buttonRow = function (parent, buttons) {
    var row = el('div', 'rnl-btn-row');
    parent.appendChild(row);
    var self = this;
    var made = {};
    buttons.forEach(function (spec) {
      made[spec.id || spec.label] = self._button(row, spec.label, spec.onClick, spec);
    });
    return made;
  };

  Panel.prototype._section = function (parent, title) {
    var section = el('div', 'rnl-section');
    if (title) section.appendChild(el('div', 'rnl-section-title', title));
    parent.appendChild(section);
    return section;
  };

  Panel.prototype._hint = function (parent, text) {
    parent.appendChild(el('div', 'rnl-hint', text));
  };

  /* ---------------------------------------------------------------- blur */
  Panel.prototype._buildBlur = function (pane) {
    var self = this;
    var overlay = this.overlay;

    var basics = this._section(pane, 'Blur burned-in captions');
    this._switch(basics, 'Blur enabled', function (s) {
      return s.blur.enabled;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.blur.enabled = value;
      }, 'blur-enabled');
    });
    this._hint(
      basics,
      'Everything inside a band is blurred in real time. Outside it, the video stays untouched.'
    );

    var zonesSection = this._section(pane, 'Bands');
    this.zoneList = el('div', 'rnl-zones');
    zonesSection.appendChild(this.zoneList);

    var rows = this._buttonRow(zonesSection, [
      {
        label: '＋ Add band',
        onClick: function () {
          overlay.mutate(function (draft) {
            var id = 'zone-' + Math.random().toString(36).slice(2, 7);
            draft.blur.zones.push(
              RNL.settings.newZone(id, { x: 0.1, y: 0.45, w: 0.8, h: 0.12 })
            );
            draft.blur.selectedId = id;
          }, 'add-zone');
          overlay.toast('Band added — drag it where you need it');
        }
      },
      {
        label: '⌖ Auto-find',
        title: 'Ask the local bridge to OCR a frame and locate the caption band',
        onClick: function (button) {
          if (!self.actions.detectBand) return;
          button.disabled = true;
          button.textContent = 'Scanning…';
          Promise.resolve(self.actions.detectBand())
            .catch(function (error) {
              overlay.toast(error.message || 'Could not find the band', 'bad');
            })
            .finally(function () {
              button.disabled = false;
              button.textContent = '⌖ Auto-find';
            });
        }
      }
    ]);
    this.addZoneButton = rows['＋ Add band'];

    var selected = this._section(pane, 'Selected band');
    this.selectedTitle = el('div', 'rnl-hint', 'Select a band above.');
    selected.appendChild(this.selectedTitle);
    this._range(selected, 'Blur strength', {
      min: 0,
      max: 60,
      step: 1,
      get: function (s) {
        var zone = self._selectedZone(s);
        return zone ? zone.radius : 0;
      },
      set: function (value) {
        self._mutateZone(function (zone) {
          zone.radius = value;
        });
      },
      format: function (value) {
        return value + 'px';
      }
    });
    this._range(selected, 'Soft edge', {
      min: 0,
      max: 40,
      step: 1,
      get: function (s) {
        var zone = self._selectedZone(s);
        return zone ? zone.feather : 0;
      },
      set: function (value) {
        self._mutateZone(function (zone) {
          zone.feather = value;
        });
      },
      format: function (value) {
        return value + 'px';
      }
    });
    this._range(selected, 'Dim', {
      min: 0,
      max: 0.8,
      step: 0.02,
      get: function (s) {
        var zone = self._selectedZone(s);
        return zone ? zone.dim : 0;
      },
      set: function (value) {
        self._mutateZone(function (zone) {
          zone.dim = value;
        });
      },
      format: function (value) {
        return Math.round(value * 100) + '%';
      }
    });
    this._range(selected, 'Opacity', {
      min: 0.2,
      max: 1,
      step: 0.02,
      get: function (s) {
        var zone = self._selectedZone(s);
        return zone ? zone.opacity : 1;
      },
      set: function (value) {
        self._mutateZone(function (zone) {
          zone.opacity = value;
        });
      },
      format: function (value) {
        return Math.round(value * 100) + '%';
      }
    });
    this._chips(selected, 'Shape', [
      { label: 'Rectangle', value: 'rect' },
      { label: 'Ellipse', value: 'ellipse' }
    ], function (s) {
      var zone = self._selectedZone(s);
      return zone ? zone.shape : 'rect';
    }, function (value) {
      self._mutateZone(function (zone) {
        zone.shape = value;
      });
    });

    this._buttonRow(selected, [
      {
        label: '✎ Edit handles',
        onClick: function () {
          overlay.setEditMode(true);
          overlay.toast('Drag the band, corners resize it. Alt = fine control.');
        }
      },
      {
        label: '🗑 Delete',
        onClick: function () {
          var id = overlay.settings.blur.selectedId;
          if (!id) return;
          overlay.mutate(function (draft) {
            draft.blur.zones = draft.blur.zones.filter(function (zone) {
              return zone.id !== id;
            });
            if (!draft.blur.zones.length) {
              draft.blur.zones = RNL.settings.defaultSettings().blur.zones;
            }
            draft.blur.selectedId = draft.blur.zones[0].id;
          }, 'delete-zone');
        }
      }
    ]);
    this._hint(selected, 'Tip: Alt+arrow keys nudge a band by 0.5% (Shift = 2%).');
  };

  Panel.prototype._selectedZone = function (settings) {
    var zones = settings.blur.zones || [];
    for (var i = 0; i < zones.length; i += 1) {
      if (zones[i].id === settings.blur.selectedId) return zones[i];
    }
    return null;
  };

  Panel.prototype._mutateZone = function (fn) {
    var overlay = this.overlay;
    var id = overlay.settings.blur.selectedId;
    overlay.mutate(function (draft) {
      var zones = draft.blur.zones || [];
      for (var i = 0; i < zones.length; i += 1) {
        if (zones[i].id === id) {
          fn(zones[i]);
          return;
        }
      }
    }, 'zone-edit');
  };

  Panel.prototype._syncZoneList = function (settings) {
    var self = this;
    var signature = settings.blur.zones
      .map(function (zone) {
        return zone.id + ':' + zone.enabled + ':' + Math.round(zone.radius);
      })
      .join('|') + '::' + settings.blur.selectedId;
    if (signature === this._zoneSignature) return;
    this._zoneSignature = signature;
    this.zoneList.textContent = '';
    settings.blur.zones.forEach(function (zone, index) {
      var row = el('div', 'rnl-zone-row' + (zone.id === settings.blur.selectedId ? ' is-selected' : ''));
      var toggle = el('label', 'rnl-switch');
      var input = el('input', '');
      input.type = 'checkbox';
      input.checked = zone.enabled;
      toggle.appendChild(input);
      toggle.appendChild(el('span', ''));
      input.addEventListener('click', function (event) {
        event.stopPropagation();
      });
      input.addEventListener('change', function () {
        self.overlay.mutate(function (draft) {
          draft.blur.zones.forEach(function (item) {
            if (item.id === zone.id) item.enabled = input.checked;
          });
        }, 'zone-visibility');
      });
      row.appendChild(toggle);
      row.appendChild(el('div', 'rnl-zone-name', zone.name || 'Band ' + (index + 1)));
      row.appendChild(el('div', 'rnl-zone-meta', Math.round(zone.radius) + 'px'));
      row.addEventListener('click', function () {
        self.overlay.selectZone(zone.id);
        self.overlay.setEditMode(true);
      });
      self.zoneList.appendChild(row);
    });
    var hasSelection = !!this._selectedZone(settings);
    this.selectedTitle.textContent = hasSelection
      ? 'Editing “' + (this._selectedZone(settings).name || 'band') + '” — drag it on the video.'
      : 'Select a band above.';
  };

  /* ------------------------------------------------------------ captions */
  Panel.prototype._buildCaptions = function (pane) {
    var self = this;
    var overlay = this.overlay;

    var basics = this._section(pane, 'Captions');
    this._switch(basics, 'Captions enabled', function (s) {
      return s.captions.enabled;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.captions.enabled = value;
      }, 'captions-enabled');
    });
    this._chips(basics, 'Source', [
      { label: 'Live OCR', value: 'live' },
      { label: 'Subtitles', value: 'cues' },
      { label: 'Manual', value: 'manual' }
    ], function (s) {
      return s.captions.mode;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.captions.mode = value;
      }, 'caption-mode');
    });

    var placement = this._section(pane, 'Placement');
    var gridWrap = el('div', 'rnl-row');
    gridWrap.appendChild(el('label', '', 'Anchor'));
    var grid = el('div', 'rnl-grid9');
    RNL.settings.ANCHORS.forEach(function (anchor) {
      var button = el('button', '');
      button.type = 'button';
      button.title = anchor.replace('-', ' ');
      button.dataset.anchor = anchor;
      button.addEventListener('click', function () {
        self._applyAnchor(anchor);
      });
      grid.appendChild(button);
    });
    gridWrap.appendChild(grid);
    placement.appendChild(gridWrap);
    this.anchorGrid = grid;

    this._buttonRow(placement, [
      {
        label: '↕ Caption box',
        onClick: function () {
          overlay.selectCaption();
          overlay.setEditMode(true);
          overlay.toast('Drag the caption box on the video to place it');
        }
      },
      {
        label: '⌖ Above blur',
        onClick: function () {
          self._placeAboveBlur();
        }
      }
    ]);

    this._range(placement, 'Horizontal', {
      min: 0,
      max: 0.9,
      step: 0.005,
      get: function (s) {
        return s.captions.box.x;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.captions.box.x = value;
        }, 'caption-x');
      },
      format: function (value) {
        return Math.round(value * 100) + '%';
      }
    });
    this._range(placement, 'Vertical', {
      min: 0,
      max: 1,
      step: 0.005,
      get: function (s) {
        return s.captions.box.y;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.captions.box.y = value;
        }, 'caption-y');
      },
      format: function (value) {
        return Math.round(value * 100) + '%';
      }
    });
    this._range(placement, 'Width', {
      min: 0.2,
      max: 1,
      step: 0.01,
      get: function (s) {
        return s.captions.box.w;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.captions.box.w = value;
        }, 'caption-w');
      },
      format: function (value) {
        return Math.round(value * 100) + '%';
      }
    });

    var style = this._section(pane, 'Style');
    this._range(style, 'Text size', {
      min: 12,
      max: 60,
      step: 1,
      get: function (s) {
        return s.captions.size;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.captions.size = value;
        }, 'caption-size');
      },
      format: function (value) {
        return value + 'px';
      }
    });
    this._range(style, 'Outline', {
      min: 0,
      max: 8,
      step: 0.5,
      get: function (s) {
        return s.captions.outline;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.captions.outline = value;
        }, 'caption-outline');
      },
      format: function (value) {
        return value + 'px';
      }
    });
    this._range(style, 'Box opacity', {
      min: 0,
      max: 1,
      step: 0.02,
      get: function (s) {
        return s.captions.bgOpacity;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.captions.bgOpacity = value;
          draft.captions.background = value > 0;
        }, 'caption-bg');
      },
      format: function (value) {
        return Math.round(value * 100) + '%';
      }
    });
    this._range(style, 'Corner radius', {
      min: 0,
      max: 30,
      step: 1,
      get: function (s) {
        return s.captions.radius;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.captions.radius = value;
        }, 'caption-radius');
      },
      format: function (value) {
        return value + 'px';
      }
    });
    this._range(style, 'Chars per line', {
      min: 16,
      max: 70,
      step: 1,
      get: function (s) {
        return s.captions.maxChars;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.captions.maxChars = value;
        }, 'caption-chars');
      },
      format: function (value) {
        return String(value);
      }
    });

    var colours = this._section(pane, 'Colours');
    this._textColourRow(colours, 'Text', 'color', ['#ffffff', '#ffe066', '#7dd3fc', '#fecdd3']);
    this._textColourRow(colours, 'Box', 'bgColor', ['#000000', '#1f2937', '#4a044e', '#7f1d1d']);
    this._chips(colours, 'Align', [
      { label: 'Left', value: 'left' },
      { label: 'Center', value: 'center' },
      { label: 'Right', value: 'right' }
    ], function (s) {
      return s.captions.align;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.captions.align = value;
      }, 'caption-align');
    });

    var behaviour = this._section(pane, 'Behaviour');
    this._switch(behaviour, 'Translate to English', function (s) {
      return s.captions.translate;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.captions.translate = value;
      }, 'caption-translate');
    });
    this._switch(behaviour, 'Uppercase', function (s) {
      return s.captions.uppercase;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.captions.uppercase = value;
      }, 'caption-upper');
    });
    this._switch(behaviour, 'Show source text', function (s) {
      return s.live.showOriginal;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.live.showOriginal = value;
      }, 'show-original');
    });
    this._switch(behaviour, 'Live badge', function (s) {
      return s.captions.badge;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.captions.badge = value;
      }, 'caption-badge');
    });

    var manual = this._section(pane, 'Text');
    this.manualArea = this._textarea(manual, 'Manual caption', function (s) {
      return s.captions.text;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.captions.text = value;
        if (draft.captions.mode === 'manual') {
          overlay.setCaption({ text: value, badge: 'MANUAL' });
        }
      }, 'caption-text');
    }, { rows: 2, placeholder: 'Type the caption to show…' });

    var subs = this._section(pane, 'Subtitle file');
    this._hint(subs, 'Paste SRT/VTT, drop a file, or use the .en.srt this repo already produces.');
    this.srtArea = this._textarea(subs, '', function (s) {
      return s.captions.srt;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.captions.srt = value;
      }, 'caption-srt');
    }, { rows: 4, placeholder: '1\n00:00:01,000 --> 00:00:03,000\nこんにちは' });
    this.cueCount = el('div', 'rnl-hint', 'No subtitles loaded.');
    subs.appendChild(this.cueCount);

    var fileInput = el('input', '');
    fileInput.type = 'file';
    fileInput.accept = '.srt,.vtt,text/plain';
    fileInput.style.display = 'none';
    subs.appendChild(fileInput);
    fileInput.addEventListener('change', function () {
      var file = fileInput.files && fileInput.files[0];
      if (!file) return;
      var reader = new FileReader();
      reader.onload = function () {
        overlay.mutate(function (draft) {
          draft.captions.srt = String(reader.result || '');
          draft.captions.mode = 'cues';
        }, 'caption-file');
        overlay.toast('Loaded ' + file.name);
        self.refresh();
      };
      reader.readAsText(file);
    });

    this._buttonRow(subs, [
      {
        label: '📂 Load file',
        onClick: function () {
          fileInput.click();
        }
      },
      {
        label: '🌐 Translate',
        primary: true,
        onClick: function (button) {
          if (!self.actions.translateSubtitles) return;
          button.disabled = true;
          button.textContent = 'Translating…';
          Promise.resolve(self.actions.translateSubtitles())
            .catch(function (error) {
              overlay.toast(error.message || 'Translation failed', 'bad');
            })
            .finally(function () {
              button.disabled = false;
              button.textContent = '🌐 Translate';
              self.refresh();
            });
        }
      }
    ]);
  };

  Panel.prototype._textColourRow = function (parent, label, key, presets) {
    var self = this;
    var overlay = this.overlay;
    var row = el('div', 'rnl-row');
    row.appendChild(el('label', '', label));
    var swatches = el('div', 'rnl-swatches');
    presets.forEach(function (colour) {
      var button = el('button', 'rnl-swatch');
      button.type = 'button';
      button.dataset.colour = colour;
      button.style.background = colour;
      button.title = colour;
      button.addEventListener('click', function () {
        overlay.mutate(function (draft) {
          draft.captions[key] = colour;
        }, 'caption-colour');
        self.refresh();
      });
      swatches.appendChild(button);
    });
    var picker = el('input', '');
    picker.type = 'color';
    picker.addEventListener('input', function () {
      overlay.mutate(function (draft) {
        draft.captions[key] = picker.value;
      }, 'caption-colour');
    });
    swatches.appendChild(picker);
    row.appendChild(swatches);
    parent.appendChild(row);
    return this._register({
      sync: function (settings) {
        var current = settings.captions[key];
        picker.value = /^#[0-9a-f]{6}$/i.test(current) ? current : '#ffffff';
        var buttons = swatches.querySelectorAll('.rnl-swatch');
        for (var i = 0; i < buttons.length; i += 1) {
          buttons[i].classList.toggle(
            'is-active',
            String(buttons[i].dataset.colour).toLowerCase() === String(current).toLowerCase()
          );
        }
      }
    });
  };

  Panel.prototype._applyAnchor = function (anchor) {
    var overlay = this.overlay;
    var parts = anchor.split('-');
    var vertical = parts[0];
    var horizontal = parts[1];
    overlay.mutate(function (draft) {
      var box = draft.captions.box;
      var width = Math.min(box.w, 0.92);
      draft.captions.anchor = anchor;
      draft.captions.align = horizontal;
      draft.captions.grow = vertical === 'bottom' ? 'up' : 'down';
      box.w = width;
      if (horizontal === 'left') box.x = 0.04;
      else if (horizontal === 'right') box.x = 1 - width - 0.04;
      else box.x = (1 - width) / 2;
      if (vertical === 'top') box.y = 0.12;
      else if (vertical === 'middle') box.y = 0.5;
      else box.y = 0.88;
    }, 'caption-anchor');
  };

  Panel.prototype._placeAboveBlur = function () {
    var overlay = this.overlay;
    overlay.mutate(function (draft) {
      var zones = draft.blur.zones.filter(function (zone) {
        return zone.enabled;
      });
      if (!zones.length) return;
      var top = Math.min.apply(
        null,
        zones.map(function (zone) {
          return zone.rect.y;
        })
      );
      var bottom = Math.max.apply(
        null,
        zones.map(function (zone) {
          return zone.rect.y + zone.rect.h;
        })
      );
      var captionTop = Math.max(0.16, top - 0.075);
      draft.captions.box.y = captionTop + Math.min(0.06, bottom - top);
      draft.captions.grow = 'up';
      draft.captions.anchor = 'bottom-center';
    }, 'caption-above-band');
    overlay.toast('Captions moved above the blur band');
  };

  /* ---------------------------------------------------------------- live */
  Panel.prototype._buildLive = function (pane) {
    var self = this;
    var overlay = this.overlay;

    var status = this._section(pane, 'Vision bridge');
    this.bridgeStatusEl = el('div', 'rnl-status');
    this.bridgeDot = el('i', 'rnl-dot');
    this.bridgeText = el('span', '', 'Bridge not checked');
    this.bridgeLatency = el('span', '', '');
    this.bridgeLatency.style.marginLeft = 'auto';
    this.bridgeStatusEl.appendChild(this.bridgeDot);
    this.bridgeStatusEl.appendChild(this.bridgeText);
    this.bridgeStatusEl.appendChild(this.bridgeLatency);
    status.appendChild(this.bridgeStatusEl);
    this._hint(
      status,
      'The bridge runs this repo’s OCR + translation models on your machine. Without it, captions come from subtitles you load.'
    );

    this._text(status, 'Bridge URL', function (s) {
      return s.live.bridgeUrl;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.live.bridgeUrl = value;
      }, 'bridge-url');
      if (self.actions.connectBridge) self.actions.connectBridge();
    });
    this._buttonRow(status, [
      {
        label: 'Connect',
        primary: true,
        onClick: function (button) {
          if (!self.actions.connectBridge) return;
          button.disabled = true;
          button.textContent = 'Checking…';
          Promise.resolve(self.actions.connectBridge())
            .catch(function (error) {
              overlay.toast(error.message || 'Bridge unreachable', 'bad');
            })
            .finally(function () {
              button.disabled = false;
              button.textContent = 'Connect';
            });
        }
      },
      {
        label: 'Find band',
        onClick: function () {
          if (!self.actions.detectBand) return;
          Promise.resolve(self.actions.detectBand()).catch(function (error) {
            overlay.toast(error.message || 'Detection failed', 'bad');
          });
        }
      }
    ]);

    var capture = this._section(pane, 'Frame capture');
    this._range(capture, 'Scan rate', {
      min: 0.3,
      max: 4,
      step: 0.1,
      get: function (s) {
        return s.live.fps;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.live.fps = value;
        }, 'live-fps');
        if (self.actions.rateChanged) self.actions.rateChanged();
      },
      format: function (value) {
        return value.toFixed(1) + '/s';
      }
    });
    this._select(capture, 'OCR area', [
      { label: 'Blur band', value: 'blur' },
      { label: 'Whole frame', value: 'full' }
    ], function (s) {
      return s.live.region;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.live.region = value;
      }, 'live-region');
    });
    this._range(capture, 'Crop padding', {
      min: 0,
      max: 0.5,
      step: 0.01,
      get: function (s) {
        return s.live.cropPadding;
      },
      set: function (value) {
        overlay.mutate(function (draft) {
          draft.live.cropPadding = value;
        }, 'live-padding');
      },
      format: function (value) {
        return Math.round(value * 100) + '%';
      }
    });
    this._switch(capture, 'Auto-translate', function (s) {
      return s.live.autoTranslate;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.live.autoTranslate = value;
      }, 'live-translate');
    });
    this._switch(capture, 'Auto-hide when no text', function (s) {
      return s.live.autoHide;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.live.autoHide = value;
      }, 'live-autohide');
    });

    var metrics = el('div', 'rnl-metrics');
    this.metricScans = this._metric(metrics, 'scans/min');
    this.metricLatency = this._metric(metrics, 'latency');
    this.metricHits = this._metric(metrics, 'captions');
    capture.appendChild(metrics);

    this.previewEl = el('div', 'rnl-preview');
    var previewImg = el('img', '');
    previewImg.alt = 'captured frame';
    this.previewEl.appendChild(previewImg);
    this.previewImg = previewImg;
    capture.appendChild(this.previewEl);

    this._buttonRow(capture, [
      {
        label: '◉ Test frame',
        onClick: function () {
          if (!self.actions.testFrame) return;
          Promise.resolve(self.actions.testFrame()).catch(function (error) {
            overlay.toast(error.message || 'Capture failed', 'bad');
          });
        }
      },
      {
        label: 'Clear log',
        onClick: function () {
          self.logEl.textContent = '';
        }
      }
    ]);

    this.logEl = el('div', 'rnl-log', 'Waiting for the bridge…');
    pane.appendChild(this.logEl);
  };

  Panel.prototype._metric = function (parent, label) {
    var box = el('div', 'rnl-metric');
    var value = el('b', '', '0');
    box.appendChild(value);
    box.appendChild(el('span', '', label));
    parent.appendChild(box);
    return value;
  };

  /* -------------------------------------------------------------- export */
  Panel.prototype._buildExport = function (pane) {
    var self = this;
    var overlay = this.overlay;

    var section = this._section(pane, 'Burn it in');
    this._hint(
      section,
      'Renders the same layout into a real MP4 with this repo’s pipeline: Japanese blurred, English captions where you placed them, voice-over.'
    );
    this._select(section, 'Quality', [
      { label: 'High (crf 18)', value: '18' },
      { label: 'Balanced (crf 20)', value: '20' },
      { label: 'Small (crf 24)', value: '24' }
    ], function (s) {
      return String(s.export.crf);
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.export.crf = Number(value);
      }, 'export-crf');
    });
    this._select(section, 'Speed', [
      { label: 'fast', value: 'fast' },
      { label: 'medium', value: 'medium' },
      { label: 'slow', value: 'slow' }
    ], function (s) {
      return s.export.preset;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.export.preset = value;
      }, 'export-preset');
    });
    this._select(section, 'Audio', [
      { label: 'Mix with original', value: 'mix' },
      { label: 'Music bed only', value: 'replace' }
    ], function (s) {
      return s.export.audioMode;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.export.audioMode = value;
      }, 'export-audio');
    });
    this._switch(section, 'Burn blur band', function (s) {
      return s.export.burnBlur;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.export.burnBlur = value;
      }, 'export-blur');
    });
    this._switch(section, 'Burn captions', function (s) {
      return s.export.burnCaptions;
    }, function (value) {
      overlay.mutate(function (draft) {
        draft.export.burnCaptions = value;
      }, 'export-captions');
    });

    this._buttonRow(section, [
      {
        label: '⤓ Save plan',
        onClick: function () {
          if (self.actions.savePlan) self.actions.savePlan();
        }
      },
      {
        label: '⚡ Render',
        primary: true,
        onClick: function (button) {
          if (!self.actions.startExport) {
            overlay.toast('Start the bridge to render', 'bad');
            return;
          }
          button.disabled = true;
          button.textContent = 'Starting…';
          Promise.resolve(self.actions.startExport())
            .catch(function (error) {
              overlay.toast(error.message || 'Export failed to start', 'bad');
            })
            .finally(function () {
              button.disabled = false;
              button.textContent = '⚡ Render';
            });
        }
      }
    ]);

    var job = this._section(pane, 'Render job');
    this.jobStatusEl = el('div', 'rnl-status');
    this.jobDot = el('i', 'rnl-dot');
    this.jobText = el('span', '', 'No render running');
    this.jobStatusEl.appendChild(this.jobDot);
    this.jobStatusEl.appendChild(this.jobText);
    job.appendChild(this.jobStatusEl);
    this.jobLog = el('div', 'rnl-log', '');
    this.jobLog.style.display = 'none';
    job.appendChild(this.jobLog);
    this.jobLink = el('a', 'rnl-btn is-primary', 'Download MP4');
    this.jobLink.style.display = 'none';
    this.jobLink.target = '_blank';
    this.jobLink.rel = 'noreferrer';
    job.appendChild(this.jobLink);

    var cli = this._section(pane, 'Or run it yourself');
    this.cliEl = el('div', 'rnl-log', '');
    cli.appendChild(this.cliEl);
    this._buttonRow(cli, [
      {
        label: 'Copy command',
        onClick: function () {
          var text = self.cliEl.dataset.command || self.cliEl.textContent;
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(
              function () {
                overlay.toast('Command copied');
              },
              function () {
                overlay.toast('Copy failed', 'bad');
              }
            );
          }
        }
      },
      {
        label: 'Panel off',
        onClick: function () {
          overlay.setPanelOpen(false);
        }
      }
    ]);
  };

  /* --------------------------------------------------------------- state */
  Panel.prototype.showTab = function (id) {
    this.tab = id;
    var tabs = this.panelEl.querySelectorAll('.rnl-tab');
    for (var i = 0; i < tabs.length; i += 1) {
      tabs[i].classList.toggle('is-active', tabs[i].dataset.tab === id);
    }
    var self = this;
    TABS.forEach(function (tab) {
      self.panes[tab.id].hidden = tab.id !== id;
    });
    this.refresh();
  };

  Panel.prototype.open = function (tab) {
    this.panelEl.hidden = false;
    if (tab) this.showTab(tab);
    else this.showTab(this.tab);
    this.refresh();
  };

  Panel.prototype.close = function () {
    this.panelEl.hidden = true;
  };

  Panel.prototype.isOpen = function () {
    return !this.panelEl.hidden;
  };

  Panel.prototype.refresh = function () {
    var settings = this.overlay.settings;
    this.masterEl.checked = !!settings.enabled;
    this.controls.forEach(function (control) {
      try {
        control.sync(settings);
      } catch (err) {
        /* a control must never break the panel */
      }
    });
    this._syncZoneList(settings);

    var grid = this.anchorGrid;
    if (grid) {
      var buttons = grid.querySelectorAll('button');
      for (var i = 0; i < buttons.length; i += 1) {
        buttons[i].classList.toggle('is-active', buttons[i].dataset.anchor === settings.captions.anchor);
      }
    }

    var srt = settings.captions.srt;
    var srtKey = srt.length + ':' + srt.slice(0, 40) + ':' + srt.slice(-40);
    if (!this._srtCache || this._srtCache.key !== srtKey) {
      var cues = RNL.cues.parseSubtitles(srt);
      this._srtCache = {
        key: srtKey,
        count: cues.length,
        end: cues.length ? cues[cues.length - 1].end : 0
      };
    }
    var cached = this._srtCache;
    this.cueCount.textContent = cached.count
      ? cached.count + ' captions · ' + cached.end.toFixed(1) + 's'
      : 'No subtitles loaded.';

    var mode = settings.captions.mode;
    this.manualArea.style.opacity = mode === 'manual' ? '1' : '0.55';
    this.srtArea.style.opacity = mode === 'cues' ? '1' : '0.55';
  };

  Panel.prototype.scheduleRefresh = function () {
    if (this._refreshQueued) return;
    this._refreshQueued = true;
    var self = this;
    var run = function () {
      self._refreshQueued = false;
      self.refresh();
    };
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(run);
    else setTimeout(run, 16);
  };

  Panel.prototype.updateStatus = function (status, metrics) {
    if (this.bridgeDot) {
      this.bridgeDot.className =
        'rnl-dot' +
        (status.tone === 'ok' ? ' is-ok' : status.tone === 'warn' ? ' is-warn' : status.tone === 'bad' ? ' is-bad' : '');
      this.bridgeText.textContent = status.label || 'Ready';
      this.bridgeLatency.textContent = metrics && metrics.latency ? Math.round(metrics.latency) + ' ms' : '';
    }
    if (metrics) {
      if (this.metricScans) this.metricScans.textContent = String(metrics.scansPerMinute || 0);
      if (this.metricLatency) this.metricLatency.textContent = metrics.latency ? Math.round(metrics.latency) + 'ms' : '—';
      if (this.metricHits) this.metricHits.textContent = String(metrics.captions || 0);
    }
  };

  Panel.prototype.log = function (message) {
    if (!this.logEl) return;
    var stamp = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    var line = '[' + stamp + '] ' + message;
    var current = this.logEl.textContent === 'Waiting for the bridge…' ? '' : this.logEl.textContent;
    this.logEl.textContent = (current ? current + '\n' : '') + line;
    this.logEl.scrollTop = this.logEl.scrollHeight;
  };

  Panel.prototype.showPreview = function (dataUrl) {
    if (!this.previewEl || !this.previewImg) return;
    this.previewImg.src = dataUrl;
    this.previewEl.classList.add('is-on');
  };

  Panel.prototype.setJob = function (job) {
    if (!this.jobStatusEl) return;
    var tone = job.state === 'done' ? 'ok' : job.state === 'failed' ? 'bad' : job.state === 'running' ? 'warn' : '';
    this.jobDot.className = 'rnl-dot' + (tone ? ' is-' + tone : '');
    this.jobText.textContent = job.label || 'No render running';
    if (job.log) {
      this.jobLog.style.display = '';
      this.jobLog.textContent = job.log;
    }
    if (job.downloadUrl) {
      this.jobLink.style.display = '';
      this.jobLink.href = job.downloadUrl;
    } else {
      this.jobLink.style.display = 'none';
    }
  };

  Panel.prototype.setCli = function (command) {
    if (!this.cliEl) return;
    this.cliEl.textContent = command;
    this.cliEl.dataset.command = command;
  };

  Panel.prototype.destroy = function () {
    if (this.panelEl && this.panelEl.parentNode) this.panelEl.parentNode.removeChild(this.panelEl);
  };

  RNL.Panel = Panel;
  RNL.createPanel = createPanel;
})(typeof globalThis !== 'undefined' ? globalThis : this);
