"""今回の全掲載IDを元の比較順位順に処理し、写真確認用に保存する。"""
import argparse
import json
import re
import time
from pathlib import Path

def ordered_rows(sources, order_path):
    # 元の検索結果と順位表のURL集合が完全一致していることを先に確認する。
    entries = {}
    for source in sources:
        for row in json.loads(source.read_text(encoding="utf-8")):
            url = row["url"]
            if url in entries:
                raise ValueError(f"duplicate source URL: {url}")
            entries[url] = row
    order = json.loads(order_path.read_text(encoding="utf-8"))
    if len(order) != len(set(order)) or set(order) != set(entries):
        raise ValueError("ranked URL list does not match search results")
    return [entries[url] for url in order]


def run(args):
    from housing.client import Client
    from tools import photo_probe

    # 取得済みコードのアクセス制限・検証・途中停止判定をそのまま利用する。
    rows = ordered_rows(args.sources, args.order)
    if len(rows) != 589 or not 1 <= args.start <= args.end <= len(rows):
        raise ValueError("unexpected listing count or batch boundaries")
    rows = rows[args.start - 1:args.end]
    print(f"順位{args.start}〜{args.end} / {len(rows)}件", flush=True)

    # 内装とトイレ写真も採点対象に追加する。画像の種類はキャプションで判定する。
    photo_probe.PHOTO_LABELS.update({
        "living": re.compile(r"居室|リビング|洋室|ダイニング"),
        "toilet": re.compile(r"トイレ|温水洗浄便座"),
    })
    args.images.mkdir(parents=True, exist_ok=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    report = photo_probe.collect(
        rows, Client(), args.report,
        time.monotonic() + photo_probe.TIME_BUDGET_SECONDS, args.images,
    )
    entries = {item["listing-url"]: item for item in report["results"]}
    photo_probe.export_review_csv(args.report.with_suffix(".csv"), rows, entries)
    summary = {key: value for key, value in report.items() if key != "results"}
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    # アクセス拒否、時間制限などの場合は以降のバッチを実行しない。
    complete = report["status"] in ("complete", "review-required")
    return 0 if complete and report["processed-count"] == len(rows) else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sources", nargs=2, type=Path, required=True)
    parser.add_argument("--order", type=Path, required=True)
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--end", type=int, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
