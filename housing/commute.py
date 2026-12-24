"""通勤検索フォームの公開項目を調査し、条件の誤指定を防ぐ。"""
import json
import os
from pathlib import Path
from urllib.parse import urlencode, urlsplit, parse_qs
import re
from bs4 import BeautifulSoup
from .client import Client, StopSearch
from .parser import clean, parse_list, parse_detail, listing_evidence, merge_listing_evidence
from .evaluator import evaluate

FORM_URL = "https://suumo.jp/jj/chintai/kensaku/FR301FB005/"
LIST_URL = "https://suumo.jp/jj/chintai/ichiran/FR301FC001/"

# 公開フォームと利用者の検索結果URLで確認した都県・駅コード。
AREAS = {"東京都": "13", "神奈川県": "14", "埼玉県": "11", "千葉県": "12",
         "茨城県": "08", "栃木県": "09", "群馬県": "10"}
DESTINATIONS = {"秋葉原": "00480", "岩本町": "03950"}
SAMPLE_COUNT = 3
CORE_FIELDS = ("rent-yen", "management-yen", "address", "walk-minutes", "commute-minutes")

def describe_form(markup):
    soup = BeautifulSoup(markup, "html.parser")
    forms = []
    for form in soup.select("form"):
        controls = []
        for node in form.select("input[name], select[name]"):
            kind = node.get("type", "select" if node.name == "select" else "text")
            if kind in ("password", "email") or any(word in node["name"].lower() for word in ("token", "session", "csrf", "password")):
                continue
            label = node.find_parent("label")
            if not label and node.get("id"):
                label = soup.find("label", attrs={"for": node["id"]})
            item = {"name": node["name"], "type": kind, "id": node.get("id"), "label": clean(label.get_text(" ")) if label else ""}
            if kind == "select":
                item["options"] = [{"text": clean(o.get_text(" ")), "value": o.get("value", ""), "selected": o.has_attr("selected")} for o in node.select("option")]
            elif kind in ("checkbox", "radio"):
                item["value"] = node.get("value", "")
                item["checked"] = node.has_attr("checked")
                if not item["label"] and node.parent:
                    item["label"] = clean(node.parent.get_text(" "))[:150]
            elif kind == "hidden":
                # 公開検索条件のパラメータのみ。セッション値などは保存しない。
                if node["name"] in ("ar", "bs", "ta", "ekInput", "et", "nk", "rn", "rnDisFlg", "page", "pc", "pj", "pm", "fw2", "mb", "mt", "cb", "ct", "cn", "co", "tj"):
                    item["value"] = node.get("value", "")
            controls.append(item)
        if controls:
            forms.append({"action": form.get("action", ""), "method": form.get("method", "get"), "id": form.get("id"), "controls": controls})
    if not forms or not any(c["type"] == "select" for f in forms for c in f["controls"]):
        raise StopSearch("commute-form-parse-failed")
    return forms

def search_patterns(config):
    # 検索対象地域を設定から選ぶ。未指定なら従来どおり全都県を対象にする。
    configured_areas = config.get("search-areas", list(AREAS))
    has_valid_areas = bool(configured_areas) and isinstance(configured_areas, list)
    if not has_valid_areas:
        raise ValueError("search-areas must be a non-empty list")
    has_unknown_area = any(not isinstance(area, str) or area not in AREAS
                           for area in configured_areas)
    if has_unknown_area:
        raise ValueError("search-areas contains an unsupported area")

    # 選択した地域と両方の通勤先の組み合わせだけを生成する。
    return [dict(config, **{"area": area, "area-code": area_code,
                            "destination": destination, "station-code": station_code})
            for area, area_code in AREAS.items() if area in configured_areas
            for destination, station_code in DESTINATIONS.items()]

def search_url(config):
    # 実際の検索結果URLに合わせ、確認済みの必須条件を追加する。
    costs = []
    if config["include-management"]:
        costs.append("1")
    if config["include-parking"]:
        costs.append("2")
    params = {"ar": "030", "ta": config["area-code"], "bs": "040",
              "ekInput": config["station-code"], "tj": config["commute-minutes"],
              "nk": "-1", "ct": f'{config["max-rent-yen"] / 10000:.1f}',
              "cb": "0.0", "co": costs, "md": config["layout-codes"], "ts": "1",
              "et": config["walk-max-minutes"], "mt": "9999999", "mb": config["min-area"],
              "cn": "9999999", "kz": "1", "tc": config["equipment-codes"],
              "shkr1": "03", "shkr2": "03", "shkr3": "03", "shkr4": "03",
              "fw2": "", "pc": "30"}
    return LIST_URL + "?" + urlencode(params, doseq=True)

def filter_evidence(markup, config):
    # 一覧側で選択済みの条件を確認する。表示のない項目は未確認とする。
    soup = BeautifulSoup(markup, "html.parser")
    expected = parse_qs(urlsplit(search_url(config)).query)
    keys = ("ta", "ekInput", "tj", "nk", "ct", "co", "md", "ts", "et", "mb", "kz", "tc")
    selected = {}
    for node in soup.select("input[name], select[name]"):
        name = node["name"]
        if name not in keys:
            continue
        if node.name == "select":
            options = node.select("option[selected]")
            if not options:
                options = node.select("option")[:1]
            selected.setdefault(name, set()).update(o.get("value", "") for o in options)
        elif node.get("type") in ("checkbox", "radio") and node.has_attr("checked"):
            selected.setdefault(name, set()).add(node.get("value", ""))
        elif node.get("type") == "hidden":
            selected.setdefault(name, set()).add(node.get("value", ""))
    # 空欄は未使用の通勤先として除く。複数フォームの値が混在する場合も確認待ちにする。
    actual = {name: sorted(values - {""}) for name, values in selected.items()}
    verified = [name for name in keys if set(actual.get(name, [])) == set(expected.get(name, []))]
    unverified = [name for name in keys if name not in verified]
    return {"selected": actual, "verified-filters": verified, "unverified-filters": unverified}

def inspect_result(markup, url):
    soup = BeautifulSoup(markup, "html.parser")
    # 物件詳細リンクまたは明示的な0件表示がある場合だけ一覧として扱う。
    has_details = any("詳細を見る" in clean(a.get_text()) for a in soup.select("a[href]"))
    has_zero = any(re.fullmatch(r"(?:該当物件数[：:]?\s*)?0件", clean(n.get_text(" ")))
                   for n in soup.select(".pagination-parts, .paginate_count, .searchresult-count, h1, h2"))
    if has_details or has_zero:
        links, next_page, count = parse_list(markup, url)
        return {"status": "property-list", "detail-links": links,
                "detail-count": count, "next-page": next_page}
    # 検索ボタンの公開属性だけを記録し、非公開APIや認証情報は調査しない。
    controls = []
    for node in soup.select("button, input[type=submit], a, input[type=button]"):
        label = clean(node.get_text(" ") or node.get("value", ""))
        if "この条件で検索" not in label:
            continue
        controls.append({"tag": node.name, "label": label, "id": node.get("id"),
                         "class": node.get("class", []), "type": node.get("type"),
                         "form": node.get("form"), "formaction": node.get("formaction"),
                         "href": node.get("href")})
    title = soup.select_one("title")
    # 0件表示や検索条件の警告の候補を記録する。これだけで0件とは判定しない。
    messages = []
    for node in soup.find_all(["p", "li", "h1", "h2", "h3", "span", "div"]):
        message = clean(node.get_text(" "))
        is_relevant = re.search(r"(?<!\d)0件|該当.*(?:なし|ありません)|見つかりません|検索条件|対象エリア|指定できません", message)
        if is_relevant and len(message) <= 180 and message not in messages:
            messages.append(message)
        if len(messages) >= 12:
            break
    return {"status": "search-form-only" if controls else "search-response-unverified",
            "page-title": clean(title.get_text()) if title else "",
            "search-controls": controls, "messages": messages}


def sample_urls(links, count):
    # 一覧の先頭・中央・末尾から最大3件を選び、掲載IDの偏りを減らす。
    if count <= 0:
        return []
    if len(links) <= count:
        return links
    if count == 1:
        return links[:1]
    return [links[i * (len(links) - 1) // (count - 1)] for i in range(count)]

def evaluate_sample(client, markup, url, config, scoring):
    # 詳細と同一掲載IDの一覧情報を比較し、未取得と金額の不一致を記録する。
    detail = parse_detail(client.get(url), url)
    evidence = listing_evidence(markup, url, config["destination"])
    return evaluate_evidence(detail, evidence, scoring)

def evaluate_evidence(detail, evidence, scoring):
    # 一覧情報を保存して再開した場合も、サンプルと同じ品質検査を使う。
    merged = merge_listing_evidence(detail, evidence)
    missing = [key for key in CORE_FIELDS if merged.get(key) is None or merged.get(key) == ""]
    conflicts = {key: {"detail": detail[key], "list": evidence[key]}
                 for key in ("rent-yen", "management-yen")
                 if detail.get(key) is not None and evidence.get(key) is not None
                 and detail[key] != evidence[key]}
    return {"detail": evaluate(merged, scoring), "list-evidence": evidence,
            "missing-fields": missing, "price-conflicts": conflicts}

def main():
    output = Path("output")
    output.mkdir(exist_ok=True)
    # リクエスト上限にはrobots.txtと一覧も含める。取得は従来どおり直列。
    limit = int(os.environ.get("REQUEST_LIMIT", "5"))
    if not 2 <= limit <= 60:
        raise ValueError("request limit must be 2..60")
    client = Client(limit)
    config = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
    patterns = search_patterns(config)
    # 設定ファイルで指定された1パターンだけ実行する。
    if not any(p == config for p in patterns):
        raise ValueError("invalid configured search target")
    url = search_url(config)
    report = {"target": config, "url": url, "method": "GET", "status": "not-started",
              "pattern-count": len(patterns)}
    (output / "commute-patterns.json").write_text(
        json.dumps([{"area": p["area"], "destination": p["destination"], "url": search_url(p)}
                    for p in patterns], ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        markup = client.get(url)
        report.update(inspect_result(markup, url))
        if report["status"] == "property-list":
            report.update(filter_evidence(markup, config))
            if report["unverified-filters"]:
                report["status"] = "property-list-filters-unverified"
            elif report["detail-links"]:
                # 取得上限内で最大3件を検証し、拒否・解析失敗時は以降の取得を止める。
                scoring = json.loads(Path("config/scoring.json").read_text(encoding="utf-8"))
                urls = sample_urls(report["detail-links"], min(SAMPLE_COUNT, limit - client.count))
                report["samples"] = []
                report["sample-planned-count"] = len(urls)
                for sample_url in urls:
                    try:
                        report["samples"].append(evaluate_sample(client, markup, sample_url, config, scoring))
                    except StopSearch as error:
                        report["sample-detail-status"] = str(error)
                        report["status"] = "sample-detail-failed"
                        break
                samples = report["samples"]
                report["sample-evaluated-count"] = len(samples)
                report["sample-complete-core-count"] = sum(not sample["missing-fields"] and not sample["price-conflicts"] for sample in samples)
                if report["status"] == "property-list":
                    if not samples:
                        report["sample-detail-status"] = "not-requested"
                    elif report["sample-complete-core-count"] != len(samples):
                        report["sample-detail-status"] = "quality-review-required"
                        report["status"] = "sample-quality-review-required"
                    else:
                        report["sample-detail-status"] = "evaluated"
    except StopSearch as error:
        report["status"] = str(error)
    report["requests"] = client.count
    (output / "commute-search.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report["status"] == "property-list" else 1

if __name__ == "__main__":
    raise SystemExit(main())
