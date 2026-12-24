"""採点、一覧抽出、詳細抽出、拒否時停止を検証する。"""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from housing.evaluator import evaluate
from housing.parser import amount, parse_list, parse_detail, listing_evidence, merge_listing_evidence, walking_minutes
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
        result = evaluate(dict(BASE, **{"parking": False}), CONFIG)
        self.assertFalse(result["candidate"])
    def test_pending(self):
        result = evaluate(dict(BASE, **{"parking": None}), CONFIG)
        self.assertIn("parking", result["pending"])
        self.assertEqual(result["deductions"], 0.5)
    def test_washer_pan_is_optional(self):
        # 防水パンの有無・未確認は採点と必須判定に影響しない。
        for value in (True, False, None):
            with self.subTest(washer_pan=value):
                result = evaluate(dict(BASE, **{"washer-pan": value}), CONFIG)
                self.assertTrue(result["candidate"])
                self.assertEqual(result["deductions"], 0)
                self.assertNotIn("washer-pan", result["pending"])
                self.assertNotIn("washer-pan", result["rejected"])
                self.assertNotIn("washer-pan", result["unknown"])
    def test_distances(self):
        result = evaluate(dict(BASE, **{"walk-minutes": 25, "commute-minutes": 80}), CONFIG)
        self.assertEqual(result["stars"], 4)

    def test_silver_bathtub_caps_rating(self):
        # 他の条件が満点でも銀色の浴槽は星3、候補から外す。
        result = evaluate(dict(BASE, **{"silver-bathtub": True}), CONFIG)
        self.assertEqual(result["stars"], 3)
        self.assertEqual(result["rating-cap"], 3)
        self.assertFalse(result["candidate"])

    def test_silver_bathtub_never_increases_rating(self):
        result = evaluate(dict(BASE, **{"silver-bathtub": True, "area": 20, "shared": 2, "work": 1}), CONFIG)
        self.assertEqual(result["stars"], 1)

    def test_bathtub_color_unknown_or_not_silver(self):
        # 不明は減点せず、確認済みの非銀色も従来通り評価する。
        unknown = evaluate(BASE, CONFIG)
        self.assertEqual(unknown["stars"], 5)
        self.assertIn("silver-bathtub", unknown["unknown"])
        known = evaluate(dict(BASE, **{"silver-bathtub": False}), CONFIG)
        self.assertEqual(known["stars"], 5)
        self.assertNotIn("silver-bathtub", known["unknown"])
        self.assertIsNone(known["rating-cap"])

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
    def test_detail_summary_fields(self):
        # 概要表にない上部の家賃・住所・アクセスを補完する。
        markup = '<h1>Test</h1><div>賃料・初期費用</div><div>8.9万円</div><dl><dt>管理費・共益費</dt><dd>7000円</dd><dt>所在地</dt><dd>東京都板橋区成増5</dd><dt>アクセス</dt><dd>地下鉄成増駅 歩15分 成増駅 歩13分</dd></dl><table><tr><th>構造</th><td>鉄筋コン</td></tr></table>'
        row = parse_detail(markup, "https://suumo.jp/chintai/bc_123/")
        self.assertEqual(row["rent-yen"], 89000)
        self.assertEqual(row["management-yen"], 7000)
        self.assertEqual(row["address"], "東京都板橋区成増5")
        self.assertEqual(row["walk-minutes"], 13)

    def test_listing_evidence_matches_listing_and_destination(self):
        markup = '<div class="cassetteitem"><div class="cassetteitem_detail-col1">東京都板橋区</div><div class="cassetteitem_detail-col2">成増駅 歩13分</div><div>岩本町駅（52分・1回） 秋葉原駅（60分・2回）</div><table><tr><td class="cassetteitem_price--rent">8.9万円</td><td class="cassetteitem_price--administration">7000円</td><td><a href="/chintai/bc_123/">詳細を見る</a></td></tr><tr><td class="cassetteitem_price--rent">9.9万円</td><td><a href="/chintai/bc_456/">詳細を見る</a></td></tr></table></div>'
        evidence = listing_evidence(markup, "https://suumo.jp/chintai/bc_123/", "岩本町")
        self.assertEqual(evidence["rent-yen"], 89000)
        self.assertEqual(evidence["commute-minutes"], 52)
        self.assertEqual(evidence["commute-transfers"], 1)
        self.assertEqual(evidence["walk-minutes"], 13)
        self.assertEqual(listing_evidence(markup, "https://suumo.jp/chintai/bc_999/", "岩本町"), {})
        other = listing_evidence(markup, "https://suumo.jp/chintai/bc_456/", "秋葉原")
        self.assertEqual(other["rent-yen"], 99000)
        self.assertEqual(other["commute-minutes"], 60)

    def test_merge_preserves_known_detail(self):
        row = {"rent-yen": 89000, "management-yen": 0, "address": None}
        merged = merge_listing_evidence(row, {"rent-yen": 90000, "management-yen": 7000, "address": "東京都"})
        self.assertEqual(merged, {"rent-yen": 89000, "management-yen": 0, "address": "東京都"})
        self.assertIsNone(walking_minutes("バス15分"))
        self.assertEqual(walking_minutes("歩15分 歩13分"), 13)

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

    def test_unlimited_client(self):
        # 明示的な上限なしでは60件を超えても件数を理由に停止しない。
        client = Client()
        client.count = 60
        client.session.get = Mock(return_value=Mock(status_code=200))
        client.request("https://suumo.jp/chintai/")
        self.assertEqual(client.count, 61)

    def test_redirect_records_destination_without_following(self):
        client = Client()
        client.session.get = Mock(return_value=Mock(status_code=301, headers={"Location": "/library/example/?token=secret"}))
        url = "https://suumo.jp/chintai/bc_123/"
        with self.assertRaisesRegex(StopSearch, "http-301") as error:
            client.request(url)
        self.assertEqual(error.exception.url, url)
        self.assertEqual(error.exception.redirect_url, "https://suumo.jp/library/example/")
        client.session.get.assert_called_once_with(url, timeout=25, allow_redirects=False)

    def test_retry_after_from_server(self):
        client = Client()
        client.session.get = Mock(return_value=Mock(status_code=503, headers={"Retry-After": "120"}))
        url = "https://suumo.jp/chintai/bc_123/"
        with self.assertRaisesRegex(StopSearch, "http-503") as error:
            client.request(url)
        self.assertEqual(error.exception.retry_after, 120)
        client.session.get.assert_called_once_with(url, timeout=25, allow_redirects=False)
