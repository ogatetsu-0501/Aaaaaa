import unittest
from unittest.mock import patch, Mock
from housing.commute import describe_form, search_url, search_patterns, filter_evidence, inspect_result, sample_urls, evaluate_sample, FORM_URL, LIST_URL
import json
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from housing.client import valid_url, StopSearch

class CommuteTest(unittest.TestCase):
    def test_form(self):
        forms = describe_form('<form method="get"><label><input type="radio" name="ta" value="13">東京都</label><select name="et"><option value="80">80分以内</option></select></form>')
        self.assertEqual(forms[0]["controls"][0]["label"], "東京都")
        self.assertEqual(forms[0]["controls"][1]["options"][0]["value"], "80")
        self.assertTrue(valid_url(FORM_URL))

    def test_unexpected_form(self):
        with self.assertRaises(StopSearch):
            describe_form("<h1>unexpected</h1>")

    def test_search_query(self):
        config = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
        url = search_url(config)
        self.assertTrue(url.startswith(LIST_URL + "?"))
        self.assertTrue(valid_url(url))
        params = parse_qs(urlsplit(url).query)
        self.assertEqual(params["shkr1"], ["03"])
        self.assertEqual(params["kz"], ["1"])
        self.assertEqual(params["ta"], [config["area-code"]])
        self.assertEqual(params["ekInput"], ["03950"])
        self.assertEqual(params["et"], ["20"])
        self.assertEqual(params["tj"], ["80"])
        self.assertEqual(params["ct"], ["12.0"])
        self.assertEqual(params["co"], ["1", "2"])
        self.assertEqual(params["mb"], ["40"])
        self.assertEqual(len(params["md"]), 9)
        self.assertEqual(len(params["tc"]), 7)
        self.assertNotIn("0400601", params["tc"])

    def test_search_patterns(self):
        base = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
        # 実行地域に依存せず、千葉県と東京都の両方の検索URLを検証する。
        for area, area_code in (("千葉県", "12"), ("東京都", "13")):
            with self.subTest(area=area):
                config = dict(base, **{"area": area, "area-code": area_code,
                                       "search-areas": [area]})
                patterns = search_patterns(config)
                self.assertEqual(len(patterns), 2)
                self.assertEqual(len({search_url(p) for p in patterns}), 2)
                self.assertEqual({p["area"] for p in patterns}, {area})
                self.assertEqual({p["destination"] for p in patterns}, {"秋葉原", "岩本町"})
                self.assertIn(config, patterns)
                for pattern in patterns:
                    params = parse_qs(urlsplit(search_url(pattern)).query)
                    self.assertEqual(params["ta"], [area_code])
                    self.assertEqual(params["et"], ["20"])

        # 実際の設定も、設定された地域と通勤先の組み合わせを生成する。
        patterns = search_patterns(base)
        self.assertIn(base, patterns)
        selected_areas = set(base["search-areas"])
        self.assertEqual({p["area"] for p in patterns}, selected_areas)
        self.assertEqual(len(patterns), len(selected_areas) * 2)

    def test_unconfigured_areas_keep_all_patterns(self):
        # 地域指定がない場合は従来の全都県検索が可能。
        config = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
        config.pop("search-areas")
        patterns = search_patterns(config)
        self.assertEqual(len(patterns), 14)
        self.assertEqual(len({search_url(p) for p in patterns}), 14)

    def test_invalid_search_areas(self):
        config = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
        for invalid in ([], ["未対応県"], "千葉県"):
            with self.subTest(invalid=invalid):
                config["search-areas"] = invalid
                with self.assertRaises(ValueError):
                    search_patterns(config)

    def test_filter_evidence_missing_is_not_verified(self):
        config = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
        result = filter_evidence('<input type="checkbox" name="tc" value="0400101" checked>', config)
        self.assertIn("tc", result["unverified-filters"])
        self.assertIn("mb", result["unverified-filters"])

    def test_submit_rejects_unapproved_action(self):
        from housing.client import Client
        with self.assertRaises(StopSearch):
            Client(2).submit_commute("https://suumo.jp/chintai/", [])

    def test_search_form_is_not_empty_property_list(self):
        markup = '<title>通勤検索</title><a id="search" class="js-search">この条件で検索する</a>'
        result = inspect_result(markup, FORM_URL)
        self.assertEqual(result["status"], "search-form-only")
        self.assertEqual(result["search-controls"][0]["id"], "search")
        self.assertNotIn("detail-count", result)

    def test_direct_property_list(self):
        markup = '<a href="/chintai/bc_123/">詳細を見る</a>'
        result = inspect_result(markup, FORM_URL)
        self.assertEqual(result["status"], "property-list")
        self.assertEqual(result["detail-links"], ["https://suumo.jp/chintai/bc_123/"])

    def test_unknown_page_is_not_zero_results(self):
        self.assertEqual(inspect_result("<h1>検索</h1>", FORM_URL)["status"], "search-response-unverified")

    def test_sample_urls(self):
        self.assertEqual(sample_urls(["a", "b", "c", "d", "e"], 3), ["a", "c", "e"])
        self.assertEqual(sample_urls(["a", "b"], 3), ["a", "b"])
        self.assertEqual(sample_urls(["a", "b"], 1), ["a"])
        self.assertEqual(sample_urls(["a"], 0), [])

    def test_sample_quality_reports_conflicts_and_missing(self):
        detail = {"rent-yen": 80000, "management-yen": 0, "address": "東京都", "walk-minutes": 10}
        evidence = {"rent-yen": 90000, "management-yen": 0, "commute-minutes": None}
        with patch("housing.commute.parse_detail", return_value=detail), patch("housing.commute.listing_evidence", return_value=evidence), patch("housing.commute.evaluate", side_effect=lambda row, config: row):
            result = evaluate_sample(Mock(), "", "https://suumo.jp/chintai/bc_123/", {"destination": "岩本町"}, {})
        self.assertEqual(result["missing-fields"], ["commute-minutes"])
        self.assertEqual(result["price-conflicts"], {"rent-yen": {"detail": 80000, "list": 90000}})
        self.assertEqual(result["detail"]["management-yen"], 0)
