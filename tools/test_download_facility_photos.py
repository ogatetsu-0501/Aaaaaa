"""間取り・キッチン画像の計画、重複排除と停止を検証する。"""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from housing.client import StopSearch
from tools.download_facility_photos import plan_downloads, collect

URL = "https://suumo.jp/chintai/bc_123/"
PHOTO = "https://img01.suumo.com/sample.jpg"

class FacilityArchiveTest(unittest.TestCase):
    def test_plan_excludes_unavailable_and_bath(self):
        row = {"listing-url": URL, "floor-plan-status": "image-fetched", "floor-plan-url": PHOTO,
               "kitchen-status": "not-found", "kitchen-url": "", "bath-status": "image-fetched", "bath-url": PHOTO}
        excluded = dict(row, **{"listing-url": "https://suumo.jp/chintai/bc_100535311925/"})
        self.assertEqual(plan_downloads([row, row, excluded]), {"floor-plan": {"bc_123": PHOTO}, "kitchen": {}})

    def test_duplicate_photo_across_categories_is_fetched_once(self):
        plan = {"floor-plan": {"bc_123": PHOTO}, "kitchen": {"bc_123": PHOTO}}
        with tempfile.TemporaryDirectory() as folder, patch("tools.download_facility_photos.fetch_with_retry", return_value=(b"image", ".jpg", "image/jpeg")) as fetch:
            report = collect(plan, Path(folder), Mock(count=1), time.monotonic() + 100)
            self.assertTrue((Path(folder) / "kitchen-photos.zip").is_file())
        fetch.assert_called_once()
        self.assertEqual(report["categories"]["floor-plan"]["archived-images"], 1)
        self.assertEqual(report["categories"]["kitchen"]["archived-images"], 1)

    def test_denial_stops_both_categories(self):
        plan = {"floor-plan": {"bc_123": PHOTO}, "kitchen": {"bc_123": PHOTO}}
        with tempfile.TemporaryDirectory() as folder, patch("tools.download_facility_photos.fetch_with_retry", side_effect=StopSearch("http-403", PHOTO)) as fetch:
            report = collect(plan, Path(folder), Mock(count=1), time.monotonic() + 100)
        fetch.assert_called_once()
        self.assertEqual(report["status"], "http-403")
        self.assertEqual(report["categories"]["kitchen"]["archived-images"], 0)
