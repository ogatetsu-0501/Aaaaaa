"""浴室画像の抽出と画像ホストの制限を検証する。"""
import unittest
from tools.photo_probe import bath_images, image_url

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
