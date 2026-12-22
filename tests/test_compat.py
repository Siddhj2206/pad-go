import unittest
import xml.etree.ElementTree as ET

from scripts.compat import BT, accepts, gaps, hidl_versions, kernel_check


class Compatibility(unittest.TestCase):
    def test_ranges(self):
        self.assertTrue(accepts("2.1", "2.0-1"))
        self.assertFalse(accepts("2.2", "2.0-1"))
        self.assertFalse(accepts("3.0", "2.0-1"))

    def test_fragment_and_format(self):
        stock = ET.fromstring(
            f'<manifest><hal format="hidl"><name>{BT}</name><fqname>@2.1::IBluetoothAudioProvidersFactory/default</fqname></hal></manifest>'
        )
        offered = hidl_versions([stock])
        self.assertEqual(offered, {BT: {"2.1"}})

        def matrix(fmt):
            return ET.fromstring(
                f'<compatibility-matrix><hal format="{fmt}"><name>{BT}</name><version>2.0-1</version></hal></compatibility-matrix>'
            )

        self.assertEqual(gaps(offered, matrix("aidl")), {BT: ["2.1"]})
        self.assertFalse(gaps(offered, matrix("hidl")))

    def test_kernel(self):
        conditional = """<kernel minlts="5.10.43"/><group>
        <conditions><config><key>CONFIG_ARM64</key><value type="bool">y</value></config></conditions>
        <config><key>CONFIG_X</key><value type="bool">y</value></config></group>"""
        r = kernel_check(
            "# Linux/arm64 5.10.42\nCONFIG_ARM64=y\nCONFIG_X=m",
            "# CONFIG_UNUSED is not set",
            conditional,
        )
        self.assertFalse(r["minimum_met"])
        self.assertEqual(r["differences"], ["CONFIG_X expected y, found m"])
