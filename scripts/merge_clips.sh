#!/usr/bin/env bash
# Merge the downloaded clips, in filename order, into one video.
#   merge_clips.sh <clips_dir> <output_file>
set -euo pipefail

DIR="${1:-clips}"
OUT="${2:-one-punch-man-s01e01.mp4}"

cd "$DIR"

if [ ! -f concat.txt ]; then
  echo "concat.txt missing — building it from *.mp4 in name order"
  ls -1 *.mp4 | sed "s/^/file '/; s/$/'/" > concat.txt
fi

echo "Clips to merge: $(wc -l < concat.txt)"
head -n 3 concat.txt

# Try a lossless concat first (all clips come from the same source encode).
if ffmpeg -hide_banner -loglevel warning -nostdin -f concat -safe 0 -i concat.txt \
     -c copy -movflags +faststart "../$OUT.part.mp4"; then
  mv -f "../$OUT.part.mp4" "../$OUT"
  echo "Lossless merge OK: $OUT"
  exit 0
fi

echo "Stream copy failed, re-encoding instead..."
rm -f "../$OUT.part.mp4"

# Re-encode fallback: normalise everything to a single H.264/AAC 1080p timeline.
n=$(wc -l < concat.txt)
ffmpeg -hide_banner -loglevel warning -nostdin -f concat -safe 0 -i concat.txt \
  -vf "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,fps=24000/1001,setsar=1" \
  -c:v libx264 -preset veryfast -crf 20 -c:a aac -b:a 192k -ar 48000 -ac 2 \
  -movflags +faststart "../$OUT.part.mp4"

mv -f "../$OUT.part.mp4" "../$OUT"
echo "Re-encoded merge OK: $OUT"
