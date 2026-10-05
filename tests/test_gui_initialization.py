import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import gui


def write_product(path: Path) -> None:
    """Create the smallest product accepted by the real core loaders."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.json").write_text(
        json.dumps(
            {
                "product_id": path.name,
                "theme": {"name": "測試", "keywords": ["測試"]},
                "target_seconds": 15,
                "count": 1,
                "cta": "立即了解",
                "font_file": None,
                "font_family": None,
                "music_file": None,
                "music_volume": 0.12,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (path / "sources.json").write_text("[]\n", encoding="utf-8")


class ProductInitializationTests(unittest.TestCase):
    def test_missing_default_is_initialized_completely(self):
        with tempfile.TemporaryDirectory() as directory:
            default = Path(directory) / "products" / "first-product"
            self.assertTrue(gui.initialize_fresh_default(default, write_product))
            self.assertIsNone(gui.product_validation_error(default))

    def test_empty_directory_skeleton_is_safe_to_initialize(self):
        with tempfile.TemporaryDirectory() as directory:
            default = Path(directory) / "first-product"
            (default / "media" / "nested").mkdir(parents=True)
            self.assertTrue(gui.initialize_fresh_default(default, write_product))
            self.assertIsNone(gui.product_validation_error(default))

    def test_existing_media_is_never_hidden_by_empty_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            default = Path(directory) / "first-product"
            media = default / "media" / "customer.mov"
            media.parent.mkdir(parents=True)
            media.write_bytes(b"existing customer media")
            initializer = mock.Mock()

            self.assertFalse(gui.initialize_fresh_default(default, initializer))
            initializer.assert_not_called()
            self.assertEqual(media.read_bytes(), b"existing customer media")
            self.assertIn("缺少", gui.product_validation_error(default))

    def test_only_valid_products_are_returned(self):
        with tempfile.TemporaryDirectory() as directory:
            products = Path(directory)
            good = products / "good"
            broken = products / "broken"
            write_product(good)
            (broken / "media").mkdir(parents=True)

            valid, invalid = gui.valid_products(products)

            self.assertEqual(valid, [good])
            self.assertEqual([path for path, _error in invalid], [broken])

    def test_import_guard_rejects_incomplete_product_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            product = Path(directory) / "broken"
            media = product / "media" / "keep.mov"
            media.parent.mkdir(parents=True)
            media.write_bytes(b"keep")
            app = type("FakeApp", (), {"product": product})()

            with mock.patch.object(gui.messagebox, "showerror") as showerror:
                allowed = gui.VideoFactoryApp._require_product_ready(app)

            self.assertFalse(allowed)
            showerror.assert_called_once()
            self.assertEqual(media.read_bytes(), b"keep")
            self.assertFalse((product / "sources.json").exists())


if __name__ == "__main__":
    unittest.main()
