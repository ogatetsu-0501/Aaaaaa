"""複数の都県・目的駅を巡回し、同じ掲載IDの物件詳細を共有する。"""
import argparse
import json
import os
import time
from pathlib import Path
from .__main__ import read, write, export
from .client import Client, StopSearch, valid_url
from .commute import search_patterns, search_url, evaluate_evidence, DESTINATIONS
from .crawl import CHECKPOINT, PROGRESS_INTERVAL, new_state, read_page
from .parser import parse_detail, DETAIL
from urllib.parse import urlsplit

VERSION = 2
ROUTE_FIELDS = ("commute-minutes", "commute-transfers")
# 利用者が岩本町検索で該当物件なしと確認した地域。秋葉原の検索条件は変更しない。
EXCLUDED_AREAS = {"岩本町": {"栃木県", "群馬県"}}

def pattern_id(config):
    return config["area-code"] + "-" + config["station-code"]

def selected_patterns(config, destination):
    # 明示的に除外された地域だけを省く。別の目的駅には影響させない。
    excluded = EXCLUDED_AREAS.get(destination, set())
    return [pattern for pattern in search_patterns(config)
            if pattern["destination"] == destination and pattern["area"] not in excluded]

def shared_detail(row):
    # 目的駅固有の情報・以前の採点結果は共通キャッシュに入れない。
    excluded = set(ROUTE_FIELDS) | {"penalties", "unknown", "deductions", "stars", "rejected",
        "pending", "candidate", "known-monthly-yen", "data-quality-pending"}
    return {key: value for key, value in row.items() if key not in excluded}

def initialize(saved, config):
    # 単一検索の旧チェックポイントを移行し、取得済み詳細をそのまま再利用する。
    if saved is None:
        return {"version": VERSION, "config": config, "patterns": {}, "details": {}}
    if saved.get("version") == VERSION and saved.get("config") == config:
        return saved
    if saved.get("version") != 1 or saved.get("target") not in search_patterns(config):
        raise ValueError("checkpoint schema or search conditions changed")
    old = saved["target"]
    if saved.get("seed") != search_url(old):
        raise ValueError("checkpoint seed mismatch")
    state = {"version": VERSION, "config": config, "patterns": {},
             "details": {url: shared_detail(row) for url, row in saved["rows"].items()}}
    # 保存済みの一覧証拠と品質情報を残す。過去の評価済み行は重複保持しない。
    pattern = dict(saved)
    pattern["rows"] = {}
    state["patterns"][pattern_id(old)] = pattern
    return state

def prepare_patterns(state, config, destination):
    # 対象を追加しても既存のエリアの一覧・詳細は初期化しない。
    for config_item in selected_patterns(config, destination):
        key = pattern_id(config_item)
        if key not in state["patterns"]:
            state["patterns"][key] = new_state(config_item)
    return [state["patterns"][pattern_id(item)] for item in selected_patterns(config, destination)]

def listing_index(patterns):
    # 掲載URLを共通キーにし、各都県・目的駅の検索証拠を別々に保持する。
    index = {}
    for pattern in patterns:
        for url, evidence in pattern["evidence"].items():
            index.setdefault(url, []).append((pattern, evidence))
    return index

def check_budget(client, deadline):
    # 件数上限は任意。Actionsの実行時間上限に達する前に保存して終了する。
    if client.limit is not None and client.count >= client.limit:
        raise StopSearch("request-limit")
    if deadline is not None and time.monotonic() >= deadline:
        raise StopSearch("time-limit")

def collect(client, state, patterns, checkpoint, deadline=None):
    status = "complete"
    initial = len(state["details"])
    unresolved = []
    try:
        print(f"[開始] 共通キャッシュ詳細 {initial}件", flush=True)
        # 先に全都県の一覧を確定して、重複を除いた新規取得数を把握する。
        for pattern in patterns:
            target = pattern["target"]
            label = target["area"] + "×" + target["destination"]
            print(f'[検索] {label} / 一覧取得済み {len(pattern["seen-pages"])}ページ', flush=True)
            while pattern["pages"]:
                check_budget(client, deadline)
                try:
                    read_page(client, pattern)
                except StopSearch as error:
                    # 検索フォームだけが返る地域は未確認のまま残す。
                    # HTTP拒否・robots拒否・その他の異常は全体を停止する。
                    if str(error) != "search-form-only":
                        raise
                    unresolved.append(label)
                    write(checkpoint, state)
                    print(f'[一覧確認待ち] {label} / {json.dumps(pattern.get("list-diagnostic", {}), ensure_ascii=False)}', flush=True)
                    break
                write(checkpoint, state)
                print(f'[一覧] {label} / {len(pattern["seen-pages"])}ページ / {len(pattern["evidence"])}件', flush=True)
            if not pattern["pages"]:
                print(f'[一覧完了] {label} / {len(pattern["evidence"])}件', flush=True)
        index = listing_index(patterns)
        pending = [url for url in index if url not in state["details"]]
        reused = len(index) - len(pending)
        total = len(index)
        planned = len(pending)
        scope = "確認済み一覧" if unresolved else "全"
        print(f"[取得予定] {scope}{total}件 / 詳細再利用{reused}件 / 今回取得予定{planned}件", flush=True)
        if unresolved:
            print(f"[未確定地域] {'、'.join(unresolved)}", flush=True)
        for count, url in enumerate(pending, 1):
            check_budget(client, deadline)
            if not valid_url(url) or not DETAIL.fullmatch(urlsplit(url).path):
                raise StopSearch("invalid-detail-url")
            # 一つの掲載IDの詳細ページは一度だけ取得する。
            state["details"][url] = shared_detail(parse_detail(client.get(url), url))
            write(checkpoint, state)
            if count % PROGRESS_INTERVAL == 0 or count == planned:
                print(f"[詳細] 今回 {count}/{planned}件 / 累計 {reused + count}/{total}件 / 残り {planned - count}件", flush=True)
        if unresolved:
            status = "list-review-required"
    except StopSearch as error:
        status = str(error)
        print(f'[停止] {status} / 共通キャッシュ詳細 {len(state["details"])}件', flush=True)
    write(checkpoint, state)
    return status

def build_rows(state, scoring):
    # 全取得済みパターンを統合する。駅固有の通勤情報を上書きしない。
    # 除外地域の古い保存データは消さず、今回の統合結果からだけ外す。
    active = [pattern for pattern in state["patterns"].values()
              if pattern["target"]["area"] not in EXCLUDED_AREAS.get(pattern["target"]["destination"], set())]
    index = listing_index(active)
    rows, quality = {}, {}
    for url, matches in index.items():
        if url not in state["details"]:
            continue
        routes = {}
        evaluated = []
        for pattern, evidence in matches:
            target = pattern["target"]
            station = target["destination"]
            result = evaluate_evidence(state["details"][url], evidence, scoring)
            row = result["detail"]
            issue = {"missing-fields": result["missing-fields"], "price-conflicts": result["price-conflicts"]}
            row["data-quality-pending"] = bool(issue["missing-fields"] or issue["price-conflicts"])
            minutes = row.get("commute-minutes")
            transfers = row.get("commute-transfers")
            # 通勤時間が明記された検索を優先し、同じ駅なら短い経路を保持する。
            route = {"area": target["area"], "minutes": minutes, "transfers": transfers}
            previous = routes.get(station)
            if previous is None or (minutes is not None and (previous["minutes"] is None or minutes < previous["minutes"])):
                routes[station] = route
            evaluated.append((row, station, issue))
        # OR検索なので、確認済み通勤情報のある最も有利な評価を採用する。
        row, station, issue = min(evaluated, key=lambda item: (
            item[0].get("commute-minutes") is None,
            item[0]["data-quality-pending"], item[0]["deductions"],
            item[0].get("commute-minutes") if item[0].get("commute-minutes") is not None else float("inf")))
        row["commute-destination"] = station
        row["commute-routes"] = routes
        rows[url] = row
        quality[url] = issue
    return rows, quality

def summarize(state, patterns, status, requests):
    index = listing_index(patterns)
    areas = []
    for pattern in patterns:
        urls = pattern["evidence"]
        complete_details = sum(url in state["details"] for url in urls)
        areas.append({"area": pattern["target"]["area"], "destination": pattern["target"]["destination"],
            "pages-read": len(pattern["seen-pages"]), "listings": len(urls),
            "details-read": complete_details, "list-complete": not pattern["pages"],
            "list-diagnostic": pattern.get("list-diagnostic"),
            "complete": not pattern["pages"] and complete_details == len(urls)})
    return {"status": status, "complete": status == "complete" and all(area["complete"] for area in areas),
            "requests": requests, "areas": areas, "unique-listings": len(index),
            "details-read": sum(url in state["details"] for url in index),
            "remaining-details": sum(url not in state["details"] for url in index),
            "cache-size": len(state["details"])}

def main():
    parser = argparse.ArgumentParser()
    raw_limit = os.environ.get("REQUEST_LIMIT", "").strip()
    parser.add_argument("--limit", type=int, default=int(raw_limit) if raw_limit else None)
    parser.add_argument("--destination", choices=tuple(DESTINATIONS), default="岩本町")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 2:
        parser.error("limit must be at least 2")
    config = read(Path("config/commute.json"), {})
    try:
        state = initialize(read(CHECKPOINT, None), config)
    except ValueError as error:
        parser.error(str(error))
    patterns = prepare_patterns(state, config, args.destination)
    excluded = sorted(EXCLUDED_AREAS.get(args.destination, set()))
    if excluded:
        print(f'[対象外] {args.destination}: { "、".join(excluded)}（利用者確認済み）', flush=True)
    scoring = read(Path("config/scoring.json"), {})
    # CIでは6時間の強制終了を避けるため、保存用の余裕時間を確保する。
    budget = os.environ.get("SEARCH_TIME_BUDGET_SECONDS", "").strip()
    deadline = time.monotonic() + int(budget) if budget else None
    client = Client(args.limit)
    status = collect(client, state, patterns, CHECKPOINT, deadline)
    report = summarize(state, patterns, status, client.count)
    report["excluded-areas"] = excluded
    rows, quality = build_rows(state, scoring)
    report["quality-pending"] = sum(row["data-quality-pending"] for row in rows.values())
    Path("output").mkdir(exist_ok=True)
    write(Path("output/commute-patterns.json"), [{"area": p["area"], "destination": p["destination"], "url": search_url(p)} for p in search_patterns(config)])
    write(Path("output/quality.json"), quality)
    export({"rows": rows}, report)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if status in ("complete", "request-limit", "time-limit") else 1

if __name__ == "__main__":
    raise SystemExit(main())
