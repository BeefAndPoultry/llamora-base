#!/usr/bin/env bash
# make-collage.sh — build a montage collage from image files.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: make-collage.sh [-o OUTPUT] [-t COLSxROWS] [-r SPEC] [-g GEOMETRY] [-b BACKGROUND] [--border N] IMAGE...

  -o OUTPUT     output file (default: collage.png)
  -t COLSxROWS  grid size, e.g. 3x2 (default: near-square grid fitting the image count)
  -r SPEC       rotate tiles: ANGLE applied to all tiles (negative allowed),
                or MIN:MAX for a random angle per tile (e.g. 15:45, -45:-15, -45:45)
  -g GEOMETRY   per-tile geometry including gaps, e.g. "+6+6" (default: "+6+6")
  -b BACKGROUND background/border color (default: "#1e1e2e")
  --border N    border width around each tile in px (default: 2)

Empty slots (fewer images than grid cells) are filled with the background color.
Exits non-zero when there are more images than grid slots.
EOF
  exit 1
}

output="collage.png"
tile=""
rotate=""
geometry="+6+6"
background="#1e1e2e"
border=2

while [[ $# -gt 0 ]]; do
  case "$1" in
    -o) output=${2:?}; shift 2 ;;
    -t) tile=${2:?}; shift 2 ;;
    -r) rotate=${2:?}; shift 2 ;;
    -g) geometry=${2:?}; shift 2 ;;
    -b) background=${2:?}; shift 2 ;;
    --border) border=${2:?}; shift 2 ;;
    -h|--help) usage ;;
    *) break ;;
  esac
done

imgs=("$@")
count=${#imgs[@]}
(( count > 0 )) || { echo "error: no input images" >&2; exit 1; }

if [[ -n $tile ]]; then
  [[ $tile =~ ^([0-9]+)x([0-9]+)$ ]] || { echo "error: bad tile '$tile' (want COLSxROWS)" >&2; exit 1; }
  cols=${BASH_REMATCH[1]}
  rows=${BASH_REMATCH[2]}
else
  cols=$(awk -v n="$count" 'BEGIN { c = int(sqrt(n)); while (c * c < n) c++; print c }')
  rows=$(( (count + cols - 1) / cols ))
fi

slots=$(( cols * rows ))
if (( count > slots )); then
  echo "error: $count images do not fit a ${cols}x${rows} grid ($slots slots)" >&2
  exit 1
fi
(( count < slots )) && echo "note: $(( slots - count )) empty slot(s) filled with background" >&2

# Optional per-tile rotation (negative angles allowed; MIN:MAX = random per tile)
if [[ -n $rotate ]]; then
  if [[ $rotate == *:* ]]; then
    rmin=${rotate%%:*}
    rmax=${rotate##*:}
    [[ $rmin =~ ^-?[0-9]+$ && $rmax =~ ^-?[0-9]+$ ]] || { echo "error: bad rotate spec '$rotate' (want ANGLE or MIN:MAX)" >&2; exit 1; }
    (( rmin <= rmax )) || { echo "error: rotate MIN ($rmin) must be <= MAX ($rmax)" >&2; exit 1; }
  else
    rmin=$rotate
    rmax=$rotate
    [[ $rmin =~ ^-?[0-9]+$ ]] || { echo "error: bad rotate angle '$rotate'" >&2; exit 1; }
  fi

  tmpdir=$(mktemp -d)
  trap 'rm -rf "$tmpdir"' EXIT
  rotated=()
  i=0
  for f in "${imgs[@]}"; do
    if (( rmin == rmax )); then
      a=$rmin
    else
      a=$(( RANDOM % (rmax - rmin + 1) + rmin ))
    fi
    echo "  tile $((i + 1)): $f -> ${a} deg"
    magick "$f" -background none -rotate "$a" "$tmpdir/$(printf '%03d' "$i").png"
    rotated+=("$tmpdir/$(printf '%03d' "$i").png")
    i=$(( i + 1 ))
  done
  imgs=("${rotated[@]}")
fi

magick montage "${imgs[@]}" \
  -tile "${cols}x${rows}" -geometry "$geometry" \
  -background "$background" -bordercolor "$background" -border "$border" \
  "$output"

echo "wrote $output ($(magick identify -format '%wx%h' "$output"))"
