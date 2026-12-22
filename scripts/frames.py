"""Read-only gfxinfo sampling. Android's own jank count handles variable refresh rates."""

import argparse
import json
import math
import re
import subprocess
import time


def parse(raw):
    def number(pattern):
        found = re.findall(pattern, raw, re.MULTILINE)
        if len(found) != 1:
            raise ValueError(f"Expected one process and one {pattern} counter")
        return int(found[0])

    hist = re.search(r"^HISTOGRAM: (.*)", raw, re.MULTILINE)
    return (
        number(r"^Stats since: (\d+)"),
        number(r"^Total frames rendered: (\d+)"),
        number(r"^Janky frames: (\d+)"),
        {int(k): int(v) for k, v in re.findall(r"(\d+)ms=(\d+)", hist[1])}
        if hist
        else {},
    )


def delta(start, end):
    n, j = end[1] - start[1], end[2] - start[2]
    if (
        start[0] != end[0]
        or n <= 0
        or not 0 <= j <= n
        or start[3].keys() != end[3].keys()
    ):
        raise ValueError("Counters reset or no frames rendered")
    hist = {k: end[3][k] - v for k, v in start[3].items()}
    if any(v < 0 for v in hist.values()):
        raise ValueError("Histogram reset")
    result = {
        "frames": n,
        "janky": j,
        "jank_percent": round(100 * j / n, 2),
        "low_sample": n < 300,
    }
    if sum(hist.values()) == n:
        for p in [50, 95, 99]:
            rank = math.ceil(n * p / 100)
            for ms, count in sorted(hist.items()):
                rank -= count
                if rank <= 0:
                    result[f"p{p}_bucket_ms"] = ms
                    break
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("serial")
    parser.add_argument("package", nargs="?", default="com.android.settings")
    parser.add_argument("--seconds", type=int, default=60)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_.]+", args.package) or args.seconds <= 0:
        parser.error("Invalid app or duration")

    def shell(*cmd):
        return subprocess.check_output(
            ["adb", "-s", args.serial, "shell", *cmd], text=True
        ).strip()

    def sample():
        return parse(shell("dumpsys", "gfxinfo", args.package))

    meta = {
        "build": shell("getprop", "ro.build.fingerprint"),
        "package": args.package,
        "seconds": args.seconds,
    }
    for key in (
        "window_animation_scale",
        "transition_animation_scale",
        "animator_duration_scale",
    ):
        meta[key] = shell("settings", "get", "global", key)
    meta["peak_hz"] = shell("settings", "get", "system", "peak_refresh_rate")
    start = sample()
    time.sleep(args.seconds)
    print(json.dumps(meta | delta(start, sample()), indent=2))


if __name__ == "__main__":
    main()
