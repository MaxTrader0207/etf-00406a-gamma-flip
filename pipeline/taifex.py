"""臺灣期貨交易所每日盤後資料：下載與整理。"""
import csv
import io
import os
import time
from collections import defaultdict
from datetime import timedelta

import requests

from . import txo_gex as tg

BASE = "https://www.taifex.com.tw/cht/3/"
UA = {"User-Agent": "Mozilla/5.0 (etf-00406a-gamma-flip data job)"}
# 投信官網代碼 → 期交所週別代碼
SUFFIX = {"TXO": "", "TX1": "W1", "TX2": "W2", "TX4": "W4", "TX5": "W5",
          "TXU": "F1", "TXV": "F2", "TXX": "F3", "TXY": "F4", "TXZ": "F5"}


def contract(row):
    """官網的一列選擇權 → 期交所契約代碼，例如 ['TX5','202612',…] → 202612W5"""
    return row[1] + SUFFIX[row[0]]


def iso_day(x):
    """20261230 或 2026/12/30 → 2026-12-30"""
    s = "".join(c for c in x if c.isdigit())
    if len(s) != 8:
        raise ValueError(f"到期日格式不明：{x}")
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def held_expiry(rec, market):
    """當日持有合約的官方到期日。台指期與同月份的月選同一天到期。"""
    out = {f"{o[0]} {o[1]}": market.expiry.get(contract(o)) for o in rec["o"]}
    out.update({f"TX {f[1]}": market.expiry.get(f[1]) for f in rec["f"]})
    lack = [k for k, v in out.items() if not v]
    if lack:
        raise RuntimeError(f"{rec['d']} 期交所資料沒有 {lack} 的到期日")
    return {k: iso_day(v) for k, v in out.items()}


def _post(name, form, minimum):
    for k in range(4):
        try:
            r = requests.post(BASE + name, data=form, headers=UA, timeout=90)
            r.raise_for_status()
            time.sleep(1.5)
            if len(r.content) >= minimum:
                return r.content.decode("big5", "ignore")
            return ""
        except requests.RequestException as e:
            print(f"期交所 {name} 第 {k + 1} 次失敗：{e}")
            time.sleep(5 * (k + 1))
    raise RuntimeError(f"期交所 {name} 下載失敗")


def _until_published(name, form, a, z, minimum):
    """查詢迄日尚未公布時，三大法人那支會整段回傳錯誤頁，所以把迄日往前縮到有資料為止。"""
    while z >= a:
        txt = _post(name, {**form, "queryStartDate": a.strftime("%Y/%m/%d"), "queryEndDate": z.strftime("%Y/%m/%d")}, minimum)
        if txt and "<html" not in txt[:2000].lower() and "<!doctype" not in txt[:200].lower():
            return txt
        z -= timedelta(1)
    return ""


def download(start, end, cache=None):
    """回傳 {'opt': [...], 'fut': [...], 'inst': [...], 'lt': [...]} 的 CSV 文字。"""
    out = defaultdict(list)
    a = start
    while a <= end:
        z = min(a + timedelta(6), end)
        jobs = (
            ("opt", "optDataDown", {"down_type": "1", "commodity_id": "TXO", "commodity_id2": ""}, 5000),
            ("fut", "futDataDown", {"down_type": "1", "commodity_id": "TX", "commodity_id2": ""}, 500),
            ("inst", "callsAndPutsDateDown", {"commodityId": "TXO"}, 300),
            ("lt", "largeTraderOptDown", {}, 300),
        )
        for key, name, form, minimum in jobs:
            path = cache and os.path.join(cache, f"{key}_{a}_{z}.csv")
            if path and os.path.exists(path):
                out[key].append(open(path, encoding="utf-8").read())
                continue
            txt = _until_published(name, form, a, z, minimum)
            out[key].append(txt)
            if path:
                open(path, "w", encoding="utf-8").write(txt)
        a = z + timedelta(1)
    return out


def _f(x):
    x = x.strip()
    return 0.0 if x in ("-", "") else float(x)


class Market:
    """一段期間的期交所資料。日期一律用 YYYY-MM-DD。"""

    def __init__(self, raw):
        self.calls = defaultdict(dict)   # (日, 契約) → {履約價: [結算價, 未平倉, 成交量]}
        self.puts = defaultdict(dict)
        self.trade = defaultdict(dict)   # (日, 契約) → {履約價: (最高, 最低, 估計均價)}
        self.expiry = {}
        self.settle = defaultdict(dict)  # 日 → {月份: 期貨結算價}
        self.trust = {}                  # 日 → 投信買權買賣與未平倉
        self.top5 = {}                   # 日 → 週契約前五大特定法人賣方口數
        self.rows, self.front = {}, {}   # Gamma 計算用
        for txt in raw["opt"]:
            self._options(txt)
            self.rows.update({str(d): r for d, r in tg.parse_options(txt).items()})
        for txt in raw["fut"]:
            self._futures(txt)
            self.front.update({str(d): r for d, r in tg.parse_futures(txt).items()})
        for txt in raw["inst"]:
            for r in csv.reader(io.StringIO(txt)):
                if len(r) > 12 and r[1] == "臺指選擇權" and r[2] == "CALL" and r[3] == "投信":
                    self.trust[r[0].replace("/", "-")] = {
                        "bq": int(r[4]), "sq": int(r[6]), "sa": int(r[7]), "oi": int(r[12]), "oa": int(r[13])}
        for txt in raw["lt"]:
            for r in csv.reader(io.StringIO(txt)):
                if len(r) > 10 and r[1].strip() == "TXO" and r[3] == "買權" and r[4].strip() == "666666" and r[5] == "1":
                    self.top5[r[0].replace("/", "-")] = int(r[7])

    def _options(self, txt):
        acc = defaultdict(dict)
        for r in csv.reader(io.StringIO(txt)):
            if len(r) < 20 or r[1].strip() != "TXO":
                continue
            d, c, k = r[0].replace("/", "-"), r[2].strip(), int(float(r[3]))
            call, vol = r[4] == "買權", int(_f(r[9]))
            e = (self.calls if call else self.puts)[d, c].setdefault(k, [0, 0, 0])
            e[2] += vol
            if r[17].strip() == "一般":
                e[0], e[1] = _f(r[10]), int(_f(r[11]))
            if len(r) > 20 and r[20].strip():
                self.expiry[c] = r[20].strip()
            if call and vol:
                o, h, l, cl = map(_f, r[5:9])
                t = acc[d, c].setdefault(k, [0, 0.0, 1e9, 0.0])
                t[0] += vol
                t[1], t[2] = max(t[1], h), min(t[2], l)
                t[3] += vol * (o + h + l + cl) / 4
        for key, v in acc.items():
            self.trade[key] = {k: (t[1], t[2], t[3] / t[0]) for k, t in v.items()}

    def _futures(self, txt):
        for r in csv.reader(io.StringIO(txt)):
            if len(r) < 18 or r[1].strip() != "TX" or "/" in r[2] or r[17].strip() != "一般":
                continue
            px = _f(r[10]) or _f(r[6])
            if px:
                self.settle[r[0].replace("/", "-")][r[2].strip()] = px

    def ready(self, day):
        """當日四種資料是否都已完整公布。"""
        oi = sum(v[1] for (d, _), ks in self.calls.items() if d == day for v in ks.values())
        return oi > 0 and day in self.settle and day in self.front and day in self.trust and day in self.top5

    @property
    def days(self):
        return sorted(self.settle)
