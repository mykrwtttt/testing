/* RedNote Lens — client for the local vision bridge.
 *
 * The extension can do blur and captions entirely on its own, but reading
 * Japanese *out of the video pixels* needs a real OCR model. That model already
 * exists in this repository (PP-OCR detector + Tesseract/manga-ocr recogniser +
 * MarianMT translator); `python -m rednote_translator serve` exposes it on
 * 127.0.0.1 so the extension stays small and the heavy lifting runs on your
 * machine. Every call here is optional: if the bridge is down the overlay keeps
 * working with imported subtitles.
 */
(function (root) {
  'use strict';

  var RNL = (root.RNL = root.RNL || {});

  function BridgeError(message, status, code) {
    var error = new Error(message);
    error.name = 'BridgeError';
    error.status = status || 0;
    error.code = code || 'bridge-error';
    return error;
  }

  function BridgeClient(options) {
    var opts = options || {};
    this.baseUrl = String(opts.url || 'http://127.0.0.1:8765').replace(/\/+$/, '');
    this.timeoutMs = Number(opts.timeoutMs) || 4000;
    this.token = opts.token || '';
    this._fetch = opts.fetch || (typeof root.fetch === 'function' ? root.fetch.bind(root) : null);
    this._health = null;
    this._healthAt = 0;
    this._healthTtl = 8000;
    this._failures = 0;
  }

  BridgeClient.prototype.setUrl = function (url) {
    var next = String(url || '').replace(/\/+$/, '');
    if (next && next !== this.baseUrl) {
      this.baseUrl = next;
      this._health = null;
      this._healthAt = 0;
      this._failures = 0;
    }
  };

  BridgeClient.prototype._headers = function () {
    var headers = { 'Content-Type': 'application/json' };
    if (this.token) headers['X-RNL-Token'] = this.token;
    return headers;
  };

  BridgeClient.prototype.request = function (path, options) {
    var self = this;
    var opts = options || {};
    if (!this._fetch) return Promise.reject(BridgeError('fetch is unavailable', 0, 'no-fetch'));
    var controller = typeof AbortController === 'function' ? new AbortController() : null;
    var timeout = Number(opts.timeout) || this.timeoutMs;
    var timer = controller
      ? setTimeout(function () {
          controller.abort();
        }, timeout)
      : null;
    var init = {
      method: opts.method || 'GET',
      headers: this._headers(),
      cache: 'no-store'
    };
    if (controller) init.signal = controller.signal;
    if (opts.body !== undefined) init.body = JSON.stringify(opts.body);

    return this._fetch(this.baseUrl + path, init)
      .then(
        function (response) {
          return response
            .text()
            .then(function (text) {
              var data = null;
              if (text) {
                try {
                  data = JSON.parse(text);
                } catch (err) {
                  data = { raw: text.slice(0, 500) };
                }
              }
              if (!response.ok) {
                var message =
                  (data && (data.error || data.message)) || 'bridge returned HTTP ' + response.status;
                throw BridgeError(message, response.status, (data && data.code) || 'http-error');
              }
              self._failures = 0;
              return data || {};
            });
        },
        function (error) {
          self._failures += 1;
          self._health = null;
          self._healthAt = 0;
          if (error && error.name === 'AbortError') {
            throw BridgeError('bridge timed out after ' + timeout + 'ms', 0, 'timeout');
          }
          throw BridgeError(
            'bridge not reachable at ' + self.baseUrl + ' (' + (error && error.message) + ')',
            0,
            'offline'
          );
        }
      )
      .finally(function () {
        if (timer) clearTimeout(timer);
      });
  };

  BridgeClient.prototype.health = function (force) {
    var self = this;
    var now = Date.now();
    if (!force && this._health && now - this._healthAt < this._healthTtl) {
      return Promise.resolve(this._health);
    }
    return this.request('/health', { timeout: Math.min(2500, this.timeoutMs) })
      .then(function (data) {
        self._health = {
          ok: true,
          name: data.name || 'rednote-translator',
          version: data.version || '',
          ocr: !!data.ocr,
          translator: data.translator || 'none',
          engine: data.engine || '',
          target: data.target || 'en'
        };
        self._healthAt = Date.now();
        return self._health;
      })
      .catch(function (error) {
        self._health = {
          ok: false,
          error: error.message,
          code: error.code || 'offline'
        };
        self._healthAt = Date.now();
        return self._health;
      });
  };

  /** OCR (and optionally translate) one JPEG frame or a crop of it. */
  BridgeClient.prototype.ocr = function (payload) {
    return this.request('/ocr', {
      method: 'POST',
      body: payload,
      timeout: Math.max(6000, this.timeoutMs * 2)
    });
  };

  /** Ask the bridge to locate the burned-in caption band on a full frame. */
  BridgeClient.prototype.detect = function (payload) {
    return this.request('/detect', {
      method: 'POST',
      body: payload,
      timeout: Math.max(8000, this.timeoutMs * 3)
    });
  };

  BridgeClient.prototype.translate = function (texts, sourceLang, targetLang) {
    return this.request('/translate', {
      method: 'POST',
      body: { texts: texts, source: sourceLang || 'ja', target: targetLang || 'en' },
      timeout: Math.max(8000, this.timeoutMs * 3)
    });
  };

  BridgeClient.prototype.startExport = function (plan) {
    return this.request('/export', { method: 'POST', body: plan, timeout: 15000 });
  };

  BridgeClient.prototype.exportStatus = function (id) {
    return this.request('/export/' + encodeURIComponent(id), { timeout: 6000 });
  };

  BridgeClient.prototype.cancelExport = function (id) {
    return this.request('/export/' + encodeURIComponent(id), { method: 'DELETE', timeout: 6000 });
  };

  BridgeClient.prototype.artifactUrl = function (id, name) {
    return this.baseUrl + '/export/' + encodeURIComponent(id) + '/file/' + encodeURIComponent(name);
  };

  function geometryFor(video, rect, options) {
    var opts = options || {};
    var maxWidth = Number(opts.maxWidth) || 960;
    if (!video || !video.videoWidth || !video.videoHeight) {
      throw BridgeError('video has no frames yet', 0, 'no-frame');
    }
    var sourceWidth = video.videoWidth;
    var sourceHeight = video.videoHeight;
    var cropX = 0;
    var cropY = 0;
    var cropW = sourceWidth;
    var cropH = sourceHeight;
    if (rect) {
      cropX = Math.max(0, Math.round(rect.x * sourceWidth));
      cropY = Math.max(0, Math.round(rect.y * sourceHeight));
      cropW = Math.min(sourceWidth - cropX, Math.max(8, Math.round(rect.w * sourceWidth)));
      cropH = Math.min(sourceHeight - cropY, Math.max(8, Math.round(rect.h * sourceHeight)));
    }
    var scale = Math.min(1, maxWidth / cropW);
    return {
      sourceWidth: sourceWidth,
      sourceHeight: sourceHeight,
      cropX: cropX,
      cropY: cropY,
      cropW: cropW,
      cropH: cropH,
      width: Math.max(8, Math.round(cropW * scale)),
      height: Math.max(8, Math.round(cropH * scale)),
      quality: Number(opts.quality) || 0.72,
      rect: rect || null
    };
  }

  function newCanvas(width, height) {
    var canvas = root.document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    var ctx = canvas.getContext('2d');
    if (!ctx) throw BridgeError('canvas is unavailable', 0, 'no-canvas');
    return { canvas: canvas, ctx: ctx };
  }

  function encode(canvas, geo) {
    var dataUrl;
    try {
      dataUrl = canvas.toDataURL('image/jpeg', geo.quality);
    } catch (error) {
      throw BridgeError('frame capture was blocked by the page', 0, 'tainted-canvas');
    }
    return {
      dataUrl: dataUrl,
      width: geo.width,
      height: geo.height,
      crop: geo.rect ? { x: geo.rect.x, y: geo.rect.y, w: geo.rect.w, h: geo.rect.h } : null,
      source: { width: geo.sourceWidth, height: geo.sourceHeight }
    };
  }

  /**
   * Draw the current video frame (optionally only `rect`, in normalised video
   * coordinates) into a JPEG data URL small enough to POST. Returns
   * `{dataUrl, width, height}` or throws a labelled error describing why the
   * frame could not be read.
   */
  function captureFrame(video, rect, options) {
    var geo = geometryFor(video, rect, options);
    var surface = newCanvas(geo.width, geo.height);
    try {
      surface.ctx.drawImage(
        video, geo.cropX, geo.cropY, geo.cropW, geo.cropH, 0, 0, geo.width, geo.height
      );
    } catch (error) {
      throw BridgeError(
        'this video is cross-origin protected, so frames cannot be read directly',
        0,
        'tainted-canvas'
      );
    }
    return encode(surface.canvas, geo);
  }

  /**
   * Async variant used when the direct canvas is tainted (video served from a
   * CDN without CORS). It replays the element's own MediaStream into a hidden
   * <video> and draws *that*, which Chrome does not taint, so live OCR still
   * works on RedNote and most players.
   */
  function captureFrameAsync(video, rect, options) {
    var geo;
    try {
      geo = geometryFor(video, rect, options);
    } catch (error) {
      return Promise.reject(error);
    }
    var captureStream = video.captureStream || video.mozCaptureStream;
    if (typeof captureStream !== 'function') {
      return Promise.reject(
        BridgeError('this video blocks frame capture', 0, 'tainted-canvas')
      );
    }
    var stream;
    try {
      stream = captureStream.call(video);
    } catch (error) {
      return Promise.reject(
        BridgeError('the player does not allow capturing its stream', 0, 'tainted-canvas')
      );
    }
    var track = stream && stream.getVideoTracks ? stream.getVideoTracks()[0] : null;
    if (!track) {
      return Promise.reject(BridgeError('no video track available', 0, 'tainted-canvas'));
    }

    var helper = root.document.createElement('video');
    helper.muted = true;
    helper.playsInline = true;
    helper.autoplay = true;
    helper.style.cssText =
      'position:fixed;left:-9999px;top:0;width:2px;height:2px;opacity:0;pointer-events:none;';
    helper.srcObject = stream;
    (root.document.body || root.document.documentElement).appendChild(helper);

    var cleanup = function () {
      try {
        helper.pause();
      } catch (err) {
        /* ignore */
      }
      helper.srcObject = null;
      if (helper.parentNode) helper.parentNode.removeChild(helper);
      try {
        track.stop();
      } catch (err) {
        /* ignore */
      }
    };

    var waitForFrame = function () {
      return new Promise(function (resolve, reject) {
        var done = false;
        var finish = function () {
          if (done) return;
          done = true;
          resolve();
        };
        helper.onloadeddata = finish;
        helper.oncanplay = finish;
        var playResult;
        try {
          playResult = helper.play();
        } catch (err) {
          reject(BridgeError('could not start the capture stream', 0, 'tainted-canvas'));
          return;
        }
        if (playResult && typeof playResult.then === 'function') {
          playResult.then(finish, function () {
            reject(BridgeError('could not play the capture stream', 0, 'tainted-canvas'));
          });
        }
        // MediaStream video may never fire loadeddata for a paused source.
        setTimeout(finish, 180);
      });
    };

    return waitForFrame()
      .then(function () {
        var surface = newCanvas(geo.width, geo.height);
        surface.ctx.drawImage(
          helper, geo.cropX, geo.cropY, geo.cropW, geo.cropH, 0, 0, geo.width, geo.height
        );
        return encode(surface.canvas, geo);
      })
      .catch(function () {
        throw BridgeError('this video blocks frame capture', 0, 'tainted-canvas');
      })
      .finally(cleanup);
  }

  RNL.bridge = {
    BridgeClient: BridgeClient,
    BridgeError: BridgeError,
    captureFrame: captureFrame,
    captureFrameAsync: captureFrameAsync
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);
