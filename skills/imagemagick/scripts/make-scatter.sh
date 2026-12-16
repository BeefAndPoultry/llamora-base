#!/usr/bin/env bash
# make-scatter.sh — haphazard collage: randomly placed, rotated, and scaled images.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: make-scatter.sh [-o OUTPUT] [-s WxH] [-r MIN:MAX] [-z MIN:MAX] [-w WIDTH] [-b BACKGROUND] IMAGE...

  -o OUTPUT     output file (default: scatter.png)
  -s WxH        canvas size (default: 1920x1080)
  -r MIN:MAX    rotation angle range per image, negative allowed (default: -35:35)
  -z MIN:MAX    scale range as percent of base width (default: 80:120)
  -w WIDTH      base tile width in px (default: 420)
  -b BACKGROUND canvas background color (default: "#1e1e2e")

Images are dropped at random positions (up to half a tile may overhang the
canvas edge), in the order given (later images stack on top).
EOF
  exit 1
}

output="scatter.png"
canvas="1920x1080"
rotate="-35:35"
scale="80:120"
tilew=420
background="#1e1e2e"

while [[ $# -gt 0 ]]; do
  case "$1" in
    -o) output=${2:?}; shift 2 ;;
    -s) canvas=${2:?}; shift 2 ;;
    -r) rotate=${2:?}; shift 2 ;;
    -z) scale=${2:?}; shift 2 ;;
    -w) tilew=${2:?}; shift 2 ;;
    -b) background=${2:?}; shift 2 ;;
    -h|--help) usage ;;
    *) break ;;
  esac
done

imgs=("$@")
count=${#imgs[@]}
(( count > 0 )) || { echo "error: no input images" >&2; exit 1; }

[[ $canvas =~ ^([0-9]+)x([0-9]+)$ ]] || { echo "error: bad canvas '$canvas' (want WxH)" >&2; exit 1; }
cw=${BASH_REMATCH[1]}
ch=${BASH_REMATCH[2]}

parse_range() {  # $1 = spec, $2 = label; sets RE_LO/RE_HI
  [[ $1 == *:* ]] || { echo "error: bad $2 '$1' (want MIN:MAX)" >&2; exit 1; }
  local lo=${1%%:*} hi=${1##*:}
  [[ $lo =~ ^-?[0-9]+$ && $hi =~ ^-?[0-9]+$ ]] || { echo "error: bad $2 '$1' (want MIN:MAX)" >&2; exit 1; }
  (( lo <= hi )) || { echo "error: $2 MIN ($lo) must be <= MAX ($hi)" >&2; exit 1; }
  RE_LO=$lo
  RE_HI=$hi
}

parse_range "$rotate" "rotate range"
rmin=$RE_LO
rmax=$RE_HI
parse_range "$scale" "scale range"
zmin=$RE_LO
zmax=$RE_HI

tmpdir=$(mktemp -d)
trap 'rm -rf "$tmpdir"' EXIT

args=( -size "${cw}x${ch}" "xc:$background" )
i=0
for f in "${imgs[@]}"; do
  a=$(( RANDOM % (rmax - rmin + 1) + rmin ))
  z=$(( RANDOM % (zmax - zmin + 1) + zmin ))
  tw=$(( tilew * z / 100 ))
  tile="$tmpdir/$(printf '%03d' "$i").png"
  magick "$f" -background none -rotate "$a" -resize "$tw" "$tile"

  dims=$(magick identify -format '%w %h' "$tile")
  ow=${dims%% *}
  oh=${dims##* }
  maxx=$(( cw - ow / 2 )); (( maxx < 1 )) && maxx=1
  maxy=$(( ch - oh / 2 )); (( maxy < 1 )) && maxy=1
  x=$(( RANDOM % maxx ))
  y=$(( RANDOM % maxy ))

  echo "  tile $((i + 1)): $f -> ${a} deg, ${z}%, at +${x}+${y}"
  args+=( \( "$tile" \) -gravity northwest -geometry "+${x}+${y}" -composite )
  i=$(( i + 1 ))
done

magick "${args[@]}" "$output"
echo "wrote $output ($(magick identify -format '%wx%h' "$output"))"
