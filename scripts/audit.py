"""Offline structural checks. Never execute programs from a guest filesystem."""

import hashlib
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "local"
STOCK = LOCAL / "tree"
OUT = ROOT / "out"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def resources(apk):
    output = subprocess.check_output(
        [LOCAL / "aapt2", "dump", "resources", apk], text=True
    )
    return dict(re.findall(r"resource 0x[0-9a-f]+ (\w+/\w+)\n\s+\(\) ([^\n]+)", output))


def budget(layout):
    limit = int(re.search(r"Name: main_b\s+Maximum size: (\d+)", layout)[1])
    sizes = {}
    for name, extents in re.findall(
        r"Name: (\w+)_b\s+Group: main_b(.*?)(?=  Name: |$)", layout, re.DOTALL
    ):
        ranges = re.findall(r"(\d+) \.\. (\d+) linear super", extents)
        if not ranges:
            raise ValueError("Missing extents for " + name)
        sizes[name] = 512 * sum(int(b) - int(a) + 1 for a, b in ranges)
    return limit - sum(sizes.values()) + sizes["system"]


def check_stock():
    hashes = json.loads((ROOT / "stock-lock.json").read_text())
    for name, expected in hashes.items():
        if digest(LOCAL / name) != expected:
            raise ValueError("Stock mismatch: " + name)
    overlay = resources(OUT / "PadGoDisplayOverlay.apk")
    source = resources(
        STOCK
        / "my_product/overlay/android_framework_res_overlay.display.product.23973.apk"
    )
    if len(overlay) != 5 or not overlay.items() <= source.items():
        raise ValueError("Overlay differs from stock")
    return overlay


def probe(system, ext, overlay):
    tree = ET.parse(STOCK / "vendor/etc/vintf/manifest.xml")
    level = tree.getroot().attrib["target-level"]
    ndk = ET.parse(STOCK / "vendor/etc/vintf/compatibility_matrix.xml").findtext(
        "vendor-ndk/version"
    )
    policy = (STOCK / "vendor/etc/selinux/plat_sepolicy_vers.txt").read_text().strip()
    names = resources(system / "framework/framework-res.apk")
    return {
        "framework_matrix_" + level: (
            system / f"etc/vintf/compatibility_matrix.{level}.xml"
        ).is_file(),
        "sepolicy_mapping_" + policy: (
            system / f"etc/selinux/mapping/{policy}.cil"
        ).is_file(),
        "vndk_" + ndk + "_apex": any(
            list((d / "apex").glob("com.android.vndk.v" + ndk + ".*apex"))
            for d in (system, ext)
        ),
        "missing_framework_defaults": sorted(overlay.keys() - names.keys()),
        "oplus_brightness_xml": (
            ext / "etc/display_brightness_config_default.xml"
        ).is_file(),
    }


def compare_hal_formats(stock, matrix):
    # Screen names and formats only. Vendor extensions and OEM matrices need separate resolution.
    def hal_formats(doc):
        return {
            (h.findtext("name"), h.get("format", "hidl"))
            for h in doc.findall("hal")
            if h.findtext("name").startswith("android.hardware.")
        }

    return sorted(f"{n} ({f})" for n, f in hal_formats(stock) - hal_formats(matrix))


def main():
    from scripts.compat import screen
    from scripts.upstream import SRC, check

    upstream = check()
    overlay = check_stock()
    vendor = ET.parse(STOCK / "vendor/etc/vintf/manifest.xml")
    level = int(vendor.getroot().attrib["target-level"])
    report = {
        "upstream": upstream,
        "stock": probe(STOCK / "system/system", STOCK / "system_ext", overlay),
        "stock_fcm": level,
        "compatibility_screen": screen(),
        "stock_fcm_in_upstream_defaults": level in upstream["matrix_levels"],
        "main_vendor_hal_formats_absent_from_matrix7": compare_hal_formats(
            vendor, ET.parse(SRC / "matrix7")
        ),
        "theoretical_system_ceiling": budget((LOCAL / "stock/layout.txt").read_text()),
        "rom_compiled": False,
        "hardware_tested": False,
    }
    result = json.dumps(report, indent=2) + "\n"
    (OUT / "audit.json").write_text(result)
    print(result)


if __name__ == "__main__":
    main()
