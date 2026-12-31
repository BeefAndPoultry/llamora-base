---
name: imagemagick
description: Inspect, convert, resize, crop, composite, annotate, and batch-process images with ImageMagick (magick) on Fedora.
---

# ImageMagick 7 Image Processing

Use this skill when inspecting image dimensions or metadata, converting formats (PNG, JPEG, WebP, AVIF, ICO), resizing or cropping assets, stripping EXIF data, compositing layers, or batch-processing images with ImageMagick 7 (`magick`).

## Inspecting Images First

Check format, dimensions, color space, alpha channel, and file size before modifying images.

```bash
# One-line summary (format, geometry, colorspace, file size)
magick identify input.png

# Custom structured output
magick identify -format "%f | %m | %wx%h | %[colorspace] | alpha=%A | %B bytes\n" input.png

# Full metadata and EXIF dump
magick identify -verbose input.jpg
```

## Format Conversion and Compression

In ImageMagick 7, always invoke `magick` (and `magick mogrify` for batch jobs) rather than deprecated v6 standalone commands like `convert`.

```bash
# Convert PNG to JPEG (flatten alpha onto a solid background first)
magick input.png -background white -alpha remove -alpha off -quality 88 output.jpg

# Convert to lossy WebP or lossless WebP
magick input.png -quality 82 output.webp
magick input.png -define webp:lossless=true output.webp

# Convert to AVIF
magick input.png -quality 65 output.avif

# Strip EXIF, GPS, and embedded color/comment metadata for privacy or size
magick input.jpg -strip -quality 85 clean.jpg

# Build a multi-resolution .ico icon from a square PNG
magick icon.png -define icon:auto-resize=256,128,64,48,32,16 app.ico
```

## Resizing, Cropping, and Orientation

Always run `-auto-orient` early when working with camera JPEGs so EXIF rotation tags are applied to pixel data before cropping or resizing.

```bash
# Fit inside 1920x1080 preserving aspect ratio (shrink only with '>')
magick input.jpg -auto-orient -resize "1920x1080>" resized.jpg

# Resize by width only (auto height)
magick input.png -resize 1280x resized.png

# Fill exact 1200x630 frame and center-crop overflow
magick input.jpg -auto-orient -resize "1200x630^" -gravity center -extent 1200x630 cover.jpg

# Crop explicit region (WIDTHxHEIGHT+X+Y) and reset virtual canvas
magick input.png -crop 800x600+100+50 +repage cropped.png

# Trim uniform border whitespace with small fuzz tolerance
magick input.png -fuzz 3% -trim +repage trimmed.png
```

## Compositing, Borders, and Annotations

```bash
# Overlay a watermark or badge in the bottom-right corner with 24px padding
magick base.png overlay.png -gravity southeast -geometry +24+24 -composite output.png

# Join images side-by-side (+append) or vertically (-append)
magick left.png right.png +append side_by_side.png
magick top.png bottom.png -append stacked.png

# Add a solid border around an image
magick input.png -bordercolor "#1e1e2e" -border 16 bordered.png

# Add text label with background box
magick input.png -gravity south -fill white -undercolor "#00000080" \
  -pointsize 32 -annotate +0+20 "Sample Caption" labeled.png
```

## Collages

Use the bundled script to tile any number of images into a grid collage (defaults to a near-square grid, 6px gaps, dark background):

```bash
# Explicit 3x2 grid
bash scripts/make-collage.sh -t 3x2 -o collage.png img1.png img2.png img3.png img4.png img5.png img6.png

# Auto grid (near-square), custom gaps and background
bash scripts/make-collage.sh -g "+10+10" -b "#000000" -o out.png *.jpg

# Tilted tiles: fixed angle (negative = counterclockwise) or random per tile.
# A MIN:MAX range may straddle zero to mix both signs:
bash scripts/make-collage.sh -t 3x2 -r -30 -o tilted.png img1.png img2.png
bash scripts/make-collage.sh -t 3x2 -r "-45:-15" -o scattered.png img1.png img2.png
bash scripts/make-collage.sh -t 3x2 -r "-45:45" -o mixed.png img1.png img2.png
```

The script refuses to run when there are more images than grid slots; empty slots are filled with the background color. Run with `-h` for all options.

For haphazard, non-grid layouts, use `scripts/make-scatter.sh`, which composites each tile with low-level `magick` calls (random position, angle, and scale per image; later images stack on top):

```bash
bash scripts/make-scatter.sh -s 1920x1080 -r "-35:35" -z 80:120 -o scatter.png *.png
```

## Batch Processing (`magick mogrify`)

Always write batch output into a separate directory with `-path` so source files stay untouched.

```bash
mkdir -p out
magick mogrify -path out -format webp -auto-orient -strip -resize "1600x1600>" -quality 82 *.png *.jpg
```

## Workflow Rules

1. **Preserve originals:** Never overwrite input files directly; write to a new filename for single commands and always pass `-path <out_dir>` when running `magick mogrify`.
2. **Use IM7 syntax (`magick`):** Prefix subcommands with `magick` (for example, `magick identify` and `magick mogrify`) and place the input file before operator flags.
3. **Flatten transparency for JPEG:** Remove alpha with `-background <color> -alpha remove -alpha off` before writing `.jpg` files so transparent regions do not turn black.
4. **Reset canvas after crops and trims:** Append `+repage` after `-crop` or `-trim` so stale virtual page offsets do not break PNG/WebP layout.
5. **Respect policy limits on huge files or PDFs:** Check `magick -list policy` if ImageMagick rejects a large canvas or restricted coder (such as PDF/PostScript); prefer `pdftoppm` when rasterizing PDF pages.

## Delegating Work

The pi `delegate` tool runs self-contained subtasks in a child agent and returns only its final response. Use it to keep bulky `magick` output — verbose `identify` dumps, per-file conversion logs — out of the main session's context, which reduces compactions and keeps the session focused. A single call takes an array of tasks, and `read_only: true` sandboxes the child (only `~/.pi` and `/tmp` writable).

- **Batch conversions:** send one array of `delegate` tasks — e.g. "run `magick mogrify -path /tmp/webp-out -format webp -quality 82 ...` on <dir>", then "compress <dir>/*.jpg to <85 quality into /tmp" — and have the child return a short per-file summary instead of every command's full log.
- **Grid layout experiments:** delegate each candidate layout as its own task ("build a 3x2 collage of <paths> with `bash scripts/make-collage.sh -t 3x2 -r -30 -o /tmp/tilted.png ...`") so several montage/scatter variants are compared without cluttering context.
- **Read-only inspection:** with `read_only: true`, have children run `magick identify -format ...` / `-verbose` over many files, or pixel-level checks (e.g. `-crop` + `-format "%[fx:...]"`, histogram/trim probes), writing any scratch output to `/tmp` only.
- **Verbose output on big batches:** delegate `identify -verbose` over large batches or other chatty operations (large AVIF encodes, huge-canvas composites) so their verbose output stays in the child and only a summary comes back.
- Children can't see the conversation: include every absolute path, target format, and size threshold in each task's text.
