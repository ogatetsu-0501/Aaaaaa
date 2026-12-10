"""アクセス制限とリクエスト間隔を管理する。"""
import time
from urllib.parse import urlsplit, urljoin, urlunsplit
import requests
from protego import Protego

AGENT = "PersonalHousingSearch/1.0"
ORIGIN = "https://suumo.jp"
MIN_REQUEST_INTERVAL_SECONDS = 10

class StopSearch(RuntimeError):
    def __init__(self, reason, url=None, redirect_url=None):
        super().__init__(reason)
        self.url = url
        self.redirect_url = redirect_url

def valid_url(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc == "suumo.jp" and (p.path.startswith("/chintai/") or p.path in ("/jj/chintai/kensaku/FR301FB005/", "/jj/chintai/ichiran/FR301FC001/"))

class Client:
    def __init__(self, limit=None):
        self.limit = limit
        self.count = 0
        self.last = None
        self.delay = MIN_REQUEST_INTERVAL_SECONDS
        self.robots = None
        self.session = requests.Session()
        self.session.headers["User-Agent"] = AGENT

    def request(self, url, data=None):
        # 最低10秒間隔で直列取得し、拒否やリダイレクトを回避しない。
        if self.limit is not None and self.count >= self.limit:
            raise StopSearch("request-limit")
        if self.last is not None:
            time.sleep(max(0, self.delay - (time.monotonic() - self.last)))
        self.count += 1
        self.last = time.monotonic()
        try:
            # POSTは公開の通勤検索フォームの送信に限る。
            if data is None:
                response = self.session.get(url, timeout=25, allow_redirects=False)
            else:
                response = self.session.post(url, data=data, timeout=25, allow_redirects=False)
        except requests.RequestException:
            raise StopSearch("network-error", url) from None
        if response.status_code != 200:
            # 転送先は記録するだけ。追跡せず、認証情報やクエリは保存しない。
            redirect_url = None
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if location:
                    target = urlsplit(urljoin(url, location))
                    if target.scheme in ("http", "https") and target.hostname:
                        redirect_url = urlunsplit((target.scheme, target.hostname, target.path, "", ""))
            raise StopSearch(f"http-{response.status_code}", url, redirect_url)
        return response

    def get(self, url):
        return self.fetch(url)

    def submit_commute(self, url, data):
        if url != ORIGIN + "/jj/chintai/kensaku/FR301FB005/":
            raise StopSearch("invalid-form-action")
        return self.fetch(url, data)

    def fetch(self, url, data=None):
        if not valid_url(url):
            raise StopSearch("invalid-url")
        if self.robots is None:
            response = self.request(ORIGIN + "/robots.txt")
            if "user-agent:" not in response.text.lower():
                raise StopSearch("invalid-robots", ORIGIN + "/robots.txt")
            self.robots = Protego.parse(response.text)
            self.delay = max(MIN_REQUEST_INTERVAL_SECONDS, self.robots.crawl_delay(AGENT) or 0)
        if not self.robots.can_fetch(url, AGENT):
            raise StopSearch("robots-disallowed", url)
        response = self.request(url, data)
        if "text/html" not in response.headers.get("Content-Type", "").lower():
            raise StopSearch("unexpected-content", url)
        return response.content
