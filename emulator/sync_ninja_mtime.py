#!/usr/bin/env python3
"""Preserve Ninja incremental cache validity across tar-based CI restores.

Two subcommands:
  clamp-sources <root>   Set mtime of all files/symlinks outside out/ and .repo/
                         to 2020-01-01 UTC so freshly synced sources never look
                         newer than restored build outputs (eliminating `tar -m`).
  sync-deps <root> <deps_path>
                         Re-align sub-second GNU tar truncation inside Ninja's
                         binary `.ninja_deps` (v4): when a restored output file's
                         mtime_ns trails the recorded deps mtime by <1s, update
                         the record to match the exact on-disk mtime_ns. Genuine
                         staleness (>=1s mismatch) is left untouched.
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
import time
from pathlib import Path

SOURCE_EPOCH = 1577836800  # 2020-01-01T00:00:00Z
DEPS_SIGNATURE = b"# ninjadeps\n"
DEPS_VERSION = 4
DEPS_RECORD_BIT = 0x80000000
ONE_SECOND_NS = 1_000_000_000


def clamp_sources(root: Path, *, epoch: int = SOURCE_EPOCH, skip_dirs: tuple[str, ...] = ("out", ".repo")) -> int:
    """Reset mtime of source files, symlinks, and directories under root, skipping skip_dirs.

    Directories must also be clamped because Soong phony edges (such as
    clangToolchainDepsPhonyForLdRules) can reference prebuilt directories whose
    fresh checkout mtime would otherwise invalidate tens of thousands of cached
    link and compile outputs.
    """
    skip = set(skip_dirs)
    touched = 0
    failed = 0
    sample_errors: list[str] = []
    ts_ns = epoch * ONE_SECOND_NS
    dirs_to_clamp: list[Path] = []
    stack: list[Path] = []

    def _utime(path: str | Path) -> None:
        nonlocal touched, failed
        try:
            os.utime(path, ns=(ts_ns, ts_ns), follow_symlinks=False)
            touched += 1
        except (FileNotFoundError, PermissionError, NotImplementedError, OSError) as exc:
            failed += 1
            if len(sample_errors) < 10:
                sample_errors.append(f"{path}: {exc}")

    with os.scandir(root) as it:
        for entry in it:
            if entry.name in skip:
                continue
            if entry.is_dir(follow_symlinks=False):
                p = Path(entry.path)
                stack.append(p)
                dirs_to_clamp.append(p)
            else:
                _utime(entry.path)

    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        p = Path(entry.path)
                        stack.append(p)
                        dirs_to_clamp.append(p)
                    else:
                        _utime(entry.path)
        except (FileNotFoundError, PermissionError, NotADirectoryError) as exc:
            failed += 1
            if len(sample_errors) < 10:
                sample_errors.append(f"{cur}: {exc}")

    # Clamp directories post-order so no child updates disturb parent mtimes.
    for d in reversed(dirs_to_clamp):
        _utime(d)

    if failed:
        print(f"WARNING: clamp_sources failed on {failed} path(s): {sample_errors}", file=sys.stderr)
    return touched


def sync_ninja_deps(root: Path, deps_path: Path) -> tuple[int, int]:
    """Patch sub-second (<1s) GNU tar truncation in a Ninja v4 .ninja_deps file.

    Returns (patched_count, total_deps_records).
    """
    if not deps_path.exists():
        return (0, 0)
    raw = bytearray(deps_path.read_bytes())
    if len(raw) < 16 or raw[:12] != DEPS_SIGNATURE:
        raise ValueError(f"Unsupported .ninja_deps signature in {deps_path}")
    version = struct.unpack_from("<I", raw, 12)[0]
    if version != DEPS_VERSION:
        raise ValueError(f"Unsupported .ninja_deps version {version} in {deps_path}")

    paths: list[str] = []
    patched = 0
    total = 0
    pos = 16
    end = len(raw)
    while pos + 4 <= end:
        size_word = struct.unpack_from("<I", raw, pos)[0]
        is_deps = bool(size_word & DEPS_RECORD_BIT)
        rec_len = size_word & 0x7FFFFFFF
        rec_start = pos + 4
        rec_end = rec_start + rec_len
        if rec_end > end:
            break
        if is_deps:
            total += 1
            if rec_len >= 12:
                out_id, mtime_lo, mtime_hi = struct.unpack_from("<III", raw, rec_start)
                if out_id < len(paths):
                    deps_mtime = mtime_lo | (mtime_hi << 32)
                    out_file = root / paths[out_id]
                    try:
                        actual_ns = os.lstat(out_file).st_mtime_ns
                    except OSError:
                        actual_ns = -1
                    if actual_ns >= 0 and 0 < (deps_mtime - actual_ns) < ONE_SECOND_NS:
                        struct.pack_into(
                            "<II",
                            raw,
                            rec_start + 4,
                            actual_ns & 0xFFFFFFFF,
                            (actual_ns >> 32) & 0xFFFFFFFF,
                        )
                        patched += 1
        else:
            if rec_len >= 4:
                path_bytes = bytes(raw[rec_start : rec_end - 4]).rstrip(b"\x00")
                paths.append(path_bytes.decode("utf-8", errors="surrogateescape"))
        pos = rec_end

    if patched > 0:
        tmp_path = deps_path.with_suffix(deps_path.suffix + ".tmp")
        tmp_path.write_bytes(raw)
        tmp_path.replace(deps_path)
    return (patched, total)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Preserve Ninja mtime consistency across tar restores")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_clamp = sub.add_parser("clamp-sources")
    p_clamp.add_argument("root", type=Path)
    p_clamp.add_argument("--epoch", type=int, default=SOURCE_EPOCH)

    p_deps = sub.add_parser("sync-deps")
    p_deps.add_argument("root", type=Path)
    p_deps.add_argument("deps_path", type=Path)

    args = parser.parse_args(argv)
    if args.cmd == "clamp-sources":
        t0 = time.monotonic()
        count = clamp_sources(args.root, epoch=args.epoch)
        print(f"Clamped {count} source path(s) (files/symlinks/dirs) to epoch {args.epoch} in {time.monotonic() - t0:.1f}s.")
        return 0
    if args.cmd == "sync-deps":
        patched, total = sync_ninja_deps(args.root, args.deps_path)
        print(f"Synced {patched} of {total} .ninja_deps record(s) in {args.deps_path}.")
        return 0
    raise SystemExit(f"unknown command: {args.cmd}")


if __name__ == "__main__":
    raise SystemExit(main())
