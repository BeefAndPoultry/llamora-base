#!/bin/bash
# xfade_slideshow.sh — Create an image slideshow with overlapping xfade crossfades.
#
# Usage: xfade_slideshow.sh [OPTIONS]
#
# Options:
#   -i DIR        Input directory containing images (default: current directory)
#   -d DURATION   Seconds each image stays on screen (default: 5)
#   -f FADE       Crossfade duration in seconds (default: 1)
#   -W WIDTH      Output video width (default: 1920)
#   -H HEIGHT     Output video height (default: 1080)
#   -r FPS        Output frame rate (default: 30)
#   -o OUTPUT     Output file name (default: slideshow.mp4)
#   -h            Show this help

set -euo pipefail

# Defaults
IMGDIR="."
DURATION=5
FADE=1
WIDTH=1920
HEIGHT=1080
FPS=30
OUTPUT="slideshow.mp4"

# Parse arguments
while getopts "i:d:f:W:H:r:o:h" opt; do
  case $opt in
    i) IMGDIR="$OPTARG" ;;
    d) DURATION="$OPTARG" ;;
    f) FADE="$OPTARG" ;;
    W) WIDTH="$OPTARG" ;;
    H) HEIGHT="$OPTARG" ;;
    r) FPS="$OPTARG" ;;
    o) OUTPUT="$OPTARG" ;;
    h) echo "Usage: xfade_slideshow.sh [OPTIONS]"; exit 0 ;;
    *) echo "Unknown option: -$opt"; exit 1 ;;
  esac
done

# Resolve IMGDIR to absolute path
IMGDIR=$(cd "$IMGDIR" && pwd)

# Gather all JPG and PNG files alphabetically, excluding thumbs and tesseract
shopt -s nullglob nocaseglob
IMAGES=(*.jpg *.jpeg *.png)
FILTERED=()
for img in "${IMAGES[@]}"; do
  if [[ "$img" != *thumb* && "$img" != *tesseract* ]]; then
    FILTERED+=("$img")
  fi
done
IMAGES=("${FILTERED[@]}")
COUNT=${#IMAGES[@]}

if [ "$COUNT" -lt 2 ]; then
  echo "Error: Found $COUNT images in $IMGDIR. Need at least 2."
  exit 1
fi

echo "Using $COUNT images from $IMGDIR"
echo "DURATION=$DURATION FADE=$FADE WIDTH=$WIDTH HEIGHT=$HEIGHT FPS=$FPS"
echo "Output: $OUTPUT"

INPUTS=()
FILTER=""

# Build inputs and scale/pad every image to match exact resolution & SAR
for i in "${!IMAGES[@]}"; do
  INPUTS+=(-loop 1 -framerate "$FPS" -t "$DURATION" -i "${IMAGES[$i]}")
  FILTER+="[$i:v]scale=${WIDTH}:${HEIGHT}:force_original_aspect_ratio=decrease,pad=${WIDTH}:${HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1[v$i];"
done

# Chain xfade transitions between the scaled streams
LAST_OUT="v0"
for ((i=1; i<COUNT; i++)); do
  OFFSET=$(awk "BEGIN {print $i * ($DURATION - $FADE)}")
  NEXT_OUT="f$i"
  if [ "$i" -eq $((COUNT - 1)) ]; then NEXT_OUT="out"; fi
  FILTER+="[$LAST_OUT][v$i]xfade=transition=fade:duration=${FADE}:offset=${OFFSET}[$NEXT_OUT];"
  LAST_OUT="$NEXT_OUT"
done
FILTER="${FILTER%;}"

echo "Expected duration: $(echo "$DURATION + ($COUNT - 1) * ($DURATION - $FADE)" | bc) seconds"

# Execute FFmpeg
ffmpeg -y "${INPUTS[@]}" \
  -filter_complex "$FILTER" \
  -map "[out]" \
  -c:v libx264 -pix_fmt yuv420p -crf 20 -movflags +faststart \
  "$OUTPUT" 2>&1 | tail -15

echo "Done! Output: $OUTPUT"