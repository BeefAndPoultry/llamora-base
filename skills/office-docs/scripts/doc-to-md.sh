#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
    echo "Usage: $0 <input_doc> [output_md]" >&2
    echo "Example: $0 report.docx /tmp/report.md" >&2
    exit 1
fi

INPUT_FILE="$1"
BASENAME="$(basename "${INPUT_FILE%.*}")"
OUTPUT_FILE="${2:-/tmp/${BASENAME}.md}"

if [[ ! -f "$INPUT_FILE" ]]; then
    echo "Error: Input file not found: $INPUT_FILE" >&2
    exit 1
fi

WORK_DIR="/tmp/lo_to_md_$$"
PROFILE_DIR="/tmp/lo_profile_$$"
mkdir -p "$WORK_DIR" "$PROFILE_DIR"
trap 'rm -rf "$WORK_DIR" "$PROFILE_DIR"' EXIT

soffice --headless \
    -env:UserInstallation="file://$PROFILE_DIR" \
    --convert-to "md:Markdown" \
    --outdir "$WORK_DIR" \
    "$INPUT_FILE" >/dev/null

GENERATED_FILE="$WORK_DIR/${BASENAME}.md"

if [[ ! -f "$GENERATED_FILE" ]]; then
    echo "Error: LibreOffice failed to generate $GENERATED_FILE" >&2
    exit 1
fi

OUT_DIR="$(dirname "$(realpath -m "$OUTPUT_FILE")")"
mkdir -p "$OUT_DIR"
mv "$GENERATED_FILE" "$OUTPUT_FILE"

echo "Converted '$INPUT_FILE' -> '$OUTPUT_FILE'"
