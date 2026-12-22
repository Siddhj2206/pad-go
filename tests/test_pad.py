import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from scripts.audit import budget
from scripts.frames import delta, parse


class Tests(unittest.TestCase):
    def test_extents(self):
        # Count split extents, exclude snapshots, replace only system.
        layout = """  Name: system_b
  Group: main_b
    0 .. 4 linear super 12
  Name: vendor_b
  Group: main_b
    0 .. 1 linear super 17
    2 .. 4 linear super 35
  Name: vendor_b-cow
  Group: cow
    0 .. 9 linear super 55
  Name: main_b
  Maximum size: 8192 bytes"""
        self.assertEqual(budget(layout), 8192 - 5 * 512)

    def test_delta(self):
        a = parse(
            "Stats since: 44ns\nTotal frames rendered: 55\nJanky frames: 2\nHISTOGRAM: 9ms=53 33ms=2"
        )
        b = parse(
            "Stats since: 44ns\nTotal frames rendered: 65\nJanky frames: 3\nHISTOGRAM: 9ms=62 33ms=3"
        )
        self.assertEqual(delta(a, b)["p95_bucket_ms"], 33)
        self.assertEqual(delta(a, b)["jank_percent"], 10)
        for invalid in [a, (88, 65, 3, b[3]), (44, 65, 3, {9: 52, 33: 13})]:
            with self.assertRaises(ValueError):
                delta(a, invalid)

    def test_display(self):
        values = {
            n.attrib["name"]: n.text
            for n in ET.parse("overlay/res/values/config.xml").getroot()
        }
        self.assertEqual(
            values,
            {
                "config_stableDeviceDisplayWidth": "1720",
                "config_stableDeviceDisplayHeight": "2408",
                "config_defaultPeakRefreshRate": "90",
                "config_defaultRefreshRate": "0",
                "config_mainBuiltInDisplayCutout": None,
            },
        )

    def test_no_device_writes(self):
        for p in Path("scripts").glob("*.sh"):
            self.assertNotRegex(p.read_text(), r"\b(adb|fastboot)\b")

    def test_android17_matrix_selection(self):
        from scripts.upstream import levels

        self.assertEqual(
            levels(
                'SYSTEM_MATRIX_DEPS_A18 = ["framework_compatibility_matrix.8.xml"]\nSYSTEM_MATRIX_DEPS_A17 = ["framework_compatibility_matrix.7.xml", "framework_compatibility_matrix.device.xml"]'
            ),
            [7],
        )

    def test_android17_target(self):
        sdk = ET.parse("overlay/AndroidManifest.xml").find("uses-sdk")
        self.assertEqual(
            sdk.get("{http://schemas.android.com/apk/res/android}targetSdkVersion"),
            "37",
        )

    def test_same_hal_name_different_transport(self):
        from scripts.audit import compare_hal_formats

        def manifest(fmt):
            return ET.fromstring(
                f'<manifest><hal format="{fmt}"><name>android.hardware.bluetooth.audio</name></hal></manifest>'
            )

        self.assertEqual(
            compare_hal_formats(manifest("hidl"), manifest("aidl")),
            ["android.hardware.bluetooth.audio (hidl)"],
        )
