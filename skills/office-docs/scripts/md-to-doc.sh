#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 2 ]]; then
    echo "Usage: $0 <input_md> <output_doc>" >&2
    echo "Examples:" >&2
    echo "  $0 /tmp/draft.md final_report.odt" >&2
    echo "  $0 /tmp/draft.md final_report.docx" >&2
    exit 1
fi

INPUT_FILE="$1"
OUTPUT_FILE="$2"

if [[ ! -f "$INPUT_FILE" ]]; then
    echo "Error: Input file not found: $INPUT_FILE" >&2
    exit 1
fi

WORK_DIR="/tmp/lo_from_md_$$"
PROFILE_DIR="/tmp/lo_profile_$$"
mkdir -p "$WORK_DIR" "$PROFILE_DIR"
trap 'rm -rf "$WORK_DIR" "$PROFILE_DIR"' EXIT

EXT="${OUTPUT_FILE##*.}"
EXT_LOWER="${EXT,,}"

case "$EXT_LOWER" in
    odt) FILTER="odt"; ACTUAL_EXT="odt" ;;
    docx) FILTER="docx"; ACTUAL_EXT="docx" ;;
    pdf) FILTER="pdf:writer_pdf_Export"; ACTUAL_EXT="pdf" ;;
    rtf) FILTER="rtf"; ACTUAL_EXT="rtf" ;;
    *) FILTER="$EXT_LOWER"; ACTUAL_EXT="$EXT_LOWER" ;;
esac

soffice --headless \
    -env:UserInstallation="file://$PROFILE_DIR" \
    --convert-to "$FILTER" \
    --outdir "$WORK_DIR" \
    "$INPUT_FILE" >/dev/null

BASENAME="$(basename "${INPUT_FILE%.*}")"
GENERATED_FILE="$WORK_DIR/${BASENAME}.${ACTUAL_EXT}"

if [[ ! -f "$GENERATED_FILE" ]]; then
    echo "Error: LibreOffice failed to generate $GENERATED_FILE" >&2
    exit 1
fi

OUT_DIR="$(dirname "$(realpath -m "$OUTPUT_FILE")")"
mkdir -p "$OUT_DIR"
mv "$GENERATED_FILE" "$OUTPUT_FILE"

echo "Converted '$INPUT_FILE' -> '$OUTPUT_FILE'"
