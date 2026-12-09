/* RedNote Lens — subtitle parsing and lookup.
 *
 * Supports SRT and WebVTT (the two formats people actually have), plus the
 * `.en.srt` files this repository already produces. Parsing is deliberately
 * forgiving: BOMs, CRLF, missing counters, HTML/ASS tags, cue settings after
 * the timestamp and VTT headers all show up in the wild.
 */
(function (root) {
  'use strict';

  var RNL = (root.RNL = root.RNL || {});

  function parseTimestamp(raw) {
    if (typeof raw !== 'string') return null;
    var text = raw.trim().replace(',', '.');
    var match = text.match(/^(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:\.(\d{1,3}))?$/);
    if (!match) return null;
    var hours = match[1] ? parseInt(match[1], 10) : 0;
    var minutes = parseInt(match[2], 10);
    var seconds = parseInt(match[3], 10);
    var fraction = match[4] ? parseFloat('0.' + match[4]) : 0;
    return hours * 3600 + minutes * 60 + seconds + fraction;
  }

  function formatTimestamp(seconds, comma) {
    var total = Math.max(0, Number(seconds) || 0);
    var ms = Math.round((total % 1) * 1000);
    var whole = Math.floor(total);
    var s = whole % 60;
    var m = Math.floor(whole / 60) % 60;
    var h = Math.floor(whole / 3600);
    var pad = function (value, width) {
      return String(value).padStart(width, '0');
    };
    return (
      pad(h, 2) + ':' + pad(m, 2) + ':' + pad(s, 2) + (comma ? ',' : '.') + pad(ms, 3)
    );
  }

  function cleanCueText(text) {
    return String(text || '')
      .replace(/\r\n?/g, '\n')
      .replace(/<br\s*\/?>/gi, '\n')
      .replace(/<\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3}>/g, '') // VTT inline cue timings
      .replace(/\{[^}]*\}/g, '') // ASS override tags
      .replace(/<\/?[a-z][^>]*>/gi, '') // <i>, <b>, <font ...>
      .replace(/&nbsp;/gi, ' ')
      .replace(/&amp;/gi, '&')
      .replace(/&lt;/gi, '<')
      .replace(/&gt;/gi, '>')
      .replace(/[ \t]+\n/g, '\n')
      .replace(/\n{3,}/g, '\n\n')
      .trim();
  }

  function normaliseCues(cues) {
    var list = (cues || [])
      .map(function (cue) {
        return {
          start: Number(cue.start) || 0,
          end: Number(cue.end) || 0,
          text: cleanCueText(cue.text)
        };
      })
      .filter(function (cue) {
        return cue.text && cue.end > cue.start;
      });
    list.sort(function (a, b) {
      return a.start - b.start;
    });
    return list;
  }

  function parseSrt(source) {
    var text = String(source || '').replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n');
    var blocks = text.split(/\n{2,}/);
    var cues = [];
    blocks.forEach(function (block) {
      var lines = block.split('\n').filter(function (line) {
        return line.trim() !== '';
      });
      if (!lines.length) return;
      var index = 0;
      if (/^\d+$/.test(lines[0].trim()) && lines.length > 1) index = 1;
      var timing = lines[index];
      var match =
        timing &&
        timing.match(
          /(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})/
        );
      if (!match) return;
      var start = parseTimestamp(match[1]);
      var end = parseTimestamp(match[2]);
      if (start === null || end === null) return;
      cues.push({ start: start, end: end, text: lines.slice(index + 1).join('\n') });
    });
    return normaliseCues(cues);
  }

  function parseVtt(source) {
    var text = String(source || '')
      .replace(/^\uFEFF/, '')
      .replace(/\r\n?/g, '\n')
      .replace(/^WEBVTT[^\n]*\n/, '');
    var blocks = text.split(/\n{2,}/);
    var cues = [];
    blocks.forEach(function (block) {
      var lines = block.split('\n').filter(function (line) {
        return line.trim() !== '';
      });
      if (!lines.length) return;
      if (/^(NOTE|STYLE|REGION)\b/.test(lines[0])) return;
      var timingIndex = lines.findIndex(function (line) {
        return line.indexOf('-->') !== -1;
      });
      if (timingIndex === -1) return;
      var timing = lines[timingIndex];
      var parts = timing.split('-->');
      var start = parseTimestamp(parts[0].trim());
      var endToken = (parts[1] || '').trim().split(/\s+/)[0];
      var end = parseTimestamp(endToken);
      cues.push({
        start: start === null ? 0 : start,
        end: end === null ? 0 : end,
        text: lines.slice(timingIndex + 1).join('\n')
      });
    });
    return normaliseCues(cues);
  }

  function parseSubtitles(source) {
    var text = String(source || '');
    if (/^\uFEFF?WEBVTT/.test(text)) return parseVtt(text);
    var parsed = parseSrt(text);
    if (parsed.length) return parsed;
    return parseVtt(text);
  }

  /** Index of the cue covering `time`, or -1. Binary search; cues are sorted. */
  function cueIndexAt(cues, time) {
    if (!cues || !cues.length) return -1;
    var low = 0;
    var high = cues.length - 1;
    while (low <= high) {
      var mid = (low + high) >> 1;
      var cue = cues[mid];
      if (time < cue.start) high = mid - 1;
      else if (time >= cue.end) low = mid + 1;
      else return mid;
    }
    return -1;
  }

  function cueAt(cues, time) {
    var index = cueIndexAt(cues, time);
    return index === -1 ? null : cues[index];
  }

  /** Word-wrap that never splits a word unless it is longer than the line. */
  function wrapText(text, maxChars) {
    var limit = Math.max(8, Math.floor(maxChars || 42));
    var output = [];
    String(text || '')
      .split('\n')
      .forEach(function (paragraph) {
        var words = paragraph.split(/\s+/).filter(Boolean);
        if (!words.length) {
          output.push('');
          return;
        }
        var line = '';
        words.forEach(function (word) {
          if (!line) {
            line = word;
            return;
          }
          if ((line + ' ' + word).length <= limit) {
            line += ' ' + word;
          } else {
            output.push(line);
            line = word;
          }
        });
        if (line) output.push(line);
      });
    return output.length ? output : [''];
  }

  /** "Hello. Next one." -> ["Hello.", "Next one."] (used for 2-line captions). */
  function splitSentences(text) {
    return String(text || '')
      .split(/(?<=[.!?！？。])\s+/)
      .map(function (part) {
        return part.trim();
      })
      .filter(Boolean);
  }

  /**
   * Choose how a live caption should be shown: keep a line on screen for a
   * short hold after the OCR text disappears so captions do not flicker at
   * 1.2 Hz.
   */
  function createCaptionHolder(options) {
    var opts = options || {};
    var holdMs = Number(opts.holdMs) || 2500;
    var current = '';
    var changedAt = 0;
    return {
      update: function (text, now) {
        var stamp = Number(now) || Date.now();
        var next = String(text || '').trim();
        if (next) {
          if (next !== current) {
            current = next;
            changedAt = stamp;
          }
          return { text: current, changed: false, stale: false };
        }
        if (current && stamp - changedAt < holdMs) {
          return { text: current, changed: false, stale: true };
        }
        var had = !!current;
        current = '';
        return { text: '', changed: had, stale: false };
      },
      clear: function () {
        current = '';
        changedAt = 0;
      },
      get text() {
        return current;
      }
    };
  }

  RNL.cues = {
    parseTimestamp: parseTimestamp,
    formatTimestamp: formatTimestamp,
    parseSrt: parseSrt,
    parseVtt: parseVtt,
    parseSubtitles: parseSubtitles,
    cueIndexAt: cueIndexAt,
    cueAt: cueAt,
    wrapText: wrapText,
    splitSentences: splitSentences,
    cleanCueText: cleanCueText,
    createCaptionHolder: createCaptionHolder
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);
