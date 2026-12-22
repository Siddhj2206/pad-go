"""Check selected pinned PixelOS source files, independently of local firmware."""

import hashlib
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "local/source17"


def fetch():
    SRC.mkdir(exist_ok=True, parents=True)
    pins = json.loads((ROOT / "upstream.json").read_text())
    for name, entry in pins.items():
        path = SRC / name
        if not path.exists():
            url = "https://raw.githubusercontent.com/PixelOS-AOSP/{repo}/{commit}/{path}".format(
                **entry
            )
            with urllib.request.urlopen(url, timeout=40) as resp:
                data = resp.read()
        else:
            data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("Unexpected source data for " + name)
        if not path.exists():
            path.write_bytes(data)
    return pins


def levels(bp):
    block = re.search(r"SYSTEM_MATRIX_DEPS_A17\s*=\s*\[([^\]]+)\]", bp)[1]
    return [
        int(v)
        for v in re.findall(r'"framework_compatibility_matrix\.(\d+)\.xml"', block)
    ]


def check():
    pins = fetch()
    manifest = ET.parse(SRC / "manifest")
    projects = {p.attrib["name"] for p in ET.parse(SRC / "pixelos").iter("project")}
    for key in (
        "hardware_interfaces",
        "bt_manager",
        "s_bp",
        "system_sepolicy",
        "vendor_custom",
        "frameworks_base",
    ):
        if "PixelOS-AOSP/" + pins[key]["repo"] not in projects:
            raise ValueError("Not in PixelOS manifest: " + key)
    branch = manifest.find("remote[@name='github']").get("revision")
    if branch != "refs/heads/seventeen-qpr2":
        raise ValueError(branch)
    fields = lambda path: {(x.tag, x.get("name")) for x in ET.parse(path).getroot()}
    missing = fields(ROOT / "overlay/res/values/config.xml") - fields(
        SRC / "frameworks_base"
    )
    if missing:
        raise ValueError(f"Missing framework resources: {missing}")
    if "TARGET_IS_TABLET := true" not in (SRC / "vendor_custom").read_text():
        raise ValueError("Tablet config changed")
    return {
        "branch": branch,
        "manifest": pins["manifest"]["commit"],
        "aosp": manifest.find("default").get("revision"),
        "matrix_levels": levels((SRC / "hardware_interfaces").read_text()),
        "vndk31_project": manifest.find("project[@path='prebuilts/vndk/v31']")
        is not None,
        "policy31_source": (SRC / "system_sepolicy").stat().st_size > 0,
        "display_resource_names_match": True,
    }


if __name__ == "__main__":
    print(json.dumps(check(), indent=2))
