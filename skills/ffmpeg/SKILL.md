---
name: ffmpeg
description: Inspect, convert, trim, resize, compress, and process audio/video with ffmpeg/ffprobe, including subtitles and slideshows with fades.
---

# FFmpeg & FFprobe Media Processing

Use this skill when inspecting media metadata, transcoding audio/video, trimming clips, resizing or cropping footage, handling subtitles, or reducing file size with RPM Fusion `ffmpeg` and `ffprobe`.

## Inspecting Media First

Always run `ffprobe` before encoding so you know the exact container, codecs, pixel format, resolution, frame rate, and stream indices.

```bash
# Compact JSON summary of container format and all streams
ffprobe -v error -print_format json -show_format -show_streams input.mp4

# Duration in seconds only
ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 input.mp4

# List stream indices, types, and codecs
ffprobe -v error -show_entries stream=index,codec_type,codec_name,width,height,r_frame_rate -of csv=p=0 input.mp4
```

## Fast Lossless Operations (Stream Copy)

Use `-c copy` whenever you do not need to change codecs, resolution, or filters.

```bash
# Remux container (for example, MKV to MP4) without re-encoding
ffmpeg -i input.mkv -c copy -movflags +faststart output.mp4

# Fast trim at nearest keyframe (put -ss before -i)
ffmpeg -ss 00:01:15 -to 00:02:30 -i input.mp4 -c copy clip.mp4

# Strip audio track
ffmpeg -i input.mp4 -c:v copy -an muted.mp4

# Extract audio without re-encoding (match container to source codec)
ffmpeg -i input.mp4 -vn -c:a copy audio.m4a

# Concatenate files that share identical codecs, resolution, and timebase
printf "file '%s'\n" part1.mp4 part2.mp4 > concat.txt
ffmpeg -f concat -safe 0 -i concat.txt -c copy joined.mp4
```

## Image Slideshow with Fades and Crossfades

Create a slideshow from images with per-frame fade in/out and crossfade transitions between frames.

### Approach: Per-frame clips + concat demuxer

1. Scale all images to a common resolution (e.g. 640x480) using `scale=` with `flags=lanczos`.
2. For each image, create a 5-second clip with `-loop 1 -i image -t 5 -r 25` and apply fade in/out via `-vf "fade=t=in:st=0:d=1,fade=t=out:st=4:d=1"`.
3. Build a concat file listing all clip paths.
4. Concatenate with `ffmpeg -f concat -safe 0 -i concat.txt -c copy output.mp4`.

```bash
# Create slideshow from PNG images in a directory
IMGDIR="/path/to/images"
OUTPUT="slideshow.mp4"
CLIPS_DIR="/tmp/slideshow_clips"

# Clean and create clips directory
rm -rf "$CLIPS_DIR" && mkdir -p "$CLIPS_DIR"

# Create individual clips with fades (5s each, 1s fade in/out)
for i in "$(ls $IMGDIR/*.png | grep -v thumb | grep -v tesseract | sort)"; do
    idx=$(basename "$i" .png | sed 's/.*-//')
    ffmpeg -y -loop 1 -i "$i" \
        -vf "scale=640:480:flags=lanczos,fade=t=in:st=0:d=1,fade=t=out:st=4:d=1" \
        -c:v libx264 -crf 23 -preset medium -pix_fmt yuv420p \
        -t 5 -r 25 -an "$CLIPS_DIR/clip_$idx.mp4"
done

# Build concat file
CONCAT_FILE="/tmp/slideshow_concat.txt"
> "$CONCAT_FILE"
for f in "$CLIPS_DIR"/*.mp4; do
    echo "file '$f'" >> "$CONCAT_FILE"
done

# Concatenate
ffmpeg -y -f concat -safe 0 -i "$CONCAT_FILE" -c copy "$OUTPUT"
```

### Chained xfade Crossfades

For true overlapping crossfades (not hard cuts), chain `xfade` filters in a single filtergraph. Each `xfade` takes two video streams and overlaps them by `duration` seconds. The offset is the start time of the crossfade in the first stream.

```bash
# Two-image crossfade: 5s each, 1s overlap
ffmpeg -i img1.png -i img2.png \
  -filter_complex "[0:v]scale=640:480:flags=lanczos,fade=t=in:st=0:d=1,fade=t=out:st=4:d=1[v0];[1:v]scale=640:480:flags=lanczos,fade=t=in:st=0:d=1,fade=t=out:st=4:d=1[v1];[v0][v1]xfade=transition=fade:duration=1:offset=4[out]" \
  -map "[out]" -c:v libx264 -crf 23 -pix_fmt yuv420p output.mp4

# Multi-image chain: each xfade offset = previous cumulative duration - overlap
# For 5s frames and 1s crossfade: offsets are 4, 9, 14, 19, ...
```

#### Multi-image xfade script

Run the bundled script with optional arguments:

```bash
bash scripts/xfade_slideshow.sh [OPTIONS]
```

Options: `-i DIR` (input dir, default `.`), `-d DURATION` (default 5), `-f FADE` (default 1), `-W WIDTH` (default 1920), `-H HEIGHT` (default 1080), `-r FPS` (default 30), `-o OUTPUT` (default `slideshow.mp4`), `-h` for help.

The script filters out `*thumb*` and `*tesseract*` files, scales all images to the target resolution, and chains `xfade` crossfades. For N images with DURATION seconds each and FADE seconds overlap, the total duration is `DURATION + (N-1) * (DURATION - FADE)`.

### Common Pitfalls

- **Resolution mismatch in xfade chains:** All inputs to `xfade` must have identical width, height, and pixel format. Scale images first.
- **Duplicate labels in filtergraph:** Use unique labels (e.g. `[v0]`, `[v1]`) for each filter output; do not reuse the same label.
- **Unconnected filter outputs:** Every filter output must be consumed by a subsequent filter or mapped to `-map`.
- **Single-image video duration:** Use `-loop 1 -i image -t 5 -r 25` to create a 5-second video from one image.
- **Concat timestamps:** The concat demuxer can produce non-monotonic DTS warnings if input clips have inconsistent timebases. Ensure all clips share the same codec, resolution, frame rate, and timebase.

## Common Software Re-encoding Recipes

RPM Fusion `ffmpeg` includes `libx264`, `libx265`, and `libsvtav1`. Use `-pix_fmt yuv420p` for broad player compatibility when outputting H.264/H.265.

```bash
# Frame-accurate trim (re-encode)
ffmpeg -ss 00:01:15.500 -to 00:02:30.250 -i input.mp4 -c:v libx264 -crf 20 -preset medium -pix_fmt yuv420p -c:a aac -b:a 160k clip.mp4

# Compress video with H.264 (CRF 18 = near-lossless, 23 = default, 28 = smaller)
ffmpeg -i input.mp4 -c:v libx264 -crf 23 -preset medium -pix_fmt yuv420p -c:a aac -b:a 128k -movflags +faststart compressed.mp4

# Compress video with H.265/HEVC
ffmpeg -i input.mp4 -c:v libx265 -crf 26 -preset medium -pix_fmt yuv420p -tag:v hvc1 -c:a aac -b:a 128k -movflags +faststart compressed_hevc.mp4

# Compress video with SVT-AV1 (higher CRF scale; 28-35 is typical)
ffmpeg -i input.mp4 -c:v libsvtav1 -crf 32 -preset 6 -pix_fmt yuv420p10le -c:a libopus -b:a 128k output.mkv

# Scale to 1080p height while keeping even dimensions required by yuv420p
ffmpeg -i input.mp4 -vf "scale=-2:1080" -c:v libx264 -crf 21 -pix_fmt yuv420p -c:a copy scaled.mp4

# Convert audio to Opus or MP3
ffmpeg -i input.wav -c:a libopus -b:a 128k output.opus
ffmpeg -i input.flac -c:a libmp3lame -q:a 2 output.mp3

# Two-pass palette GIF from a short clip
ffmpeg -ss 00:00:10 -t 5 -i input.mp4 -vf "fps=12,scale=640:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse" output.gif
```

## Hardware-Accelerated Encoding (Intel, AMD, NVIDIA)

Check the active GPU and available render nodes before selecting a hardware encoder.

```bash
# Inspect GPUs and DRM render nodes
lspci -nn | grep -iE "vga|3d|display"
ls -l /dev/dri/renderD*

# Check compiled hardware encoders
ffmpeg -hide_banner -encoders | grep -E "vaapi|nvenc"
```

### Intel and AMD (VA-API)

Pick the matching `/dev/dri/renderD*` device (often `/dev/dri/renderD128` on single-GPU systems; verify on hybrid laptops).

```bash
# H.264 encode via VA-API (constant quality; lower -qp = higher quality)
ffmpeg -vaapi_device /dev/dri/renderD128 -i input.mp4 \
  -vf "format=nv12,hwupload" \
  -c:v h264_vaapi -qp 22 -c:a copy -movflags +faststart output_vaapi.mp4

# Scale to 1080p on GPU and encode HEVC via VA-API
ffmpeg -vaapi_device /dev/dri/renderD128 -i input.mp4 \
  -vf "format=nv12,hwupload,scale_vaapi=w=-2:h=1080" \
  -c:v hevc_vaapi -qp 24 -tag:v hvc1 -c:a copy output_vaapi_hevc.mp4
```

### NVIDIA (NVENC)

Requires the proprietary NVIDIA driver stack (`nvidia-smi` working).

```bash
# H.264 encode via NVENC (VBR constant quality; lower -cq = higher quality)
ffmpeg -i input.mp4 \
  -c:v h264_nvenc -preset p5 -rc vbr -cq 23 -b:v 0 -pix_fmt yuv420p \
  -c:a copy -movflags +faststart output_nvenc.mp4

# HEVC encode via NVENC
ffmpeg -i input.mp4 \
  -c:v hevc_nvenc -preset p5 -rc vbr -cq 25 -b:v 0 -pix_fmt yuv420p -tag:v hvc1 \
  -c:a copy -movflags +faststart output_nvenc_hevc.mp4
```

## Subtitles and Audio Normalization

```bash
# Mux soft subtitles into MKV without re-encoding video
ffmpeg -i input.mp4 -i subs.srt -c copy -c:s srt output.mkv

# Burn subtitles into video frames (escape colons and quotes in paths)
ffmpeg -i input.mp4 -vf "subtitles=subs.srt" -c:v libx264 -crf 20 -pix_fmt yuv420p -c:a copy burned.mp4

# Single-pass EBU R128 loudness normalization for speech/video
ffmpeg -i input.mp4 -c:v copy -af "loudnorm=I=-16:TP=-1.5:LRA=11" normalized.mp4
```

## Workflow Rules

1. **Never overwrite the source file in place:** FFmpeg cannot read and write the same path simultaneously; always write to a new filename and pass `-n` unless the user explicitly asked to overwrite (`-y`).
2. **Fall back to software encoding on hardware errors:** If VA-API or NVENC fails due to missing drivers (such as Nouveau on NVIDIA), unsupported codec profiles on older GPUs, or hybrid GPU node selection, retry with `libx264`, `libx265`, or `libsvtav1`.
3. **Keep dimensions divisible by 2:** Use `-2` instead of `-1` in `scale=` and `scale_vaapi=` filters whenever encoding `yuv420p` or `nv12` so odd dimensions do not abort the run.
4. **Test filters on a short slice first:** For long recordings, validate filter chains, hardware device flags, and quality settings with `-t 10` before encoding the full file.

## Delegating Work

The `delegate` tool runs a subtask in a child agent and returns only its final response. Use it to keep bulky ffmpeg output — per-frame progress spam, raw probe dumps, per-file logs — out of the main session's context, which reduces compactions and keeps the session focused. Pass absolute paths and the exact commands in the task text — children cannot see this conversation.

- **Bulk ffprobe inspection:** Delegate the `ffprobe` JSON/csv commands from "Inspecting Media First" across a whole directory of videos and have the child report only codec/resolution/duration summaries, instead of flooding the main context with raw stream dumps.
- **Long encodes:** Offload full-file `ffmpeg` transcodes (e.g. the `libx264`/`libsvtav1`/NVENC compression recipes, multi-clip slideshow builds via `scripts/xfade_slideshow.sh`) to a delegate; ffmpeg's verbose progress output never enters the main session, and the child returns just the outcome (optionally verified with a quick `ffprobe` of the result).
- **Batch processing:** One delegate call with an ARRAY of tasks runs many conversions (e.g. `ffmpeg -i X -c:a libopus output.opus` for every file in a directory, or per-file remuxes with `-c copy`); the child returns a one-line status per file instead of every command's full log.
- **Filter validation on short slices:** Delegate the `-t 10` test-encode from Workflow Rule 4 to a child (with `read_only: true` writing outputs to /tmp) so trial runs of `xfade` chains or hardware flags never touch real files and their output never clutters the parent context.
