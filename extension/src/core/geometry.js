/* RedNote Lens — geometry helpers.
 *
 * Everything the user places (blur bands, the caption box) is stored in
 * *normalised* coordinates (0..1) relative to the displayed video content,
 * never in CSS pixels. That is what makes a layout survive resizing,
 * fullscreen, letterboxing and different screen sizes.
 *
 * This file is a classic script on purpose: MV3 content scripts cannot be
 * ES modules, and the demo page loads the exact same file. Everything hangs
 * off `globalThis.RNL` so node tests can load it with `vm`.
 */
(function (root) {
  'use strict';

  var RNL = (root.RNL = root.RNL || {});

  function clamp(value, lo, hi) {
    return Math.min(hi, Math.max(lo, value));
  }

  function isNum(value) {
    return typeof value === 'number' && Number.isFinite(value);
  }

  function num(value, fallback) {
    return isNum(value) ? value : fallback;
  }

  function clamp01(value, fallback) {
    return isNum(value) ? clamp(value, 0, 1) : fallback;
  }

  function snap(value, step) {
    if (!isNum(step) || step <= 0) return value;
    return Math.round(value / step) * step;
  }

  /** Coerce anything into a sane normalised rect inside the frame. */
  function toRect(raw, fallback) {
    var base = fallback || { x: 0.05, y: 0.76, w: 0.9, h: 0.16 };
    var source = raw && typeof raw === 'object' ? raw : {};
    var w = clamp(num(source.w, base.w), 0.02, 1);
    var h = clamp(num(source.h, base.h), 0.02, 1);
    var x = clamp(num(source.x, base.x), 0, 1 - w);
    var y = clamp(num(source.y, base.y), 0, 1 - h);
    return { x: x, y: y, w: w, h: h };
  }

  function rectsEqual(a, b, epsilon) {
    var eps = isNum(epsilon) ? epsilon : 1e-6;
    return (
      Math.abs(a.x - b.x) <= eps &&
      Math.abs(a.y - b.y) <= eps &&
      Math.abs(a.w - b.w) <= eps &&
      Math.abs(a.h - b.h) <= eps
    );
  }

  function unionRects(rects) {
    var list = (rects || []).filter(Boolean);
    if (!list.length) return null;
    var left = 1;
    var top = 1;
    var right = 0;
    var bottom = 0;
    list.forEach(function (rect) {
      left = Math.min(left, rect.x);
      top = Math.min(top, rect.y);
      right = Math.max(right, rect.x + rect.w);
      bottom = Math.max(bottom, rect.y + rect.h);
    });
    return { x: left, y: top, w: right - left, h: bottom - top };
  }

  function padRect(rect, padX, padY) {
    var px = num(padX, 0.01);
    var py = num(padY, 0.01);
    var x = clamp(rect.x - px, 0, 1);
    var y = clamp(rect.y - py, 0, 1);
    var right = clamp(rect.x + rect.w + px, 0, 1);
    var bottom = clamp(rect.y + rect.h + py, 0, 1);
    return { x: x, y: y, w: Math.max(0.02, right - x), h: Math.max(0.02, bottom - y) };
  }

  function containsPoint(rect, x, y) {
    return x >= rect.x && x <= rect.x + rect.w && y >= rect.y && y <= rect.y + rect.h;
  }

  /**
   * Where the *picture* actually is inside a <video> element, in viewport
   * coordinates. `object-fit: cover` (the usual choice on short-video sites)
   * makes the picture larger than the element and crops it; `contain` leaves
   * letterbox bars. Getting this right is the difference between a blur that
   * sits on the subtitles and one that drifts off them on another screen.
   */
  function videoContentRect(video) {
    var box = video.getBoundingClientRect();
    var naturalWidth = video.videoWidth || 0;
    var naturalHeight = video.videoHeight || 0;
    var fallback = {
      left: box.left,
      top: box.top,
      width: box.width,
      height: box.height,
      box: box,
      natural: { width: naturalWidth, height: naturalHeight },
      fit: 'fill',
      letterboxed: false
    };
    if (!naturalWidth || !naturalHeight || !box.width || !box.height) return fallback;

    var style = null;
    try {
      style = root.getComputedStyle ? root.getComputedStyle(video) : null;
    } catch (err) {
      style = null;
    }
    var fit = (style && style.objectFit) || 'fill';
    if (fit === 'none') {
      return {
        left: box.left,
        top: box.top,
        width: naturalWidth,
        height: naturalHeight,
        box: box,
        natural: { width: naturalWidth, height: naturalHeight },
        fit: fit,
        letterboxed: true
      };
    }

    var scaleX = box.width / naturalWidth;
    var scaleY = box.height / naturalHeight;
    var scale;
    if (fit === 'cover') scale = Math.max(scaleX, scaleY);
    else if (fit === 'contain' || fit === 'scale-down') scale = Math.min(scaleX, scaleY);
    else scale = 0; // 'fill' stretches to the element box

    var width = scale ? naturalWidth * scale : box.width;
    var height = scale ? naturalHeight * scale : box.height;
    return {
      left: box.left + (box.width - width) / 2,
      top: box.top + (box.height - height) / 2,
      width: width,
      height: height,
      box: box,
      natural: { width: naturalWidth, height: naturalHeight },
      fit: fit,
      letterboxed: Math.abs(width - box.width) > 1 || Math.abs(height - box.height) > 1
    };
  }

  /** Normalised rect -> pixels, relative to the top-left of the video picture. */
  function rectToPixels(rect, content, viewport) {
    var originLeft = viewport ? content.left : 0;
    var originTop = viewport ? content.top : 0;
    return {
      left: rect.x * content.width + originLeft,
      top: rect.y * content.height + originTop,
      width: rect.w * content.width,
      height: rect.h * content.height
    };
  }

  /** Pixels (same origin as rectToPixels) -> normalised rect. */
  function pixelsToRect(pixels, content, viewport) {
    if (!content.width || !content.height) return null;
    return toRect({
      x: (pixels.left - (viewport ? content.left : 0)) / content.width,
      y: (pixels.top - (viewport ? content.top : 0)) / content.height,
      w: pixels.width / content.width,
      h: pixels.height / content.height
    });
  }

  /** Move/resize a normalised rect by a handle drag in normalised units. */
  function applyDrag(startRect, delta, handle, opts) {
    var minW = num(opts && opts.minW, 0.03);
    var minH = num(opts && opts.minH, 0.02);
    var dx = delta.x;
    var dy = delta.y;
    var x = startRect.x;
    var y = startRect.y;
    var w = startRect.w;
    var h = startRect.h;

    if (handle === 'move') {
      x = clamp(x + dx, 0, 1 - w);
      y = clamp(y + dy, 0, 1 - h);
      return { x: x, y: y, w: w, h: h };
    }

    if (handle.indexOf('w') !== -1) {
      var newX = clamp(x + dx, 0, x + w - minW);
      w = w + (x - newX);
      x = newX;
    }
    if (handle.indexOf('e') !== -1) {
      w = clamp(w + dx, minW, 1 - x);
    }
    if (handle.indexOf('n') !== -1) {
      var newY = clamp(y + dy, 0, y + h - minH);
      h = h + (y - newY);
      y = newY;
    }
    if (handle.indexOf('s') !== -1) {
      h = clamp(h + dy, minH, 1 - y);
    }
    return { x: x, y: y, w: w, h: h };
  }

  /** Largest rect of the given aspect ratio centred on a point. */
  function rectForAspect(centerX, centerY, aspect, widthFraction) {
    var w = clamp(widthFraction || 0.9, 0.05, 1);
    var h = clamp(w / aspect, 0.02, 1);
    return {
      x: clamp(centerX - w / 2, 0, 1 - w),
      y: clamp(centerY - h / 2, 0, 1 - h),
      w: w,
      h: h
    };
  }

  function formatPercent(value, digits) {
    var places = isNum(digits) ? digits : 0;
    return (value * 100).toFixed(places) + '%';
  }

  RNL.geometry = {
    clamp: clamp,
    clamp01: clamp01,
    isNum: isNum,
    num: num,
    snap: snap,
    toRect: toRect,
    rectsEqual: rectsEqual,
    unionRects: unionRects,
    padRect: padRect,
    containsPoint: containsPoint,
    videoContentRect: videoContentRect,
    rectToPixels: rectToPixels,
    pixelsToRect: pixelsToRect,
    applyDrag: applyDrag,
    rectForAspect: rectForAspect,
    formatPercent: formatPercent
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);
