"""Offline screening of the Pad Go's stock vendor and kernel. No device access."""

import base64
import gzip
import hashlib
import re
import subprocess
import urllib.request
import xml.etree.ElementTree as ET

from .upstream import ROOT, SRC

BT = "android.hardware.bluetooth.audio"


def config(text):
    values = {}
    for line in text.splitlines():
        if line.startswith("CONFIG_"):
            key, value = line.split("=", 1)
            values[key] = value
        elif disabled := re.fullmatch(r"# (CONFIG_\w+) is not set", line):
            values[disabled[1]] = "n"
    return values


def kernel_check(text, base, conditional):
    actual = config(text)
    release = re.search(r"Linux/arm64 (5\.10\.\d+)", text)[1]
    xml = ET.fromstring("<root>" + conditional + "</root>")
    minimum = xml.find("kernel").get("minlts")
    rules = list(config(base).items())

    def group_rules(group):
        return [
            (node.findtext("key"), node.findtext("value"))
            for node in group.findall("config")
        ]

    for group in xml.findall("group"):
        if all(
            actual.get(k, "n") == v for k, v in group_rules(group.find("conditions"))
        ):
            rules.extend(group_rules(group))
    return {
        "kernel": release,
        "minimum": minimum,
        "minimum_met": tuple(map(int, release.split(".")))
        >= tuple(map(int, minimum.split("."))),
        "checks": len(rules),
        "differences": [
            f"{k} expected {v}, found {actual.get(k, 'n')}"
            for k, v in rules
            if actual.get(k, "n") != v
        ],
    }


def accepts(version, spec):
    start, sep, end = spec.partition("-")
    major, minor = map(int, start.split("."))
    vmaj, vmin = map(int, version.split("."))
    return vmaj == major and minor <= vmin <= (int(end) if sep else minor)


def hidl_versions(documents):
    result = {}
    for doc in documents:
        for hal in doc.findall("hal"):
            name = hal.findtext("name")
            if hal.get("format", "hidl") != "hidl" or not name.startswith(
                "android.hardware."
            ):
                continue
            versions = result.setdefault(name, set())
            versions.update(v.text for v in hal.findall("version"))
            for fq in hal.findall("fqname"):
                if match := re.match(r"@(\d+\.\d+)::", fq.text):
                    versions.add(match[1])
    return result


def gaps(offered, matrix):
    listed = hidl_versions([matrix])
    return {
        name: sorted(versions)
        for name, versions in sorted(offered.items())
        if not any(accepts(v, s) for v in versions for s in listed.get(name, ()))
    }


def screen():
    tree = ROOT / "local/tree"
    vintf = tree / "vendor/etc/vintf"
    paths = [
        vintf / "manifest.xml",
        *sorted((vintf / "manifest").glob("*.xml")),
        *sorted((tree / "odm/etc/vintf/manifest").glob("*.xml")),
    ]
    docs = [ET.parse(p) for p in paths]
    kernel = gzip.decompress((ROOT / "local/stock/analysis/boot/kernel").read_bytes())
    start = kernel.index(b"IKCFG_ST") + 8
    text = gzip.decompress(kernel[start : kernel.index(b"IKCFG_ED", start)]).decode()
    offered = hidl_versions(docs)
    report = {
        "common_manifest_files": len(docs),
        "kernel_target_level": docs[0].find("kernel").get("target-level"),
    }
    for level, branch in [(6, "s"), (7, "t")]:
        matrix = ET.parse(SRC / f"matrix{level}")
        report[f"level_{level}"] = {
            "hidl_names_without_version_overlap": gaps(offered, matrix),
            "kernel_profile": kernel_check(
                text,
                (SRC / f"{branch}_base").read_text(),
                (SRC / f"{branch}_conditions").read_text(),
            ),
        }
    manager = (SRC / "bt_manager").read_text()
    bp = (SRC / "bt_build").read_text()
    service = (
        tree / "vendor/bin/hw/android.hardware.audio.service.mediatek"
    ).read_bytes()
    report["bluetooth"] = {
        "stock_hidl": sorted(offered[BT]),
        "stock_factory_symbol_string": b"android.hardware.bluetooth.audio@2.1::IBluetoothAudioProvidersFactory"
        in service,
        "pixelos_hidl_fallback": "listManifestByInterface(kFullyQualifiedInterfaceName_2_1"
        in manager
        and "hal_version_ = BluetoothAudioHalVersion::VERSION_2_1" in manager,
        "pixelos_hidl_a2dp_sources": "hidl/a2dp_encoding_hidl.cc" in bp
        and "android.hardware.bluetooth.audio@2.1" in bp,
        "stock_a2dp_offload_disabled_default": "persist.bluetooth.a2dp_offload.disabled=true"
        in (tree / "vendor/build.prop").read_text().splitlines(),
    }
    return report


def stage():
    from .upstream import check

    metadata = check()
    if 6 in metadata["matrix_levels"]:
        raise ValueError("Upstream already supplies level 6, check for a duplicate")
    matrix = ET.parse(SRC / "matrix6")
    if (
        matrix.getroot().get("level") != "6"
        or matrix.getroot().get("type") != "framework"
    ):
        raise ValueError("Expected a level 6 framework matrix")
    if gaps({BT: {"2.1"}}, matrix):
        raise ValueError("Stock Bluetooth audio version missing")
    if 'name: "kernel_config_s_5.10"' not in (SRC / "s_bp").read_text():
        raise ValueError("Missing Android 17 kernel_config module")
    out = ROOT / "out/device/oneplus/OPD2305/compat"
    out.mkdir(parents=True, exist_ok=True)
    for src, dest in [
        (SRC / "matrix6", "compatibility_matrix.6.xml"),
        (ROOT / "compat/Android.bp.in", "Android.bp"),
        (ROOT / "compat/product.mk", "product.mk"),
    ]:
        (out / dest).write_bytes(src.read_bytes())
    schema = SRC / "matrix.xsd"
    if not schema.exists():
        url = "https://android.googlesource.com/platform/system/libvintf/+/refs/tags/android-17.0.0_r2/xsd/compatibilityMatrix/compatibility_matrix.xsd?format=TEXT"
        with urllib.request.urlopen(url, timeout=45) as response:
            schema.write_bytes(base64.b64decode(response.read()))
    if (
        hashlib.sha256(schema.read_bytes()).hexdigest()
        != "6adb6e8028dc9b01861ebe72ba428a406315c8897d4fe2d7ed4885808c779550"
    ):
        raise ValueError("Unexpected Android 17 VINTF schema")
    subprocess.run(
        [
            "xmllint",
            "--nonet",
            "--noout",
            "--schema",
            schema,
            out / "compatibility_matrix.6.xml",
        ],
        check=True,
    )
    return out


if __name__ == "__main__":
    print("Staged Soong inputs in", stage())
