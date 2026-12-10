"""検証済み浴室URLから個人PCへ画像を保存する。公開CIでは実行しない。"""
import argparse
import csv
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit
from housing.client import Client, StopSearch
from housing.multi import REVIEWED_EXCLUSIONS, DEFERRED_DETAIL_ERRORS
from housing.parser import DETAIL
from tools.photo_probe import fetch_image, fetch_with_retry, TIME_BUDGET_SECONDS

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("csv", type=Path)
    parser.add_argument("--output", type=Path, default=Path("local/bath-photos"))
    args = parser.parse_args()
    # 画像本体はGit管理外のlocal配下だけに保存する。
    root = Path("local").resolve()
    output = args.output.resolve()
    if root not in output.parents:
        parser.error("output must be inside local/")
    output.mkdir(parents=True, exist_ok=True)
    with args.csv.open(encoding="utf-8-sig", newline="") as file:
        rows = [row for row in csv.DictReader(file)
                if row["listing-url"] not in REVIEWED_EXCLUSIONS
                and row["bath-status"] == "image-fetched" and row["bath-url"]]
    client = Client()
    robots = {}
    deadline = time.monotonic() + TIME_BUDGET_SECONDS
    stop_reason = None
    print(f"[取得予定] {len(rows)}枚", flush=True)
    # 掲載IDをファイル名に使い、既に保存済みの画像を再取得しない。
    for index, row in enumerate(rows, 1):
        path = urlsplit(row["listing-url"]).path
        if not DETAIL.fullmatch(path):
            stop_reason = "invalid-detail-url"
            break
        listing_id = path.strip("/").split("/")[-1]
        url = row["bath-url"]
        if any((output / (listing_id + suffix)).is_file() for suffix in (".jpg", ".png", ".gif", ".webp")):
            continue
        try:
            data, suffix, _ = fetch_with_retry(lambda: fetch_image(client, url, robots), url, client, deadline)
            (output / (listing_id + suffix)).write_bytes(data)
        except StopSearch as error:
            # 個別の消失・転送は記録して続行。拒否や再試行失敗は停止する。
            print(f"[取得不可] {listing_id} / {error}", flush=True)
            if error.url != url or str(error) not in DEFERRED_DETAIL_ERRORS:
                stop_reason = str(error)
                break
        if index % 5 == 0 or index == len(rows):
            print(f"[進捗] {index}/{len(rows)}", flush=True)
    # 個人PCにだけZIPを作成する。途中停止の場合も取得済み画像は残す。
    archive = shutil.make_archive(str(output), "zip", root_dir=output)
    print(f"[保存] {archive}", flush=True)
    if stop_reason:
        print(f"[停止] {stop_reason}", flush=True)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
