"""把資料放進模板，輸出兩個獨立網頁到 docs/。"""
import json
import os
from statistics import median

from . import study

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _read(name):
    with open(os.path.join(ROOT, "template", name), encoding="utf-8") as f:
        return f.read()


def stats(records):
    lots = {"H": 0, "M": 0, "L": 0}
    ratio = []
    for r in records:
        for g, ks in r["x"]:
            lots[g] += sum(k[1] for k in ks)
        p = sum(k[1] * k[3] * 50 for x in r["x"] for k in x[1]) / 1e3
        if p:
            ratio.append(p / r["t"][1])
    ft = [r["ft"] for r in records if r["ft"][0]]
    weekly = [r for r in records if any(o[0] != "TXO" for o in r["o"])]
    tot = sum(lots.values())
    return {
        "PCT_H": f"{lots['H'] / tot * 100:.0f}", "PCT_M": f"{lots['M'] / tot * 100:.0f}", "PCT_L": f"{lots['L'] / tot * 100:.0f}",
        "N_POS": len(ratio), "N_UNDER": sum(x <= 1 for x in ratio), "RATIO60": f"{median(ratio[-60:]) * 100:.0f}",
        "FT_N": len(ft), "FT_OK": sum(f[1] for f in ft), "FT_ERR": f"{median(f[2] for f in ft if f[2] is not None) * 100:.0f}",
        "WK_N": len(weekly), "WK_EQ": sum(r["q"] for r in weekly), "N_PAIR": len(records) - 1,
    }


def render(records, gammas, expiry, first, updated):
    j = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
    slim = [{k: v for k, v in r.items() if k not in ("u", "ft")} for r in records]
    pos, gam, day, chk, base = (_read(x + ".html") for x in ("positions", "gamma", "insight", "study", "base"))
    pages = {
        "index.html": {
            "TITLE": "00406A 期貨與選擇權留倉", "OTHER": '<a href="gamma.html">Gamma Flip 獨立版</a>',
            "BODY": _read("tabs.html").replace("{{POSITIONS}}", pos).replace("{{GAMMA}}", gam).replace("{{INSIGHT}}", day).replace("{{STUDY}}", chk)},
        "gamma.html": {
            "TITLE": "00406A × Gamma Flip", "OTHER": '<a href="index.html">留倉 Dashboard</a>',
            "BODY": day + gam + chk + '<details class="old" id="od"><summary>留倉部位：履約價、市值、權利金與明細</summary>\n' + pos + "</details>\n"},
    }
    out = {}
    for name, v in pages.items():
        html = base
        for k, x in {**v, **stats(records), "UPDATED": updated, "REPLAY": "2026/12/30"}.items():
            html = html.replace("{{" + k + "}}", str(x))
        left = html.find("{{")
        if left >= 0:
            raise ValueError(f"{name} 有未填的欄位：{html[left:left + 30]}")
        out[name] = html.replace("/*DATA*/", j(slim)).replace("/*GAMMA_DATA*/", j(gammas)).replace("/*EXPIRY*/", j(expiry)).replace("/*STUDY*/", j(study.summary(records, gammas, first)))
    return out


def site(records, gammas, expiry, first, updated):
    if [r["d"] for r in records] != sorted({r["d"] for r in records}) or len(records) != len(gammas):
        raise ValueError("日期重複、未排序，或兩份資料長度不同")
    docs = os.path.join(ROOT, "docs")
    os.makedirs(docs, exist_ok=True)
    for name, html in render(records, gammas, expiry, first, updated).items():
        with open(os.path.join(docs, name), "w", encoding="utf-8") as f:
            f.write(html)


if __name__ == "__main__":
    load = lambda n: json.load(open(os.path.join(ROOT, "data", n), encoding="utf-8"))
    site(load("positions.json"), load("gamma.json"), load("expiry.json"), load("first.json"), load("status.json")["updated"])
