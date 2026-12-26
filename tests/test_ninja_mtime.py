import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from emulator.sync_ninja_mtime import SOURCE_EPOCH, clamp_sources, sync_ninja_deps


class NinjaMtimeTests(unittest.TestCase):
    def test_clamp_sources_skips_out_and_repo(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "out").mkdir()
            (root / ".repo").mkdir()
            src_file = root / "src" / "a.c"
            out_file = root / "out" / "a.o"
            repo_file = root / ".repo" / "meta"
            for f in (src_file, out_file, repo_file):
                f.write_text("x")
            out_dir_before = (root / "out").stat().st_mtime_ns
            repo_dir_before = (root / ".repo").stat().st_mtime_ns
            out_before = out_file.stat().st_mtime_ns
            repo_before = repo_file.stat().st_mtime_ns

            touched = clamp_sources(root)
            self.assertEqual(touched, 2)  # src/a.c and src/ directory
            self.assertEqual(src_file.stat().st_mtime, SOURCE_EPOCH)
            self.assertEqual((root / "src").stat().st_mtime, SOURCE_EPOCH)
            self.assertEqual((root / "out").stat().st_mtime_ns, out_dir_before)
            self.assertEqual((root / ".repo").stat().st_mtime_ns, repo_dir_before)
            self.assertEqual(out_file.stat().st_mtime_ns, out_before)
            self.assertEqual(repo_file.stat().st_mtime_ns, repo_before)

    @unittest.skipUnless(shutil.which("ninja") and shutil.which("cc"), "ninja and cc required")
    def test_sync_deps_patches_gnu_tar_subsecond_truncation_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            out = root / "out"
            src.mkdir()
            out.mkdir()
            (src / "a.h").write_text("int x = 1;\n")
            (src / "a.c").write_text('#include "a.h"\nint main(){return x;}\n')
            (out / "build.ninja").write_text(
                "builddir = out\n"
                "rule cc\n"
                "  command = cc -MMD -MF $out.d -c $in -o $out\n"
                "  depfile = $out.d\n"
                "  deps = gcc\n"
                "build out/a.o: cc src/a.c\n"
                "default out/a.o\n"
            )
            subprocess.run(["ninja", "-f", "out/build.ninja"], cwd=root, check=True)
            deps = out / ".ninja_deps"
            obj = out / "a.o"
            # Force sub-second timestamp so GNU tar definitely truncates it.
            orig_sec = int(obj.stat().st_mtime)
            os.utime(obj, ns=(orig_sec * 1_000_000_000 + 500_000_000, orig_sec * 1_000_000_000 + 500_000_000))
            subprocess.run(["ninja", "-f", "out/build.ninja"], cwd=root, check=True)
            # Pack with GNU tar (truncates ns) and restore without -m.
            tar_path = root / "out.tar"
            subprocess.run(["tar", "--format=gnu", "-cf", str(tar_path), "out"], cwd=root, check=True)
            clamp_sources(root)
            shutil.rmtree(out)
            subprocess.run(["tar", "-xf", str(tar_path)], cwd=root, check=True)
            patched, total = sync_ninja_deps(root, deps)
            self.assertGreaterEqual(total, 1)
            self.assertGreaterEqual(patched, 1)
            res = subprocess.run(
                ["ninja", "-f", "out/build.ninja", "-n", "-d", "explain"],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("no work to do", res.stdout + res.stderr)

            # A genuine >=1s mismatch must NOT be patched away.
            st = obj.stat()
            os.utime(obj, ns=(st.st_atime_ns - 5_000_000_000, st.st_mtime_ns - 5_000_000_000))
            patched2, _ = sync_ninja_deps(root, deps)
            self.assertEqual(patched2, 0)


if __name__ == "__main__":
    unittest.main()
