"""通勤巡回の途中保存・再開・条件維持をネット接続なしで確認する。"""
import json
import io
from contextlib import redirect_stdout
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from housing.crawl import new_state, page_key, read_page, run_batch
from housing.client import StopSearch

CONFIG = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
FIRST = "https://suumo.jp/chintai/bc_123/"
SECOND = "https://suumo.jp/chintai/bc_456/"

class CrawlTest(unittest.TestCase):
    def test_pagination_conditions(self):
        state = new_state(CONFIG)
        seed = state["seed"]
        self.assertEqual(page_key(seed + "&page=2", seed), 2)
        with self.assertRaisesRegex(StopSearch, "pagination-filter-mismatch"):
            page_key(seed.replace("et=20", "et=15") + "&page=2", seed)

    def test_filter_failure_does_not_consume_page(self):
        state = new_state(CONFIG)
        with patch("housing.crawl.inspect_result", return_value={"status": "property-list"}), patch("housing.crawl.filter_evidence", return_value={"unverified-filters": ["tc"]}):
            with self.assertRaisesRegex(StopSearch, "property-list-filters-unverified"):
                read_page(Mock(), state)
        self.assertEqual(state["pages"], [state["seed"]])
        self.assertEqual(state["seen-pages"], [])

    def test_resume_and_deduplicate(self):
        state = new_state(CONFIG)
        next_page = state["seed"] + "&page=2"
        responses = [{"status": "property-list", "detail-links": [FIRST], "detail-count": 1, "next-page": next_page},
                     {"status": "property-list", "detail-links": [FIRST, SECOND], "detail-count": 2, "next-page": None}]
        client = Mock(limit=2, count=0)
        def fetch(url):
            client.count += 1
            return ""
        client.get.side_effect = fetch
        quality = {"detail": {"rent-yen": 80000}, "missing-fields": [], "price-conflicts": {}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "checkpoint.json"
            with patch("housing.crawl.inspect_result", side_effect=responses), patch("housing.crawl.filter_evidence", return_value={"unverified-filters": []}), patch("housing.crawl.listing_evidence", return_value={"commute-minutes": 40}), patch("housing.crawl.parse_detail", return_value={}), patch("housing.crawl.evaluate_evidence", side_effect=lambda *args: dict(quality, detail=dict(quality["detail"]))):
                first = run_batch(client, state, {}, path)
                self.assertEqual(first["status"], "request-limit")
                self.assertEqual(first["pages-read"], 2)
                self.assertEqual(first["details-read"], 0)
                restored = json.loads(path.read_text(encoding="utf-8"))
                client.count = 0
                second = run_batch(client, restored, {}, path)
                self.assertTrue(second["complete"])
                self.assertEqual(second["pages-read"], 2)
                self.assertEqual(second["unique-listings"], 2)
                self.assertEqual(second["details-read"], 2)
                self.assertEqual(restored["seen-details"], [FIRST, SECOND])
                self.assertEqual(restored["evidence"][FIRST]["commute-minutes"], 40)

    def test_progress_every_five_and_final(self):
        # 一覧確定済み・58件取得済みからの再開を想定する。
        state = new_state(CONFIG)
        state["pages"] = []
        state["seen-details"] = [f"https://suumo.jp/chintai/bc_{i}/" for i in range(58)]
        state["details"] = [f"https://suumo.jp/chintai/bc_{i}/" for i in range(58, 69)]
        state["evidence"] = {url: {} for url in state["seen-details"] + state["details"]}
        client = Mock(limit=None, count=0)
        quality = {"detail": {"rent-yen": 80000}, "missing-fields": [], "price-conflicts": {}}
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()) as logs:
            path = Path(folder) / "checkpoint.json"
            with patch("housing.crawl.parse_detail", return_value={}), patch("housing.crawl.evaluate_evidence", side_effect=lambda *args: dict(quality, detail=dict(quality["detail"]))):
                result = run_batch(client, state, {}, path)
            output = logs.getvalue()
        self.assertTrue(result["complete"])
        self.assertIn("[取得予定] 全69件 / 取得済み58件 / 今回取得予定11件", output)
        self.assertIn("[詳細] 今回 5/11件 / 累計 63/69件", output)
        self.assertIn("[詳細] 今回 10/11件 / 累計 68/69件", output)
        self.assertIn("[詳細] 今回 11/11件 / 累計 69/69件", output)
        self.assertEqual(output.count("[詳細]"), 3)
