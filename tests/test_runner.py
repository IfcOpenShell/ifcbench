"""Sanity checks for runner helpers."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from ifcbench import runner


class ResolveModelPathTests(unittest.TestCase):
    def test_resolve_model_path_accepts_direct_file(self):
        models_dir = Path("/virtual/models")
        model_path = models_dir / "sample.ifc"

        def fake_exists(self: Path) -> bool:
            return self == model_path

        with (
            mock.patch.object(runner, "MODELS_DIR", models_dir),
            mock.patch("pathlib.Path.exists", fake_exists),
            mock.patch("pathlib.Path.resolve", lambda self: self),
        ):
            label, resolved = runner.resolve_model_path(str(model_path))

        self.assertEqual(label, "sample.ifc")
        self.assertEqual(resolved, model_path)

    def test_resolve_model_path_uses_unique_manifest_match(self):
        models_dir = Path("/tmp/models")
        with (
            mock.patch.object(runner, "MODELS_DIR", models_dir),
            mock.patch.object(runner, "resolve_models", return_value=[{"file": "a/baz.ifc"}]),
        ):
            label, resolved = runner.resolve_model_path("baz")

        self.assertEqual(label, "a/baz.ifc")
        self.assertEqual(resolved, models_dir / "a/baz.ifc")

    def test_resolve_model_path_rejects_ambiguous_match(self):
        with mock.patch.object(
            runner,
            "resolve_models",
            return_value=[{"file": "a.ifc"}, {"file": "b.ifc"}],
        ):
            with self.assertRaisesRegex(ValueError, "matched multiple files"):
                runner.resolve_model_path("ifc")


if __name__ == "__main__":
    unittest.main()
