import unittest
from housing.commute import describe_form, search_url, search_form_data, FORM_URL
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
        params = parse_qs(urlsplit(search_url(config)).query)
        self.assertEqual(params["ta"], ["13"])
        self.assertEqual(params["ekInput"], ["00480"])
        self.assertEqual(params["tj"], ["80"])
        self.assertEqual(params["ct"], ["12.0"])
        self.assertEqual(params["co"], ["1", "2"])
        self.assertEqual(params["mb"], ["40"])
        self.assertEqual(len(params["md"]), 9)
        self.assertEqual(len(params["tc"]), 7)
        self.assertNotIn("0400601", params["tc"])

    def test_post_form_data(self):
        config = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
        data = search_form_data(config)
        self.assertEqual([value for name, value in data if name == "ekInput"], ["00480", "", "", ""])
        self.assertEqual([value for name, value in data if name == "tj"], ["80", "10", "10", "10"])
        self.assertEqual([value for name, value in data if name == "tc"], config["equipment-codes"])

    def test_submit_rejects_unapproved_action(self):
        from housing.client import Client
        with self.assertRaises(StopSearch):
            Client(2).submit_commute("https://suumo.jp/chintai/", [])
