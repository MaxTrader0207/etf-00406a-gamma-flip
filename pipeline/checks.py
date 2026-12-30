"""發布前檢查。任何一項不過就不發布，網頁保留前一版。"""
from .taifex import SUFFIX, contract


def official(rec, prev, market):
    """官方數字 vs 期交所。回傳問題清單。"""
    d, bad = rec["d"], []
    if rec["aum"] <= 0 or abs(rec["aum"] - rec["nav"] * rec["u"]) > .0051 * rec["u"] + 1:
        bad.append("淨資產與「淨值×單位數」不符")
    if not 40 <= rec["st"] <= 110:
        bad.append(f"股票權重 {rec['st']}% 不合理")
    if rec["f"] and not 0 < rec["m"] < .5 * rec["aum"]:
        bad.append(f"保證金 {rec['m']} 不合理")
    for _, ym, lots, w in rec["f"]:
        px = market.settle[d].get(ym)
        if not px:
            bad.append(f"期交所沒有台指期 {ym}")
        elif lots <= 0 or abs(lots * 200 * px / rec["aum"] * 100 - w) > .011:
            bad.append(f"台指期 {ym} {lots} 口與權重 {w}% 不符")
    for o in rec["o"]:
        if o[0] not in SUFFIX or (d, contract(o)) not in market.calls:
            bad.append(f"期交所沒有對應契約 {o[0]} {o[1]}")
    if bad:
        return bad
    now = {contract(o): -o[2] for o in rec["o"]}
    old = {contract(o): -o[2] for o in prev["o"]} if prev else {}
    alive = lambda c: market.expiry.get(c, "99999999") > d.replace("-", "")
    up = sum(max(0, q - old.get(c, 0)) for c, q in now.items())
    down = sum(max(0, q - now.get(c, 0)) for c, q in old.items() if alive(c))
    t = market.trust[d]
    if sum(now.values()) > t["oi"]:
        bad.append(f"賣出買權 {sum(now.values())} 口超過全體投信 {t['oi']} 口")
    if up > t["sq"] or down > t["bq"]:
        bad.append(f"增 {up}／減 {down} 口超過投信買賣量 賣 {t['sq']}／買 {t['bq']}")
    return bad


def result(rec, z):
    """反推與 Gamma 結果的內部一致性。"""
    bad = []
    for o, (g, ks) in zip(rec["o"], rec["x"]):
        if sum(k[1] for k in ks) != -o[2]:
            bad.append(f"{contract(o)} 履約價口數合計不等於官方口數")
        if g not in "HML" or any(k[1] <= 0 for k in ks):
            bad.append(f"{contract(o)} 推估結果異常")
    premium = sum(k[1] * k[3] * 50 for x in rec["x"] for k in x[1])
    if premium > rec["t"][1] * 1000 * 1.01:
        bad.append("推估權利金超過全體投信總額")
    if abs(sum(y["g"] for y in z["s"].values()) - z["g"]) > .02:
        bad.append("分類 Gamma 相加不等於合計")
    if z["F"] <= 0 or z["hl"][1] < z["hl"][2]:
        bad.append("台指期價格異常")
    return bad
