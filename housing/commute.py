"""通勤検索フォームの公開項目を調査し、条件の誤指定を防ぐ。"""
import json
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit, parse_qsl
import re
from bs4 import BeautifulSoup
from .client import Client, StopSearch, valid_url
from .parser import clean, parse_list

FORM_URL = "https://suumo.jp/jj/chintai/kensaku/FR301FB005/"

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

def search_url(config):
    # 実フォームから確認済みの値を使う。複数選択は同じキーで送信する。
    params = {"ar": "030", "bs": "040", "ta": config["area-code"],
              "ekInput": config["station-code"], "toEki": config["destination"],
              "tj": config["commute-minutes"], "nk": "-1", "cb": "0.0",
              "ct": f'{config["max-rent-yen"] / 10000:.1f}',
              "co": ["1", "2"], "et": "9999999", "md": config["layout-codes"],
              "ts": "1", "cn": "9999999", "mb": config["min-area"], "mt": "9999999",
              "kz": "1", "tc": config["equipment-codes"], "pc": "30", "page": "1"}
    return FORM_URL + "?" + urlencode(params, doseq=True)

def search_form_data(config):
    # フォームの4駅欄を送信する。使わない3駅は空欄のままにする。
    params = parse_qsl(urlsplit(search_url(config)).query)
    fields = []
    for name, value in params:
        fields.append((name, value))
        if name in ("ekInput", "toEki"):
            fields.extend([(name, "")] * 3)
        elif name == "tj":
            fields.extend([(name, "10")] * 3)
        elif name == "nk":
            fields.extend([(name, "-1")] * 3)
    return fields

def summarize_response(markup, url, config):
    soup = BeautifulSoup(markup, "html.parser")
    forms = describe_form(markup)
    form = next((f for f in forms if f["id"] == "js-areaSelectForm"), None)
    if not form:
        raise StopSearch("unexpected-search-response")
    # サーバーが選択を保持したか確認する。条件が失われた結果は採用しない。
    required = {"ta": [config["area-code"]], "co": ["1", "2"],
                "md": config["layout-codes"], "ts": ["1"], "kz": ["1"],
                "tc": config["equipment-codes"], "et": ["9999999"], "cn": ["9999999"]}
    selected = {}
    for control in form["controls"]:
        if control.get("checked"):
            selected.setdefault(control["name"], []).append(control["value"])
        for option in control.get("options", []):
            if option["selected"]:
                selected.setdefault(control["name"], []).append(option["value"])
    mismatch = {name: {"expected": values, "actual": selected.get(name, [])}
                for name, values in required.items() if set(values) != set(selected.get(name, []))}
    for name, expected in (("ct", f'{config["max-rent-yen"] / 10000:.1f}'), ("mb", str(config["min-area"])), ("tj", str(config["commute-minutes"]))):
        if expected not in selected.get(name, []):
            mismatch[name] = {"expected": [expected], "actual": selected.get(name, [])}
    station = soup.select_one("#js-timePanel-ekiCdText_1")
    station_name = soup.select_one("#js-timePanel-ekiText_1")
    if not station or station.get("value") != config["station-code"]:
        mismatch["station-code"] = {"expected": config["station-code"], "actual": station.get("value") if station else None}
    # 通勤検索は沿線選択を前提にしない。物件一覧の明示的な証拠だけを採用する。
    result = inspect_result(markup, url)
    result.update({"selected": selected,
                   "station-name": station_name.get("value") if station_name else None,
                   "mismatch": mismatch})
    if mismatch:
        result["status"] = "filter-mismatch"
    return result

def inspect_result(markup, url):
    soup = BeautifulSoup(markup, "html.parser")
    # 物件詳細リンクまたは明示的な0件表示がある場合だけ一覧として扱う。
    has_details = any("詳細を見る" in clean(a.get_text()) for a in soup.select("a[href]"))
    has_zero = any(re.fullmatch(r"(?:該当物件数[：:]?\\s*)?0件", clean(n.get_text(" ")))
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
    return {"status": "search-form-only" if controls else "search-response-unverified",
            "page-title": clean(title.get_text()) if title else "",
            "search-controls": controls}


def main():
    output = Path("output")
    output.mkdir(exist_ok=True)
    client = Client(2)
    config = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
    # 前回のPOSTは条件画面を返したため、今回は公開フォームの検索操作を調査する。
    url = FORM_URL + "?" + urlencode({"ar": "030", "bs": "040", "ta": config["area-code"]})
    report = {"target": config, "url": url, "method": "GET", "status": "not-started"}
    try:
        markup = client.get(url)
        report.update(inspect_result(markup, url))
        if report["status"] == "property-list":
            # 初期フォームのGETは確定条件の送信ではないため候補に採用しない。
            report["status"] = "search-response-unverified"
    except StopSearch as error:
        report["status"] = str(error)
    report["requests"] = client.count
    (output / "commute-search.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 1  # フォーム診断は物件検索の完了ではない。

if __name__ == "__main__":
    raise SystemExit(main())
