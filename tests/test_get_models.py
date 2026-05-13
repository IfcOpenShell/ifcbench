"""Sanity checks for model catalog helpers."""

from __future__ import annotations

import unittest

from ifcbench import get_models


class PathTests(unittest.TestCase):
    def test_normalise_model_path(self):
        self.assertEqual(get_models.normalise_model_path("ifclite/duplex.ifc"), "ifclite/duplex.ifc")
        self.assertEqual(get_models.normalise_model_path(r"ifclite\duplex.ifc"), "ifclite/duplex.ifc")
        self.assertIsNone(get_models.normalise_model_path("../duplex.ifc"))
        self.assertIsNone(get_models.normalise_model_path("/abs/duplex.ifc"))


if __name__ == "__main__":
    unittest.main()
