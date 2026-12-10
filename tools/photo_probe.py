"""候補の浴室画像を少数だけ検証する。CIでは画像本体を保存しない。"""
import argparse
import json
import re
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from bs4 import BeautifulSoup
from protego import Protego
from housing.client import AGENT, Client, StopSearch, valid_url
from housing.parser import DETAIL

BATH_LABEL = re.compile(r"バス[・･／/ ]?シャワー|浴室|浴槽|お風呂|風呂")
IMAGE_HOST = re.compile(r"img[0-9]+\.suumo\.(?:com|jp)")
MAX_SAMPLE_COUNT = 3
MAX_REQUESTS = 12
SAMPLE_COUNT = 2

def image_url(value, page_url):
    # 掲載HTMLに実在するSUUMOの画像ホストだけを対象とする。
    if not value:
        return None
    url = urljoin(page_url, value)
    target = urlsplit(url)
    if target.scheme != "https" or not IMAGE_HOST.fullmatch(target.netloc):
        return None
    return url

def bath_images(markup, page_url):
    # 画像の代替文字または近傍のキャプションを使い、別画像との混同を避ける。
    soup = BeautifulSoup(markup, "html.parser")
    results = []
    for img in soup.find_all("img"):
        label = " ".join(str(img.get(key, "")) for key in ("alt", "title", "data-title", "data-caption"))
        for parent in list(img.parents)[:3]:
            if parent.name not in ("div", "li", "figure", "a"):
                continue
            if len(parent.find_all("img")) != 1:
                break
            caption = parent.get_text(" ", strip=True)
            if len(caption) <= 100:
                label += " " + caption
            label += " " + str(parent.get("data-title", "")) + " " + str(parent.get("data-caption", ""))
        if not BATH_LABEL.search(label):
            continue
        for key in ("data-src", "data-original", "src"):
            url = image_url(img.get(key), page_url)
            if url and url not in results:
                results.append(url)
                break
    return results

def fetch_image(client, url, robots_by_host):
    # 画像配信ホストにもrobots確認を行い、拒否・転送は回避しない。
    host = urlsplit(url).netloc
    if host not in robots_by_host:
        robots_url = "https://" + host + "/robots.txt"
        try:
            response = client.request(robots_url)
        except StopSearch as error:
            # robots.txtが存在しない場合だけ、ルール未設定として扱う。
            if str(error) not in ("http-404", "http-410"):
                raise
            robots_by_host[host] = Protego.parse("")
        else:
            if "user-agent:" not in response.text.lower():
                raise StopSearch("invalid-image-robots", robots_url)
            robots_by_host[host] = Protego.parse(response.text)
    robots = robots_by_host[host]
    if not robots.can_fetch(url, AGENT):
        raise StopSearch("robots-disallowed", url)
    client.delay = max(client.delay, robots.crawl_delay(AGENT) or 0)
    response = client.request(url)
    data = response.content
    # HTMLのエラーページを画像と誤認しない。形式と実データを確認する。
    content_type = response.headers.get("Content-Type", "").split(";")[0].lower()
    signatures = {
        "image/jpeg": (b"\xff\xd8\xff", ".jpg"),
        "image/png": (b"\x89PNG\r\n\x1a\n", ".png"),
        "image/gif": (b"GIF8", ".gif"),
        "image/webp": (b"RIFF", ".webp"),
    }
    signature = signatures.get(content_type)
    if not signature or not data.startswith(signature[0]):
        raise StopSearch("unexpected-image-content", url)
    if content_type == "image/webp" and data[8:12] != b"WEBP":
        raise StopSearch("unexpected-image-content", url)
    return data, signature[1], content_type

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--count", type=int, choices=range(1, MAX_SAMPLE_COUNT + 1), default=SAMPLE_COUNT)
    parser.add_argument("--local-images", type=Path, help="個人PCでのみ画像本体を保存するディレクトリ")
    args = parser.parse_args()
    if args.local_images:
        args.local_images.mkdir(parents=True, exist_ok=True)
    candidates = json.loads(args.candidates.read_text(encoding="utf-8"))
    # 通勤時間が短い候補から、異なる掲載IDの少数サンプルを選ぶ。
    rows = sorted(candidates, key=lambda row: (row.get("commute-minutes") or 999, row["url"]))[:args.count]
    client = Client(MAX_REQUESTS)
    robots_by_host = {}
    results = []
    status = "complete"
    for row in rows:
        url = row["url"]
        item = {"name": row["name"], "listing-url": url}
        results.append(item)
        try:
            if not valid_url(url) or not DETAIL.fullmatch(urlsplit(url).path):
                raise StopSearch("invalid-detail-url", url)
            photos = bath_images(client.get(url), url)
            item["bath-photo-count"] = len(photos)
            if not photos:
                item["status"] = "bath-photo-not-found"
                continue
            # 試験では物件ごとに浴室画像1枚だけ取得する。
            photo = photos[0]
            item["image-url"] = photo
            data, suffix, content_type = fetch_image(client, photo, robots_by_host)
            item.update({"status": "image-fetched", "bytes": len(data), "content-type": content_type})
            if args.local_images:
                filename = urlsplit(url).path.strip("/").split("/")[-1] + suffix
                (args.local_images / filename).write_bytes(data)
        except StopSearch as error:
            item.update({"status": str(error), "request-url": error.url})
            status = "stopped"
            break
    report = {"status": status, "sample-count": len(rows), "requests": client.count, "results": results}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 1 if status == "stopped" else 0

if __name__ == "__main__":
    raise SystemExit(main())
