import tempfile
import unittest
from pathlib import Path

from emulator.plan_slices import (
    classify_target,
    merge_ninja_logs,
    parse_target_names,
    plan_slices,
    to_github_matrix,
)


class SlicePlannerTests(unittest.TestCase):
    def test_parse_and_plan_only_existing_targets(self):
        sample = [
            "framework-minus-apex: phony",
            "SystemUI: phony",
            "com.android.art: phony",
            "com.android.connectivity: phony",
            "MODULES-IN-external-cronet-stable: phony",
            "libgui: phony",
            "Settings: phony",
            "/abs/path/ignored: phony",
            "unrelated-target: phony",
        ]
        names = parse_target_names(sample)
        self.assertNotIn("/abs/path/ignored", names)
        plan = plan_slices(names)
        self.assertEqual(
            plan["apexes"],
            ["com.android.art", "com.android.connectivity", "MODULES-IN-external-cronet-stable"],
        )
        self.assertEqual(plan["framework"], ["SystemUI", "framework-minus-apex"])
        self.assertEqual(plan["native"], ["libgui"])
        self.assertEqual(plan["apps"], ["Settings"])
        # Exact targets are disjoint across all slices.
        seen = [t for ts in plan.values() for t in ts]
        self.assertEqual(len(seen), len(set(seen)))

    def test_empty_slices_omitted_from_matrix(self):
        matrix = to_github_matrix(plan_slices({"libart", "services"}))
        self.assertEqual(
            matrix,
            {
                "include": [
                    {"name": "native", "targets": "libart"},
                    {"name": "framework", "targets": "services"},
                ]
            },
        )

    def test_unknown_target_returns_none(self):
        self.assertIsNone(classify_target("emu_img_zip"))

    def test_histogram_tuned_prefixes_disjoint(self):
        self.assertEqual(classify_target("MODULES-IN-external-boringssl"), "apexes")
        self.assertEqual(classify_target("MODULES-IN-external-perfetto"), "framework")
        self.assertEqual(classify_target("MODULES-IN-external-llvm-lib"), "native")
        self.assertEqual(classify_target("MODULES-IN-external-abseil-cpp"), "apps")
        self.assertEqual(classify_target("MODULES-IN-external-rust-android-crates-io"), "apps")
        self.assertEqual(classify_target("MODULES-IN-external-protobuf"), "apps")
        self.assertEqual(classify_target("MODULES-IN-external-icu-icu4c"), "apps")

    def test_merge_ninja_logs_preserves_base_and_dedupes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / ".ninja_log"
            s1 = root / ".ninja_log.slice-apexes"
            s2 = root / ".ninja_log.slice-native"
            base.write_text("# ninja log v6\n1\t2\t3\tout/base.o\tdeadbeef\n")
            s1.write_text(
                "# ninja log v6\n"
                "1\t2\t3\tout/base.o\tdeadbeef\n"
                "4\t5\t6\tout/apex.o\tcafebabe\n"
            )
            s2.write_text(
                "# ninja log v6\n"
                "7\t8\t9\tout/libart.so\t01234567\n"
                "4\t5\t6\tout/apex.o\tcafebabe\n"
            )
            added = merge_ninja_logs(base, [s1, s2])
            self.assertEqual(added, 2)
            self.assertEqual(
                base.read_text().splitlines(),
                [
                    "# ninja log v6",
                    "1\t2\t3\tout/base.o\tdeadbeef",
                    "4\t5\t6\tout/apex.o\tcafebabe",
                    "7\t8\t9\tout/libart.so\t01234567",
                ],
            )

    def test_merge_ninja_logs_rejects_header_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / ".ninja_log"
            s1 = root / ".ninja_log.slice-bad"
            base.write_text("# ninja log v6\n1\t2\t3\tout/a\th1\n")
            s1.write_text("# ninja log v5\n4\t5\t6\tout/b\th2\n")
            with self.assertRaises(ValueError):
                merge_ninja_logs(base, [s1])


if __name__ == "__main__":
    unittest.main()
