"""不連網的測試：官網回應解析、發布前檢查、網頁產生。"""
import copy
import json
import os
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from pipeline import build, checks, ctbc, study, taifex

DATA = os.path.join(os.path.dirname(__file__), "..", "data")


def row(code, ym, lots, w, cp="", amount="0"):
    return {"code_": code, "ename_": cp, "ym_": ym, "qty_": lots, "weights_": w, "amount_": amount}


# 2026-12-28 官網實際回應的精簡版
SAMPLE = {
    "FundAssets": [{"基金淨資產": "193,352,562,381", "基金在外流通單位數": "32,316,062,000", "基金每單位淨值": "5.98",
                    "NAV_DT": "2026-12-28T00:00:00"}],
    "FundAssetsDetail": [
        {"Code": "STOCK", "Sum": 79.36, "Data": [row("2330", "", "8,279,000.00", "9.06")]},
        {"Code": "FUTURE", "Sum": 23.97, "Data": [row("TX", "202701", "6,100.00", "23.97")]},
        {"Code": "MARGIN", "Sum": 0, "Data": [row("", "", "0.00", "9.93", amount="19,206,235,495.00")]},
        {"Code": "OPTION", "Sum": -13.21, "Data": [row("TXU", "202701", "-6,900.00", "-4.02", "C"),
                                                    row("TX5", "202612", "-13,727.00", "-9.19", "C")]},
        {"Code": "CASH", "Sum": 0, "Data": []}],
}


def market():
    d = "2026-12-28"
    return SimpleNamespace(settle={d: {"202701": 37983.0}}, calls={(d, "202701F1"): {}, (d, "202612W5"): {}},
                           expiry={"202612F4": "20261228"}, trust={d: {"bq": 0, "sq": 13427, "sa": 555756, "oi": 21635, "oa": 1047963}})


PREV = {"o": [["TX5", "202612", -7200, -5.21], ["TXY", "202612", -17322, -12.08]]}


class Ctbc(unittest.TestCase):
    def test_parse(self):
        r = ctbc.parse(SAMPLE, "2026-12-28")
        self.assertEqual((r["aum"], r["u"], r["m"], r["st"]), (193352562381, 32316062000, 19206235495, 79.36))
        self.assertEqual(r["f"], [["TX", "202701", 6100, 23.97]])
        self.assertEqual(r["o"], [["TXU", "202701", -6900, -4.02], ["TX5", "202612", -13727, -9.19]])

    def test_not_published(self):
        self.assertIsNone(ctbc.parse(SAMPLE, "2026-12-29"))

    def test_new_instrument_needs_review(self):
        for i, bad in ((3, row("TX5", "202612", "-10.00", "0.10", "P")), (3, row("TX5", "202612", "10.00", "0.10", "C")),
                       (1, row("MTX", "202701", "10.00", "0.10"))):
            s = copy.deepcopy(SAMPLE)
            s["FundAssetsDetail"][i]["Data"].append(bad)
            with self.assertRaises(ctbc.Unexpected):
                ctbc.parse(s, "2026-12-28")


class Checks(unittest.TestCase):
    def setUp(self):
        self.r = ctbc.parse(SAMPLE, "2026-12-28")

    def test_good(self):
        self.assertEqual(checks.official(self.r, PREV, market()), [])

    def test_catches_errors(self):
        for change in (lambda r: r.update(aum=r["aum"] * 2), lambda r: r["f"][0].__setitem__(2, 6200),
                       lambda r: r["o"][0].__setitem__(2, -9900), lambda r: r["o"][0].__setitem__(0, "TX9"),
                       lambda r: r.update(m=0)):
            r = copy.deepcopy(self.r)
            change(r)
            self.assertTrue(checks.official(r, PREV, market()))


class Taifex(unittest.TestCase):
    def test_unpublished_end_date(self):
        """迄日還沒公布時回傳錯誤頁，要改查較早的迄日，不能整段當成沒資料"""
        asked = []

        def fake(name, form, minimum):
            asked.append(form["queryEndDate"])
            return "日期,商品名稱\n" if form["queryEndDate"] <= "2026/12/30" else "<!DOCTYPE HTML><head></head>"

        with mock.patch.object(taifex, "_post", fake):
            txt = taifex._until_published("x", {}, date(2026, 12, 28), date(2027, 1, 1), 1)
        self.assertTrue(txt.startswith("日期"))
        self.assertEqual(asked, ["2027/01/01", "2026/12/31", "2026/12/30"])


class Study(unittest.TestCase):
    def setUp(self):
        self.P, self.Z, self.F = ([json.load(open(os.path.join(DATA, n), encoding="utf-8")) for n in ("positions.json", "gamma.json", "first.json")])

    def test_first_complete(self):
        for r in self.P:
            f = self.F[r["d"]]
            self.assertIsNotNone(f["rt"], r["d"])
            self.assertEqual([sum(k[1] for k in ks) for _, ks in f["x"]], [-o[2] for o in r["o"]], r["d"])

    def test_no_future_data(self):
        # 刪掉最後 30 天，較早日期的統計列只應變少，不應改變單日報酬
        a = study.events(self.P, self.Z, self.F)[0]["c"]
        b = study.events(self.P[:-30], self.Z[:-30], self.F)[0]["c"]
        self.assertEqual(a - b, 30)

    def test_accuracy_bounds(self):
        for x in study.accuracy(self.P, self.Z, self.F)["g"]:
            if x["c"]:
                self.assertTrue(0 <= x["s"] <= 100)


class Site(unittest.TestCase):
    def test_render(self):
        load = lambda n: json.load(open(os.path.join(DATA, n), encoding="utf-8"))
        P, G = load("positions.json"), load("gamma.json")
        E = load("expiry.json")
        self.assertEqual(len(P), len(G))
        for r in P:
            for k in [f"{o[0]} {o[1]}" for o in r["o"]] + [f"TX {f[1]}" for f in r["f"]]:
                self.assertGreater(E[k], r["d"], k)
        self.assertEqual([r["d"] for r in P], sorted({r["d"] for r in P}))
        for r, z in zip(P, G):
            self.assertEqual(checks.result(r, z), [], r["d"])
        for html in build.render(P, G, E, load("first.json"), "測試").values():
            self.assertNotIn("{{", html)
            self.assertNotIn("NaN", html.split("const RAW=")[1][:200000])


if __name__ == "__main__":
    unittest.main()
