"""候補の設備写真を分類して取得する。CIでは画像本体を保存しない。"""
import argparse
import csv
import time
import json
import re
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from bs4 import BeautifulSoup
from protego import Protego
from housing.client import AGENT, Client, StopSearch, valid_url, RETRYABLE_SERVER_ERRORS
from housing.__main__ import write
from housing.parser import DETAIL
from housing.multi import DEFERRED_DETAIL_ERRORS, check_budget

PHOTO_LABELS = {
    "bath": re.compile(r"バス[・･／/ ]?シャワー|浴室|浴槽|お風呂|風呂"),
    "floor-plan": re.compile(r"間取り|間取図|平面図"),
    "kitchen": re.compile(r"キッチン|台所"),
    "washer": re.compile(r"洗濯機|洗濯機置場|洗濯機置き場|防水パン"),
}
RETRY_SECONDS = 60
MAX_CONSECUTIVE_FAILURES = 2
TIME_BUDGET_SECONDS = 19800
IMAGE_HOST = re.compile(r"img[0-9]+\.suumo\.(?:com|jp)")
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

def classified_images(markup, page_url):
    # 画像の代替文字または近傍のキャプションを使い、別画像との混同を避ける。
    soup = BeautifulSoup(markup, "html.parser")
    results = {category: [] for category in PHOTO_LABELS}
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
        categories = [category for category, pattern in PHOTO_LABELS.items() if pattern.search(label)]
        if not categories:
            continue
        for key in ("data-src", "data-original", "src"):
            url = image_url(img.get(key), page_url)
            if url:
                for category in categories:
                    if url not in results[category]:
                        results[category].append(url)
                break
    return results

def bath_images(markup, page_url):
    return classified_images(markup, page_url)["bath"]

def fetch_image(client, url, robots_by_host):
    # 画像配信ホストにもrobots確認を行い、拒否・転送は回避しない。
    if image_url(url, url) != url:
        raise StopSearch("invalid-image-url", url)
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

def fetch_with_retry(operation, url, client, deadline):
    # 個別の一時的なサーバーエラーだけを1回再試行する。
    check_budget(client, deadline)
    try:
        return operation()
    except StopSearch as error:
        if error.url != url or str(error) not in RETRYABLE_SERVER_ERRORS:
            raise
        delay = max(RETRY_SECONDS, client.delay, error.retry_after)
        if time.monotonic() + delay >= deadline:
            raise StopSearch("time-limit") from None
        print(f"[再試行待ち] {url} / {delay}秒", flush=True)
        time.sleep(delay)
        check_budget(client, deadline)
    return operation()

def is_item_failure(error, url):
    return error.url == url and str(error) in (DEFERRED_DETAIL_ERRORS | RETRYABLE_SERVER_ERRORS)

def make_report(rows, entries, status, requests):
    # 未処理・確認待ちを明示し、写真を取得しただけで設備を確定しない。
    counts = {category: {"image-fetched": 0, "not-found": 0, "review-required": 0}
              for category in PHOTO_LABELS}
    results = [entries[row["url"]] for row in rows if row["url"] in entries]
    for item in results:
        for category, photo in item.get("photos", {}).items():
            if photo["status"] in counts[category]:
                counts[category][photo["status"]] += 1
    return {"status": status, "planned-count": len(rows), "requests": requests,
            "processed-count": sum(item["status"] in ("processed", "review-required") for item in results),
            "categories": counts, "results": results}

def save_report(path, rows, entries, status, requests):
    report = make_report(rows, entries, status, requests)
    write(path, report)
    return report

def export_review_csv(path, rows, entries):
    # 画像URLを種類別に並べ、判定欄は空欄のまま出力する。
    fields = ["name", "listing-url", "listing-status"]
    for category in PHOTO_LABELS:
        fields.extend((category + "-url", category + "-status"))
    fields.extend(("silver-bathtub", "bath-penalty", "washer-pan", "dishwasher-penalty", "layout-penalty"))
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            url = row["url"]
            item = entries.get(url, {})
            data = {"name": row["name"], "listing-url": url, "listing-status": item.get("status", "pending")}
            for category in PHOTO_LABELS:
                photo = item.get("photos", {}).get(category, {})
                data[category + "-url"] = photo.get("image-url", "")
                data[category + "-status"] = photo.get("status", "pending")
            writer.writerow({key: "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
                             for key, value in data.items()})

def collect(rows, client, report_path, deadline, local_images=None, entries=None):
    # 物件ページは1回だけ取得し、写真のURLが同一なら1回だけ実データを取得する。
    entries = entries if entries is not None else {}
    robots_by_host = {}
    status = "complete"
    consecutive_failures = 0
    print(f"[取得予定] {len(rows)}物件 / 最大{len(rows) * len(PHOTO_LABELS)}画像", flush=True)
    for index, row in enumerate(rows, 1):
        url = row["url"]
        previous = entries.get(url, {})
        if previous.get("status") in ("processed", "review-required"):
            continue
        item = {"name": row["name"], "listing-url": url, "status": "pending", "photos": {}}
        entries[url] = item
        try:
            if not valid_url(url) or not DETAIL.fullmatch(urlsplit(url).path):
                raise StopSearch("invalid-detail-url", url)
            try:
                markup = fetch_with_retry(lambda: client.get(url), url, client, deadline)
            except StopSearch as error:
                if not is_item_failure(error, url):
                    raise
                item["status"] = "review-required"
                item["reason"] = str(error)
                item["redirect-url"] = error.redirect_url
                consecutive_failures = consecutive_failures + 1 if str(error) in RETRYABLE_SERVER_ERRORS else 0
                save_report(report_path, rows, entries, "running", client.count)
                if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    raise
                continue
            selected = classified_images(markup, url)
            fetched = {}
            had_server_failure = False
            for category, urls in selected.items():
                if not urls:
                    item["photos"][category] = {"status": "not-found"}
                    continue
                photo_url = urls[0]
                if photo_url not in fetched:
                    try:
                        data, suffix, content_type = fetch_with_retry(
                            lambda: fetch_image(client, photo_url, robots_by_host), photo_url, client, deadline)
                        fetched[photo_url] = {"status": "image-fetched", "image-url": photo_url,
                                              "bytes": len(data), "content-type": content_type}
                        if local_images:
                            filename = urlsplit(url).path.strip("/").split("/")[-1] + "-" + category + suffix
                            (local_images / filename).write_bytes(data)
                            fetched[photo_url]["local-file"] = filename
                    except StopSearch as error:
                        if not is_item_failure(error, photo_url):
                            raise
                        fetched[photo_url] = {"status": "review-required", "image-url": photo_url, "reason": str(error)}
                        if str(error) in RETRYABLE_SERVER_ERRORS:
                            had_server_failure = True
                item["photos"][category] = fetched[photo_url]
                save_report(report_path, rows, entries, "running", client.count)
                # 連続失敗の際は次の画像へ進まない。
                if had_server_failure:
                    break
            item["status"] = "review-required" if had_server_failure or any(
                photo["status"] != "image-fetched" for photo in item["photos"].values()) else "processed"
            consecutive_failures = consecutive_failures + 1 if had_server_failure else 0
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                raise StopSearch("consecutive-server-errors", url)
        except StopSearch as error:
            item["status"] = "stopped"
            item["reason"] = str(error)
            item["request-url"] = error.url
            status = str(error)
            print(f"[停止] {url} / {error}", flush=True)
            break
        finally:
            save_report(report_path, rows, entries, "running", client.count)
            if index % 5 == 0 or index == len(rows):
                print(f"[画像進捗] {index}/{len(rows)}物件 / リクエスト{client.count}回", flush=True)
    if status == "complete" and any(item["status"] == "review-required" for item in entries.values()):
        status = "review-required"
    return save_report(report_path, rows, entries, status, client.count)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--count", type=int, default=SAMPLE_COUNT, help="0で全候補")
    parser.add_argument("--local-images", type=Path, help="個人PCでのみ画像本体を保存するディレクトリ")
    parser.add_argument("--resume", action="store_true", help="保存済みのメタデータから再開")
    args = parser.parse_args()
    if args.count < 0:
        parser.error("count must be nonnegative")
    if args.local_images:
        args.local_images.mkdir(parents=True, exist_ok=True)
    candidates = json.loads(args.candidates.read_text(encoding="utf-8"))
    rows = sorted({row["url"]: row for row in candidates}.values(),
                  key=lambda row: (row.get("commute-minutes") or 999, row["url"]))
    if args.count:
        rows = rows[:args.count]
    entries = {}
    if args.resume and args.report.exists():
        previous = json.loads(args.report.read_text(encoding="utf-8"))
        # 拒否・制限等の停止結果を自動で再試行しない。
        if previous["status"] not in ("complete", "review-required", "time-limit"):
            parser.error("previous stop requires review")
        entries = {item["listing-url"]: item for item in previous["results"]}
    client = Client()
    report = collect(rows, client, args.report, time.monotonic() + TIME_BUDGET_SECONDS, args.local_images, entries)
    export_review_csv(args.report.with_suffix(".csv"), rows, {item["listing-url"]: item for item in report["results"]})
    print(json.dumps({key: value for key, value in report.items() if key != "results"}, ensure_ascii=False), flush=True)
    return 0 if report["status"] in ("complete", "review-required", "time-limit") else 1

if __name__ == "__main__":
    raise SystemExit(main())
