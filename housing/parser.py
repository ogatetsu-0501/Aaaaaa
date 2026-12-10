"""公開ページに明記された情報だけを抽出する。"""
import re
import unicodedata
from urllib.parse import urljoin, urlsplit, parse_qs
from bs4 import BeautifulSoup
from .client import valid_url, StopSearch

DETAIL = re.compile(r"/chintai/(?:bc|jnc)_\d+/")

def clean(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").split())

def amount(value):
    value = clean(value).replace(",", "")
    if value in ("-", "なし", "0", "無料"):
        return 0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(万円|円)", value)
    return round(float(m[1]) * (10000 if m[2] == "万円" else 1)) if m else None

def number(value, pattern):
    m = re.search(pattern, clean(value))
    return float(m[1]) if m else None

def parse_list(html, url):
    soup = BeautifulSoup(html, "html.parser")
    links = set()
    count = 0
    for a in soup.select("a[href]"):
        if "詳細を見る" not in clean(a.get_text()):
            continue
        target = urljoin(url, a["href"])
        m = DETAIL.fullmatch(urlsplit(target).path)
        if not valid_url(target) or not m:
            raise StopSearch("unsupported-detail-link")
        count += 1
        # 一覧に明記された部屋数と賃料で、確実な対象外だけ省く。
        row = a.find_parent("tr")
        text = clean(row.get_text(" ")) if row else ""
        layout = re.search(r"(?<!\d)(\d+)\s*(?:S)?(?:LDK|DK|K)\b", text)
        if layout and int(layout[1]) < 2:
            continue
        rent = re.search(r"(\d+(?:\.\d+)?)万円", text)
        if rent and float(rent[1]) > 12:
            continue
        # jncにbcが付く場合は個別掲載IDを保持する。
        bc = parse_qs(urlsplit(target).query).get("bc", [""])[0]
        path = "/chintai/bc_" + bc + "/" if bc.isdigit() else m[0]
        links.add("https://suumo.jp" + path)
    pages = set()
    for a in soup.select("a[href]"):
        if clean(a.get_text()) in ("次へ", "次のページへ"):
            target = urljoin(url, a["href"])
            if not valid_url(target):
                raise StopSearch("unsupported-pagination")
            pages.add(target)
    if len(pages) > 1:
        raise StopSearch("ambiguous-pagination")
    if not count and not re.search(r"該当.*(?:ありません|なし)|(?<!\d)0件", soup.get_text()):
        raise StopSearch("list-parse-failed")
    return sorted(links), next(iter(pages), None), count

def parse_detail(html, url):
    soup = BeautifulSoup(html, "html.parser")
    fields = {}
    for row in soup.select("tr"):
        headers = row.find_all("th", recursive=False)
        values = row.find_all("td", recursive=False)
        if len(headers) == len(values):
            for key, value in zip(headers, values):
                fields.setdefault(clean(key.get_text()), clean(value.get_text(" ")))
    for label in soup.select(".property_data-title"):
        value = label.find_next_sibling(class_="property_data-body")
        if value:
            fields.setdefault(clean(label.get_text()), clean(value.get_text(" ")))
    name = soup.select_one("h1.section_h1-header-title, h1")
    rent = soup.select_one(".property_view_note-emphasis")
    # SUUMOでは概要表の構造欄が「構造」と表示される場合がある。
    structure = fields.get("構造") or fields.get("建物構造")
    if not name or not structure:
        print("Detail diagnostics: heading=" + str(bool(name)) + ", labels=" + repr(sorted(fields)))
        raise StopSearch("detail-parse-failed")
    cost = amount(rent.get_text(strip=True)) if rent else None
    if cost is None and rent:
        # 金額と単位が別要素の場合は親要素も確認する。
        match = re.search(r"(\d+(?:\.\d+)?)\s*万円", clean(rent.parent.get_text(" ")))
        cost = amount(match[0]) if match else None
    if cost is None:
        cost = amount(fields.get("賃料"))
    fee = amount(fields.get("管理費・共益費") or fields.get("管理費"))
    if fee is None:
        node = soup.select_one(".property_view_note-list, .property_view_note")
        m = re.search(r"(?:管理費・共益費|管理費|共益費)\s*[:：]?\s*([\d,.]+(?:万円|円)|-)", clean(node.get_text(" ")) if node else "")
        fee = amount(m[1]) if m else None
    parking = fields.get("駐車場", "")
    m = re.search(r"([\d,.]+(?:万円|円))", parking)
    parking_yen = amount(m[1]) if m else (0 if "無料" in parking else None)
    node = soup.select_one("#bkdt-option ul.inline_list, .featurelist")
    features = clean(node.get_text(" ")) if node else ""
    conditions = fields.get("条件", "")
    layout = fields.get("間取り", "")
    rooms = fields.get("間取り詳細", "")
    # 洋室を優先して寝室と仕事部屋へ割り当てる。
    western = sorted([float(x) for x in re.findall(r"洋(?:室)?\s*(\d+(?:\.\d+)?)", rooms)], reverse=True)
    japanese = sorted([float(x) for x in re.findall(r"和(?:室)?\s*(\d+(?:\.\d+)?)", rooms)], reverse=True)
    shared = number(rooms, r"(?:LDK|DK|K)\s*(\d+(?:\.\d+)?)")
    allocated = western + japanese
    access = fields.get("駅徒歩") or fields.get("交通", "")
    transport = soup.select_one(".property_view_detail")
    walk = number(access or (transport.get_text(" ") if transport else ""), r"歩\s*(\d+)分")
    return {"url": url, "name": clean(name.get_text()), "address": fields.get("所在地"),
        "structure": structure, "layout": layout, "area": number(fields.get("専有面積"), r"(\d+(?:\.\d+)?)"),
        "rent-yen": cost, "management-yen": fee, "parking-yen": parking_yen,
        "parking": False if parking in ("無", "なし", "無し") else True if parking_yen is not None else None,
        "two-person": False if re.search(r"二人入居不可|2人入居不可|単身者限定", conditions) else True if re.search(r"二人入居可|2人入居可", conditions) else None,
        "floor": number(fields.get("所在階") or fields.get("階建"), r"(\d+)階"),
        "walk-minutes": walk, "western-count": len(western) if allocated else None,
        "bed": allocated[0] if len(allocated) >= 2 else None, "work": allocated[1] if len(allocated) >= 2 else None,
        "shared": shared + sum(allocated[2:]) if shared is not None and len(allocated) >= 2 else None,
        "washlet": True if "温水洗浄便座" in features else None,
        "washer-pan": True if "防水パン" in features else None,
        "move-in": fields.get("入居") or fields.get("入居可能時期")}
