"""順位順復元に漏れ・重複がないことを検証する。"""
import json
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from tools.review_all_properties import ordered_rows


class ReviewAllPropertiesTest(unittest.TestCase):
    def test_order_and_source_mismatch(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            first = folder / "first.json"
            second = folder / "second.json"
            order = folder / "order.json"
            first.write_text(json.dumps([{"url": "a"}, {"url": "b"}]))
            second.write_text(json.dumps([{"url": "c"}]))
            order.write_text(json.dumps(["c", "a", "b"]))
            result = ordered_rows([first, second], order)
            self.assertEqual([row["url"] for row in result], ["c", "a", "b"])
            order.write_text(json.dumps(["a", "a", "b"]))
            with self.assertRaises(ValueError):
                ordered_rows([first, second], order)

    def test_reject_duplicate_sources(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            first = folder / "first.json"
            second = folder / "second.json"
            order = folder / "order.json"
            first.write_text(json.dumps([{"url": "a"}]))
            second.write_text(json.dumps([{"url": "a"}]))
            order.write_text(json.dumps(["a"]))
            with self.assertRaises(ValueError):
                ordered_rows([first, second], order)


if __name__ == "__main__":
    unittest.main()
