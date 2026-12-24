"""必須条件と減点を分け、未確認を0.5点として集計する。"""
import re

def evaluate(row, config):
    penalties, unknown, rejected, pending = {}, [], [], []
    def check(key, value, points):
        if value is None:
            unknown.append(key)
            penalties[key] = config["unknown"]
        elif points:
            penalties[key] = points
    def required(key, value):
        if value is False:
            rejected.append(key)
        elif value is None:
            pending.append(key)
            check(key, None, 0)
    structure = row.get("structure")
    required("structure", None if not structure else bool(re.search(r"\b(?:RC|SRC)\b|鉄筋コン", structure, re.I)))
    match = re.match(r"(\d+)\s*(?:S)?(?:LDK|DK|K)", row.get("layout") or "", re.I)
    required("layout", None if not match else int(match[1]) >= 2)
    # 防水パンの有無は判定しない。洗濯機の設置寸法・給排水は個別に確認する。
    for key in ("two-person", "parking"):
        required(key, row.get(key))
    # 不明の費用を無料とみなさない。
    parts = [row.get(k) for k in ("rent-yen", "management-yen", "parking-yen")]
    total = sum(x for x in parts if x is not None) + (row.get("monthly-extra") or 0)
    if total > config["max-yen"]:
        rejected.append("max-yen")
    if any(x is None for x in parts):
        pending.append("monthly-total")
        check("monthly-total", None, 0)
    if total >= config["budget-yen"]:
        penalties["monthly-total"] = config["over-budget"]
    for key, free, one in (("walk-minutes", "walk-free", "walk-one"), ("commute-minutes", "commute-free", "commute-one")):
        value = row.get(key)
        points = 0 if value is None or value <= config[free] else 1 if value <= config[one] else 2
        check(key, value, points)
    for key, minimum in (("area", "area-min"), ("shared", "shared-min"), ("bed", "bed-min"), ("work", "work-min")):
        value = row.get(key)
        gap = 0 if value is None else config[minimum] - value
        points = 0 if gap <= 0 else 1 if gap <= (5 if key == "area" else 1) else 2 if key == "area" or gap <= 2 else 3
        check(key, value, points)
    for key, condition, points in (("western-count", lambda x: x < 2, 1), ("floor", lambda x: x <= 1, 2), ("washlet", lambda x: x is False, 1)):
        value = row.get(key)
        check(key, value, points if value is not None and condition(value) else 0)
    for key in ("bath-penalty", "dishwasher-penalty", "layout-penalty"):
        value = row.get(key)
        if value not in (None, 0, 1, 2):
            raise ValueError("invalid manual penalty")
        check(key, value, value or 0)
    score = sum(penalties.values())
    stars = 5 if score == 0 else 4 if score <= 2 else 3 if score <= 4 else 2 if score <= 6 else 1
    # 銀色の浴槽は星3を上限とする。色が未確認なら従来の減点を維持する。
    silver_bathtub = row.get("silver-bathtub")
    if silver_bathtub is not None and not isinstance(silver_bathtub, bool):
        raise ValueError("invalid silver-bathtub review")
    rating_cap = 3 if silver_bathtub else None
    if rating_cap:
        stars = min(stars, rating_cap)
    if silver_bathtub is None:
        unknown.append("silver-bathtub")
    return dict(row, **{"known-monthly-yen": total, "penalties": penalties, "unknown": unknown, "deductions": score,
        "silver-bathtub": silver_bathtub, "rating-cap": rating_cap,
        "stars": stars, "rejected": rejected, "pending": pending, "candidate": not rejected and stars >= 4})
