import unittest
from housing.commute import describe_form, FORM_URL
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
