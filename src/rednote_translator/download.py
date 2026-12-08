"""Resolve a RedNote/Xiaohongshu URL and download the source video.

Primary path: yt-dlp (open source, actively maintained Xiaohongshu extractor).
Fallbacks for URLs yt-dlp cannot handle:
  * short share links (xhslink.com / xhs.cn) are resolved to the canonical note
  * videos already posted as plain .mp4 links
  * a minimal built-in scraper for the note page (``window.__INITIAL_STATE__``)

Nothing here needs an account, but public RedNote notes are often rate limited
or region gated.  A cookies.txt exported from a logged-in browser can be passed
through the ``XHS_COOKIES_B64`` / ``XHS_COOKIES`` environment variable; it is
evaluated at runtime only and is never stored in the repository.
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .utils import LOG, PipelineError, read_json, run, sha1_of, write_json

URL_RE = re.compile(r"https?://[^\s'\"<>）)】\]]+", re.IGNORECASE)
NOTE_ID_RE = re.compile(r"/(?:explore|discovery/item|note)/([0-9a-f]{16,24})")
XHS_HOSTS = (
    "xiaohongshu.com",
    "xhslink.com",
    "xhs.cn",
    "rednote.com",
    "xhscdn.com",
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


@dataclass
class SourceVideo:
    path: Path
    title: str
    duration: float
    webpage_url: str
    uploader: str = ""
    source_id: str = ""
    extra: dict = field(default_factory=dict)


def extract_url(text: str) -> str:
    """Pull a URL out of share text such as '看看这个... http://xhslink.com/a/xxx 复制'."""
    if not text or not text.strip():
        raise PipelineError("No video URL was provided.")
    match = URL_RE.search(text.strip())
    if not match:
        raise PipelineError(f"Could not find a URL in: {text[:120]!r}")
    url = match.group(0).rstrip(".,;!?")
    parsed = urllib.parse.urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        raise PipelineError(f"Not a valid URL: {url}")
    return url


def is_rednote_url(url: str) -> bool:
    host = urllib.parse.urlparse(url).netloc.lower().split(":")[0]
    return any(host == h or host.endswith("." + h) for h in XHS_HOSTS)


def video_id(url: str) -> str:
    match = NOTE_ID_RE.search(normalise_host(url))
    if match:
        return match.group(1)
    parsed = urllib.parse.urlparse(url)
    slug = (parsed.path.rsplit("/", 1)[-1] or "video").split("?")[0]
    return slug or sha1_of(url)[:12]


# RedNote (rednote.com) and Xiaohongshu (xiaohongshu.com) are the same service
# with different domains. yt-dlp's extractor only matches xiaohongshu.com, so
# international links are rewritten before they reach it.
CANONICAL_HOSTS = {
    "www.rednote.com": "www.xiaohongshu.com",
    "rednote.com": "www.xiaohongshu.com",
    "www.xiaohongshu.com": "www.xiaohongshu.com",
    "xiaohongshu.com": "www.xiaohongshu.com",
}


def normalise_host(url: str) -> str:
    """Point rednote.com / bare hosts at the canonical xiaohongshu.com domain."""
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.lower().split(":")[0]
    canonical = CANONICAL_HOSTS.get(host)
    if not canonical or canonical == parsed.netloc:
        return url
    LOG.info("Rewriting %s -> %s (same service, canonical domain)", host, canonical)
    return urllib.parse.urlunparse(parsed._replace(netloc=canonical))


def resolve_share_link(url: str) -> str:
    """Follow a short share link to its final URL."""
    if "xhslink.com" not in url and "xhs.cn" not in url:
        return url
    LOG.info("Resolving share link %s", url)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": DESKTOP_UA})
        with urllib.request.urlopen(request, timeout=30) as response:
            final = response.geturl()
            if final and final != url:
                LOG.info("Share link resolves to %s", final.split("?")[0])
                return final
    except Exception as exc:  # noqa: BLE001 - yt-dlp may still cope
        LOG.warning("Could not resolve share link (%s); passing it to yt-dlp", str(exc)[:160])
    return url


def url_candidates(original_url: str, canonical_url: str) -> list[str]:
    """Every way to reach the same note, original first.

    The ``xsec_token`` in search/share links can be bound to the host and path
    it was issued for, and RedNote's web extractor matches specific paths -
    so try the link exactly as given, the canonical domain, and the two note
    path flavours on both hosts.  Duplicates keep their first position.
    """
    candidates = [canonical_url, original_url]
    host = (urllib.parse.urlparse(canonical_url).netloc or "").lower()
    match = NOTE_ID_RE.search(urllib.parse.urlparse(canonical_url).path) if host in CANONICAL_HOSTS else None
    if match:
        note_id = match.group(1)
        parsed = urllib.parse.urlparse(canonical_url)
        query = parsed.query
        for host_name in ("www.xiaohongshu.com", "www.rednote.com"):
            for path in (f"/explore/{note_id}", f"/discovery/item/{note_id}"):
                candidates.append(
                    urllib.parse.urlunparse(parsed._replace(netloc=host_name, path=path, query=query))
                )
    unique: list[str] = []
    for candidate in candidates:
        if candidate and candidate not in unique:
            unique.append(candidate)
    return unique


def _write_cookies(workdir: Path) -> Path | None:
    """Materialise cookies.txt from the environment when present."""
    cookie_path = workdir / "cookies.txt"
    inline = os.environ.get("XHS_COOKIES", "").strip()
    b64 = os.environ.get("XHS_COOKIES_B64", "").strip()
    if b64 and not inline:
        try:
            inline = base64.b64decode(b64).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            LOG.warning("XHS_COOKIES_B64 could not be decoded; ignoring")
    if not inline:
        existing = os.environ.get("XHS_COOKIES_FILE", "").strip()
        if existing and Path(existing).exists():
            cookie_path.write_text(Path(existing).read_text(encoding="utf-8"))
        else:
            return None
    else:
        cookie_path.write_text(inline if inline.endswith("\n") else inline + "\n", encoding="utf-8")
    LOG.info("Using provided RedNote cookies (%d bytes)", cookie_path.stat().st_size)
    return cookie_path


def _ydl_options(workdir: Path, cookies: Path | None) -> dict:
    options: dict = {
        "format": "bv*+ba/b",
        "format_sort": ["res:720", "ext:mp4:m4a"],
        "merge_output_format": "mp4",
        "outtmpl": str(workdir / "video" / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "restrictfilenames": True,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 45,
        "nocheckcertificate": True,
        "user_agent": DESKTOP_UA,
        "referer": "https://www.xiaohongshu.com/",
        "consoletitle": False,
        "progress_hooks": [],
        "logger": _YdlLogger(),
    }
    if cookies:
        options["cookiefile"] = str(cookies)
    proxy = os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")
    if proxy:
        options["proxy"] = proxy
    return options


_LAST_DOWNLOAD_ERROR: list[str] = []


def _set_last_error(message: str) -> None:
    _LAST_DOWNLOAD_ERROR.clear()
    _LAST_DOWNLOAD_ERROR.append(message)


def _ydl_take_error() -> str:
    return _LAST_DOWNLOAD_ERROR[-1] if _LAST_DOWNLOAD_ERROR else ""


class _YdlLogger:
    """Route yt-dlp chatter through our logger."""

    def debug(self, msg: str) -> None:
        if msg.startswith("[debug] "):
            LOG.debug("yt-dlp: %s", msg)

    def info(self, msg: str) -> None:  # noqa: D102
        if msg.strip():
            LOG.info("yt-dlp: %s", msg)

    def warning(self, msg: str) -> None:  # noqa: D102
        LOG.warning("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:  # noqa: D102
        LOG.error("yt-dlp: %s", msg)
        _set_last_error(f"yt-dlp: {msg.strip()[:400]}")


def _download_with_ytdlp(url: str, workdir: Path) -> tuple[Path, dict] | None:
    try:
        import yt_dlp  # noqa: F401
    except ImportError:  # pragma: no cover
        LOG.warning("yt-dlp is not installed; using the built-in downloader")
        return None

    from yt_dlp import YoutubeDL

    cookie = _write_cookies(workdir)
    LOG.info("Downloading video with yt-dlp")
    _ydl_take_error()
    try:
        with YoutubeDL(_ydl_options(workdir, cookie)) as ydl:
            info = ydl.extract_info(url, download=True)
            if info is None:
                raise PipelineError("yt-dlp returned no video information")
            if info.get("_type") == "playlist":
                entries = [e for e in info.get("entries") or [] if e]
                if not entries:
                    raise PipelineError("The URL points to an empty playlist")
                info = entries[0]
            path = Path(ydl.prepare_filename(info))
    except PipelineError:
        raise
    except Exception as exc:  # noqa: BLE001 - yt-dlp raises many types
        message = str(exc).replace("\n", " ")[:400]
        LOG.warning("yt-dlp failed: %s", message)
        _set_last_error(f"yt-dlp: {message}")
        return None

    if not path.exists():  # merged into mp4
        suffix_path = path.with_suffix(".mp4")
        if suffix_path.exists():
            path = suffix_path
        else:
            matches = sorted((workdir / "video").glob("source.*"))
            if not matches:
                raise PipelineError("yt-dlp finished but produced no file")
            path = matches[0]
    return path, info


def _extract_initial_state(page: str) -> dict:
    """Parse ``window.__INITIAL_STATE__`` with a balanced-brace scan.

    A regex stops at the first ``}`` before ``</script>`` and silently
    truncates real pages (the script often continues after the object), so
    count braces while skipping strings to find the true end of the JSON.
    """
    marker = "window.__INITIAL_STATE__"
    idx = page.find(marker)
    if idx == -1:
        return {}
    eq = page.find("=", idx + len(marker))
    start = page.find("{", eq) if eq != -1 else -1
    if start == -1:
        return {}
    depth = 0
    in_str = False
    escaped = False
    for pos in range(start, min(len(page), start + 4_000_000)):
        ch = page[pos]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                raw = re.sub(r"\bundefined\b", "null", page[start : pos + 1])
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    LOG.debug("__INITIAL_STATE__ JSON did not parse (%d bytes)", pos - start)
                    return {}
    return {}


def _scrape_note(url: str, workdir: Path) -> tuple[str, str]:
    """Extract (video_url, title) from a public note page as a last resort."""
    LOG.info("Falling back to direct page scrape")
    cookie = _write_cookies(workdir)
    headers = {
        "User-Agent": DESKTOP_UA,
        "Referer": "https://www.xiaohongshu.com/",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8,en;q=0.7",
    }
    if cookie:
        pairs = []
        for line in cookie.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                pairs.append(f"{parts[5]}={parts[6]}")
        if pairs:
            headers["Cookie"] = "; ".join(pairs)
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            page = response.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        raise PipelineError(
            "RedNote refused the request. Public notes sometimes require a "
            "cookie: set XHS_COOKIES (contents of a cookies.txt export) as a "
            f"repository secret and re-run. ({str(exc)[:200]})"
        ) from exc

    # Normalise escaped slashes once so every regex below sees real URLs.
    flat = page.replace("\\u002F", "/").replace("\\/", "/")
    title = ""
    video_urls: list[str] = []
    state = _extract_initial_state(flat)
    if state:
        details = ((state.get("note") or {}).get("noteDetailMap") or {}).values()
        for detail in details:
            note = (detail or {}).get("note") or {}
            title = title or str(note.get("title") or "")
            streams = ((note.get("video") or {}).get("media") or {}).get("stream") or {}
            for value in streams.values():
                if isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict) and item.get("masterUrl"):
                            video_urls.append(item["masterUrl"])
                            video_urls.extend(item.get("backupUrls") or [])
    if not video_urls:
        # og:video is the most reliable marker on modern note pages.
        og = re.search(
            r'<meta[^>]+(?:property|name)="og:video"[^>]+content="([^"]+)"', flat
        ) or re.search(r'<meta[^>]+content="([^"]+)"[^>]+(?:property|name)="og:video"', flat)
        if og:
            video_urls.append(html.unescape(og.group(1)))
    if not video_urls:
        # Stream keys and video CDN hosts outside the initial-state blob.
        video_urls.extend(re.findall(r'"(?:masterUrl|backupUrl)"\s*:\s*"(https?:[^"]+)"', flat))
        video_urls.extend(re.findall(r"https?://sns-video[^\"'\\\s]+", flat))
    if not video_urls:
        video_urls = [
            html.unescape(u)
            for u in re.findall(r'https?://[^"\'\\]+?\.mp4[^"\'\\]*', flat)
        ]
    video_urls = [u for u in dict.fromkeys(u for u in video_urls if u)]
    if not video_urls:
        if "Please refresh and try again" in flat or "__INITIAL_STATE__" not in flat:
            raise PipelineError(
                "RedNote served the note page without any media stream - the "
                "player is login-gated from this network (datacenter IPs are "
                "anti-bot limited). Export a cookies.txt from a browser logged "
                "into RedNote and add it as the repository secret "
                "XHS_COOKIES_B64 (or pass cookies_b64 to the workflow), then "
                "re-run."
            )
        raise PipelineError(
            "Could not find a video stream on the note page. The note may be "
            "image-only, private, or geo-blocked."
        )
    return video_urls[0], title


def _download_direct(url: str, dest: Path) -> Path:
    LOG.info("Downloading %s", url.split("?")[0][:120])
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": DESKTOP_UA, "Referer": "https://www.xiaohongshu.com/"}
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=120) as response, open(dest, "wb") as handle:
            total = 0
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                handle.write(chunk)
                total += len(chunk)
    except Exception as exc:  # noqa: BLE001
        raise PipelineError(f"Direct video download failed: {str(exc)[:200]}") from exc
    if dest.stat().st_size < 50_000:
        raise PipelineError("Downloaded file is suspiciously small - the note is probably protected")
    return dest


def fetch_video(raw_url: str, workdir: Path, ffmpeg_exe: str = "ffmpeg") -> SourceVideo:
    """Download the note video into ``workdir`` and return a handle."""
    original_url = extract_url(raw_url)
    url = normalise_host(original_url)
    url = resolve_share_link(url)
    url = normalise_host(url)
    cache_file = workdir / "source.json"
    cached = read_json(cache_file)
    if cached and Path(cached.get("path", "")).exists():
        LOG.info("Reusing previously downloaded video: %s", cached["path"])
        return SourceVideo(
            path=Path(cached["path"]),
            title=cached.get("title", ""),
            duration=float(cached.get("duration") or 0.0),
            webpage_url=cached.get("webpage_url", url),
            uploader=cached.get("uploader", ""),
            source_id=cached.get("source_id", video_id(url)),
        )

    (workdir / "video").mkdir(parents=True, exist_ok=True)
    result = None
    direct_media = url.lower().split("?")[0].endswith((".mp4", ".m4v", ".mov", ".webm"))
    candidates = url_candidates(original_url, url)
    errors = []
    if not direct_media:  # yt-dlp understands ~1800 sites, not just RedNote
        for candidate in candidates:
            result = _download_with_ytdlp(candidate, workdir)
            if result is not None:
                break
            if _ydl_take_error():
                errors.append(f"{candidate.split('?')[0]}: {_ydl_take_error()}")

    if result is None:
        if url.lower().endswith((".mp4", ".m4v", ".mov", ".webm")):
            direct = _download_direct(url, workdir / "video" / "source.mp4")
            result = (direct, {"title": video_id(url), "webpage_url": url})
        elif is_rednote_url(url):
            # The token in share links can be bound to the domain/path it was
            # issued for, so scrape every candidate flavour of the URL.
            if not errors:
                errors = [_ydl_take_error()] if _ydl_take_error() else []
            for candidate in candidates:
                try:
                    stream_url, title = _scrape_note(candidate, workdir)
                    direct = _download_direct(stream_url, workdir / "video" / "source.mp4")
                    result = (direct, {"title": title or video_id(url), "webpage_url": url})
                    break
                except PipelineError as exc:
                    errors.append(f"{candidate.split('?')[0]}: {exc}")
                    LOG.warning("Scrape attempt failed: %s", str(exc)[:200])
            if result is None:
                raise PipelineError(
                    "Could not download this RedNote video. Attempts:\n  - "
                    + "\n  - ".join(errors[-6:])
                    + "\nRedNote rate-limits datacenter IPs. Add a cookies.txt "
                    "export as the repository secret XHS_COOKIES_B64 and re-run."
                )
        else:
            # One more attempt: yt-dlp handles thousands of sites (YouTube, X, ...)
            result = _download_with_ytdlp(url, workdir)
            if result is None:
                raise PipelineError(
                    "Could not download the video. Check that the URL is public "
                    "and still online. For RedNote, try the full "
                    "https://www.xiaohongshu.com/explore/... link."
                )

    path, info = result
    meta = {
        "path": str(path),
        "title": str(info.get("title") or info.get("description") or "")[:300]
        or video_id(url),
        "duration": float(info.get("duration") or 0.0),
        "webpage_url": str(info.get("webpage_url") or url),
        "uploader": str(info.get("uploader") or info.get("channel") or ""),
        "source_id": str(info.get("id") or video_id(url)),
    }
    if path.suffix.lower() != ".mp4":
        LOG.info("Remuxing %s into an mp4 container", path.name)
        remuxed = workdir / "video" / "source.mp4"
        run(
            [
                ffmpeg_exe,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(path),
                "-c",
                "copy",
                str(remuxed),
            ],
            check=False,
        )
        if remuxed.exists() and remuxed.stat().st_size > 100_000:
            path = remuxed
            meta["path"] = str(path)
    write_json(cache_file, meta)
    LOG.info("Downloaded '%s' (%.1fs) -> %s", meta["title"], meta["duration"], path.name)
    return SourceVideo(
        path=path,
        title=meta["title"],
        duration=meta["duration"],
        webpage_url=meta["webpage_url"],
        uploader=meta["uploader"],
        source_id=meta["source_id"],
    )
