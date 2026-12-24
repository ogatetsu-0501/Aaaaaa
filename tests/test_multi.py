"""複数都県・目的駅の統合と旧データの引き継ぎを検証する。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from housing.crawl import new_state
from housing.client import StopSearch
from housing.multi import initialize, prepare_patterns, collect, build_rows, summarize, REVIEWED_REDIRECT

ACTIVE_CONFIG = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
# 複数都県の既存テストには、意図的に地域制限のない設定を使う。
CONFIG = dict(ACTIVE_CONFIG, **{"area": "東京都", "area-code": "13"})
CONFIG.pop("search-areas")
SCORING = json.loads(Path("config/scoring.json").read_text(encoding="utf-8"))
URL = "https://suumo.jp/chintai/bc_123/"
OTHER = "https://suumo.jp/chintai/bc_456/"

class MultiTest(unittest.TestCase):
    def test_single_area_searches_both_stations(self):
        # 実行地域に依存せず、千葉県・東京都それぞれで両駅の検索を同じ状態に統合する。
        for area, area_code in (("千葉県", "12"), ("東京都", "13")):
            with self.subTest(area=area):
                config = dict(ACTIVE_CONFIG, **{"area": area, "area-code": area_code,
                                                "search-areas": [area]})
                state = initialize(None, config)
                for destination in ("岩本町", "秋葉原"):
                    patterns = prepare_patterns(state, config, destination)
                    self.assertEqual(len(patterns), 1)
                    self.assertEqual(patterns[0]["target"]["area"], area)
                    self.assertEqual(patterns[0]["target"]["destination"], destination)
                self.assertEqual(set(state["patterns"]),
                                 {area_code + "-03950", area_code + "-00480"})

    def test_old_area_checkpoint_is_rejected(self):
        old_state = initialize(None, CONFIG)
        with self.assertRaises(ValueError):
            initialize(old_state, ACTIVE_CONFIG)

    def test_migrate_and_reuse(self):
        old = new_state(CONFIG)
        old["pages"] = []
        old["seen-pages"] = [1]
        old["seen-details"] = [URL]
        old["evidence"] = {URL: {"commute-minutes": 40, "commute-transfers": 1}}
        old["rows"] = {URL: {"rent-yen": 89000, "commute-minutes": 40, "commute-transfers": 1}}
        state = initialize(old, CONFIG)
        patterns = prepare_patterns(state, CONFIG, "岩本町")
        self.assertEqual(len(patterns), 5)
        self.assertEqual(patterns[0]["pages"], [])
        self.assertEqual(state["details"][URL], {"rent-yen": 89000})
        self.assertEqual(patterns[0]["evidence"][URL]["commute-minutes"], 40)

    def test_cross_station_reuse_and_routes(self):
        state = initialize(None, CONFIG)
        first = prepare_patterns(state, CONFIG, "岩本町")[0]
        second = prepare_patterns(state, CONFIG, "秋葉原")[0]
        for pattern in (first, second):
            pattern["pages"] = []
        first["evidence"] = {URL: {"commute-minutes": 40, "commute-transfers": 1}}
        second["evidence"] = {URL: {"commute-minutes": 35, "commute-transfers": 0}, OTHER: {"commute-minutes": 50}}
        state["details"][URL] = {"rent-yen": 80000, "management-yen": 0, "address": "東京都", "walk-minutes": 10}
        client = Mock(limit=None, count=0)
        with tempfile.TemporaryDirectory() as folder, patch("housing.multi.parse_detail", return_value={"rent-yen": 85000}):
            status = collect(client, state, [second], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "complete")
        client.get.assert_called_once_with(OTHER)
        rows, _ = build_rows(state, SCORING)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[URL]["commute-routes"]["岩本町"]["minutes"], 40)
        self.assertEqual(rows[URL]["commute-routes"]["秋葉原"]["transfers"], 0)
        self.assertEqual(rows[URL]["commute-destination"], "秋葉原")
        self.assertEqual(summarize(state, [first, second], status, 1)["unique-listings"], 2)

    def test_reject_changed_conditions(self):
        old = new_state(CONFIG)
        changed = dict(CONFIG, **{"walk-max-minutes": 15})
        with self.assertRaises(ValueError):
            initialize(old, changed)

    def test_form_only_does_not_discard_other_areas(self):
        # 一地域のフォーム応答を0件扱いせず、別地域の既知物件を取得する。
        state = initialize(None, CONFIG)
        first, second = prepare_patterns(state, CONFIG, "岩本町")[:2]
        second["pages"] = []
        second["evidence"] = {OTHER: {"commute-minutes": 50}}
        client = Mock(limit=None, count=0)
        with tempfile.TemporaryDirectory() as folder, patch("housing.multi.read_page", side_effect=StopSearch("search-form-only")), patch("housing.multi.parse_detail", return_value={"rent-yen": 85000}):
            status = collect(client, state, [first, second], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "list-review-required")
        self.assertTrue(first["pages"])
        self.assertIn(OTHER, state["details"])
        self.assertFalse(summarize(state, [first, second], status, 1)["complete"])

    def test_denial_stops_all_collection(self):
        state = initialize(None, CONFIG)
        first, second = prepare_patterns(state, CONFIG, "岩本町")[:2]
        second["pages"] = []
        second["evidence"] = {OTHER: {}}
        client = Mock(limit=None, count=0)
        with tempfile.TemporaryDirectory() as folder, patch("housing.multi.read_page", side_effect=StopSearch("http-403")):
            status = collect(client, state, [first, second], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "http-403")
        client.get.assert_not_called()

    def test_confirmed_excluded_areas_for_both_destinations(self):
        # 両駅とも利用者確認済みの5都県のみを対象とする。
        state = initialize(None, CONFIG)
        first = prepare_patterns(state, CONFIG, "岩本町")
        second = prepare_patterns(state, CONFIG, "秋葉原")
        self.assertEqual({p["target"]["area"] for p in first},
                         {"東京都", "神奈川県", "埼玉県", "千葉県", "茨城県"})
        self.assertEqual({p["target"]["area"] for p in second},
                         {"東京都", "神奈川県", "埼玉県", "千葉県", "茨城県"})

    def test_reviewed_redirect_is_excluded_and_reported(self):
        state = initialize(None, CONFIG)
        pattern = prepare_patterns(state, CONFIG, "岩本町")[0]
        pattern["pages"] = []
        pattern["evidence"] = {REVIEWED_REDIRECT: {}, OTHER: {}}
        client = Mock(limit=None, count=0)
        with tempfile.TemporaryDirectory() as folder, patch("housing.multi.parse_detail", return_value={"rent-yen": 85000}):
            status = collect(client, state, [pattern], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "complete")
        client.get.assert_called_once_with(OTHER)
        report = summarize(state, [pattern], status, 1)
        self.assertEqual(report["details-read"], 1)
        self.assertEqual(report["deferred-details"], 0)
        self.assertEqual(report["excluded-details"], 1)
        self.assertTrue(report["complete"])
        self.assertEqual(state["page-errors"]["detail:" + REVIEWED_REDIRECT]["reason"], "http-301")

    def test_unreviewed_detail_failure_records_url_and_stops(self):
        state = initialize(None, CONFIG)
        pattern = prepare_patterns(state, CONFIG, "岩本町")[0]
        pattern["pages"] = []
        pattern["evidence"] = {URL: {}, OTHER: {}}
        client = Mock(limit=None, count=0)
        client.get.side_effect = StopSearch("http-403", URL)
        with tempfile.TemporaryDirectory() as folder:
            status = collect(client, state, [pattern], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "http-403")
        client.get.assert_called_once_with(URL)
        self.assertEqual(state["page-errors"]["detail:" + URL]["request-url"], URL)
        self.assertEqual(state["page-errors"]["detail:" + URL]["status"], "stopped")

    def test_listing_redirect_or_gone_is_deferred(self):
        # 個別の物件だけ保留にして、次の物件へ進む。
        for reason in ("http-301", "http-302", "http-404", "http-410"):
            with self.subTest(reason=reason):
                state = initialize(None, CONFIG)
                pattern = prepare_patterns(state, CONFIG, "岩本町")[0]
                pattern["pages"] = []
                pattern["evidence"] = {URL: {}, OTHER: {}}
                client = Mock(limit=None, count=0)
                client.get.side_effect = [StopSearch(reason, URL, "https://suumo.jp/library/example/"), b""]
                with tempfile.TemporaryDirectory() as folder, patch("housing.multi.parse_detail", return_value={"rent-yen": 85000}):
                    status = collect(client, state, [pattern], Path(folder) / "checkpoint.json")
                self.assertEqual(status, "detail-review-required")
                self.assertEqual(client.get.call_count, 2)
                self.assertIn(OTHER, state["details"])
                self.assertNotIn(URL, state["details"])
                entry = state["page-errors"]["detail:" + URL]
                self.assertEqual(entry["status"], "deferred")
                self.assertEqual(entry["redirect-url"], "https://suumo.jp/library/example/")
                report = summarize(state, [pattern], status, 2)
                self.assertEqual(report["deferred-details"], 1)
                self.assertEqual(report["unprocessed-details"], 0)

    def test_robots_redirect_and_rate_limit_stop(self):
        # 物件個別のエラーとサイト全体の異常を混同しない。
        for reason, request_url in (("http-301", "https://suumo.jp/robots.txt"), ("http-429", URL)):
            with self.subTest(reason=reason):
                state = initialize(None, CONFIG)
                pattern = prepare_patterns(state, CONFIG, "岩本町")[0]
                pattern["pages"] = []
                pattern["evidence"] = {URL: {}, OTHER: {}}
                client = Mock(limit=None, count=0)
                client.get.side_effect = StopSearch(reason, request_url)
                with tempfile.TemporaryDirectory() as folder:
                    status = collect(client, state, [pattern], Path(folder) / "checkpoint.json")
                self.assertEqual(status, reason)
                client.get.assert_called_once_with(URL)
                self.assertEqual(state["page-errors"]["detail:" + URL]["status"], "stopped")

    def test_restore_stopped_listing_redirect(self):
        state = initialize(None, CONFIG)
        pattern = prepare_patterns(state, CONFIG, "岩本町")[0]
        pattern["pages"] = []
        pattern["evidence"] = {URL: {}, OTHER: {}}
        state["page-errors"] = {"detail:" + URL: {"stage": "detail", "url": URL, "request-url": URL, "reason": "http-301", "status": "stopped"}}
        client = Mock(limit=None, count=0)
        with tempfile.TemporaryDirectory() as folder, patch("housing.multi.parse_detail", return_value={"rent-yen": 85000}):
            status = collect(client, state, [pattern], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "detail-review-required")
        client.get.assert_called_once_with(OTHER)
        self.assertEqual(state["page-errors"]["detail:" + URL]["status"], "deferred")

    def test_server_retry_succeeds_and_records_recovery(self):
        state = initialize(None, CONFIG)
        pattern = prepare_patterns(state, CONFIG, "岩本町")[0]
        pattern["pages"] = []
        pattern["evidence"] = {URL: {}, OTHER: {}}
        client = Mock(limit=None, count=0, delay=10)
        client.get.side_effect = [StopSearch("http-500", URL), b"", b""]
        with tempfile.TemporaryDirectory() as folder, patch("housing.multi.time.sleep") as wait, patch("housing.multi.parse_detail", return_value={"rent-yen": 85000}):
            status = collect(client, state, [pattern], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "complete")
        wait.assert_called_once_with(60)
        self.assertEqual([call.args[0] for call in client.get.call_args_list], [URL, URL, OTHER])
        entry = state["page-errors"]["detail:" + URL]
        self.assertEqual(entry["status"], "resolved")
        self.assertEqual(entry["retry-count"], 1)

    def test_server_retry_failure_defers_one_listing(self):
        for reason in ("http-500", "http-502", "http-503", "http-504"):
            with self.subTest(reason=reason):
                state = initialize(None, CONFIG)
                pattern = prepare_patterns(state, CONFIG, "岩本町")[0]
                pattern["pages"] = []
                pattern["evidence"] = {URL: {}, OTHER: {}}
                client = Mock(limit=None, count=0, delay=10)
                client.get.side_effect = [StopSearch(reason, URL, retry_after=90), StopSearch(reason, URL), b""]
                with tempfile.TemporaryDirectory() as folder, patch("housing.multi.time.sleep") as wait, patch("housing.multi.parse_detail", return_value={"rent-yen": 85000}):
                    status = collect(client, state, [pattern], Path(folder) / "checkpoint.json")
                self.assertEqual(status, "detail-review-required")
                wait.assert_called_once_with(90)
                self.assertIn(OTHER, state["details"])
                self.assertNotIn(URL, state["details"])
                self.assertEqual(state["page-errors"]["detail:" + URL]["retry-count"], 1)

    def test_two_consecutive_persistent_server_errors_stop(self):
        state = initialize(None, CONFIG)
        pattern = prepare_patterns(state, CONFIG, "岩本町")[0]
        pattern["pages"] = []
        third = "https://suumo.jp/chintai/bc_789/"
        pattern["evidence"] = {URL: {}, OTHER: {}, third: {}}
        client = Mock(limit=None, count=0, delay=10)
        client.get.side_effect = [StopSearch("http-500", URL), StopSearch("http-500", URL),
                                  StopSearch("http-503", OTHER), StopSearch("http-503", OTHER)]
        with tempfile.TemporaryDirectory() as folder, patch("housing.multi.time.sleep") as wait:
            status = collect(client, state, [pattern], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "http-503")
        self.assertEqual(wait.call_count, 2)
        self.assertEqual([call.args[0] for call in client.get.call_args_list], [URL, URL, OTHER, OTHER])
        self.assertEqual(state["page-errors"]["detail:" + URL]["status"], "deferred")
        self.assertEqual(state["page-errors"]["detail:" + OTHER]["status"], "stopped")

    def test_retry_receives_denial_and_stops(self):
        state = initialize(None, CONFIG)
        pattern = prepare_patterns(state, CONFIG, "岩本町")[0]
        pattern["pages"] = []
        pattern["evidence"] = {URL: {}, OTHER: {}}
        client = Mock(limit=None, count=0, delay=10)
        client.get.side_effect = [StopSearch("http-500", URL), StopSearch("http-429", URL)]
        with tempfile.TemporaryDirectory() as folder, patch("housing.multi.time.sleep"):
            status = collect(client, state, [pattern], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "http-429")
        self.assertEqual(client.get.call_count, 2)
        entry = state["page-errors"]["detail:" + URL]
        self.assertEqual(entry["initial-reason"], "http-500")
        self.assertEqual(entry["reason"], "http-429")
        self.assertEqual(entry["status"], "stopped")

    def test_confirmed_library_redirect_not_retried_in_akihabara(self):
        # 岩本町で確認した対象外掲載が秋葉原にも出た場合、再取得しない。
        state = initialize(None, CONFIG)
        first = prepare_patterns(state, CONFIG, "岩本町")[0]
        second = prepare_patterns(state, CONFIG, "秋葉原")[0]
        for pattern in (first, second):
            pattern["pages"] = []
        first["evidence"] = {REVIEWED_REDIRECT: {}, URL: {}}
        second["evidence"] = {REVIEWED_REDIRECT: {}, URL: {}, OTHER: {}}
        state["details"][URL] = {"rent-yen": 80000}
        client = Mock(limit=None, count=0)
        with tempfile.TemporaryDirectory() as folder, patch("housing.multi.parse_detail", return_value={"rent-yen": 85000}):
            status = collect(client, state, [second], Path(folder) / "checkpoint.json")
        self.assertEqual(status, "complete")
        client.get.assert_called_once_with(OTHER)
        report = summarize(state, [second], status, 1)
        self.assertEqual(report["excluded-details"], 1)
        self.assertEqual(report["unprocessed-details"], 0)
        self.assertEqual(state["page-errors"]["detail:" + REVIEWED_REDIRECT]["status"], "excluded")

    def test_confirmed_unavailable_cached_listing_is_not_exported(self):
        # 写真確認時に対象外と判明した掲載は保存済みでも候補出力から外す。
        url = "https://suumo.jp/chintai/bc_100535311925/"
        state = initialize(None, CONFIG)
        pattern = prepare_patterns(state, CONFIG, "秋葉原")[0]
        pattern["pages"] = []
        pattern["evidence"] = {url: {}, OTHER: {}}
        state["details"] = {url: {"rent-yen": 85000}, OTHER: {"rent-yen": 90000}}
        rows, quality = build_rows(state, SCORING)
        self.assertNotIn(url, rows)
        self.assertNotIn(url, quality)
        self.assertIn(url, state["details"])
        self.assertIn(OTHER, rows)
