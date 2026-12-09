/* RedNote Lens — translation chain.
 *
 * Order of preference:
 *   1. the local bridge (MarianMT ja→en from this repo — the same model the
 *      burned-in pipeline uses, so live and downloaded captions read the same),
 *   2. Chrome's built-in on-device Translator API (no server, no key; Chrome
 *      downloads the language pack once),
 *   3. nothing — captions still show the source text instead of breaking.
 *
 * Results are memoised per session so a caption that lingers on screen is only
 * translated once (OCR runs at ~1 Hz and would otherwise hammer the model).
 */
(function (root) {
  'use strict';

  var RNL = (root.RNL = root.RNL || {});

  function loadBuiltin(sourceLang, targetLang, onProgress) {
    var api = root.Translator || (root.ai && root.ai.translator);
    if (!api || typeof api.create !== 'function') return Promise.resolve(null);
    var availability = typeof api.availability === 'function' ? api.availability.bind(api) : null;
    var capabilities = typeof api.capabilities === 'function' ? api.capabilities.bind(api) : null;
    var query = { sourceLanguage: sourceLang, targetLanguage: targetLang };

    var probe = availability
      ? availability(query)
      : capabilities
        ? capabilities()
        : Promise.resolve('available');

    return Promise.resolve(probe)
      .then(function (status) {
        if (status === 'unavailable' || (status && status.available === 'no')) return null;
        if (status === 'downloadable' && onProgress) {
          onProgress({ state: 'downloading', label: 'Downloading on-device language pack…' });
        }
        var monitor = function (target) {
          if (!onProgress || !target) return;
          if (typeof target.addEventListener === 'function') {
            target.addEventListener('downloadprogress', function (event) {
              var loaded = event && event.loaded ? event.loaded : 0;
              onProgress({
                state: 'downloading',
                progress: Math.max(0, Math.min(1, loaded)),
                label: 'Downloading language pack… ' + Math.round(loaded * 100) + '%'
              });
            });
          }
        };
        return api.create({ sourceLanguage: sourceLang, targetLanguage: targetLang, monitor: monitor });
      })
      .then(function (translator) {
        if (!translator) return null;
        if (onProgress) onProgress({ state: 'ready', label: 'On-device translator ready' });
        return translator;
      })
      .catch(function () {
        return null;
      });
  }

  function createTranslator(options) {
    var opts = options || {};
    var bridge = opts.bridge || null;
    var sourceLang = opts.sourceLang || 'ja';
    var targetLang = opts.targetLang || 'en';
    var onStatus = typeof opts.onStatus === 'function' ? opts.onStatus : function () {};
    var cache = new Map();
    var builtinPromise = null;
    var builtinUnavailable = false;
    var stats = { bridge: 0, builtin: 0, misses: 0 };
    var lastError = '';

    function key(text) {
      return sourceLang + '>' + targetLang + ':' + text;
    }

    function remember(text, translation, via) {
      cache.set(key(text), { translation: translation, via: via });
      return { source: text, translation: translation, via: via };
    }

    function batch(unique) {
      var canTryBridge = bridge && typeof bridge.translate === 'function';

      function tryBuiltin(reason) {
        if (builtinUnavailable) return Promise.resolve({ results: [], via: 'none', reason: reason });
        if (!builtinPromise) {
          builtinPromise = loadBuiltin(sourceLang, targetLang, function (status) {
            onStatus(Object.assign({ via: 'builtin' }, status));
          });
        }
        return builtinPromise.then(function (translator) {
          if (!translator) {
            builtinUnavailable = true;
            return { results: [], via: 'none', reason: reason || 'no on-device translator' };
          }
          onStatus({ state: 'ready', via: 'builtin', label: 'On-device translation' });
          var chain = Promise.resolve();
          var results = [];
          unique.forEach(function (text, index) {
            chain = chain.then(function () {
              return translator.translate(text).then(
                function (translation) {
                  results[index] = typeof translation === 'string' ? translation : '';
                  stats.builtin += 1;
                },
                function (error) {
                  results[index] = '';
                  lastError = String((error && error.message) || error);
                }
              );
            });
          });
          return chain.then(function () {
            return { results: results, via: results.some(Boolean) ? 'builtin' : 'none' };
          });
        });
      }

      if (!canTryBridge) return tryBuiltin('bridge not configured');
      return bridge
        .health()
        .then(function (health) {
          if (!health || !health.ok) return tryBuiltin(health && health.error);
          onStatus({ state: 'ready', via: 'bridge', label: 'bridge' });
          return bridge.translate(unique, sourceLang, targetLang).then(
            function (data) {
              var list = (data && data.translations) || [];
              stats.bridge += 1;
              return {
                results: unique.map(function (_, index) {
                  return list[index] || '';
                }),
                via: 'bridge'
              };
            },
            function (error) {
              lastError = String((error && error.message) || error);
              return tryBuiltin(lastError);
            }
          );
        })
        .then(function (outcome) {
          // If the bridge answered but left blanks, let the on-device model try
          // the gaps before giving up.
          var results = outcome.results || [];
          var blanks = [];
          unique.forEach(function (text, index) {
            if (!results[index]) blanks.push(index);
          });
          if (!blanks.length || outcome.via !== 'bridge') return outcome;
          return tryBuiltin('bridge returned empty translations').then(function (fallback) {
            var extra = fallback.results || [];
            blanks.forEach(function (index, offset) {
              if (extra[offset]) {
                results[index] = extra[offset];
                outcome.via = fallback.via;
              }
            });
            return outcome;
          });
        });
    }

    return {
      stats: stats,
      get lastError() {
        return lastError;
      },
      describe: function () {
        return { sourceLang: sourceLang, targetLang: targetLang, cache: cache.size, stats: stats };
      },
      translate: function (texts) {
        var list = (texts || []).map(function (text) {
          return String(text || '').trim();
        });
        var hits = list.map(function (text) {
          if (!text) return { source: '', translation: '', via: 'empty' };
          var cached = cache.get(key(text));
          if (cached) return { source: text, translation: cached.translation, via: cached.via };
          return null;
        });
        var unique = Array.from(new Set(list.filter(function (text, index) {
          return text && !hits[index];
        })));
        if (!unique.length) return Promise.resolve(hits);

        return batch(unique).then(function (outcome) {
          var results = outcome.results || [];
          var byText = new Map();
          unique.forEach(function (text, index) {
            byText.set(text, results[index] || '');
          });
          var via = outcome.via || 'none';
          return hits.map(function (hit, index) {
            if (hit) return hit;
            var text = list[index];
            var translation = byText.get(text) || '';
            if (!translation) {
              stats.misses += 1;
              return { source: text, translation: '', via: 'none' };
            }
            return remember(text, translation, via);
          });
        });
      },
      clearCache: function () {
        cache.clear();
      }
    };
  }

  RNL.translate = { createTranslator: createTranslator };
})(typeof globalThis !== 'undefined' ? globalThis : this);
