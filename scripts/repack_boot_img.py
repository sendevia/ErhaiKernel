#!/usr/bin/env python3
"""Repack an Android GKI v3/v4 boot.img with a replacement ARM64 kernel Image.

Preserves header metadata (os_version, cmdline, header_version), preserves
ramdisk presence/absence verbatim (never injecting an unwanted empty cpio into
GKI v4 boot.img), matches the original kernel compression format (raw, gzip,
or lz4 legacy), clears v4 boot signature / stale AVB tail, and performs a
round-trip decompression verification against the replacement kernel Image.
"""

from __future__ import annotations

import argparse
import gzip
import shutil
import struct
import subprocess
import sys
from pathlib import Path

BOOT_MAGIC = b"ANDROID!"
PAGE_SIZE = 4096
ARM64_MAGIC = b"ARM\x64"
ARM64_MAGIC_OFFSET = 0x38
GZIP_MAGIC = b"\x1f\x8b"
LZ4_LEGACY_MAGIC = b"\x02\x21\x4c\x18"
CMDLINE_LEN = 1536

# Header layout (v3):
#   0..8     magic[8]
#   8..12    kernel_size (uint32)
#   12..16   ramdisk_size (uint32)
#   16..20   os_version (uint32)
#   20..24   header_size (uint32)
#   24..40   reserved[4] (16 bytes)
#   40..44   header_version (uint32)
#   44..1580 cmdline[1536]
# Header layout (v4) adds:
#   1580..1584 signature_size (uint32)
V3_HEADER_FMT = "<8sIIII16sI1536s"
V3_HEADER_SIZE = struct.calcsize(V3_HEADER_FMT)
V4_SIGNATURE_OFFSET = V3_HEADER_SIZE
V4_HEADER_SIZE = V3_HEADER_SIZE + 4


def align_up(value: int, alignment: int = PAGE_SIZE) -> int:
    return (value + alignment - 1) // alignment * alignment


def detect_compression(kernel_bytes: bytes) -> str:
    if (
        len(kernel_bytes) >= ARM64_MAGIC_OFFSET + 4
        and kernel_bytes[ARM64_MAGIC_OFFSET : ARM64_MAGIC_OFFSET + 4] == ARM64_MAGIC
    ):
        return "raw"
    if kernel_bytes.startswith(GZIP_MAGIC):
        return "gzip"
    if kernel_bytes.startswith(LZ4_LEGACY_MAGIC):
        return "lz4"
    raise RuntimeError(
        f"Unsupported or unrecognized kernel format in boot image "
        f"(first 8 bytes: {kernel_bytes[:8].hex()})"
    )


def _run_lz4(args: list[str], data: bytes) -> bytes:
    lz4_bin = shutil.which("lz4")
    if lz4_bin is None:
        raise RuntimeError("lz4 binary not found in PATH (required for lz4-compressed kernel)")
    proc = subprocess.run(
        [lz4_bin, *args],
        input=data,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"lz4 {' '.join(args)} failed (exit {proc.returncode}): {stderr}")
    return proc.stdout


def compress_kernel(raw_kernel: bytes, fmt: str) -> bytes:
    if fmt == "raw":
        return raw_kernel
    if fmt == "gzip":
        return gzip.compress(raw_kernel, compresslevel=9, mtime=0)
    if fmt == "lz4":
        return _run_lz4(["-l", "-12", "-c", "-"], raw_kernel)
    raise RuntimeError(f"Unsupported compression format: {fmt}")


def decompress_kernel(stored_kernel: bytes, fmt: str) -> bytes:
    if fmt == "raw":
        return stored_kernel
    if fmt == "gzip":
        return gzip.decompress(stored_kernel)
    if fmt == "lz4":
        return _run_lz4(["-d", "-c", "-"], stored_kernel)
    raise RuntimeError(f"Unsupported compression format: {fmt}")


def parse_boot_header(data: bytes) -> tuple[int, int, int, int, bytes, int, bytes, int]:
    """Parse Android boot image header v3/v4."""
    if len(data) < PAGE_SIZE:
        raise RuntimeError(f"Boot image too small ({len(data)} bytes < {PAGE_SIZE})")

    magic, kernel_size, ramdisk_size, os_version, header_size, reserved, header_version, cmdline = (
        struct.unpack_from(V3_HEADER_FMT, data, 0)
    )
    if magic != BOOT_MAGIC:
        raise RuntimeError(f"Invalid boot image magic: {magic!r} (expected {BOOT_MAGIC!r})")
    if header_version not in (3, 4):
        raise RuntimeError(
            f"Unsupported boot header version {header_version} (only v3/v4 are supported)"
        )
    if header_version == 4:
        signature_size = struct.unpack_from("<I", data, V4_SIGNATURE_OFFSET)[0]
    else:
        signature_size = 0
    return (
        kernel_size,
        ramdisk_size,
        os_version,
        header_size,
        reserved,
        header_version,
        cmdline,
        signature_size,
    )


def repack_boot_image(boot_path: Path, kernel_path: Path, output_path: Path) -> None:
    if not boot_path.is_file():
        raise RuntimeError(f"Stock boot image not found: {boot_path}")
    if not kernel_path.is_file():
        raise RuntimeError(f"Replacement kernel Image not found: {kernel_path}")

    stock = boot_path.read_bytes()
    new_raw_kernel = kernel_path.read_bytes()

    if (
        len(new_raw_kernel) < ARM64_MAGIC_OFFSET + 4
        or new_raw_kernel[ARM64_MAGIC_OFFSET : ARM64_MAGIC_OFFSET + 4] != ARM64_MAGIC
    ):
        raise RuntimeError(f"Replacement kernel is not a valid ARM64 Image: {kernel_path}")

    (
        old_kernel_size,
        ramdisk_size,
        os_version,
        header_size,
        reserved,
        header_version,
        cmdline,
        old_signature_size,
    ) = parse_boot_header(stock)

    kernel_offset = PAGE_SIZE
    kernel_end = kernel_offset + old_kernel_size
    if kernel_end > len(stock):
        raise RuntimeError(
            f"Truncated stock boot image: kernel ends at {kernel_end}, file size is {len(stock)}"
        )

    old_kernel = stock[kernel_offset:kernel_end]
    comp_fmt = detect_compression(old_kernel)

    ramdisk_offset = kernel_offset + align_up(old_kernel_size)
    ramdisk_end = ramdisk_offset + ramdisk_size
    if ramdisk_end > len(stock):
        raise RuntimeError(
            f"Truncated stock boot image: ramdisk ends at {ramdisk_end}, file size is {len(stock)}"
        )
    ramdisk_bytes = stock[ramdisk_offset:ramdisk_end]

    packed_kernel = compress_kernel(new_raw_kernel, comp_fmt)

    header_page = bytearray(PAGE_SIZE)
    struct.pack_into(
        V3_HEADER_FMT,
        header_page,
        0,
        BOOT_MAGIC,
        len(packed_kernel),
        ramdisk_size,
        os_version,
        header_size,
        reserved,
        header_version,
        cmdline,
    )
    if header_version == 4:
        # Clear boot signature size since kernel content changed (drops stale AVB tail).
        struct.pack_into("<I", header_page, V4_SIGNATURE_OFFSET, 0)

    out_buf = bytearray()
    out_buf.extend(header_page)
    out_buf.extend(packed_kernel)
    out_buf.extend(b"\x00" * (align_up(len(packed_kernel)) - len(packed_kernel)))
    if ramdisk_size > 0:
        out_buf.extend(ramdisk_bytes)
        out_buf.extend(b"\x00" * (align_up(ramdisk_size) - ramdisk_size))

    repacked = bytes(out_buf)

    # Round-trip verification
    (
        chk_ksize,
        chk_rsize,
        chk_osver,
        _,
        _,
        chk_hver,
        chk_cmdline,
        chk_sigsize,
    ) = parse_boot_header(repacked)
    assert chk_hver == header_version, "Header version mismatch after repack"
    assert chk_osver == os_version, "os_version mismatch after repack"
    assert chk_cmdline == cmdline, "cmdline mismatch after repack"
    assert chk_rsize == ramdisk_size, "ramdisk_size mismatch after repack"
    assert chk_sigsize == 0, "signature_size was not cleared to 0"

    chk_kernel_stored = repacked[PAGE_SIZE : PAGE_SIZE + chk_ksize]
    chk_fmt = detect_compression(chk_kernel_stored)
    assert chk_fmt == comp_fmt, f"Compression mismatch after repack: {chk_fmt} != {comp_fmt}"
    chk_kernel_raw = decompress_kernel(chk_kernel_stored, chk_fmt)
    if chk_kernel_raw != new_raw_kernel:
        raise RuntimeError("Round-trip verification failed: repacked kernel differs from input Image")

    if len(repacked) > len(stock):
        print(
            f"WARNING: repacked image ({len(repacked)} B) is larger than stock file "
            f"({len(stock)} B); ensure it fits the target boot partition.",
            file=sys.stderr,
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(repacked)
    print(
        f"[+] Repacked {output_path} (v{header_version}, fmt={comp_fmt}, "
        f"kernel={len(new_raw_kernel)}->{len(packed_kernel)} B, "
        f"ramdisk={ramdisk_size} B, cleared_sig={old_signature_size} B, "
        f"total={len(repacked)} B)"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Repack an Android GKI v3/v4 boot.img with a new ARM64 kernel Image."
    )
    parser.add_argument("--boot", type=Path, required=True, help="Stock boot.img path.")
    parser.add_argument("--kernel", type=Path, required=True, help="New ARM64 Image path.")
    parser.add_argument("--output", type=Path, required=True, help="Output boot.img path.")
    args = parser.parse_args()
    repack_boot_image(args.boot, args.kernel, args.output)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
