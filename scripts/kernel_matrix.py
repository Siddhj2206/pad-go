"""Exercise the same kconfig XML preprocessor as the PixelOS 17 Soong module."""

import json
import subprocess
import sys
import xml.etree.ElementTree as ET

from .compat import config, stage
from .upstream import ROOT, SRC


def main():
    stage()
    report = {}
    for branch in ("s", "t"):
        matrix = ROOT / "out" / f"{branch}-conditional.xml"
        version = matrix.with_suffix(".version")
        subprocess.run(
            [
                sys.executable,
                "-I",
                SRC / "kconfig_fixup",
                "--input",
                SRC / f"{branch}_conditions",
                "--output-version",
                version,
                "--output-matrix",
                matrix,
            ],
            check=True,
        )
        subprocess.run(
            ["xmllint", "--nonet", "--noout", "--schema", SRC / "matrix.xsd", matrix],
            check=True,
        )
        src = ET.fromstring(
            "<root>" + (SRC / f"{branch}_conditions").read_text() + "</root>"
        )
        kernels = ET.parse(matrix).findall("kernel")
        groups = src.findall("group")
        minimum = src.find("kernel").attrib["minlts"]
        if (
            version.read_text() != minimum
            or len(kernels) != len(groups) + 1
            or any(k.get("version") != minimum for k in kernels)
        ):
            raise ValueError("Incorrect kernel version or condition count")
        for old, new in zip(groups, kernels[1:], strict=True):
            old.tag = "kernel"
            old.set("version", minimum)
            for val in old.iter("value"):
                if val.get("type") == "bool":
                    val.set("type", "tristate")
            if ET.canonicalize(ET.tostring(old), strip_text=True) != ET.canonicalize(
                ET.tostring(new), strip_text=True
            ):
                raise ValueError("Conditional requirements changed during generation")
        report[branch] = {
            "minimum": minimum,
            "groups": len(groups),
            "base_options": len(config((SRC / f"{branch}_base").read_text())),
        }
    data = json.dumps(report, indent=2)
    print(data)
    (ROOT / "out/kernel-report.json").write_text(data + "\n")


if __name__ == "__main__":
    main()
