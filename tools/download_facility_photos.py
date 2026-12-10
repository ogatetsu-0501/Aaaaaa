"""検証済み画像URLから種類別ZIPを作成する。"""
import argparse
import csv
import json
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit
from housing.client import Client, StopSearch, valid_url
from housing.multi import REVIEWED_EXCLUSIONS, DEFERRED_DETAIL_ERRORS
from housing.parser import DETAIL
from tools.photo_probe import fetch_image, fetch_with_retry, TIME_BUDGET_SECONDS

CATEGORIES = ("floor-plan", "kitchen")
SUFFIXES = (".jpg", ".png", ".gif", ".webp")

def plan_downloads(rows):
    # 確認済み対象外を除き、種類別に取得済みURLだけを計画する。
    planned = {category: {} for category in CATEGORIES}
    for row in rows:
        listing_url = row["listing-url"]
        if listing_url in REVIEWED_EXCLUSIONS:
            continue
        path = urlsplit(listing_url).path
        is_valid = valid_url(listing_url) and DETAIL.fullmatch(path)
        if not is_valid:
            raise ValueError("invalid listing URL")
        listing_id = path.strip("/").split("/")[-1]
        for category in CATEGORIES:
            photo_url = row.get(category + "-url")
            is_available = row.get(category + "-status") == "image-fetched" and bool(photo_url)
            if is_available:
                planned[category][listing_id] = photo_url
    return planned

def collect(planned, root, client, deadline):
    # 種類をまたいでも単一クライアントで直列取得し、拒否を受けたら全体を停止する。
    robots = {}
    saved_by_url = {}
    failures = []
    stop_reason = None
    total = sum(len(items) for items in planned.values())
    processed = 0
    for category, items in planned.items():
        output = root / (category + "-photos")
        output.mkdir(parents=True, exist_ok=True)
        for listing_id, url in items.items():
            try:
                existing = next((output / (listing_id + suffix) for suffix in SUFFIXES
                                 if (output / (listing_id + suffix)).is_file()), None)
                if existing:
                    saved_by_url[url] = existing
                elif url in saved_by_url:
                    source = saved_by_url[url]
                    shutil.copyfile(source, output / (listing_id + source.suffix))
                else:
                    data, suffix, _ = fetch_with_retry(lambda: fetch_image(client, url, robots), url, client, deadline)
                    destination = output / (listing_id + suffix)
                    destination.write_bytes(data)
                    saved_by_url[url] = destination
            except StopSearch as error:
                failures.append({"category": category, "listing-id": listing_id, "reason": str(error)})
                print(f"[取得不可] {category} / {listing_id} / {error}", flush=True)
                is_missing = error.url == url and str(error) in DEFERRED_DETAIL_ERRORS
                if not is_missing:
                    stop_reason = str(error)
                    break
            processed += 1
            if processed % 5 == 0 or processed == total:
                print(f"[進捗] {processed}/{total} / リクエスト{client.count}回", flush=True)
        if stop_reason:
            break
    # 部分結果でも種類別のZIPと件数を残す。未取得は成功扱いしない。
    report = {"status": stop_reason or "complete", "categories": {}, "failures": failures, "requests": client.count}
    for category, items in planned.items():
        output = root / (category + "-photos")
        output.mkdir(parents=True, exist_ok=True)
        archive = shutil.make_archive(str(output), "zip", root_dir=output)
        archived = sum(file.is_file() and file.suffix in SUFFIXES for file in output.iterdir())
        report["categories"][category] = {"expected-images": len(items), "archived-images": archived}
        print(f"[保存] {archive} / {archived}/{len(items)}枚", flush=True)
    if not stop_reason and failures:
        report["status"] = "review-required"
    return report

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("csv", type=Path)
    args = parser.parse_args()
    root = Path("local")
    root.mkdir(exist_ok=True)
    with args.csv.open(encoding="utf-8-sig", newline="") as file:
        planned = plan_downloads(csv.DictReader(file))
    print("[取得予定] " + json.dumps({category: len(items) for category, items in planned.items()}), flush=True)
    report = collect(planned, root, Client(), time.monotonic() + TIME_BUDGET_SECONDS)
    (root / "facility-archive-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report["status"] in ("complete", "review-required") else 1

if __name__ == "__main__":
    raise SystemExit(main())
