"""設定された通勤検索を直列巡回し、取得単位ごとに保存する。"""
import argparse
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from .__main__ import read, write, export
from .client import Client, StopSearch, valid_url
from .commute import search_url, search_patterns, inspect_result, filter_evidence, evaluate_evidence
from .parser import listing_evidence, parse_detail, DETAIL

CHECKPOINT = Path("local/commute-checkpoint.json")
SCHEMA_VERSION = 1

def page_key(url, seed):
    # ページ番号以外の検索条件が変わったURLは巡回しない。
    target = urlsplit(url)
    original = urlsplit(seed)
    params = parse_qs(target.query, keep_blank_values=True)
    expected = parse_qs(original.query, keep_blank_values=True)
    page = params.pop("page", ["1"])
    expected.pop("page", None)
    if not valid_url(url) or target.path != original.path or params != expected:
        raise StopSearch("pagination-filter-mismatch")
    if len(page) != 1 or not page[0].isdigit() or int(page[0]) < 1:
        raise StopSearch("invalid-page-number")
    return int(page[0])

def new_state(config):
    # 古い市区町村検索とは別の途中保存ファイルを使う。
    return {"version": SCHEMA_VERSION, "target": config, "seed": search_url(config),
            "pages": [search_url(config)], "seen-pages": [], "details": [],
            "seen-details": [], "rows": {}, "evidence": {}, "quality": {},
            "list-links": 0, "next-kind": "page"}

def read_page(client, state):
    # 次ページ・検索条件・掲載IDを検証してから処理済みにする。
    url = state["pages"][0]
    page = page_key(url, state["seed"])
    markup = client.get(url)
    result = inspect_result(markup, url)
    if result["status"] != "property-list":
        raise StopSearch(result["status"])
    filters = filter_evidence(markup, state["target"])
    if filters["unverified-filters"]:
        raise StopSearch("property-list-filters-unverified")
    next_page = result["next-page"]
    if next_page:
        next_number = page_key(next_page, state["seed"])
        if next_number != page + 1 or next_number in state["seen-pages"]:
            raise StopSearch("pagination-cycle-or-gap")
    links = result["detail-links"]
    if not all(valid_url(link) and DETAIL.fullmatch(urlsplit(link).path) for link in links):
        raise StopSearch("invalid-detail-url")
    known = set(state["details"]) | set(state["seen-details"])
    new_links = [link for link in links if link not in known]
    evidence = {link: listing_evidence(markup, link, state["target"]["destination"])
                for link in new_links}
    # 検索ページを読み直さなくても一覧由来の情報を再利用できる。
    state["evidence"].update(evidence)
    state["details"].extend(new_links)
    state["seen-pages"].append(page)
    state["pages"].pop(0)
    if next_page:
        state["pages"].append(next_page)
    state["list-links"] += result["detail-count"]
    state["next-kind"] = "detail"

def read_detail(client, state, scoring):
    # 同じ掲載IDの一覧情報と詳細を比較する。採点は既存ロジックに委ねる。
    url = state["details"][0]
    if not valid_url(url) or not DETAIL.fullmatch(urlsplit(url).path):
        raise StopSearch("invalid-detail-url")
    raw = parse_detail(client.get(url), url)
    sample = evaluate_evidence(raw, state["evidence"].get(url, {}), scoring)
    quality = {"missing-fields": sample["missing-fields"], "price-conflicts": sample["price-conflicts"]}
    row = sample["detail"]
    row["data-quality-pending"] = bool(quality["missing-fields"] or quality["price-conflicts"])
    state["rows"][url] = row
    state["quality"][url] = quality
    state["seen-details"].append(url)
    state["details"].pop(0)
    state["next-kind"] = "page"

def run_batch(client, state, scoring, checkpoint):
    # 一覧・詳細を交互に処理し、途中停止しても次の未処理項目から再開する。
    status = "complete"
    try:
        while state["pages"] or state["details"]:
            if client.count >= client.limit:
                raise StopSearch("request-limit")
            has_pages = bool(state["pages"])
            has_details = bool(state["details"])
            if has_pages and (state["next-kind"] == "page" or not has_details):
                read_page(client, state)
            else:
                read_detail(client, state, scoring)
            write(checkpoint, state)
    except StopSearch as error:
        status = str(error)
    write(checkpoint, state)
    return {"status": status, "complete": status == "complete", "requests": client.count,
            "target": state["target"], "pages-read": len(state["seen-pages"]),
            "list-links": state["list-links"], "unique-listings": len(state["evidence"]),
            "details-read": len(state["seen-details"]), "remaining-pages": len(state["pages"]),
            "remaining-details": len(state["details"]),
            "quality-pending": sum(row["data-quality-pending"] for row in state["rows"].values())}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=int(os.environ.get("REQUEST_LIMIT", "5")))
    args = parser.parse_args()
    if not 2 <= args.limit <= 60:
        parser.error("limit must be 2..60")
    config = read(Path("config/commute.json"), {})
    if config not in search_patterns(config):
        parser.error("invalid configured search target")
    state = read(CHECKPOINT, None)
    if state is None:
        state = new_state(config)
    if state.get("version") != SCHEMA_VERSION or state.get("target") != config or state.get("seed") != search_url(config):
        parser.error("checkpoint schema or search conditions changed; archive checkpoint before restarting")
    scoring = read(Path("config/scoring.json"), {})
    report = run_batch(Client(args.limit), state, scoring, CHECKPOINT)
    Path("output").mkdir(exist_ok=True)
    write(Path("output/commute-patterns.json"),
          [{"area": p["area"], "destination": p["destination"], "url": search_url(p)}
           for p in search_patterns(config)])
    write(Path("output/quality.json"), state["quality"])
    export(state, report)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report["status"] in ("complete", "request-limit") else 1

if __name__ == "__main__":
    raise SystemExit(main())
