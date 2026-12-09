#!/usr/bin/env python3
"""Prefetch a RedNote/Xiaohongshu video at the best available quality.

RedNote only serves video streams to browser-like requests; plain HTTP
clients and yt-dlp hit the login wall from datacenter IPs.  XHS-Downloader
impersonates Chrome at the TLS layer (curl_cffi), so its extraction works
without an account.  This driver then downloads the *master* stream URL
directly (``originVideoKey`` -> sns-video-bd CDN = original quality) with a
fast single-request transfer instead of the toolkit's paced downloader.

Run inside an environment with XHS-Downloader's requirements installed and
its repository checked out:

    python tools/xhs_prefetch.py <note-url> <dest.mp4> <xhs-downloader-repo> [cookie]

``cookie`` may be a raw Cookie header or ``@/path/to/cookies.txt`` (Netscape).
Writes <dest.mp4> plus <dest>.meta.json ({"title": ...}) on success.
Exit codes: 0 ok, 3 extraction failed, 4 no video file produced.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
)


def cookie_header_from_netscape(path: Path) -> str:
    pairs = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            pairs.append(f"{parts[5]}={parts[6]}")
    return "; ".join(pairs)


def harvest_anonymous_cookies() -> str:
    """Visit the site once and keep the device/session cookies it hands out.

    XHS-Downloader's docs note that even a non-logged-in cookie unlocks the
    higher-quality stream list (原画 needs no account).
    """
    try:
        from curl_cffi.requests import get

        response = get(
            "https://www.xiaohongshu.com/explore",
            impersonate="chrome146",
            timeout=15,
            allow_redirects=True,
        )
        cookies = "; ".join(f"{k}={v}" for k, v in response.cookies.items())
        if cookies:
            print(f"xhs-prefetch: harvested anonymous session cookies ({len(cookies)} bytes)")
        return cookies
    except Exception as exc:  # noqa: BLE001 - cookies are a bonus, not a requirement
        print(f"xhs-prefetch: cookie harvest skipped ({exc})", file=sys.stderr)
        return ""


def pick_best_url(urls: list[str]) -> str | None:
    """originVideoKey links (sns-video-bd) are the original-quality stream."""
    origin = [u for u in urls if "sns-video-bd" in u]
    if origin:
        return origin[0]
    return urls[0] if urls else None


def download_direct(url: str, dest: Path, cookie: str = "") -> bool:
    print(f"xhs-prefetch: direct download {url.split('?')[0][:110]}")
    headers = {
        "User-Agent": UA,
        "Referer": "https://www.xiaohongshu.com/",
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }
    if cookie:
        headers["Cookie"] = cookie
    started = time.monotonic()
    last_log = started
    total = 0
    try:
        from curl_cffi.requests import Session

        # curl_cffi's timeout applies to the whole response, not just reads.
        # Long RedNote videos can be several gigabytes.
        timeout = float(os.environ.get("XHS_DOWNLOAD_TIMEOUT", "1800"))
        with Session(impersonate="chrome146", timeout=timeout) as session:
            with session.stream("GET", url, headers=headers) as response:
                response.raise_for_status()
                with open(dest, "wb") as handle:
                    for chunk in response.iter_content(1 << 18):
                        handle.write(chunk)
                        total += len(chunk)
                        now = time.monotonic()
                        if now - last_log >= 10:
                            rate = total / max(now - started, 1e-6) / 1e6
                            print(
                                f"xhs-prefetch: {total / 1e6:.1f} MB "
                                f"at {rate:.2f} MB/s"
                            )
                            last_log = now
    except Exception as exc:  # noqa: BLE001 - fall back to next URL
        print(f"xhs-prefetch: direct download failed ({exc})", file=sys.stderr)
        dest.unlink(missing_ok=True)
        return False
    size = dest.stat().st_size if dest.exists() else 0
    print(f"xhs-prefetch: downloaded {size / 1e6:.1f} MB in "
          f"{time.monotonic() - started:.0f}s")
    return size > 50_000


async def prefetch(url: str, dest: Path, repo: Path, cookie: str) -> int:
    sys.path.insert(0, str(repo))
    from source import XHS  # noqa: E402  (XHS-Downloader's public API)

    dest.parent.mkdir(parents=True, exist_ok=True)
    cookie = cookie or harvest_anonymous_cookies()
    with tempfile.TemporaryDirectory(prefix="xhs-prefetch-") as tmp:
        kwargs = dict(
            work_path=tmp,
            folder_name="dl",
            impersonate="chrome146",
            cookie=cookie,
            timeout=25,
            max_retry=3,
            avg_delay=1.5,
            record_data=False,
            download_record=False,
            image_download=False,
            cover_download=False,
            live_download=False,
            video_download=True,
            author_archive=False,
            folder_mode=False,
            write_mtime=False,
            note_format="",
        )
        async with XHS(**kwargs) as xhs:
            # 1) metadata only - fast
            result = await xhs.extract(url, download=False)

        items = result if isinstance(result, list) else [result]
        item = next((d for d in items if isinstance(d, dict) and d), {})
        if not item:
            print("xhs-prefetch: extraction returned no data", file=sys.stderr)
            return 3

        title = str(item.get("作品标题") or item.get("title") or item.get("desc") or "").strip()
        addrs = item.get("下载地址") or item.get("download") or []
        if isinstance(addrs, str):
            addrs = [addrs]
        urls = [u for u in addrs if isinstance(u, str) and u.startswith("http")]

        # 2) direct CDN download: origin-quality (sns-video-bd) first, then
        #    the remaining streams; every attempt has a hard deadline
        prefer_small = os.environ.get("XHS_PREFER_SMALL", "0") == "1"
        candidates = sorted(urls, key=lambda u: (("sns-video-bd" in u) if prefer_small else ("sns-video-bd" not in u), u))
        downloaded = ""
        for cand in candidates:
            if download_direct(cand, dest, cookie=cookie):
                downloaded = cand
                break
        if not downloaded:
            # 3) last resort: let the toolkit download whatever it can
            print("xhs-prefetch: falling back to toolkit downloader")
            async with XHS(**kwargs) as xhs:
                await xhs.extract(url, download=True)
            files = sorted(Path(tmp).rglob("*"), key=lambda p: p.stat().st_size, reverse=True)
            video = next(
                (
                    p
                    for p in files
                    if p.suffix.lower() in {".mp4", ".mov", ".m4v", ".webm"}
                    and p.stat().st_size > 50_000
                ),
                None,
            )
            if video is None:
                print("xhs-prefetch: no video file was produced", file=sys.stderr)
                return 4
            shutil.copy2(video, dest)

        meta = {
            "title": re.sub(r"\s+", " ", title)[:200],
            "source": "xhs-downloader",
            "stream": downloaded or "",
            "origin_quality": bool(downloaded and "sns-video-bd" in downloaded),
        }
        dest.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        print(
            f"xhs-prefetch: saved {dest} ({dest.stat().st_size / 1e6:.1f} MB) "
            f"origin_quality={meta['origin_quality']} title={title[:80]!r}"
        )
        return 0


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__, file=sys.stderr)
        return 2
    url, dest, repo = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    cookie = sys.argv[4] if len(sys.argv) > 4 else ""
    if cookie.startswith("@"):  # Netscape cookies.txt file
        cookie = cookie_header_from_netscape(Path(cookie[1:]))
    return asyncio.run(prefetch(url, dest, repo, cookie))


if __name__ == "__main__":
    sys.exit(main())
