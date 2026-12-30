---
name: pdf-utilities
description: Inspect, extract, OCR, rasterize, merge, split, rotate, decrypt, and inspect metadata of PDF files with Poppler, qpdf, and OCRmyPDF.
---

# PDF Utilities (Poppler, qpdf & OCRmyPDF)

Use this skill when inspecting PDF metadata, extracting text or embedded images, running OCR on scanned PDFs, rendering PDF pages to PNG/JPEG, or merging, splitting, rotating, decrypting, and optimizing PDF files with `poppler-utils`, `qpdf`, `ocrmypdf`, and `tesseract`.

## Inspecting PDFs First

Check page count, page dimensions, encryption status, and PDF version before transforming, running OCR, or rendering pages.

```bash
# Metadata, page count, page size, encryption, and optimization status
pdfinfo document.pdf

# Check structural health and warnings without modifying the file
qpdf --check document.pdf

# List fonts embedded or referenced in the PDF
pdffonts document.pdf
```

## Extracting Text and Embedded Images

```bash
# Extract plain text preserving reading order
pdftotext document.pdf output.txt

# Preserve column/table spacing (useful for invoices, forms, and reports)
pdftotext -layout document.pdf output.txt

# Extract pages 2 through 5 to stdout
pdftotext -f 2 -l 5 -layout document.pdf -

# List embedded raster images and their native DPI/encoding
pdfimages -list document.pdf

# Extract embedded images in original formats (-all) with prefix "img"
mkdir -p extracted_images
pdfimages -all document.pdf extracted_images/img
```

## Running OCR on Scanned PDFs (`ocrmypdf` & `tesseract`)

Use `ocrmypdf` to add a searchable text layer to image-only or partially scanned PDFs without losing the original page visuals.

```bash
# Check installed Tesseract language packs before specifying -l
tesseract --list-langs

# Standard OCR (skips pages that already contain selectable text)
ocrmypdf scanned.pdf searchable.pdf

# Deskew crooked scans, auto-rotate sideways pages, and write OCR text sidecar
ocrmypdf --deskew --rotate-pages --sidecar extracted.txt scanned.pdf searchable.pdf

# Specify language(s) (requires matching tesseract-langpack-* packages)
ocrmypdf -l eng --deskew --rotate-pages scanned.pdf searchable.pdf

# Re-run OCR on PDFs that already contain broken or garbled embedded text
ocrmypdf --redo-ocr scanned.pdf searchable.pdf

# Rasterize and OCR mixed vector/image pages when --skip-text or --redo-ocr fails
ocrmypdf --force-ocr scanned.pdf searchable.pdf

# OCR a single rendered page image directly to stdout with Tesseract
tesseract pages/page-01.png stdout -l eng
```

For OCR of standalone image files (screenshots, photos — no PDF involved), use the `image-ocr` skill instead.

## Rasterizing Pages to Images (`pdftoppm`)

Prefer `pdftoppm` over ImageMagick for rendering PDF pages cleanly and quickly.

```bash
# Render all pages as PNG at 150 DPI (page-01.png, page-02.png, ...)
mkdir -p pages
pdftoppm -png -r 150 document.pdf pages/page

# Render a single page (page 3) at 300 DPI without numeric suffix
pdftoppm -png -r 300 -f 3 -l 3 -singlefile document.pdf pages/page3

# Render JPEG previews bounded to 1600px on the longest edge
pdftoppm -jpeg -jpegopt quality=85 -scale-to 1600 document.pdf pages/preview
```

## Merging, Splitting, Rotating, and Reordering (`qpdf`)

`qpdf` edits page trees losslessly without rasterizing text or vector graphics.

```bash
# Merge multiple PDFs in order
qpdf --empty --pages part1.pdf part2.pdf part3.pdf -- merged.pdf

# Extract specific pages and ranges (1-based; "z" means last page)
qpdf input.pdf --pages . 1-3,7,10-z -- subset.pdf

# Split into one file per page (out-01.pdf, out-02.pdf, ...)
qpdf --split-pages input.pdf out.pdf

# Rotate pages 1 and 2 clockwise by 90 degrees (relative with +90 or -90)
qpdf input.pdf rotated.pdf --rotate=+90:1-2

# Reverse all pages
qpdf input.pdf --pages . z-1 -- reversed.pdf
```

## Decrypting, Repairing, and Web Optimization (`qpdf`)

```bash
# Remove password restrictions when you have the password
qpdf --password="secret" --decrypt locked.pdf unlocked.pdf

# Rebuild cross-reference tables and compress object streams
qpdf --object-streams=generate input.pdf cleaned.pdf

# Linearize for fast web viewing (progressive page loading)
qpdf --linearize input.pdf web_ready.pdf
```

## Workflow Rules

1. **Never overwrite the source file directly:** Write to a new filename (`qpdf` supports `--replace-input`, but keep originals intact unless the user explicitly asks to overwrite in place).
2. **Use `qpdf` for page operations and `pdftoppm` for rasterizing:** Do not pass PDFs through `magick` just to merge, split, rotate, or render pages.
3. **Detect scanned PDFs before extracting text:** If `pdftotext` returns empty or near-empty output while `pdfimages -list` shows full-page raster images, run `ocrmypdf --deskew --rotate-pages --sidecar <out.txt> <in.pdf> <out.pdf>` instead of failing.
4. **Choose the right OCR mode for existing text:** Default `ocrmypdf` fails if pages already contain text; pass `--skip-text` for mixed digital/scanned PDFs, `--redo-ocr` to replace garbled OCR layers cleanly, and `--force-ocr` only as a last resort since it rasterizes vector text.
5. **Bound DPI on large page counts:** Test with `-f 1 -l 1` first and keep `-r 150` for previews so high-DPI renders on large documents do not exhaust disk space or memory.

## Delegating Work

Use the `delegate` tool to keep bulky PDF output and long-running OCR/rendering jobs out of the main session's context. Pass all needed paths in the task text — children cannot see this conversation.

- **Batch OCR or inspection over many PDFs:** send an array of tasks, one per file (e.g. `ocrmypdf --deskew --rotate-pages --sidecar <dir>/<name>.txt <file> <dir>/<name>.pdf`), and have the child return just the sidecar text path plus a one-line summary instead of the full OCR dump.
- **Read-only inspection of large PDFs:** use a task with `read_only: true` to run `pdfinfo`, `qpdf --check`, `pdffonts`, and `pdfimages -list` on big documents and report page counts, encryption, and font/image findings without any risk of modifying files.
- **Page extraction as a batch:** delegate `qpdf --pages . <range> -- <out>.pdf` and `pdftotext -f N -l M` pulls to a child so the extracted pages/text stay on disk or in the child's context, with only the result paths coming back.
- **Long renders:** delegate high-DPI `pdftoppm -r 300` jobs across many documents; children can chunk the work and report output file lists instead of streaming page-by-page output into the main session.
