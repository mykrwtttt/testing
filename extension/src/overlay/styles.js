/* RedNote Lens — overlay + panel styles (injected into the shadow root).
 *
 * Kept as a JS string so the content script, the demo page and tests all use
 * exactly the same CSS without chrome.runtime.getURL() or a web-accessible
 * stylesheet (which is easy to get wrong under a page's CSP).
 */
(function (root) {
  'use strict';

  var RNL = (root.RNL = root.RNL || {});

  RNL.OVERLAY_CSS = `
:host { all: initial; }
* { box-sizing: border-box; }
.rnl-root {
  --rnl-accent: #ff3b5c;
  --rnl-accent-2: #38bdf8;
  --rnl-surface: #12141a;
  --rnl-surface-2: #191c24;
  --rnl-line: rgba(255, 255, 255, 0.09);
  --rnl-text: #eef1f7;
  --rnl-muted: #9aa3b2;
  --rnl-good: #3ddc97;
  --rnl-warn: #fbbf24;
  --rnl-bad: #f87171;
  font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
  font-size: 13px;
  line-height: 1.4;
  color: var(--rnl-text);
  -webkit-font-smoothing: antialiased;
}

/* ------------------------------------------------------------------ layer */
.rnl-layer {
  position: fixed;
  overflow: hidden;
  pointer-events: none;
  contain: layout style;
  z-index: 2147483000;
}
.rnl-content {
  position: absolute;
  pointer-events: none;
}

.rnl-zone {
  position: absolute;
  border-radius: var(--z-radius, 8px);
  pointer-events: none;
  z-index: 2;
}
.rnl-zone-fill {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  opacity: var(--z-opacity, 1);
  backdrop-filter: blur(var(--z-blur, 18px)) saturate(1.05);
  -webkit-backdrop-filter: blur(var(--z-blur, 18px)) saturate(1.05);
  -webkit-mask-image:
    linear-gradient(to right, transparent 0, #000 var(--z-feather, 0%)),
    linear-gradient(to left, transparent 0, #000 var(--z-feather, 0%)),
    linear-gradient(to bottom, transparent 0, #000 var(--z-feather, 0%)),
    linear-gradient(to top, transparent 0, #000 var(--z-feather, 0%));
  -webkit-mask-composite: source-in;
  mask-image:
    linear-gradient(to right, transparent 0, #000 var(--z-feather, 0%)),
    linear-gradient(to left, transparent 0, #000 var(--z-feather, 0%)),
    linear-gradient(to bottom, transparent 0, #000 var(--z-feather, 0%)),
    linear-gradient(to top, transparent 0, #000 var(--z-feather, 0%));
  mask-composite: intersect;
}
.rnl-zone-dim {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: rgba(8, 9, 12, var(--z-dim, 0));
  pointer-events: none;
}
.rnl-zone.is-editing {
  pointer-events: auto;
  cursor: move;
  outline: 1px dashed rgba(255, 255, 255, 0.55);
  outline-offset: 1px;
}
.rnl-zone.is-selected {
  outline: 2px solid var(--rnl-accent);
  outline-offset: 1px;
}
.rnl-zone.is-selected .rnl-zone-tag {
  opacity: 1;
  transform: translateY(0);
}
.rnl-zone-tag {
  position: absolute;
  left: 0;
  top: -22px;
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--rnl-accent);
  color: #fff;
  font: 600 10px/1.4 "Inter", system-ui, sans-serif;
  letter-spacing: 0.02em;
  white-space: nowrap;
  opacity: 0;
  transform: translateY(4px);
  transition: opacity 0.15s ease, transform 0.15s ease;
  pointer-events: none;
}
.rnl-handle {
  position: absolute;
  display: none;
  width: 13px;
  height: 13px;
  margin: -7px 0 0 -7px;
  border-radius: 50%;
  background: #fff;
  border: 2px solid var(--rnl-accent);
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.45);
  pointer-events: auto;
  touch-action: none;
  z-index: 3;
}
.rnl-zone.is-editing .rnl-handle { display: block; }
.rnl-handle[data-handle="nw"] { left: 0; top: 0; cursor: nwse-resize; }
.rnl-handle[data-handle="n"]  { left: 50%; top: 0; cursor: ns-resize; }
.rnl-handle[data-handle="ne"] { left: 100%; top: 0; cursor: nesw-resize; }
.rnl-handle[data-handle="e"]  { left: 100%; top: 50%; cursor: ew-resize; }
.rnl-handle[data-handle="se"] { left: 100%; top: 100%; cursor: nwse-resize; }
.rnl-handle[data-handle="s"]  { left: 50%; top: 100%; cursor: ns-resize; }
.rnl-handle[data-handle="sw"] { left: 0; top: 100%; cursor: nesw-resize; }
.rnl-handle[data-handle="w"]  { left: 0; top: 50%; cursor: ew-resize; }

.rnl-guide {
  position: absolute;
  z-index: 8;
  background: rgba(56, 189, 248, 0.85);
  box-shadow: 0 0 0 1px rgba(56, 189, 248, 0.35);
  pointer-events: none;
  opacity: 0;
  transition: opacity 0.12s ease;
}
.rnl-guide.is-on { opacity: 1; }
.rnl-guide.v { top: 0; bottom: 0; width: 1px; left: 50%; }
.rnl-guide.h { left: 0; right: 0; height: 1px; top: 50%; }

/* --------------------------------------------------------------- captions */
.rnl-caption-wrap {
  position: absolute;
  z-index: 6;
  display: flex;
  flex-direction: column;
  pointer-events: none;
  transition: opacity 0.16s ease;
}
.rnl-caption-wrap[data-grow="up"] { justify-content: flex-end; }
.rnl-caption-wrap[data-grow="down"] { justify-content: flex-start; }
.rnl-caption-wrap[hidden] { display: none !important; }
.rnl-caption {
  display: block;
  width: 100%;
  padding: 0.42em 0.72em;
  border-radius: var(--c-radius, 12px);
  background: rgba(0, 0, 0, var(--c-bg-opacity, 0.55));
  color: var(--c-color, #fff);
  font-weight: var(--c-weight, 600);
  line-height: var(--c-line-height, 1.34);
  letter-spacing: var(--c-tracking, 0);
  text-align: center;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  text-wrap: balance;
  text-shadow: var(--c-shadow, none);
  transition: background 0.18s ease, color 0.18s ease;
}
.rnl-caption[data-bg="off"] { background: transparent; padding: 0.1em 0; }
.rnl-caption-text { display: block; }
.rnl-caption.is-upper { text-transform: uppercase; }
.rnl-caption-orig {
  display: block;
  margin-top: 0.35em;
  font-size: 0.62em;
  font-weight: 500;
  color: rgba(255, 255, 255, 0.72);
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.8);
}
.rnl-caption.is-stale { opacity: 0.72; }
.rnl-caption-badge {
  position: absolute;
  right: 2px;
  top: -20px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 7px;
  border-radius: 999px;
  background: rgba(12, 14, 19, 0.86);
  border: 1px solid rgba(255, 255, 255, 0.12);
  color: #cbd5e1;
  font: 600 9px/1.5 "Inter", system-ui, sans-serif;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  opacity: 0;
  transition: opacity 0.2s ease;
}
.rnl-caption-badge.is-on { opacity: 1; }
.rnl-caption-badge .dot {
  width: 5px; height: 5px; border-radius: 50%;
  background: var(--rnl-good);
  box-shadow: 0 0 6px var(--rnl-good);
}
.rnl-caption-wrap.is-editing {
  pointer-events: auto;
  cursor: move;
  outline: 1px dashed rgba(255, 255, 255, 0.6);
  outline-offset: 6px;
}
.rnl-caption-wrap.is-editing .rnl-caption { pointer-events: none; }
.rnl-caption-wrap.is-selected { outline: 2px solid var(--rnl-accent-2); outline-offset: 6px; }

/* ------------------------------------------------------------------ panel */
.rnl-panel {
  position: fixed;
  right: 18px;
  bottom: 18px;
  width: 322px;
  max-height: min(78vh, 720px);
  display: flex;
  flex-direction: column;
  background: linear-gradient(180deg, rgba(20, 23, 30, 0.97), rgba(13, 15, 20, 0.98));
  border: 1px solid var(--rnl-line);
  border-radius: 16px;
  box-shadow: 0 24px 70px rgba(0, 0, 0, 0.55), 0 2px 8px rgba(0, 0, 0, 0.4);
  backdrop-filter: blur(18px);
  pointer-events: auto;
  z-index: 2147483600;
  overflow: hidden;
  animation: rnl-in 0.18s ease-out;
}
@keyframes rnl-in {
  from { opacity: 0; transform: translateY(10px) scale(0.985); }
  to { opacity: 1; transform: none; }
}
.rnl-panel[hidden] { display: none !important; }
.rnl-panel.dragging { transition: none; }
.rnl-panel-head {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 11px 12px;
  border-bottom: 1px solid var(--rnl-line);
  cursor: grab;
  user-select: none;
}
.rnl-panel-head:active { cursor: grabbing; }
.rnl-logo {
  width: 24px; height: 24px; border-radius: 8px;
  display: grid; place-items: center;
  background: linear-gradient(135deg, var(--rnl-accent), #ff7a45);
  box-shadow: 0 2px 10px rgba(255, 59, 92, 0.35);
  flex: none;
}
.rnl-logo svg { width: 14px; height: 14px; display: block; }
.rnl-title { font-weight: 650; font-size: 12.5px; letter-spacing: 0.01em; }
.rnl-subtitle { color: var(--rnl-muted); font-size: 10px; margin-top: 1px; }
.rnl-head-actions { margin-left: auto; display: flex; align-items: center; gap: 6px; }
.rnl-tabs {
  display: flex;
  gap: 2px;
  padding: 8px 8px 0;
  border-bottom: 1px solid var(--rnl-line);
}
.rnl-tab {
  flex: 1;
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--rnl-muted);
  font: 600 11px/1 "Inter", system-ui, sans-serif;
  padding: 8px 4px 9px;
  border-radius: 8px 8px 0 0;
  cursor: pointer;
  position: relative;
}
.rnl-tab:hover { color: var(--rnl-text); background: rgba(255, 255, 255, 0.04); }
.rnl-tab.is-active { color: var(--rnl-text); }
.rnl-tab.is-active::after {
  content: "";
  position: absolute;
  left: 20%; right: 20%; bottom: -1px;
  height: 2px; border-radius: 2px;
  background: linear-gradient(90deg, var(--rnl-accent), #ff8a5c);
}
.rnl-body {
  padding: 10px 12px 14px;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
  scrollbar-color: rgba(255,255,255,0.16) transparent;
}
.rnl-body::-webkit-scrollbar { width: 8px; }
.rnl-body::-webkit-scrollbar-thumb { background: rgba(255,255,255,0.14); border-radius: 8px; }

.rnl-section {
  padding: 9px 0 4px;
  border-top: 1px solid var(--rnl-line);
}
.rnl-section:first-child { border-top: 0; padding-top: 2px; }
.rnl-section-title {
  display: flex; align-items: center; gap: 6px;
  font: 650 10px/1.4 "Inter", system-ui, sans-serif;
  letter-spacing: 0.09em;
  text-transform: uppercase;
  color: var(--rnl-muted);
  margin-bottom: 7px;
}
.rnl-hint { color: var(--rnl-muted); font-size: 10.5px; line-height: 1.45; margin: 4px 0 8px; }
.rnl-row {
  display: flex; align-items: center; gap: 8px;
  min-height: 30px;
  padding: 2px 0;
}
.rnl-row > label { flex: 1; color: var(--rnl-text); font-size: 11.5px; }
.rnl-row .rnl-value {
  font-variant-numeric: tabular-nums;
  color: var(--rnl-muted);
  font-size: 10.5px;
  min-width: 34px;
  text-align: right;
}
.rnl-row.is-stacked { display: block; }
.rnl-row.is-stacked > label { display: block; margin-bottom: 5px; }

.rnl-switch { position: relative; width: 34px; height: 19px; flex: none; }
.rnl-switch input { position: absolute; opacity: 0; inset: 0; margin: 0; cursor: pointer; }
.rnl-switch span {
  position: absolute; inset: 0; border-radius: 999px;
  background: rgba(255, 255, 255, 0.13);
  transition: background 0.16s ease;
  pointer-events: none;
}
.rnl-switch span::after {
  content: ""; position: absolute; top: 2.5px; left: 2.5px;
  width: 14px; height: 14px; border-radius: 50%;
  background: #fff; transition: transform 0.16s ease;
  box-shadow: 0 1px 3px rgba(0,0,0,0.4);
}
.rnl-switch input:checked + span { background: var(--rnl-accent); }
.rnl-switch input:checked + span::after { transform: translateX(15px); }
.rnl-switch input:focus-visible + span { outline: 2px solid var(--rnl-accent-2); outline-offset: 2px; }

.rnl-range { -webkit-appearance: none; appearance: none; width: 100%; height: 18px; background: transparent; }
.rnl-range::-webkit-slider-runnable-track {
  height: 4px; border-radius: 999px;
  background: linear-gradient(90deg, var(--rnl-accent) var(--fill, 50%), rgba(255,255,255,0.14) var(--fill, 50%));
}
.rnl-range::-webkit-slider-thumb {
  -webkit-appearance: none; appearance: none;
  width: 13px; height: 13px; border-radius: 50%;
  background: #fff; border: 2px solid var(--rnl-accent);
  margin-top: -4.5px;
  box-shadow: 0 1px 4px rgba(0,0,0,0.5);
  cursor: pointer;
}
.rnl-range::-moz-range-track { height: 4px; background: rgba(255,255,255,0.14); border-radius: 999px; }
.rnl-range::-moz-range-progress { height: 4px; background: var(--rnl-accent); border-radius: 999px; }
.rnl-range::-moz-range-thumb { width: 13px; height: 13px; border: 2px solid var(--rnl-accent); background: #fff; border-radius: 50%; }

.rnl-input, .rnl-select, .rnl-textarea {
  width: 100%;
  background: var(--rnl-surface-2);
  border: 1px solid var(--rnl-line);
  color: var(--rnl-text);
  border-radius: 8px;
  padding: 6px 8px;
  font: 400 11.5px/1.4 "Inter", system-ui, sans-serif;
  outline: none;
}
.rnl-input:focus, .rnl-select:focus, .rnl-textarea:focus {
  border-color: rgba(56, 189, 248, 0.6);
  box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.14);
}
.rnl-textarea { resize: vertical; min-height: 56px; font-family: ui-monospace, "SF Mono", Menlo, monospace; font-size: 10.5px; }
.rnl-input.is-compact { width: 74px; flex: none; text-align: right; }

.rnl-btn {
  appearance: none;
  display: inline-flex; align-items: center; justify-content: center; gap: 5px;
  border: 1px solid var(--rnl-line);
  background: var(--rnl-surface-2);
  color: var(--rnl-text);
  border-radius: 9px;
  padding: 7px 10px;
  font: 600 11.5px/1 "Inter", system-ui, sans-serif;
  cursor: pointer;
  transition: background 0.14s ease, border-color 0.14s ease, transform 0.1s ease;
  flex: 1;
}
.rnl-btn:hover { background: #21252f; border-color: rgba(255,255,255,0.18); }
.rnl-btn:active { transform: translateY(1px); }
.rnl-btn:disabled { opacity: 0.5; cursor: default; }
.rnl-btn.is-primary {
  background: linear-gradient(135deg, var(--rnl-accent), #ff6b4a);
  border-color: transparent;
  color: #fff;
}
.rnl-btn.is-primary:hover { filter: brightness(1.06); background: linear-gradient(135deg, var(--rnl-accent), #ff6b4a); }
.rnl-btn.is-ghost { background: transparent; }
.rnl-btn.is-icon { flex: none; width: 27px; height: 27px; padding: 0; border-radius: 8px; }
.rnl-btn.is-danger { color: #ffb4b4; border-color: rgba(248,113,113,0.35); }
.rnl-btn-row { display: flex; gap: 6px; margin-top: 7px; }

.rnl-chip-row { display: flex; gap: 5px; flex-wrap: wrap; }
.rnl-chip {
  appearance: none;
  border: 1px solid var(--rnl-line);
  background: transparent;
  color: var(--rnl-muted);
  border-radius: 999px;
  padding: 4px 9px;
  font: 600 10px/1.4 "Inter", system-ui, sans-serif;
  cursor: pointer;
}
.rnl-chip:hover { color: var(--rnl-text); border-color: rgba(255,255,255,0.2); }
.rnl-chip.is-active { color: #fff; background: rgba(255, 59, 92, 0.18); border-color: rgba(255, 59, 92, 0.55); }

.rnl-zones { display: grid; gap: 5px; }
.rnl-zone-row {
  display: flex; align-items: center; gap: 7px;
  padding: 6px 7px;
  border-radius: 9px;
  background: rgba(255,255,255,0.03);
  border: 1px solid transparent;
  cursor: pointer;
}
.rnl-zone-row:hover { background: rgba(255,255,255,0.06); }
.rnl-zone-row.is-selected { border-color: rgba(255, 59, 92, 0.6); background: rgba(255, 59, 92, 0.08); }
.rnl-zone-name { flex: 1; font-size: 11.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rnl-zone-meta { color: var(--rnl-muted); font-size: 10px; font-variant-numeric: tabular-nums; }

.rnl-grid9 {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  width: 96px;
  flex: none;
}
.rnl-grid9 button {
  height: 26px;
  border-radius: 6px;
  border: 1px solid var(--rnl-line);
  background: rgba(255,255,255,0.03);
  cursor: pointer;
  position: relative;
}
.rnl-grid9 button::after {
  content: ""; position: absolute; inset: 0; margin: auto;
  width: 12px; height: 3px; border-radius: 2px;
  background: var(--rnl-muted);
  box-shadow: 0 -5px 0 var(--rnl-muted), 0 5px 0 var(--rnl-muted);
  opacity: 0.55;
}
.rnl-grid9 button:hover { border-color: rgba(255,255,255,0.24); }
.rnl-grid9 button.is-active { border-color: var(--rnl-accent); background: rgba(255,59,92,0.14); }
.rnl-grid9 button.is-active::after { background: var(--rnl-accent); box-shadow: 0 -5px 0 var(--rnl-accent), 0 5px 0 var(--rnl-accent); opacity: 1; }

.rnl-swatches { display: flex; gap: 5px; flex-wrap: wrap; }
.rnl-swatch {
  width: 21px; height: 21px; border-radius: 50%;
  border: 2px solid transparent;
  cursor: pointer; padding: 0;
  box-shadow: inset 0 0 0 1px rgba(255,255,255,0.18);
}
.rnl-swatch.is-active { border-color: #fff; }
.rnl-colour { display: flex; align-items: center; gap: 6px; }
.rnl-colour input[type="color"] {
  width: 26px; height: 24px; padding: 0; border: 1px solid var(--rnl-line);
  border-radius: 6px; background: transparent; cursor: pointer;
}

.rnl-status {
  display: flex; align-items: center; gap: 7px;
  padding: 7px 9px;
  border-radius: 9px;
  background: rgba(255,255,255,0.03);
  border: 1px solid var(--rnl-line);
  font-size: 11px;
  color: var(--rnl-muted);
}
.rnl-status strong { color: var(--rnl-text); font-weight: 600; }
.rnl-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--rnl-muted); flex: none; }
.rnl-dot.is-ok { background: var(--rnl-good); box-shadow: 0 0 8px rgba(61,220,151,0.7); }
.rnl-dot.is-warn { background: var(--rnl-warn); }
.rnl-dot.is-bad { background: var(--rnl-bad); }
.rnl-metrics {
  display: grid; grid-template-columns: repeat(3, 1fr); gap: 5px; margin-top: 7px;
}
.rnl-metric {
  background: rgba(255,255,255,0.03);
  border: 1px solid var(--rnl-line);
  border-radius: 8px;
  padding: 6px;
  text-align: center;
}
.rnl-metric b { display: block; font-size: 13px; font-weight: 650; font-variant-numeric: tabular-nums; }
.rnl-metric span { color: var(--rnl-muted); font-size: 9px; letter-spacing: 0.05em; text-transform: uppercase; }

.rnl-log {
  margin-top: 7px;
  padding: 7px 8px;
  border-radius: 8px;
  background: rgba(0,0,0,0.35);
  border: 1px solid var(--rnl-line);
  font: 400 10px/1.5 ui-monospace, "SF Mono", Menlo, monospace;
  color: #b6c0d0;
  max-height: 74px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.rnl-preview {
  margin-top: 7px;
  border-radius: 8px;
  overflow: hidden;
  border: 1px solid var(--rnl-line);
  background: #000;
  max-height: 92px;
  display: none;
}
.rnl-preview.is-on { display: block; }
.rnl-preview img { display: block; width: 100%; height: auto; }

.rnl-footer {
  padding: 7px 12px 9px;
  border-top: 1px solid var(--rnl-line);
  color: var(--rnl-muted);
  font-size: 9.5px;
  display: flex; align-items: center; gap: 8px;
  flex-wrap: wrap;
}
.rnl-kbd {
  display: inline-block;
  padding: 1px 4px;
  border-radius: 4px;
  border: 1px solid rgba(255,255,255,0.14);
  background: rgba(255,255,255,0.05);
  font: 600 9px/1.4 ui-monospace, monospace;
  color: #cfd6e2;
}

.rnl-toast {
  position: fixed;
  left: 50%;
  bottom: 92px;
  transform: translate(-50%, 8px);
  padding: 8px 13px;
  border-radius: 999px;
  background: rgba(12, 14, 19, 0.94);
  border: 1px solid var(--rnl-line);
  color: var(--rnl-text);
  font: 600 11.5px/1 "Inter", system-ui, sans-serif;
  box-shadow: 0 10px 30px rgba(0,0,0,0.5);
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.18s ease, transform 0.18s ease;
  z-index: 2147483640;
  display: flex; align-items: center; gap: 8px;
}
.rnl-toast.is-on { opacity: 1; transform: translate(-50%, 0); }
.rnl-toast.is-bad { border-color: rgba(248,113,113,0.5); }

@media (prefers-reduced-motion: reduce) {
  .rnl-panel, .rnl-toast, .rnl-caption-wrap, .rnl-zone-tag { animation: none !important; transition: none !important; }
}
`;
})(typeof globalThis !== 'undefined' ? globalThis : this);
