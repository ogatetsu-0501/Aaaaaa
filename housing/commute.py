"""通勤検索フォームの公開項目を調査し、条件の誤指定を防ぐ。"""
import json
from pathlib import Path
from bs4 import BeautifulSoup
from .client import Client, StopSearch
from .parser import clean

FORM_URL = "https://suumo.jp/jj/chintai/kensaku/FR301FB005/?ar=030&bs=040&ta=12"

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
                item["options"] = [{"text": clean(o.get_text(" ")), "value": o.get("value", "")} for o in node.select("option")]
            elif kind in ("checkbox", "radio"):
                item["value"] = node.get("value", "")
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

def main():
    output = Path("output")
    output.mkdir(exist_ok=True)
    client = Client(2)
    config = json.loads(Path("config/commute.json").read_text(encoding="utf-8"))
    report = {"target": config, "url": FORM_URL, "status": "form-inspection-only"}
    try:
        forms = describe_form(client.get(FORM_URL))
        report["forms"] = forms
    except StopSearch as error:
        report["status"] = str(error)
    report["requests"] = client.count
    (output / "commute-form.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report["status"] == "form-inspection-only" else 1

if __name__ == "__main__":
    raise SystemExit(main())
