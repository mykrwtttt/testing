#!/usr/bin/env bash
# Strip container/stream metadata when you keep a personal copy.
# This removes tags, chapters, location/device strings and per-packet
# encoder fingerprints. It does NOT alter the audiovisual content.
#   metadata_clean.sh in.mp4 out.mp4
set -euo pipefail
IN="$1"; OUT="${2:-${1%.mp4}-clean.mp4}"
ffmpeg -hide_banner -loglevel warning -nostdin -i "$IN" \
  -map 0:v:0 -map 0:a:0 \
  -c copy -map_metadata -1 -map_chapters -1 \
  -metadata title="" -metadata comment="" -metadata encoder="" \
  -metadata:s:v:0 handler_name="" -metadata:s:a:0 handler_name="" \
  -fflags +bitexact -flags:v +bitexact -flags:a +bitexact \
  -movflags +faststart "$OUT"
echo "wrote $OUT"
