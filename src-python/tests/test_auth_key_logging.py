"""Auth key setters must never write the key to process.log."""

import ast
import os
import unittest

CONTROLLER = os.path.join(os.path.dirname(__file__), "..", "controller.py")


class AuthKeyLoggingTests(unittest.TestCase):
    def test_auth_key_setters_log_without_the_key(self):
        with open(CONTROLLER, encoding="utf-8") as file:
            tree = ast.parse(file.read())

        setters = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name.startswith("set")
            and node.name.endswith(("AuthKey", "Email"))
        ]
        self.assertGreater(len(setters), 5)
        for setter in setters:
            for call in ast.walk(setter):
                if isinstance(call, ast.Call) and getattr(call.func, "id", None) == "printLog":
                    with self.subTest(setter=setter.name):
                        self.assertEqual(len(call.args) + len(call.keywords), 1)


if __name__ == "__main__":
    unittest.main()
