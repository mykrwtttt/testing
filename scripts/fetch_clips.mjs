/**
 * fetch_clips.mjs
 *
 * Downloads every clip from one episode folder of animeclips.online and writes
 * them to ./clips in playback order, plus a concat list for ffmpeg.
 *
 * The site is a WordPress install using the "Use-your-Drive" Google Drive
 * filebrowser plugin. The clip list is rendered client-side, so we drive a real
 * Chromium (Playwright) through the folder tree, read the download links out of
 * the DOM, and pull the .mp4s with the same browser session.
 *
 * Env vars:
 *   SERIES_SLUG  e.g. one-punch-man            (default: one-punch-man)
 *   SEASON       e.g. 1                        (default: 1)
 *   EPISODE      e.g. 1                        (default: 1)
 *   MAX_CLIPS    0 = all                       (default: 0)
 *   OUT_DIR      output dir                    (default: clips)
 *   DEBUG_DIR    where debug dumps go          (default: debug)
 */

import fs from 'node:fs/promises';
import path from 'node:path';
import { chromium } from 'playwright';

const SERIES = process.env.SERIES_SLUG || 'one-punch-man';
const SEASON = String(process.env.SEASON || '1');
const EPISODE = String(process.env.EPISODE || '1');
const MAX_CLIPS = Number(process.env.MAX_CLIPS || 0);
const OUT_DIR = process.env.OUT_DIR || 'clips';
const DEBUG_DIR = process.env.DEBUG_DIR || 'debug';
const BASE = 'https://animeclips.online';
const PAGE_URL = `${BASE}/${SERIES}/`;

/**
 * Every log line is printed (so the job summary keeps it) and echoed into
 * debug/run.log, because GitHub's raw job logs are not always readable.
 */
const runLog = [];
const log = (...a) => {
  const line = `[fetch] ${a.map((x) => (typeof x === 'string' ? x : JSON.stringify(x))).join(' ')}`;
  console.log(line);
  runLog.push(line);
};
const flushLog = async () => {
  try {
    await fs.mkdir(DEBUG_DIR, { recursive: true });
    await fs.writeFile(path.join(DEBUG_DIR, 'run.log'), runLog.join('\n') + '\n');
  } catch {}
};

/** Numbers that a folder name may use for a season/episode. */
const numVariants = (n) => {
  const i = Number(n);
  const pad2 = String(i).padStart(2, '0');
  return [String(i), pad2, `0${i}`];
};

function matchSeason(name, season) {
  const s = season.toLowerCase();
  const n = `(?:${numVariants(season).map((v) => v.replace(/^0+(?=\d)/, '')).join('|')})`;
  const patterns = [
    new RegExp(`season\\s*${n}(\\b|$)`, 'i'),
    new RegExp(`\\bs${n}(\\b|$)`, 'i'),
    new RegExp(`\\bs0*${Number(season)}(\\b|$)`, 'i'),
  ];
  if (s === '1' && /^\s*(season\s*1|s1)\s*$/i.test(name)) return true;
  return patterns.some((re) => re.test(name));
}

function matchEpisode(name, episode) {
  const n = `0*${Number(episode)}`;
  const patterns = [
    new RegExp(`\\bepisode\\s*${n}(\\b|$)`, 'i'),
    new RegExp(`\\bep\\.?\\s*${n}(\\b|$)`, 'i'),
    new RegExp(`\\be${n}(\\b|$)`, 'i'),
    new RegExp(`(^|[^0-9])${n}([^0-9]|$)`, 'i'), // "01", "OPM 01", "One Punch Man - 01"
  ];
  return patterns.some((re) => re.test(name));
}

const sanitize = (s) =>
  s
    .replace(/[\\/:*?"<>|\r\n]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 120);

async function diag(page) {
  const info = await page.evaluate(() => {
    const bodyText = (document.body.innerText || '').replace(/\s+/g, ' ').slice(0, 1500);
    const mod = document.querySelector('.UseyourDrive');
    return {
      url: location.href,
      title: document.title,
      modulePresent: !!mod,
      moduleAttrs: mod
        ? Object.fromEntries([...mod.attributes].map((a) => [a.name, a.value]).filter(([k]) => k.startsWith('data-')))
        : null,
      entryNodes: document.querySelectorAll('.wpcp-browser-container .entry').length,
      fileNodes: document.querySelectorAll('.wpcp-browser-container .entry.file').length,
      folderNodes: document.querySelectorAll('.wpcp-browser-container .entry.folder').length,
      navTitle: document.querySelector('.wpcp-browser-container .nav-title')?.innerText?.trim() || null,
      bodyText,
    };
  });
  try {
    await fs.mkdir(DEBUG_DIR, { recursive: true });
    await fs.writeFile(path.join(DEBUG_DIR, 'diagnostics.json'), JSON.stringify(info, null, 2));
    await flushLog();
  } catch {}
  log('diagnostics:', JSON.stringify({ ...info, bodyText: undefined }));
  return info;
}

async function dumpDebug(page, tag) {
  try {
    await fs.mkdir(DEBUG_DIR, { recursive: true });
    await fs.writeFile(path.join(DEBUG_DIR, `${tag}.html`), await page.content());
    const entries = await page.$$eval(
      '.wpcp-browser-container .entry',
      (els) =>
        els.slice(0, 5000).map((el) => ({
          cls: el.className,
          id: el.getAttribute('data-id'),
          name: el.querySelector('.entry-info-name')?.innerText?.trim() || el.innerText.trim().slice(0, 80),
          href: el.querySelector('a[href*="useyourdrive-download"]')?.getAttribute('href') || null,
      duration: el.querySelector('.entry-info-duration, .duration')?.innerText?.trim() || null,
        })),
    );
    await fs.writeFile(
      path.join(DEBUG_DIR, `${tag}.entries.json`),
      JSON.stringify(entries, null, 2),
    );
    log(`debug dump written for "${tag}" (${entries.length} entries)`);
    await flushLog();
  } catch (e) {
    log('debug dump failed:', e.message);
  }
}

/** Read the entries currently rendered in the file browser. */
async function readEntries(page) {
  return page.$$eval('.wpcp-browser-container .entry', (els) =>
    els.map((el) => ({
      isFolder: el.classList.contains('folder'),
      id: el.getAttribute('data-id'),
      name:
        el.querySelector('.entry-info-name')?.innerText?.trim() ||
        (el.innerText || '').split('\n')[0].trim(),
      href: el.querySelector('a[href*="useyourdrive-download"]')?.getAttribute('href') || null,
      duration: el.querySelector('.entry-info-duration, .duration')?.innerText?.trim() || null,
    })),
  );
}

async function waitForEntries(page, min = 1, timeout = 90_000) {
  const start = Date.now();
  let last = 0;
  while (Date.now() - start < timeout) {
    const n = await page.$$eval(
      '.wpcp-browser-container .entry:not(.skeleton-entry)',
      (els) => els.length,
    );
    if (n >= min && n === last) return n; // stable for two polls
    last = n;
    await page.waitForTimeout(750);
  }
  return last;
}

async function openFolder(page, predicate, label) {
  const entries = await readEntries(page);
  const folders = entries.filter((e) => e.isFolder);
  log(`folders visible: ${folders.map((f) => JSON.stringify(f.name)).join(', ') || '(none)'}`);
  const hit = folders.find((f) => predicate(f.name));
  if (!hit) return null;
  log(`opening ${label}: ${JSON.stringify(hit.name)} (id=${hit.id})`);
  const el = page.locator('.wpcp-browser-container .entry.folder', { hasText: hit.name }).first();
  await el.click({ force: true });
  await page.waitForTimeout(1500);
  await waitForEntries(page, 1);
  return hit;
}

/** Click "load more"/scroll so that lazy-loaded clip cards all render. */
async function expandAllClips(page) {
  for (let i = 0; i < 40; i++) {
    const before = await page.$$eval('.wpcp-browser-container .entry.file', (e) => e.length);
    const more = page.locator('.wpcp-browser-container .load-more, .wpcp-container-content .loadmore, .wpcp-loadmore').first();
    if (await more.count()) {
      try {
        await more.click({ timeout: 2000 });
      } catch {}
    }
    await page.mouse.wheel(0, 20000);
    await page.waitForTimeout(1200);
    const after = await page.$$eval('.wpcp-browser-container .entry.file', (e) => e.length);
    if (after === before && i > 3) break;
    if (after === before) continue;
  }
  // Back to the top so DOM order == visual order.
  await page.mouse.wheel(0, -100000);
}

async function main() {
  await fs.mkdir(OUT_DIR, { recursive: true });
  await fs.mkdir(DEBUG_DIR, { recursive: true });

  const browser = await chromium.launch();
  const context = await browser.newContext({
    userAgent:
      'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36',
    viewport: { width: 1600, height: 1000 },
    acceptDownloads: true,
  });
  const page = await context.newPage();
  page.setDefaultTimeout(60_000);

  log('loading', PAGE_URL);
  await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded', timeout: 120_000 });

  // The gallery is injected after the page loads; give it time.
  try {
    await page.waitForSelector('.wpcp-browser-container .entry', { timeout: 120_000 });
  } catch {
    log('no clip browser found, dumping debug');
    await diag(page);
    await dumpDebug(page, 'series-page');
    await browser.close();
    await flushLog();
    process.exit(2);
  }
  await waitForEntries(page, 1);
  await page.waitForTimeout(1500);
  await diag(page);

  let seasonOpened = null;
  if (SEASON && SEASON !== '0') {
    seasonOpened = await openFolder(page, (n) => matchSeason(n, SEASON), `season ${SEASON}`);
    if (!seasonOpened) {
      // Fall back: some shows have no season folders at all.
      log('no season folder matched — assuming the clips are laid out per episode');
    }
  }

  if (seasonOpened) await page.waitForTimeout(1000);
  const epOpened = await openFolder(page, (n) => matchEpisode(n, EPISODE), `episode ${EPISODE}`);
  if (!epOpened && seasonOpened) {
    log('no episode folder matched inside the season, dumping debug');
    await dumpDebug(page, 'season-page');
  }

  await expandAllClips(page);
  await dumpDebug(page, 'episode-page');

  const moduleCtx = await page.evaluate(() => {
    const m = document.querySelector('.UseyourDrive');
    return m
      ? {
          listtoken: m.getAttribute('data-token'),
          accountId: m.getAttribute('data-account-id'),
        }
      : null;
  });
  log('module context:', JSON.stringify(moduleCtx));
  if (!moduleCtx?.listtoken) {
    await dumpDebug(page, 'no-module-context');
    await browser.close();
    await flushLog();
    process.exit(5);
  }
  const adminUrl = await page.evaluate(() => window.UseyourDrive_vars?.ajax_url || null);
  log('ajax url:', adminUrl);
  const ajax = adminUrl || `${BASE}/wp-admin/admin-ajax.php`;

  let entries = (await readEntries(page)).filter((e) => !e.isFolder);
  log(`clip links found: ${entries.length}`);
  if (!entries.length) {
    await diag(page);
    await dumpDebug(page, 'no-clips');
    await browser.close();
    await flushLog();
    process.exit(3);
  }
  // Site sorts names lexicographically, so "... (10).mp4" lands before "... (2).mp4".
  // Re-sort on the trailing clip number to get true in-episode order.
  const clipNo = (n) => {
    const m = n.match(/\((\d+)\)\s*\.mp4$/i) || n.match(/\b(\d+)\s*\.mp4$/i);
    return m ? Number(m[1]) : null;
  };
  const numbered = entries.length > 1 && entries.every((e) => clipNo(e.name) !== null);
  entries = entries
    .map((e, i) => ({ ...e, domIndex: i, no: clipNo(e.name) }))
    .sort((a, b) => (numbered ? a.no - b.no : a.domIndex - b.domIndex));
  log('first clips:', entries.slice(0, 3).map((e) => e.name).join(' | '));
  log('last clip:', entries[entries.length - 1].name);
  if (MAX_CLIPS > 0) entries = entries.slice(0, MAX_CLIPS);

  // Download in DOM order (= clip order on the site).
  let ok = 0;
  const manifest = [];
  for (let i = 0; i < entries.length; i++) {
    const e = entries[i];
    const idx = String(i + 1).padStart(4, '0');
    const file = path.join(OUT_DIR, `${idx}_${sanitize(e.name) || 'clip'}.mp4`);
    const url = e.href
      ? new URL(e.href, BASE).toString()
      : `${ajax}?action=useyourdrive-download&account_id=${moduleCtx.accountId}` +
        `&id=${e.id}&dl=1&listtoken=${moduleCtx.listtoken}`;
    for (let attempt = 1; attempt <= 4; attempt++) {
      try {
        const res = await context.request.get(url, { timeout: 180_000 });
        if (!res.ok()) throw new Error(`HTTP ${res.status()}`);
        const body = await res.body();
        if (body.length < 1024) throw new Error(`suspiciously small (${body.length} bytes)`);
        await fs.writeFile(file, body);
        ok++;
        manifest.push({ index: i + 1, name: e.name, file: path.basename(file), bytes: body.length });
        if (ok % 10 === 0 || ok === entries.length)
          log(`downloaded ${ok}/${entries.length}`);
        break;
      } catch (err) {
        log(`clip ${i + 1} attempt ${attempt} failed: ${err.message}`);
        if (i === 0 && attempt === 1) {
          try {
            const probe = await context.request.get(url, { timeout: 60_000, maxRedirects: 0 });
            await fs.writeFile(
              path.join(DEBUG_DIR, 'download-probe.json'),
              JSON.stringify(
                {
                  url,
                  status: probe.status(),
                  headers: probe.headers(),
                  bodyStart: (await probe.text()).slice(0, 500),
                },
                null,
                2,
              ),
            );
          } catch (e2) {
            log('probe failed:', e2.message);
          }
        }
        if (attempt === 4) manifest.push({ index: i + 1, name: e.name, file: null, error: err.message });
        else await new Promise((r) => setTimeout(r, 2000 * attempt));
      }
    }
  }

  await fs.writeFile('manifest.json', JSON.stringify({ series: SERIES, season: SEASON, episode: EPISODE, clips: manifest }, null, 2));

  const sorted = manifest.filter((m) => m.file).sort((a, b) => a.index - b.index);
  const listLines = sorted.map((m) => `file '${m.file}'`).join('\n');
  await fs.writeFile(path.join(OUT_DIR, 'concat.txt'), listLines + '\n');

  const totalMB = (sorted.reduce((s, m) => s + m.bytes, 0) / 1048576).toFixed(1);
  log(`DONE: ${sorted.length}/${entries.length} clips, ${totalMB} MB, ordered list written`);

  await browser.close();
  await flushLog();
  if (!sorted.length) process.exit(4);
}

main()
  .then(flushLog)
  .catch(async (err) => {
    console.error('[fetch] fatal:', err);
    log('fatal:', err?.stack || String(err));
    await flushLog();
    process.exit(1);
  });
