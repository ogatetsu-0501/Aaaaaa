"""採点、一覧抽出、詳細抽出、拒否時停止を検証する。"""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from housing.evaluator import evaluate
from housing.parser import amount, parse_list, parse_detail
from housing.client import Client, StopSearch, valid_url

CONFIG = json.loads(Path("config/scoring.json").read_text())
BASE = {"structure": "RC", "layout": "2LDK", "two-person": True, "parking": True, "washer-pan": True,
        "rent-yen": 85000, "management-yen": 5000, "parking-yen": 10000, "walk-minutes": 15,
        "commute-minutes": 65, "area": 50, "shared": 10, "bed": 6, "work": 4.5, "western-count": 2,
        "floor": 2, "washlet": True, "bath-penalty": 0, "dishwasher-penalty": 0, "layout-penalty": 0}

class ScoringTest(unittest.TestCase):
    def test_full_score(self):
        self.assertEqual(evaluate(BASE, CONFIG)["stars"], 5)
    def test_unknown(self):
        row = dict(BASE, **{"washlet": None, "bath-penalty": None})
        self.assertEqual(evaluate(row, CONFIG)["deductions"], 1)
    def test_budget_and_western(self):
        row = dict(BASE, **{"rent-yen": 96000, "western-count": 1})
        result = evaluate(row, CONFIG)
        self.assertEqual(result["deductions"], 3)
        self.assertFalse(result["candidate"])
    def test_required(self):
        result = evaluate(dict(BASE, **{"washer-pan": False}), CONFIG)
        self.assertFalse(result["candidate"])
    def test_pending(self):
        result = evaluate(dict(BASE, **{"washer-pan": None}), CONFIG)
        self.assertIn("washer-pan", result["pending"])
        self.assertEqual(result["deductions"], 0.5)
    def test_distances(self):
        result = evaluate(dict(BASE, **{"walk-minutes": 25, "commute-minutes": 80}), CONFIG)
        self.assertEqual(result["stars"], 4)

class ParserTest(unittest.TestCase):
    def test_money(self):
        self.assertEqual(amount("8.5万円"), 85000)
        self.assertEqual(amount("1,000円"), 1000)
        self.assertIsNone(amount(""))
    def test_list(self):
        markup = '<table><tr><td>2LDK 9万円</td><td><a href="/chintai/jnc_123/?bc=456">詳細を見る</a></td></tr><tr><td>1K 6万円</td><td><a href="/chintai/bc_789/">詳細を見る</a></td></tr></table><a href="?page=2">次へ</a>'
        links, next_page, count = parse_list(markup, "https://suumo.jp/chintai/chiba/sc_matsudo/")
        self.assertEqual(links, ["https://suumo.jp/chintai/bc_456/"])
        self.assertTrue(next_page.endswith("?page=2"))
        self.assertEqual(count, 2)
    def test_detail(self):
        markup = '<h1>Test</h1><table><tr><th>建物構造</th><td>RC</td><th>間取り</th><td>3DK</td></tr><tr><th>間取り詳細</th><td>洋6 洋4.5 和6 DK7</td></tr><tr><th>駐車場</th><td>敷地内8000円</td></tr><tr><th>条件</th><td>二人入居可</td></tr></table><div class="property_view_note-emphasis">8万円</div><div class="featurelist">温水洗浄便座 防水パン</div>'
        row = parse_detail(markup, "https://suumo.jp/chintai/bc_123/")
        self.assertEqual(row["shared"], 13)
        self.assertEqual(row["work"], 4.5)
        self.assertEqual(row["parking-yen"], 8000)
        self.assertTrue(row["washlet"])
    def test_real_label_variants(self):
        markup = '<h1 class="property_view_title">Test</h1><table><tr><th>構造</th><td>鉄筋コン</td><th>間取り</th><td>2LDK</td></tr><tr><th>駅徒歩</th><td>駅 歩9分</td></tr></table><div><span class="property_view_note-emphasis">8.5</span>万円</div><div id="bkdt-option"><ul class="inline_list"><li>温水洗浄便座</li></ul></div>'
        row = parse_detail(markup, "https://suumo.jp/chintai/bc_123/")
        self.assertEqual(row["structure"], "鉄筋コン")
        self.assertEqual(row["rent-yen"], 85000)
        self.assertEqual(row["walk-minutes"], 9)
        self.assertTrue(row["washlet"])
        result = evaluate(dict(BASE, structure=row["structure"]), CONFIG)
        self.assertEqual(result["stars"], 5)
    def test_invalid_list(self):
        with self.assertRaises(StopSearch):
            parse_list("<h1>blocked</h1>", "https://suumo.jp/chintai/")

class ClientTest(unittest.TestCase):
    def test_host(self):
        self.assertFalse(valid_url("https://suumo.jp.evil.example/chintai/"))
    def test_denied(self):
        client = Client(2)
        client.session.get = Mock(return_value=Mock(status_code=403))
        with self.assertRaisesRegex(StopSearch, "http-403"):
            client.get("https://suumo.jp/chintai/")
    def test_robots(self):
        client = Client(2)
        client.session.get = Mock(return_value=Mock(status_code=200, text="User-agent: *\nDisallow: /chintai/*"))
        with self.assertRaisesRegex(StopSearch, "robots-disallowed"):
            client.get("https://suumo.jp/chintai/test/")
        self.assertEqual(client.count, 1)

    def test_request_interval(self):
        # 直前のリクエスト開始から10秒以上空ける。
        client = Client(2)
        client.session.get = Mock(return_value=Mock(status_code=200))
        with patch("housing.client.time.monotonic", side_effect=[100, 103, 110]), patch("housing.client.time.sleep") as sleep:
            client.request("https://suumo.jp/robots.txt")
            client.request("https://suumo.jp/chintai/")
        sleep.assert_called_once_with(7)
        self.assertEqual(client.count, 2)

    def test_robots_longer_interval(self):
        # robots.txtの指定が長ければ10秒よりも優先する。
        client = Client(2)
        client.session.get = Mock(return_value=Mock(status_code=200, text="User-agent: *\nCrawl-delay: 25\nDisallow:", headers={"Content-Type": "text/html"}, content=b"<html></html>"))
        with patch("housing.client.time.monotonic", return_value=100), patch("housing.client.time.sleep") as sleep:
            client.get("https://suumo.jp/chintai/")
        self.assertEqual(client.delay, 25)
        sleep.assert_called_once_with(25)
