"""複数の都県・目的駅を巡回し、同じ掲載IDの物件詳細を共有する。"""
import argparse
import csv
import json
import os
import time
from pathlib import Path
from .__main__ import read, write, export
from .client import Client, StopSearch, valid_url, RETRYABLE_SERVER_ERRORS
from .commute import search_patterns, search_url, evaluate_evidence, DESTINATIONS
from .crawl import CHECKPOINT, PROGRESS_INTERVAL, new_state, read_page
from .parser import parse_detail, DETAIL
from urllib.parse import urlsplit

VERSION = 2
ROUTE_FIELDS = ("commute-minutes", "commute-transfers")
# 両駅の検索で利用者が対象外と確認した地域。
EXCLUDED_AREAS = {destination: {"栃木県", "群馬県"} for destination in DESTINATIONS}
# 旧runのチェックポイントと取得順を照合した結果。掲載終了とは断定しない。
REVIEWED_REDIRECT = "https://suumo.jp/chintai/bc_100506848322/"
# 利用者が物件ライブラリーへの転送を確認した掲載ID。今回の検索から除外する。
REVIEWED_EXCLUSIONS = frozenset({
    "https://suumo.jp/chintai/bc_100506848322/",
    "https://suumo.jp/chintai/bc_100540904466/",
    "https://suumo.jp/chintai/bc_100532459679/",
    "https://suumo.jp/chintai/bc_100513918429/",
    "https://suumo.jp/chintai/bc_100539674260/",
    "https://suumo.jp/chintai/bc_100535985721/",
    "https://suumo.jp/chintai/bc_100533136081/",
    "https://suumo.jp/chintai/bc_100535441741/",
    "https://suumo.jp/chintai/bc_100536408645/",
    "https://suumo.jp/chintai/bc_100535311925/",  # 利用者確認済み：サンヴェルデ306号室
})
DEFERRED_DETAIL_ERRORS = {"http-301", "http-302", "http-303", "http-307", "http-308", "http-404", "http-410"}
SERVER_RETRY_SECONDS = 60
MAX_CONSECUTIVE_SERVER_FAILURES = 2
ERROR_FIELDS = ("stage", "url", "request-url", "redirect-url", "areas", "destinations", "reason", "status", "initial-reason", "retry-count")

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

def record_error(state, stage, url, patterns, error, status):
    # エラーの対象ページと実際のHTTPリクエスト先を区別して保存する。
    key = stage + ":" + url
    errors = state.setdefault("page-errors", {})
    previous = errors.get(key, {})
    errors[key] = {
        "stage": stage, "url": url, "request-url": getattr(error, "url", None) or url,
        "redirect-url": getattr(error, "redirect_url", None) or "",
        "areas": "、".join(sorted({p["target"]["area"] for p in patterns})),
        "destinations": "、".join(sorted({p["target"]["destination"] for p in patterns})),
        "reason": str(error), "status": status,
        "initial-reason": previous.get("initial-reason") or previous.get("reason") or str(error),
        "retry-count": previous.get("retry-count", 0)}

def resolve_error(state, stage, url):
    entry = state.get("page-errors", {}).get(stage + ":" + url)
    if entry:
        entry["status"] = "resolved"

def restore_reviewed_errors(state):
    # 既存チェックポイントに残る一覧診断と、調査済みの301をエラー履歴に引き継ぐ。
    errors = state.setdefault("page-errors", {})
    for pattern in state["patterns"].values():
        target = pattern["target"]
        diagnostic = pattern.get("list-diagnostic")
        if diagnostic and pattern["pages"]:
            url = pattern["pages"][0]
            excluded = target["area"] in EXCLUDED_AREAS.get(target["destination"], set())
            if excluded or "list:" + url not in errors:
                record_error(state, "list", url, [pattern], StopSearch(diagnostic["status"]),
                             "excluded" if excluded else "review-required")
    # 過去に実際の詳細URLで停止した同種のエラーも保留に移す。
    for entry in errors.values():
        if entry["stage"] == "detail" and entry["reason"] in DEFERRED_DETAIL_ERRORS and entry["request-url"] == entry["url"] and entry["status"] == "stopped":
            entry["status"] = "deferred"
        entry.setdefault("redirect-url", "")
    matches = listing_index(state["patterns"].values()).get(REVIEWED_REDIRECT, [])
    if matches and REVIEWED_REDIRECT not in state["details"] and "detail:" + REVIEWED_REDIRECT not in errors:
        record_error(state, "detail", REVIEWED_REDIRECT, [p for p, _ in matches],
                     StopSearch("http-301"), "deferred")

def apply_reviewed_exclusions(state):
    # 既存のエラー履歴だけを確認済み対象外に変更する。新しい保留には適用しない。
    for entry in state.get("page-errors", {}).values():
        is_reviewed = entry["stage"] == "detail" and entry["url"] in REVIEWED_EXCLUSIONS
        if is_reviewed and entry["status"] == "deferred" and entry["reason"] == "http-301":
            entry["status"] = "excluded"

def excluded_urls(state):
    return {entry["url"] for entry in state.get("page-errors", {}).values()
            if entry["stage"] == "detail" and entry["status"] == "excluded"
            and entry["url"] not in state["details"]}

def deferred_urls(state):
    return {entry["url"] for entry in state.get("page-errors", {}).values()
            if entry["stage"] == "detail" and entry["status"] == "deferred"
            and entry["url"] not in state["details"]}

def export_errors(state):
    # 終了時にログとCSV/JSONを出力する。復旧済み・対象外も履歴として残す。
    errors = list(state.get("page-errors", {}).values())
    write(Path("output/page-errors.json"), errors)
    with Path("output/page-errors.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=ERROR_FIELDS)
        writer.writeheader()
        for entry in errors:
            safe = {key: "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
                    for key, value in entry.items()}
            writer.writerow(safe)
    print(f"[エラーページ一覧] {len(errors)}件", flush=True)
    for entry in errors:
        print(json.dumps(entry, ensure_ascii=False), flush=True)
    return errors

def check_budget(client, deadline):
    # 件数上限は任意。Actionsの実行時間上限に達する前に保存して終了する。
    if client.limit is not None and client.count >= client.limit:
        raise StopSearch("request-limit")
    if deadline is not None and time.monotonic() >= deadline:
        raise StopSearch("time-limit")

def fetch_detail_with_retry(client, state, url, matches, checkpoint, deadline):
    # 個別物件の一時的なサーバーエラーだけを、十分な待機後に1回再試行する。
    try:
        return shared_detail(parse_detail(client.get(url), url))
    except StopSearch as error:
        is_server_error = str(error) in RETRYABLE_SERVER_ERRORS and error.url == url
        if not is_server_error:
            raise
        record_error(state, "detail", url, matches, error, "retrying")
        write(checkpoint, state)
        delay = max(SERVER_RETRY_SECONDS, error.retry_after, client.delay if isinstance(client.delay, (int, float)) else SERVER_RETRY_SECONDS)
        print(f"[再試行待ち] {url} / {error} / {delay}秒", flush=True)
        if deadline is not None and time.monotonic() + delay >= deadline:
            raise StopSearch("time-limit") from None
        check_budget(client, deadline)
        time.sleep(delay)
        check_budget(client, deadline)
        state["page-errors"]["detail:" + url]["retry-count"] += 1
        write(checkpoint, state)
    # 再試行は1回のみ。失敗時の判断は呼び出し元に委ねる。
    return shared_detail(parse_detail(client.get(url), url))

def collect(client, state, patterns, checkpoint, deadline=None):
    status = "complete"
    initial = len(state["details"])
    unresolved = []
    restore_reviewed_errors(state)
    apply_reviewed_exclusions(state)
    try:
        print(f"[開始] 共通キャッシュ詳細 {initial}件", flush=True)
        # 先に全都県の一覧を確定して、重複を除いた新規取得数を把握する。
        for pattern in patterns:
            target = pattern["target"]
            label = target["area"] + "×" + target["destination"]
            print(f'[検索] {label} / 一覧取得済み {len(pattern["seen-pages"])}ページ', flush=True)
            while pattern["pages"]:
                check_budget(client, deadline)
                url = pattern["pages"][0]
                try:
                    read_page(client, pattern)
                except StopSearch as error:
                    # 検索フォームだけが返る地域は未確認のまま残す。
                    # HTTP拒否・robots拒否・その他の異常は全体を停止する。
                    is_form_only = str(error) == "search-form-only"
                    record_error(state, "list", url, [pattern], error,
                                 "review-required" if is_form_only else "stopped")
                    if not is_form_only:
                        raise
                    unresolved.append(label)
                    write(checkpoint, state)
                    print(f'[一覧確認待ち] {label} / {json.dumps(pattern.get("list-diagnostic", {}), ensure_ascii=False)}', flush=True)
                    break
                resolve_error(state, "list", url)
                write(checkpoint, state)
                print(f'[一覧] {label} / {len(pattern["seen-pages"])}ページ / {len(pattern["evidence"])}件', flush=True)
            if not pattern["pages"]:
                print(f'[一覧完了] {label} / {len(pattern["evidence"])}件', flush=True)
        index = listing_index(patterns)
        deferred = deferred_urls(state).intersection(index)
        excluded = excluded_urls(state).intersection(index)
        skipped = deferred | excluded
        pending = [url for url in index if url not in state["details"] and url not in skipped]
        reused = sum(url in state["details"] for url in index)
        total = len(index)
        planned = len(pending)
        scope = "確認済み一覧" if unresolved else "全"
        print(f"[取得予定] {scope}{total}件 / 詳細再利用{reused}件 / 今回取得予定{planned}件", flush=True)
        print(f"[取得保留] {len(deferred)}件 / [確認済み対象外] {len(excluded)}件", flush=True)
        if unresolved:
            print(f"[未確定地域] {'、'.join(unresolved)}", flush=True)
        consecutive_server_failures = 0
        for count, url in enumerate(pending, 1):
            check_budget(client, deadline)
            try:
                if not valid_url(url) or not DETAIL.fullmatch(urlsplit(url).path):
                    raise StopSearch("invalid-detail-url")
                # 正常取得済みの掲載IDは再取得しない。一時エラーだけ例外とする。
                matches = [p for p, _ in index[url]]
                state["details"][url] = fetch_detail_with_retry(client, state, url, matches, checkpoint, deadline)
            except StopSearch as error:
                reason = str(error)
                if reason in ("request-limit", "time-limit"):
                    raise
                # 2物件連続の再試行失敗はサイト全体の異常を疑い停止する。
                is_detail_error = error.url == url
                is_server_error = is_detail_error and reason in RETRYABLE_SERVER_ERRORS
                if is_server_error:
                    consecutive_server_failures += 1
                else:
                    consecutive_server_failures = 0
                is_persistent = consecutive_server_failures >= MAX_CONSECUTIVE_SERVER_FAILURES
                is_unavailable = is_detail_error and reason in DEFERRED_DETAIL_ERRORS
                is_deferred = is_unavailable or (is_server_error and not is_persistent)
                record_error(state, "detail", url, [p for p, _ in index[url]], error,
                             "deferred" if is_deferred else "stopped")
                if is_persistent:
                    print(f"[連続サーバーエラー] {consecutive_server_failures}物件 / 停止", flush=True)
                write(checkpoint, state)
                if not is_deferred:
                    print(f"[詳細停止] {url} / {error}", flush=True)
                    raise
                deferred.add(url)
                print(f"[詳細保留] {url} / {error}", flush=True)
            else:
                consecutive_server_failures = 0
                resolve_error(state, "detail", url)
                write(checkpoint, state)
            if count % PROGRESS_INTERVAL == 0 or count == planned:
                completed = sum(url in state["details"] for url in index)
                print(f"[詳細] 今回処理 {count}/{planned}件 / 累計取得 {completed}/{total}件 / 保留 {len(deferred)}件 / 対象外 {len(excluded)}件 / 未処理 {planned - count}件", flush=True)
        if unresolved:
            status = "list-review-required"
        elif deferred:
            status = "detail-review-required"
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
        # 後日の掲載終了確認は、取得済みの履歴を保持したまま出力対象から外す。
        if url in REVIEWED_EXCLUSIONS or url not in state["details"]:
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
    deferred = deferred_urls(state).intersection(index)
    excluded = excluded_urls(state).intersection(index)
    areas = []
    for pattern in patterns:
        urls = pattern["evidence"]
        complete_details = sum(url in state["details"] for url in urls)
        excluded_count = sum(url in excluded for url in urls)
        areas.append({"area": pattern["target"]["area"], "destination": pattern["target"]["destination"],
            "pages-read": len(pattern["seen-pages"]), "listings": len(urls),
            "details-read": complete_details, "list-complete": not pattern["pages"],
            "deferred-details": sum(url in deferred for url in urls),
            "excluded-details": excluded_count,
            "list-diagnostic": pattern.get("list-diagnostic"),
            "complete": not pattern["pages"] and complete_details + excluded_count == len(urls)})
    return {"status": status, "complete": status == "complete" and all(area["complete"] for area in areas),
            "requests": requests, "areas": areas, "unique-listings": len(index),
            "details-read": sum(url in state["details"] for url in index),
            "remaining-details": sum(url not in state["details"] for url in index),
            "unprocessed-details": sum(url not in state["details"] and url not in deferred and url not in excluded for url in index),
            "cache-size": len(state["details"]),
            "deferred-details": len(deferred),
            "excluded-details": len(excluded),
            "page-error-count": len(state.get("page-errors", {}))}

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
    # 目的駅別の進捗とは別に、両駅の統合件数を報告する。
    active = [pattern for pattern in state["patterns"].values()
              if pattern["target"]["area"] not in EXCLUDED_AREAS.get(pattern["target"]["destination"], set())]
    combined = listing_index(active)
    report["combined-unique-listings"] = len(combined)
    report["combined-excluded-details"] = len((excluded_urls(state) | REVIEWED_EXCLUSIONS).intersection(combined))
    report["combined-deferred-details"] = len(deferred_urls(state).intersection(combined))
    rows, quality = build_rows(state, scoring)
    report["quality-pending"] = sum(row["data-quality-pending"] for row in rows.values())
    Path("output").mkdir(exist_ok=True)
    write(Path("output/commute-patterns.json"), [{"area": p["area"], "destination": p["destination"], "url": search_url(p)} for p in search_patterns(config)])
    write(Path("output/quality.json"), quality)
    export({"rows": rows}, report)
    export_errors(state)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if status in ("complete", "request-limit", "time-limit", "detail-review-required") else 1

if __name__ == "__main__":
    raise SystemExit(main())
