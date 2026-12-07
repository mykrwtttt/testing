# One Punch Man clip fetcher

GitHub Action that grabs every pre-cut clip from an episode on
[animeclips.online](https://animeclips.online/one-punch-man/) and stitches them
back together, in order, into one `.mp4`.

The site renders its clip library through the *Use-your-Drive* Google Drive
plugin (the file list and download links only exist in the browser DOM), so the
action drives a headless Chromium with Playwright:

1. open `https://animeclips.online/<series>/`
2. open the **Season 1** folder
3. open the **Episode 1** folder
4. collect every clip card's download link, in the order the site lists them
5. download each `.mp4`
6. `ffmpeg` concat (`-c copy`, lossless; falls back to a normalising re-encode)
7. upload the merged file + the individual clips as workflow artifacts

## Run it

GitHub → **Actions** → *Fetch and merge One Punch Man clips* → **Run workflow**

| input | default | notes |
|---|---|---|
| `series` | `one-punch-man` | any animeclips.online slug, e.g. `death-note` |
| `season` | `1` | `0` = the page has no season folders |
| `episode` | `1` | episode number inside the season |
| `max_clips` | `0` (all) | set to `2`–`3` for a fast smoke test |

Or from the CLI:

```bash
gh workflow run fetch-opm-clips.yml --ref <branch> \
  -f series=one-punch-man -f season=1 -f episode=1 -f max_clips=0
```

When the run finishes, the merged episode is in the run's **Artifacts**
(`one-punch-man-s1e01`). The episodes are typically 2–4 GB, so mind the
artifact storage limits — use `max_clips` while testing.

## Files

| file | purpose |
|---|---|
| `.github/workflows/fetch-opm-clips.yml` | the action: install deps, fetch, merge, upload |
| `scripts/fetch_clips.mjs` | Playwright crawler + downloader (writes `clips/`, `manifest.json`) |
| `scripts/merge_clips.sh` | ordered ffmpeg concat → single mp4 |
| `scripts/package.json` | Playwright dependency |

## Notes / caveats

- Clips are sorted the way the gallery lists them (name ascending), which is the
  in-episode order; filenames are numbered `0001_…`, `0002_…` so both the
  concat list and a manual import into an editor keep that order.
- If the gallery fails to load (the site occasionally renders only its logo),
  the action dumps the DOM of the page into a `debug` artifact instead of
  failing silently.
- `manifest.json` records which clips downloaded and which failed, so gaps are
  visible if a request gets rate-limited.
- The clips are the studios' copyrighted footage; animeclips.online serves them
  for AMV editing without owning the rights. Use whatever you download
  accordingly.
