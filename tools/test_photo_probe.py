"""浴室画像の抽出と画像ホストの制限を検証する。"""
import unittest
from tools.photo_probe import bath_images, classified_images, image_url, collect
from unittest.mock import Mock, patch
from tempfile import TemporaryDirectory
from pathlib import Path
from housing.client import StopSearch
import time

PAGE = "https://suumo.jp/chintai/bc_123/"
PHOTO = "https://img01.suumo.com/example.jpg"

class PhotoProbeTest(unittest.TestCase):
    def test_bath_alt(self):
        markup = f'<img alt="外観" src="{PHOTO}"><img alt="バス・シャワールーム" src="{PHOTO}">'
        self.assertEqual(bath_images(markup, PAGE), [PHOTO])

    def test_bath_caption(self):
        markup = f'<figure><img data-src="{PHOTO}"><figcaption>浴室</figcaption></figure>'
        self.assertEqual(bath_images(markup, PAGE), [PHOTO])

    def test_reject_unknown_host(self):
        self.assertIsNone(image_url("https://example.com/image.jpg", PAGE))
        self.assertIsNone(image_url("https://img01.suumo.com.evil.example/image.jpg", PAGE))

    def test_no_bath_label(self):
        self.assertEqual(bath_images(f'<img alt="キッチン" src="{PHOTO}">', PAGE), [])

    def test_classifies_four_categories(self):
        markup = "".join(f'<img alt="{label}" src="https://img01.suumo.com/{index}.jpg">'
                         for index, label in enumerate(("浴室", "間取り図", "キッチン", "室内洗濯機置場")))
        result = classified_images(markup, PAGE)
        self.assertEqual(list(result), ["bath", "floor-plan", "kitchen", "washer"])
        self.assertTrue(all(len(urls) == 1 for urls in result.values()))

    def test_collect_deduplicates_photo_and_marks_missing(self):
        client = Mock(count=0, limit=None)
        client.get.return_value = f'<img alt="浴室 キッチン" src="{PHOTO}">'
        rows = [{"url": PAGE, "name": "Test"}]
        with TemporaryDirectory() as folder, patch("tools.photo_probe.fetch_image", return_value=(b"image", ".jpg", "image/jpeg")) as fetch:
            report = collect(rows, client, Path(folder) / "report.json", time.monotonic() + 100)
        fetch.assert_called_once()
        self.assertEqual(report["status"], "review-required")
        self.assertEqual(report["categories"]["bath"]["image-fetched"], 1)
        self.assertEqual(report["categories"]["floor-plan"]["not-found"], 1)
        self.assertEqual(report["processed-count"], 1)

    def test_denial_stops_before_next_listing(self):
        client = Mock(count=0, limit=None)
        client.get.side_effect = StopSearch("http-403", PAGE)
        rows = [{"url": PAGE, "name": "First"}, {"url": "https://suumo.jp/chintai/bc_456/", "name": "Second"}]
        with TemporaryDirectory() as folder:
            report = collect(rows, client, Path(folder) / "report.json", time.monotonic() + 100)
        client.get.assert_called_once_with(PAGE)
        self.assertEqual(report["status"], "http-403")
        self.assertEqual(report["processed-count"], 0)
