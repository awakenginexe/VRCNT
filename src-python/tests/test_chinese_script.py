"""Simplified-to-Traditional conversion for Chinese Traditional output."""

import builtins
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import models.chinese_script as chinese_script
from models.chinese_script import to_traditional_chinese


class ChineseScriptTests(unittest.TestCase):
    def setUp(self):
        chinese_script._reset_for_tests()

    def test_taiwan_uses_taiwan_phrasing(self):
        self.assertEqual(
            to_traditional_chinese("软件和网络", "Chinese Traditional", "Taiwan"),
            "軟體和網路",
        )

    def test_hong_kong_uses_hong_kong_forms(self):
        self.assertEqual(
            to_traditional_chinese("头发", "Chinese Traditional", "Hong Kong"),
            "頭髮",
        )

    def test_unknown_country_defaults_to_taiwan(self):
        self.assertEqual(
            to_traditional_chinese("软件", "Chinese Traditional", None),
            "軟體",
        )

    def test_other_languages_are_unchanged(self):
        self.assertEqual(to_traditional_chinese("软件", "Chinese Simplified", "China"), "软件")
        self.assertEqual(to_traditional_chinese("软件", None, None), "软件")
        self.assertEqual(to_traditional_chinese("", "Chinese Traditional", "Taiwan"), "")

    def test_missing_opencc_passes_text_through_and_logs_once(self):
        real_import = builtins.__import__

        def fail_opencc(name, *args, **kwargs):
            if name == "opencc":
                raise ImportError("no opencc")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=fail_opencc), \
                patch.object(chinese_script, "errorLogging") as error_logging:
            self.assertEqual(to_traditional_chinese("软件", "Chinese Traditional", "Taiwan"), "软件")
            self.assertEqual(to_traditional_chinese("网络", "Chinese Traditional", "Taiwan"), "网络")
        self.assertEqual(error_logging.call_count, 1)

    def test_one_failing_config_leaves_the_other_working(self):
        import opencc

        real_open_cc = opencc.OpenCC

        def fail_hong_kong(config):
            if config == "s2hk":
                raise RuntimeError("s2hk data missing")
            return real_open_cc(config)

        with patch.object(opencc, "OpenCC", side_effect=fail_hong_kong), \
                patch.object(chinese_script, "errorLogging") as error_logging:
            self.assertEqual(to_traditional_chinese("头发", "Chinese Traditional", "Hong Kong"), "头发")
            self.assertEqual(to_traditional_chinese("头发", "Chinese Traditional", "Hong Kong"), "头发")
            self.assertEqual(to_traditional_chinese("软件", "Chinese Traditional", "Taiwan"), "軟體")
        self.assertEqual(error_logging.call_count, 1)


if __name__ == "__main__":
    unittest.main()
