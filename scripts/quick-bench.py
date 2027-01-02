#!/usr/bin/env python3
"""Generate a zero-weight GGUF that mirrors the Tiny-LLM IQ4_XS benchmark model.

Produces a structurally faithful stand-in for ``mradermacher/Tiny-LLM``
(``Tiny-LLM.IQ4_XS.gguf``, upstream ``arnir0/Tiny-LLM``) so ``llama-bench`` can
measure pp/tg throughput for *this* model shape without downloading the real
weights:

* identical architecture hyperparameters (llama, 1 block, n_embd=192,
  n_ff=1024, 2 heads / 1 kv head, rope dim 96, vocab 32000, ctx 1024);
* identical tensor set - same names, shapes, quantization types and byte sizes
  (IQ4_NL / IQ4_XS / Q8_0 / F32), so the weight count and memory footprint
  match the reference exactly;
* every weight is zeros (a benchmark only needs the compute shape, not values);
* a minimal ``no_vocab`` tokenizer - llama.cpp pads dummy tokens up to
  ``vocab_size`` (src/llama-vocab.cpp), and llama-bench feeds it random token
  ids anyway (``std::rand() % n_vocab``), so no token table is needed.

The reference file is *not* read at runtime; all metadata is hardcoded below, so
the script is fully self-contained and needs no network access.

The GGUF container is written directly with the Python standard library
(``struct``) - no numpy, no gguf-py. The byte layout (header, key/value
metadata, tensor-info table, 32-byte-aligned tensor data with relative,
contiguous offsets) replicates what llama.cpp's own ``gguf`` writer produces,
including the contiguity/alignment contract ggml enforces when it loads the
file (ggml/src/gguf.cpp).

By default the script writes the dummy, runs ``llama-bench`` against it (with
``-o json``), prints a single throughput **score** - the average of every
``avg_ts`` value llama-bench reports - then deletes it. A self-contained
throughput probe that needs no download. Pass ``--keep`` to leave the file
behind, ``--no-bench`` to only generate it, or ``--llama-bench PATH`` /
``$LLAMA_BENCH`` to point at the binary.

Usage:
    ./quick-bench.py                      # write -> bench -> score -> delete
    ./quick-bench.py --keep               # leave the dummy on disk
    ./quick-bench.py --no-bench -o d.gguf # only generate d.gguf
    ./quick-bench.py -p 512 -n 128 -r 3   # bigger sweep

Exit codes: 0 = success, 1 = llama-bench not found or a step failed,
2 = llama-bench itself exited non-zero.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Reference model: arnir0/Tiny-LLM, quantized by mradermacher to IQ4_XS.
# Values below are a byte-for-byte match of the reference GGUF's metadata and
# tensor table (verified with gguf-py GGUFReader against the cached blob).
# ---------------------------------------------------------------------------

ARCH = "llama"

# llama.* hyperparameters (all uint32 in GGUF).
HPARAMS: dict[str, int] = {
    "llama.block_count": 1,
    "llama.context_length": 1024,
    "llama.embedding_length": 192,
    "llama.feed_forward_length": 1024,
    "llama.attention.head_count": 2,
    "llama.attention.head_count_kv": 1,
    "llama.rope.dimension_count": 96,
    "llama.vocab_size": 32000,
}
# llama.attention.layer_norm_rms_epsilon is float32 (1e-5).
RMS_EPS = 1e-5

# general.file_type = 30 (IQ4_XS) and quantization version, as in the reference.
GENERAL_FILE_TYPE = 30
GENERAL_QUANT_VERSION = 2

# (name, logical shape, ggml type, stored byte size).
#
# The shape here is the tensor's LOGICAL shape - i.e. what GGUFReader reports
# as `reversed(stored_dims)` and what ggml/llama.cpp ultimately sees. The
# on-disk tensor info serialises dims reversed (ggml column-major), which the
# writer below does for us. Byte sizes are the exact reference values; the
# quantized ones follow each type's block layout:
#   IQ4_NL: 32 elems/block, 18 B/block   IQ4_XS: 256 elems/block, 136 B/block
#   Q8_0:   32 elems/block, 34 B/block   F32:    4 B/elem
# These sizes are what ggml recomputes from dims+type via ggml_nbytes(), and the
# tensor offsets below are the running sum of ggml_pad(size, 32) - the exact
# contiguity contract ggml checks when loading (ggml/src/gguf.cpp).
TENSORS: list[tuple[str, tuple[int, ...], str, int]] = [
    ("token_embd.weight",        (32000, 192), "IQ4_NL", 3456000),
    ("blk.0.attn_q.weight",      (192, 192),   "IQ4_NL", 20736),
    ("blk.0.attn_k.weight",      (96, 192),    "IQ4_NL", 10368),
    ("blk.0.attn_v.weight",      (96, 192),    "IQ4_NL", 10368),
    ("blk.0.attn_output.weight", (192, 192),   "IQ4_NL", 20736),
    ("blk.0.ffn_gate.weight",    (1024, 192),  "IQ4_NL", 110592),
    ("blk.0.ffn_down.weight",    (192, 1024),  "IQ4_XS", 104448),
    ("blk.0.ffn_up.weight",      (1024, 192),  "IQ4_NL", 110592),
    ("blk.0.attn_norm.weight",   (192,),       "F32",    768),
    ("blk.0.ffn_norm.weight",    (192,),       "F32",    768),
    ("output.weight",            (32000, 192), "Q8_0",   6528000),
    ("output_norm.weight",       (192,),       "F32",    768),
]

# ---------------------------------------------------------------------------
# Minimal GGUF writer (standard library only).
#
# Layout, matching llama.cpp's gguf writer and the loader's expectations:
#   header        : magic u32, version u32, n_tensors u64, n_kv u64
#   kv pairs      : [key_len u64][key][type u32][value]
#   tensor count  : u64
#   tensor info   : per tensor [name_len u64][name][n_dims u32][dims u64...]
#                   [type u32][offset u64]   (offset relative to data section)
#   padding       : to a multiple of ALIGNMENT (data-section start)
#   tensor data   : each tensor's bytes, then padding to ALIGNMENT
#
# Offsets are relative to the data-section start and must be contiguous
# (offset[i] == sum of ggml_pad(nbytes[j], ALIGN) for j < i) - ggml rejects the
# file otherwise. Dims are stored reversed (ggml column-major).
# ---------------------------------------------------------------------------

GGUF_MAGIC = 0x46554747          # "GGUF" little-endian
GGUF_VERSION = 3
ALIGNMENT = 32                   # GGUF_DEFAULT_ALIGNMENT (ggml/include/gguf.h)

# GGUF value types (gguf-py gguf.GGUFValueType).
_T_UINT32 = 4
_T_FLOAT32 = 6
_T_STRING = 8

# ggml quantization type codes (gguf-py gguf.GGMLQuantizationType).
_GGML_TYPE = {
    "F32": 0,
    "Q8_0": 8,
    "IQ4_NL": 20,
    "IQ4_XS": 23,
}


def _ggml_pad(n: int, align: int = ALIGNMENT) -> int:
    return (n + align - 1) & ~(align - 1)


def _pack_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def build(output: Path) -> None:
    # Precompute relative, contiguous tensor offsets.
    offsets: list[int] = []
    off = 0
    for _, _, _, nbytes in TENSORS:
        offsets.append(off)
        off += _ggml_pad(nbytes)

    out = bytearray()

    # --- header (placeholder; n_tensors / n_kv patched at the end) ---------
    out += b"\0" * 24

    # --- key/value metadata -------------------------------------------------
    n_kv = 0

    def add_kv(key: str, vtype: int, value: bytes) -> None:
        nonlocal n_kv
        out.extend(_pack_str(key))
        out.extend(struct.pack("<I", vtype))
        out.extend(value)
        n_kv += 1

    # general.architecture is required - ggml uses it to select the model type.
    add_kv("general.architecture", _T_STRING, _pack_str(ARCH))
    add_kv("general.name", _T_STRING, _pack_str("Tiny LLM (dummy)"))
    add_kv("general.type", _T_STRING, _pack_str("model"))
    add_kv("general.file_type", _T_UINT32, struct.pack("<I", GENERAL_FILE_TYPE))
    add_kv("general.quantization_version", _T_UINT32,
           struct.pack("<I", GENERAL_QUANT_VERSION))
    for key, val in HPARAMS.items():
        add_kv(key, _T_UINT32, struct.pack("<I", val))
    add_kv("llama.attention.layer_norm_rms_epsilon", _T_FLOAT32,
           struct.pack("<f", RMS_EPS))
    # Minimal tokenizer: llama.cpp fills dummy tokens up to vocab_size.
    add_kv("tokenizer.ggml.model", _T_STRING, _pack_str("no_vocab"))

    # --- tensor info (count already lives in the header) --------------------
    for (name, shape, type_name, _), offset in zip(TENSORS, offsets):
        out.extend(_pack_str(name))
        dims = list(reversed(shape))          # ggml stores dims reversed
        out.extend(struct.pack("<I", len(dims)))
        for d in dims:
            out.extend(struct.pack("<Q", d))
        out.extend(struct.pack("<I", _GGML_TYPE[type_name]))
        out.extend(struct.pack("<Q", offset))  # relative to data section

    # --- pad to the data-section start (aligned) ----------------------------
    while len(out) % ALIGNMENT:
        out.append(0)
    data_start = len(out)
    assert data_start % ALIGNMENT == 0

    # --- tensor data (all zeros) --------------------------------------------
    for (_, _, _, nbytes), offset in zip(TENSORS, offsets):
        assert len(out) == data_start + offset, "tensor offsets not contiguous"
        out.extend(b"\0" * nbytes)
        while len(out) % ALIGNMENT:
            out.append(0)

    # --- patch header -------------------------------------------------------
    struct.pack_into("<IIQQ", out, 0,
                     GGUF_MAGIC, GGUF_VERSION, len(TENSORS), n_kv)

    output.write_bytes(bytes(out))

    size = output.stat().st_size
    total_w = sum(n for _, _, _, n in TENSORS)
    print(f"wrote {output} ({size:,} bytes; {len(TENSORS)} tensors, "
          f"{total_w:,} weight bytes, all zeros)")


def _find_llama_bench(explicit: str | None) -> str | None:
    """Locate the llama-bench binary: flag, $LLAMA_BENCH, PATH, known builds."""
    if explicit:
        return explicit
    env = os.environ.get("LLAMA_BENCH")
    if env:
        return env
    found = shutil.which("llama-bench")
    if found:
        return found
    for cand in (Path.home() / "Documents/llama.cpp/build/bin/llama-bench",
                 Path("/usr/src/llama.cpp/build/bin/llama-bench")):
        if cand.is_file():
            return str(cand)
    return None


def _avg_ts_values(text: str) -> list[float] | None:
    """Every ``avg_ts`` in llama-bench JSON output, or None if unparseable."""
    try:
        results = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(results, list):
        return None
    vals = [r["avg_ts"] for r in results
            if isinstance(r, dict) and isinstance(r.get("avg_ts"), (int, float))]
    return vals or None


def run_bench(llama_bench: str, model: Path, pp: int, tg: int, reps: int):
    """Run llama-bench against ``model`` (JSON output); return (exit code, score).

    ``score`` is ``(mean avg_ts, count)`` or None when the output cannot be
    parsed. llama-bench's JSON goes to stdout (captured, echoed, and scored);
    its log messages go to stderr and stream through untouched.
    """
    # First, list available devices to ensure GPU/CPU is detected properly
    print("checking available devices...")
    sys.stdout.flush()
    try:
        devices_proc = subprocess.run(
            [llama_bench, "--list-devices"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        if devices_proc.returncode == 0 and devices_proc.stdout:
            print(devices_proc.stdout, end="")
    except OSError as exc:
        print(f"warning: failed to run llama-bench --list-devices: {exc}", file=sys.stderr)

    cmd = [llama_bench, "-m", str(model), "-p", str(pp), "-n", str(tg),
           "-r", str(reps), "-o", "json"]
    print(f"running: {' '.join(cmd)}")
    # Flush our own buffered stdout so it lands before llama-bench's output
    # (otherwise the pipe reorders them when stdout is not a tty).
    sys.stdout.flush()
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
    except OSError as exc:
        print(f"error: failed to run llama-bench: {exc}", file=sys.stderr)
        return 1, None
    out = proc.stdout or ""
    if out:
        print(out, end="" if out.endswith("\n") else "\n")
    sys.stdout.flush()
    vals = _avg_ts_values(out)
    score = (sum(vals) / len(vals), len(vals)) if vals else None
    return proc.returncode, score


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-o", "--output", default="/tmp/tiny-llm-dummy.IQ4_XS.gguf",
        help="output GGUF path (default: %(default)s)",
    )
    parser.add_argument(
        "--llama-bench", metavar="PATH", default=None,
        help="llama-bench binary (default: $LLAMA_BENCH, then PATH, then known "
             "llama.cpp build dirs)",
    )
    parser.add_argument(
        "-p", "--pp", type=int, default=128,
        help="prompt-processing batch size passed to llama-bench -p "
             "(default: %(default)s)",
    )
    parser.add_argument(
        "-n", "--tg", type=int, default=32,
        help="token-generation count passed to llama-bench -n (default: "
             "%(default)s)",
    )
    parser.add_argument(
        "-r", "--reps", type=int, default=1,
        help="repetitions passed to llama-bench -r (default: %(default)s)",
    )
    parser.add_argument(
        "--no-bench", action="store_true",
        help="only generate the dummy; do not run llama-bench (and keep it)",
    )
    parser.add_argument(
        "--keep", action="store_true",
        help="keep the dummy file after benchmarking instead of deleting it",
    )
    args = parser.parse_args(argv)

    output = Path(args.output)
    try:
        build(output)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.no_bench:
        return 0

    llama_bench = _find_llama_bench(args.llama_bench)
    if llama_bench is None:
        print("error: llama-bench not found; pass --llama-bench PATH, set "
              "$LLAMA_BENCH, or use --no-bench to only generate the model.",
              file=sys.stderr)
        if not args.keep:
            output.unlink(missing_ok=True)
        return 1

    rc, score = run_bench(llama_bench, output, args.pp, args.tg, args.reps)

    if not args.keep:
        try:
            output.unlink()
            print(f"removed {output}")
        except OSError as exc:
            print(f"warning: could not remove {output}: {exc}", file=sys.stderr)

    if score is not None:
        avg, count = score
        print(f"score (average of {count} avg_ts values):")
        print(f"{avg:.2f}")

    return rc if rc else 0


if __name__ == "__main__":
    raise SystemExit(main())