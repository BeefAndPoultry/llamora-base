---
name: ffmpeg
description: Inspect, convert, trim, concatenate, resize, extract audio, burn subtitles, and compress video or audio files using ffmpeg and ffprobe.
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
