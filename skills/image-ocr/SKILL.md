---
name: image-ocr
description: "Extract text from image files (screenshots, photos, scans) with tesseract OCR, including preprocessing, batching, and confidence output."
---

# Image OCR with Tesseract

Use this skill when OCR-ing text from standalone image files (screenshots, photos, scans, receipts). For PDF input use the pdf-utilities skill (ocrmypdf) instead — it handles orientation, text-layer insertion, and PDF/A output.

## Basic invocation

```bash
# Check installed language packs before choosing -l
tesseract --list-langs

# OCR an image -> writes output.txt
tesseract image.png output -l eng

# OCR to stdout
tesseract image.png stdout -l eng
```

## Page segmentation modes

Default `--psm 3` (full auto) suits most layouts; override only when the layout demands it:

| psm | use for |
|-----|---------|
| 3 | default, full automatic segmentation |
| 6 | a single uniform block of text |
| 7 | one text line |
| 11 | sparse text (posters, diagrams) |
| 12 | one text line with orientation detection |

Empty output usually means the image has no detectable text (photo, graphic) — try another psm before assuming failure. On comic/manga pages, default psm 3 picks up localized dialogue fine, but text comes out fragmented and out of order within each speech bubble — inherent to the layout, not an OCR failure.

## Preprocessing (ImageMagick)

Tesseract prefers high-contrast grayscale text near 300 DPI. Preprocess a copy; keep the original:

```bash
# Low-res or small images: upscale 2-3x
magick in.png -colorspace Gray -resize 300% pre.png

# Photo of a document, uneven lighting: even out levels
magick in.png -colorspace Gray -normalize pre.png

# Last resort for stubborn photos: hard binarization
magick in.png -colorspace Gray -threshold 50% pre.png

# Dark-theme screenshots (light text on dark bg): plain -negate alone often
# yields zero words; invert + normalize + upscale together works:
magick in.png -colorspace Gray -negate -normalize -resize 200% pre.png
```

## Multiple images / batch

```bash
# One .txt per image (include every extension present — archives mix .png/.jpg)
for f in *.png *.jpg *.jpeg; do [ -f "$f" ] && tesseract "$f" "${f%.*}" -l eng; done
```

Tesseract 5 rejects extra image arguments on the command line (`read_params_file: Can't open ...`). To OCR several images into one concatenated output, pass a list file of image paths instead:

```bash
printf 'page1.png\npage2.png\n' > images.txt
tesseract images.txt combined -l eng   # -> combined.txt, one page per input image
```

## Output formats and confidence

Multiple formats in one run:

```bash
tesseract in.png out -l eng txt tsv hocr alto pdf
```

TSV columns: `level page_num block_num par_num line_num word_num left top width height conf text`. Word rows have `level=5`; conf is column 11, text column 12.

```bash
# Words OCR'd with confidence < 80 (review candidates)
awk -F'\t' '$1==5 && $11!=-1 && $11<80 {print $11": "$12}' out.tsv

# Mean confidence, to A/B-test preprocessing variants
awk -F'\t' '$1==5 && $11>=0 {s+=$11; n++} END {printf "%.1f over %d words\n", s/n, n}' out.tsv
```

## Delegating OCR Work

Use the `delegate` tool to keep bulky OCR output and preprocessing experiments out of the main context — the child returns only its final response:

- **Batch OCR**: one delegate call with an array of tasks, one task per image (or per `images.txt` list-file page group), running `tesseract "$f" "${f%.*}" -l eng` per task; all results come back together.
- **Preprocessing A/B trials**: delegate experiments comparing `-normalize`, `-threshold 50%`, dark-theme `-negate -normalize -resize` variants, scoring each with the mean-confidence awk one-liner over `out.tsv` so only the winner's numbers land in the main session.
- **Survey which images contain text**: a `read_only: true` child can run tesseract on every image in a folder and report which produce empty/low-confidence output — nothing in the image tree gets modified.
- **Pass absolute paths**: children can't see the parent conversation, so include the full image paths and where to write `.txt`/`.tsv` output in each task's text.

## Notes

- Tesseract 4+/5 has no `--deskew` flag (that belongs to ocrmypdf); deskew standalone images with ImageMagick.
- Non-English text: install the matching tesseract language pack first, then pass `-l <lang>`.
