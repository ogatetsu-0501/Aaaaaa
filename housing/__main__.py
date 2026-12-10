"""検索・途中保存・再評価・出力を行う。"""
import argparse
import csv
import html
import json
from pathlib import Path
from .client import Client, StopSearch, valid_url
from .parser import parse_list, parse_detail
from .evaluator import evaluate

def read(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)

def export(state, report):
    config = read(Path("config/scoring.json"), {})
    reviews = read(Path("local/reviews.json"), {})
    rows = []
    for url, row in state["rows"].items():
        merged = dict(row)
        merged.update(reviews.get(url, {}))
        merged["url"] = url
        evaluated = evaluate(merged, config)
        # 取得品質に問題がある物件は自動確定候補から外し、全件出力に残す。
        if evaluated.get("data-quality-pending"):
            evaluated["pending"].append("data-quality")
        rows.append(evaluated)
    rows.sort(key=lambda row: (bool(row["pending"]), row["deductions"], row["known-monthly-yen"]))
    candidates = [row for row in rows if row["candidate"]]
    report.update({"evaluated": len(rows), "candidates": len(candidates),
                   "confirmed-candidates": sum(not r["pending"] for r in candidates)})
    keys = ["name", "address", "url", "known-monthly-yen", "layout", "area", "floor", "walk-minutes", "commute-minutes", "commute-transfers", "commute-destination", "commute-routes", "rent-yen", "management-yen", "parking-yen", "stars", "deductions", "silver-bathtub", "rating-cap", "penalties", "unknown", "pending", "rejected", "data-quality-pending"]
    for name, group in (("all", rows), ("candidates", candidates)):
        write(Path(f"output/{name}.json"), group)
        with Path(f"output/{name}.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
            writer.writeheader()
            for row in group:
                # CSVを表計算ソフトで開いた時の数式実行を防ぐ。
                safe = {k: "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v for k, v in row.items()}
                writer.writerow(safe)
    # 外部の文字列をエスケープし、写真を転載せず掲載ページにリンクする。
    table = []
    for row in candidates:
        cells = [row.get(k) for k in ("name", "address", "known-monthly-yen", "layout", "stars", "deductions", "unknown", "pending")]
        link = '<a href="' + html.escape(row["url"], quote=True) + '">掲載</a>' if valid_url(row["url"]) else ""
        table.append("<tr>" + "".join("<td>" + html.escape(str(x)) + "</td>" for x in cells) + "<td>" + link + "</td></tr>")
    Path("output/index.html").write_text('<!doctype html><html lang="ja"><meta charset="utf-8"><title>物件比較</title><style>body{font:16px sans-serif;margin:24px}td,th{padding:8px;border-bottom:1px solid #ccc}table{border-collapse:collapse}</style><h1>星4以上（確認待ち含む）</h1><p>既知月額は未確認費用を含みません。</p><table><tr><th>物件</th><th>所在地</th><th>既知月額</th><th>間取り</th><th>星</th><th>減点</th><th>未確認</th><th>必須確認待ち</th><th>リンク</th></tr>'+"".join(table)+"</table></html>", encoding="utf-8")
    write(Path("output/report.json"), report)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--urls", type=Path, default=Path("config/urls.json"))
    p.add_argument("--rescore", action="store_true")
    args = p.parse_args()
    if not 2 <= args.limit <= 60:
        p.error("limit must be 2..60")
    checkpoint = Path("local/checkpoint.json")
    state = read(checkpoint, None)
    if args.rescore:
        if state is None:
            p.error("checkpoint not found")
        export(state, {"status": "rescore", "complete": not state["pages"] and not state["details"]})
        return 0
    seeds = read(args.urls, [])
    if not isinstance(seeds, list) or not seeds or not all(isinstance(x, str) and valid_url(x) for x in seeds):
        p.error("valid URL array required")
    if state is None:
        state = {"seeds": seeds, "pages": list(dict.fromkeys(seeds)), "details": [], "seen-pages": [], "seen-details": [], "rows": {}, "list-links": 0}
    if seeds != state["seeds"]:
        p.error("search seeds changed; archive local/checkpoint.json before starting new search")
    client = Client(args.limit)
    status = "complete"
    try:
        # 一覧と詳細を順番に処理。正常終了した単位だけチェックポイントを更新。
        while state["pages"] or state["details"]:
            if state["details"]:
                url = state["details"][0]
                row = parse_detail(client.get(url), url)
                state["rows"][url] = row
                # 小規模テストで必要項目が取得できたかを確認する。
                keys = ("structure", "layout", "rent-yen", "management-yen", "parking-yen", "area", "floor", "walk-minutes", "western-count", "washlet", "washer-pan")
                print(json.dumps({"detail-url": url, "fields": {key: row.get(key) for key in keys}}, ensure_ascii=False))
                state["seen-details"].append(url)
                state["details"].pop(0)
            else:
                url = state["pages"][0]
                links, next_page, count = parse_list(client.get(url), url)
                if next_page and next_page in state["seen-pages"] + [url]:
                    raise StopSearch("pagination-cycle")
                state["seen-pages"].append(url)
                state["pages"].pop(0)
                state["list-links"] += count
                known = set(state["seen-details"] + state["details"])
                state["details"].extend(x for x in links if x not in known)
                if next_page and next_page not in state["pages"]:
                    state["pages"].append(next_page)
            write(checkpoint, state)
    except StopSearch as exc:
        status = str(exc)
    report = {"status": status, "complete": status == "complete", "requests": client.count,
        "pages-read": len(state["seen-pages"]), "list-links": state["list-links"], "details-read": len(state["seen-details"]),
        "remaining-pages": len(state["pages"]), "remaining-details": len(state["details"])}
    write(checkpoint, state)
    export(state, report)
    print(json.dumps(report))
    return 0 if status in ("complete", "request-limit") else 1

if __name__ == "__main__":
    raise SystemExit(main())
