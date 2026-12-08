#!/usr/bin/env python3
"""Prefetch a RedNote/Xiaohongshu video with the XHS-Downloader toolkit.

RedNote serves video streams only to requests that look like real browsers;
plain HTTP clients (and yt-dlp) get a login wall from datacenter IPs.  The
XHS-Downloader project impersonates Chrome at the TLS layer (curl_cffi) and
works without cookies (low resolution), so the pipeline can grab the source
video with it before falling back to its own downloader.

Run inside an environment with XHS-Downloader's requirements installed and
its repository checked out:

    python tools/xhs_prefetch.py <note-url> <dest.mp4> <xhs-downloader-repo> [cookie-header]

Writes <dest.mp4> plus <dest>.meta.json ({"title": ...}) on success.
Exit codes: 0 ok, 3 extraction failed, 4 no video file produced.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path


def cookie_header_from_netscape(path: Path) -> str:
    pairs = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            pairs.append(f"{parts[5]}={parts[6]}")
    return "; ".join(pairs)


async def prefetch(url: str, dest: Path, repo: Path, cookie: str) -> int:
    sys.path.insert(0, str(repo))
    from source import XHS  # noqa: E402  (XHS-Downloader's public API)

    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="xhs-prefetch-") as tmp:
        async with XHS(
            work_path=tmp,
            folder_name="dl",
            impersonate="chrome146",
            cookie=cookie,
            timeout=25,
            max_retry=3,
            avg_delay=2.0,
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
        ) as xhs:
            info = await xhs.extract(url, download=True)

        if not info:
            print("xhs-prefetch: extraction returned no data", file=sys.stderr)
            return 3

        title = str(info.get("title") or info.get("desc") or "").strip()
        files = sorted(Path(tmp).rglob("*"), key=lambda p: p.stat().st_size, reverse=True)
        video = next(
            (p for p in files if p.suffix.lower() in {".mp4", ".mov", ".m4v", ".webm"} and p.stat().st_size > 50_000),
            None,
        )
        if video is None:
            print("xhs-prefetch: no video file was produced", file=sys.stderr)
            return 4

        shutil.copy2(video, dest)
        meta = {"title": re.sub(r"\s+", " ", title)[:200], "source": "xhs-downloader"}
        dest.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        print(f"xhs-prefetch: saved {dest} ({dest.stat().st_size / 1e6:.1f} MB) title={title[:80]!r}")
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
