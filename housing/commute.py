"""通勤検索フォームの公開項目を調査し、条件の誤指定を防ぐ。"""
import json
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit, parse_qsl
import re
from bs4 import BeautifulSoup
from .client import Client, StopSearch, valid_url
from .parser import clean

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
    # 公開の沿線リンクと表示件数を記録する。検索結果と物件詳細は区別する。
    routes = []
    for anchor in soup.select("a[href]"):
        target = urljoin(url, anchor["href"])
        text = clean(anchor.get_text(" "))
        if not valid_url(target) or not re.search(r"(?:[?&])rn=", target):
            continue
        if urlsplit(target).path != urlsplit(FORM_URL).path:
            continue
        parent_text = clean(anchor.parent.get_text(" ")) if anchor.parent else text
        count = re.search(r"\(([\d,]+)\)", parent_text)
        routes.append({"label": text, "count": int(count[1].replace(",", "")) if count else None, "url": target})
    # 沿線が未選択の画面に物件が存在するかどうかは断定しない。
    text = clean(soup.get_text(" "))
    return {"status": "filter-mismatch" if mismatch else "route-selection" if routes else "search-response-unverified",
            "selected": selected, "station-name": station_name.get("value") if station_name else None,
            "mismatch": mismatch, "route-count": len(routes), "routes": routes,
            "route-heading-present": "沿線を選択" in text,
            "no-results-message": bool(re.search(r"該当する(?:物件|沿線)(?:が)?(?:ありません|ございません)", text))}

def main():
    output = Path("output")
    output.mkdir(exist_ok=True)
    client = Client(2)
    config = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
    url = search_url(config)
    report = {"target": config, "url": url, "method": "POST", "status": "not-started"}
    try:
        markup = client.submit_commute(FORM_URL, search_form_data(config))
        report.update(summarize_response(markup, url, config))
    except StopSearch as error:
        report["status"] = str(error)
    report["requests"] = client.count
    (output / "commute-search.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report["status"] == "route-selection" else 1

if __name__ == "__main__":
    raise SystemExit(main())
