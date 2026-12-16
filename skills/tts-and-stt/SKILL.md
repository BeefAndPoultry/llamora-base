---
name: tts-and-stt
description: Convert speech to text (transcribe audio files or microphone input) and text to speech (generate audio files or speak aloud) using local Linux CLI tools (whisper-cpp, piper-tts, espeak-ng, ffmpeg) on Fedora. Use when the user asks to transcribe audio, record voice notes, read text aloud, or generate spoken audio files.
---

# Linux Speech-to-Text (STT) & Text-to-Speech (TTS)

## Overview
This skill enables local, offline speech-to-text and text-to-speech workflows on Fedora Linux using `whisper-cpp` (STT) and `piper-tts` / `espeak-ng` (TTS).

## Installing the Tools
```bash
# STT — whisper-cpp with Vulkan GPU support (COPR build; also runs CPU-only without a GPU)
sudo dnf copr enable sneed/whisper-cpp-vulkan
sudo dnf install whisper-cpp

# TTS and audio plumbing
sudo dnf install python3-piper-tts espeak-ng ffmpeg
```
- `python3-piper-tts` provides `/usr/bin/piper` with the 1.4+ CLI (`-m`, `-i`, `--output_file`).

## Prerequisites & Model Paths
Before executing commands, verify that required models exist. Default to `~/.local/share/models/` if no custom path is configured.
- **Whisper GGML Model:** `~/.local/share/models/ggml-base.en.bin`
- **Piper ONNX Voice:** `~/.local/share/models/en_US-lessac-medium.onnx` (requires matching `.onnx.json` config in the same directory)

If models are missing, download them first:
```bash
mkdir -p ~/.local/share/models
curl -L -o ~/.local/share/models/ggml-base.en.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin
curl -L -o ~/.local/share/models/en_US-lessac-medium.onnx https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx
curl -L -o ~/.local/share/models/en_US-lessac-medium.onnx.json https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json
```

---

## Workflows

### 1. Speech-to-Text (Transcribe Audio File)
`whisper-cli` (from Fedora's `whisper-cpp` package) strictly requires **16kHz, 16-bit, mono WAV** audio. Always convert unknown input formats with `ffmpeg` first.

```bash
# Step 1: Normalize audio to 16kHz mono WAV (-vn skips the video stream when the input is a video file)
ffmpeg -y -i input_video.mp4 -vn -ar 16000 -ac 1 -c:a pcm_s16le /tmp/stt_input.wav

# For long files (>30 min), run in background and poll progress:
# nohup whisper-cli -m MODEL -f /tmp/stt_input.wav > /tmp/stt_transcript.txt 2>/tmp/stt_progress.log &

# Step 2: Transcribe. Default output = one line per utterance segment with a
# timestamp prefix: [00:00:00.000 --> 00:00:08.240]   text...
# Lines stay short and break at semantic boundaries — prefer this for both
# human readers and LLM agents (no post-processing needed).
whisper-cli -m ~/.local/share/models/ggml-base.en.bin -f /tmp/stt_input.wav

# Add -nt for timestamp-free text only if required: on 1.9.6 it emits the whole
# transcript as one giant unwrapped line, which is awkward for humans and hard
# for agents to chunk.
```

### 2. Speech-to-Text (Record from Microphone)
Record a fixed-duration clip using `arecord` and transcribe it:

```bash
# Record 5 seconds from default microphone
arecord -d 5 -f S16_LE -r 16000 -c 1 /tmp/mic_capture.wav

# Transcribe
whisper-cli -m ~/.local/share/models/ggml-base.en.bin -f /tmp/mic_capture.wav -nt
```

### 3. Text-to-Speech (High-Quality Neural Audio via Piper)
Use `piper` for natural-sounding speech generation. Pipe text via `stdin` to avoid shell escaping issues with quotes.

**Save to WAV file:**
```bash
cat << 'EOF' | piper --model ~/.local/share/models/en_US-lessac-medium.onnx --output_file /tmp/tts_output.wav
Your text to synthesize goes here.
EOF

# For long texts (files >~2KB, e.g. OCR-cleaned documents), pass the file with -i
# (piper 1.4+ CLI, e.g. Fedora's python3-piper-tts) instead of a heredoc, and
# background it like STT for multi-minute output:
nohup piper -m ~/.local/share/models/en_US-lessac-medium.onnx -i input.txt --output_file /tmp/tts_output.wav > /tmp/tts_progress.log 2>&1 &
# Poll: while kill -0 PID 2>/dev/null; do sleep 15; done
# Synthesis speed is hardware-dependent; background long jobs so the call never blocks
```

**Speak aloud immediately (streaming raw PCM to `aplay`):**
```bash
cat << 'EOF' | piper --model ~/.local/share/models/en_US-lessac-medium.onnx --output-raw | aplay -r 22050 -f S16_LE -t raw -
Your text to speak aloud goes here.
EOF
```

### 4. Text-to-Speech (Instant System Alert via espeak-ng)
For ultra-fast status notifications where voice quality is secondary:

```bash
spd-say "Task completed."
# Or directly via espeak-ng:
espeak-ng "Task completed."
```

---

## Agent Rules & Troubleshooting
- **Binary Naming:** On Fedora, the `whisper-cpp` package installs the executable as `whisper-cli` (not `./main`).
- **GPU Acceleration:** The COPR `whisper-cpp-vulkan` build drives the GPU via Vulkan automatically when one is present. Detect it with `ldd /usr/bin/whisper-cli | grep vulkan` — grepping only for `cuda`/`hip` gives a false negative and wrongly implies CPU-only. Use `-ng` to force CPU or `--device N` to pick among multiple GPUs. Throughput varies widely with hardware; never quote fixed speed figures as guarantees.
- **Segfault on Exit (benign):** `whisper-cpp-vulkan` 1.9.6 may crash with SIGSEGV (exit 139) *after* finishing transcription and printing timings — during Vulkan teardown. The transcript is still complete and deterministic; verify by checking the last timestamp in the output reaches the audio duration (`ffprobe -v error -show_entries format=duration -of csv=p=0 FILE.wav`) instead of trusting the exit code.
- **Piper Collision:** Never confuse Fedora's `piper` DNF package (gaming mouse GUI) with `piper-tts` (installed via `pipx` or `python3-piper-tts`). Ensure `~/.local/bin` is in `$PATH` when calling `piper`.
- **Clean Up:** Remove temporary files in `/tmp/` after returning transcriptions or delivering generated `.wav` paths to the user.
- **Sample Rate Mismatch:** If `piper --output-raw` audio sounds pitched down/slow or sped up, check the `.onnx.json` file for `"sample_rate"` (medium models use `22050`; low models use `16000`) and adjust `aplay -r` accordingly.
