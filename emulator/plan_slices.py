#!/usr/bin/env python3
"""Select real, disjoint Ninja targets for Mercury-style parallel CI slices.

Reads target lines from `ninja -f out/combined-*.ninja -t targets` (or a saved
file) and assigns matching existing targets into four coarse buckets so
parallel runners warm disjoint subtrees against a shared GHCR base checkpoint:

  apexes    - Mainline APEXes and heavy Cronet/XLA/Room dependencies
  framework - framework, services, SystemUI, telephony
  native    - ART, bionic, ANGLE, media/gui C++/Rust libraries
  apps      - Settings, Pixel/GMS packages, remaining apps

Targets are NEVER invented: only targets present in the input graph are emitted.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SLICE_ORDER = ("apexes", "native", "framework", "apps")

# Prefix rules checked in priority order so each target belongs to at most one slice.
# Matches both Soong target paths (`//dir:mod`) and installed module phony names.
SLICE_EXACT: dict[str, str] = {
    "framework-minus-apex": "framework",
    "framework": "framework",
    "services": "framework",
    "SystemUI": "framework",
    "telephony-common": "framework",
    "wifi-service": "framework",
    "Settings": "apps",
    "Launcher3": "apps",
    "DocumentsUIGoogle": "apps",
    "libart": "native",
    "libc": "native",
    "libcrypto": "native",
    "libgui": "native",
    "libskia": "native",
    "libvulkan": "native",
    "surfaceflinger": "native",
    "com.android.art": "apexes",
    "com.android.conscrypt": "apexes",
    "com.android.connectivity": "apexes",
    "com.android.extservices": "apexes",
    "com.android.media": "apexes",
    "com.android.media.swcodec": "apexes",
    "com.android.os.statsd": "apexes",
    "com.android.permission": "apexes",
    "com.android.runtime": "apexes",
    "com.android.tethering": "apexes",
    "com.android.wifi": "apexes",
}

# Balanced against the measured 45k-compile histogram from run 51722903921:
#   apexes    ~10.6k (cronet 1.8k, boringssl 7.0k, openthread 0.9k, grpc 0.9k + APEXes)
#   native    ~11.5k (bionic 4.5k, skia 2.0k, av 1.7k, native 1.3k, llvm 1.1k, angle 0.8k + art)
#   framework ~12.7k (perfetto 8.3k, frameworks/base 4.4k + opt)
#   apps      ~ 8.6k (abseil-cpp 3.9k, rust crates 2.6k, protobuf 1.2k, icu 0.9k + apps)
SLICE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("MODULES-IN-packages-modules-", "apexes"),
    ("MODULES-IN-external-cronet", "apexes"),
    ("MODULES-IN-external-tensorflow", "apexes"),
    ("MODULES-IN-external-boringssl", "apexes"),
    ("MODULES-IN-external-openthread", "apexes"),
    ("MODULES-IN-external-grpc-grpc", "apexes"),
    ("MODULES-IN-frameworks-base", "framework"),
    ("MODULES-IN-frameworks-opt-", "framework"),
    ("MODULES-IN-external-perfetto", "framework"),
    ("MODULES-IN-frameworks-av", "native"),
    ("MODULES-IN-frameworks-native", "native"),
    ("MODULES-IN-bionic", "native"),
    ("MODULES-IN-art", "native"),
    ("MODULES-IN-external-angle", "native"),
    ("MODULES-IN-external-skia", "native"),
    ("MODULES-IN-external-llvm", "native"),
    ("MODULES-IN-packages-apps-", "apps"),
    ("MODULES-IN-vendor-pixel-", "apps"),
    ("MODULES-IN-external-abseil-cpp", "apps"),
    ("MODULES-IN-external-rust-android-crates-io", "apps"),
    ("MODULES-IN-external-protobuf", "apps"),
    ("MODULES-IN-external-icu", "apps"),
)


def parse_target_names(lines: list[str]) -> set[str]:
    """Extract target names from `ninja -t targets` lines (`name: rule`)."""
    names: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        name = stripped.split(":", 1)[0].strip()
        if name and not name.startswith("/"):
            names.add(name)
    return names


def classify_target(name: str) -> str | None:
    if name in SLICE_EXACT:
        return SLICE_EXACT[name]
    for prefix, bucket in SLICE_PREFIXES:
        if name.startswith(prefix):
            return bucket
    return None


def plan_slices(target_names: set[str], *, max_per_slice: int = 8) -> dict[str, list[str]]:
    buckets: dict[str, list[str]] = {s: [] for s in SLICE_ORDER}
    # Prefer exact high-value targets first, then MODULES-IN-* aggregates.
    for name in sorted(target_names, key=lambda n: (n.startswith("MODULES-IN-"), n)):
        bucket = classify_target(name)
        if bucket is None:
            continue
        if len(buckets[bucket]) < max_per_slice:
            buckets[bucket].append(name)
    return {k: v for k, v in buckets.items() if v}


def to_github_matrix(plan: dict[str, list[str]]) -> dict[str, list[dict[str, str]]]:
    return {
        "include": [
            {"name": name, "targets": " ".join(targets)}
            for name, targets in plan.items()
            if targets
        ]
    }


def merge_ninja_logs(base_path: Path, slice_paths: list[Path]) -> int:
    """Merge Ninja .ninja_log files into base_path, preserving header and order.

    Ninja reads .ninja_log sequentially (later records override earlier ones).
    We preserve all existing base records, skip slice headers that match the
    format version, and append unseen lines so parallel slice outputs remain
    recognized as up-to-date without clobbering one another.

    Returns the number of new records appended.
    """
    header = ""
    seen: set[str] = set()
    lines: list[str] = []

    if base_path.exists():
        raw_base = base_path.read_text().splitlines()
        if raw_base and raw_base[0].startswith("# ninja log"):
            header = raw_base[0]
            raw_base = raw_base[1:]
        for line in raw_base:
            if not line or line.startswith("#"):
                continue
            if line not in seen:
                seen.add(line)
                lines.append(line)

    appended = 0
    for sp in slice_paths:
        if not sp.exists():
            continue
        raw = sp.read_text().splitlines()
        if raw and raw[0].startswith("# ninja log"):
            if not header:
                header = raw[0]
            elif raw[0] != header:
                raise ValueError(
                    f"Incompatible ninja log header in {sp}: {raw[0]!r} != {header!r}"
                )
            raw = raw[1:]
        for line in raw:
            if not line or line.startswith("#"):
                continue
            if line not in seen:
                seen.add(line)
                lines.append(line)
                appended += 1

    if appended > 0 or (header and not base_path.exists()):
        out_lines = ([header] if header else []) + lines
        tmp_path = base_path.with_suffix(base_path.suffix + ".tmp")
        tmp_path.write_text("\n".join(out_lines) + "\n")
        tmp_path.replace(base_path)
    return appended


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan disjoint Ninja slices for CI")
    parser.add_argument(
        "targets_file",
        nargs="?",
        type=Path,
        help="Output of `ninja -t targets` (reads stdin if omitted)",
    )
    parser.add_argument(
        "--slice",
        choices=SLICE_ORDER,
        help="Print space-separated targets for a single slice",
    )
    parser.add_argument(
        "--matrix",
        action="store_true",
        help="Emit GitHub Actions matrix JSON",
    )
    parser.add_argument(
        "--merge-ninja-logs",
        nargs="+",
        type=Path,
        metavar=("BASE_LOG", "SLICE_LOG"),
        help="Merge one or more slice .ninja_log files into BASE_LOG",
    )
    parser.add_argument("--max-per-slice", type=int, default=8)
    args = parser.parse_args(argv)

    if args.merge_ninja_logs:
        base_log = args.merge_ninja_logs[0]
        slice_logs = args.merge_ninja_logs[1:]
        added = merge_ninja_logs(base_log, slice_logs)
        print(f"Merged {added} new .ninja_log record(s) into {base_log}.")
        return 0

    if args.targets_file is not None:
        raw = args.targets_file.read_text().splitlines()
    else:
        raw = sys.stdin.read().splitlines()

    plan = plan_slices(parse_target_names(raw), max_per_slice=args.max_per_slice)
    if args.slice:
        print(" ".join(plan.get(args.slice, [])))
        return 0
    if args.matrix:
        print(json.dumps(to_github_matrix(plan)))
        return 0
    print(json.dumps(plan, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
