"""Request handler capacity while main functions start."""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import mainloop


class MainloopWorkerCountTests(unittest.TestCase):
    def test_default_worker_count_allows_concurrent_activations(self):
        # Translation, Speaking and Listening can each hold a handler for a
        # whole model load; other requests still need free handlers.
        self.assertGreaterEqual(mainloop.DEFAULT_WORKER_COUNT, 8)


if __name__ == "__main__":
    unittest.main()
