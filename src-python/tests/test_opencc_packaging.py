"""The frozen backend must ship OpenCC's native module and dictionaries."""

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "spec"))


class OpenCCPackagingTests(unittest.TestCase):
    def test_native_module_is_a_hidden_import(self):
        import backend_common

        self.assertIn("opencc.clib.opencc_clib", backend_common.COMMON_HIDDEN_IMPORTS)

    def test_dictionary_folder_is_collected(self):
        source = (ROOT / "spec" / "backend_common.py").read_text(encoding="utf-8")
        self.assertIn('collect_data_files("opencc", subdir="clib/share")', source)

    def test_both_runtimes_pin_opencc(self):
        for name in ("requirements.txt", "requirements_cuda.txt"):
            with self.subTest(name=name):
                lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
                self.assertIn("opencc==1.4.2", [line.strip() for line in lines])


if __name__ == "__main__":
    unittest.main()
