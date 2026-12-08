#!/usr/bin/env python3
"""Give a RedNote link, get the translated video.

Dispatches the "Translate RedNote video" GitHub Actions workflow (where the
heavy models + internet access live), waits for it, then fetches the rendered
video and subtitles back through the GitHub API and saves them locally.

    python3 tools/dispatch_run.py "https://www.xiaohongshu.com/explore/..."
    python3 tools/dispatch_run.py --demo                  # synthetic self-test
    python3 tools/dispatch_run.py --fetch-only            # re-fetch last delivery
    python3 tools/dispatch_run.py --url "<url>" --cookies-b64 "$(base64 -w0 cookies.txt)"

Only needs the `gh` CLI (authenticated) and Python 3.9+.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

DELIVERABLES = [
    ("latest.mp4", "video"),
    ("latest.en.srt", "subtitles"),
    ("latest.en.ass", "styled subtitles"),
    ("latest.sync.json", "voice-over sync table"),
    ("latest.transcript.json", "transcript"),
    ("quality-report.md", "quality report"),
    ("diagnostics.txt", "diagnostics"),
    ("selftest.mp4", "self-test video"),
    ("selftest.en.srt", "self-test subtitles"),
]


def sh(args: list[str], *, check: bool = True, capture: bool = True) -> str:
    proc = subprocess.run(args, check=False, text=True,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None)
    if check and proc.returncode != 0:
        sys.exit(f"error: {' '.join(args[:4])}...\n{(proc.stderr or '')[-800:]}")
    return (proc.stdout or "").strip()


def current_branch() -> str:
    return sh(["git", "rev-parse", "--abbrev-ref", "HEAD"])


def repo_slug() -> str:
    return sh(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"])


def dispatch(url: str, ref: str, workflow: str, demo: bool, cookies_b64: str,
             whisper_size: str, translator: str) -> int:
    cmd = ["gh", "workflow", "run", workflow, "--ref", ref]
    if demo:
        cmd += ["-f", "demo=true"]
    elif url:
        cmd += ["-f", f"video_url={url}"]
    else:
        sys.exit("error: give --url or --demo")
    if cookies_b64:
        cmd += ["-f", f"cookies_b64={cookies_b64}"]
    if whisper_size:
        cmd += ["-f", f"whisper_size={whisper_size}"]
    if translator:
        cmd += ["-f", f"translator={translator}"]
    sh(cmd)
    print(f"dispatched '{workflow}' on {ref}")
    time.sleep(6)
    runs = json.loads(sh([
        "gh", "run", "list", "--workflow", workflow, "--branch", ref,
        "--limit", "3", "--json", "databaseId,status,createdAt,displayTitle",
    ]))
    live = [r for r in runs if r.get("status") in ("queued", "in_progress", "waiting", "requested")]
    run_id = (live or runs)[0]["databaseId"]
    print(f"run: https://github.com/{repo_slug()}/actions/runs/{run_id}")
    return run_id


def wait_for(run_id: int, timeout_s: int = 3300) -> str:
    deadline = time.time() + timeout_s
    status = conclusion = ""
    while time.time() < deadline:
        data = json.loads(sh(["gh", "run", "view", str(run_id),
                              "--json", "status,conclusion"]))
        status, conclusion = data.get("status", ""), data.get("conclusion", "")
        if status == "completed":
            break
        print(f"  [{time.strftime('%H:%M:%S')}] {status or 'queued'}...", flush=True)
        time.sleep(20)
    print(f"run {status} ({conclusion or '-'})")
    return conclusion or "timeout"


def fetch(ref: str, out_dir: Path) -> list[Path]:
    """Pull `deliveries/*` from the branch through the GitHub contents API."""
    out_dir.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    slug = repo_slug()
    for name, label in DELIVERABLES:
        dest = out_dir / name.replace("latest.", "")
        url = f"/repos/{slug}/contents/deliveries/{name}?ref={ref}"
        proc = subprocess.run(
            ["gh", "api", "-H", "Accept: application/vnd.github.raw", url],
            check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if proc.returncode == 0 and proc.stdout:
            dest.write_bytes(proc.stdout)
            print(f"  saved {dest} ({len(proc.stdout)/1e6:.1f} MB) - {label}")
            saved.append(dest)
    if not saved:
        print("  nothing delivered yet - the run may have failed before rendering")
    return saved


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url", nargs="?", help="RedNote / Xiaohongshu video URL")
    parser.add_argument("--demo", action="store_true", help="run on the bundled synthetic clip")
    parser.add_argument("--fetch-only", action="store_true", help="only fetch the last delivery")
    parser.add_argument("--ref", default=None, help="branch to run on (default: current branch)")
    parser.add_argument("--workflow", default="Translate RedNote video")
    parser.add_argument("--cookies-b64", default="", help="base64 cookies.txt for RedNote")
    parser.add_argument("--whisper-size", default="", help="tiny|base|small|medium")
    parser.add_argument("--translator", default="", help="marian|phrasebook")
    parser.add_argument("--out", default="results-local", help="where to save fetched files")
    parser.add_argument("--no-wait", action="store_true", help="dispatch and exit")
    args = parser.parse_args()

    ref = args.ref or current_branch()
    if args.fetch_only:
        fetch(ref, Path(args.out))
        return 0

    run_id = dispatch(args.url or "", ref, args.workflow, args.demo,
                      args.cookies_b64, args.whisper_size, args.translator)
    if args.no_wait:
        print(f"run id {run_id} (pass --fetch-only later to collect)")
        return 0
    conclusion = wait_for(run_id)
    files = fetch(ref, Path(args.out))
    if conclusion != "success":
        print(f"run finished as '{conclusion}' - check diagnostics.txt above")
    if files:
        print("\nDone. Your video:" if any(f.suffix == ".mp4" for f in files) else "\nDone.")
        for f in files:
            print(f"  {f}")
    return 0 if conclusion == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
