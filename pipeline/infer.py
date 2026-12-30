"""由官方總口數反推 00406A 各履約價的賣出買權。

官網只公布每種合約的總口數與權重。這裡用混合整數規劃找出一組履約價，同時滿足：
  1. 口數合計等於官方口數，且不超過該履約價的全市場未平倉
  2. 每日增減不超過成交量，並盡量等於未平倉的增減
  3. 加權 Delta 接近官方權重（容許 0.02 的模型誤差）
  4. 減倉不超過投信當日買進口數；新增部位的金額符合投信當日賣出金額
投信的「未平倉權利金總額」沒有用在這裡，保留作為獨立驗證。
"""
from collections import defaultdict
from math import erf, log, sqrt
from statistics import NormalDist

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import lil_matrix

from .taifex import contract

ND = NormalDist()
# 交易成本、持有成本、覆蓋率、權重誤差、Delta 縮放；三組參數用來檢查答案是否唯一
CONFIG = {"A": (.06, .02, .3, 8, .82), "B": (.12, .05, .15, 8, .82), "C": (.03, .01, .5, 4, .9)}
INF = np.inf


def N(x):
    return .5 * (1 + erf(x / sqrt(2)))


def official_delta(x, scale=.82):
    """模型 Delta → 官方權重隱含的 Delta（以高可信合約校準）"""
    return N(ND.inv_cdf(min(max(x, .0005), .9995)) * scale)


class Problem:
    def __init__(self, records, market):
        self.mk = market
        self.days = [r["d"] for r in records]
        self.lots, self.target = defaultdict(dict), defaultdict(dict)
        for r in records:
            for o in r["o"]:
                c = contract(o)
                self.lots[c][r["d"]] = -o[2]
                self.target[c][r["d"]] = -o[3] / 100 * r["aum"] / 50

    def prev(self, d):
        i = self.days.index(d)
        return self.days[i - 1] if i else None

    def forward(self, d, c):
        C, P = self.mk.calls[d, c], self.mk.puts[d, c]
        v = sorted((abs(C[k][0] - P[k][0]), k) for k in C if k in P and C[k][0] > 0 and P[k][0] > 0)
        return float(np.median([k + C[k][0] - P[k][0] for _, k in v[:5]]))

    def delta(self, d, c, K, G):
        p = self.mk.calls[d, c][K][0]
        if p <= 0:
            return 0.
        if p <= max(G - K, 0) + .05:
            return 1.
        a, b = 1e-5, 1.
        for _ in range(45):
            m = (a + b) / 2
            q = (log(G / K) + m * m / 2) / m
            a, b = (m, b) if G * N(q) - K * N(q - m) < p else (a, m)
        return N((log(G / K) + a * a / 2) / a)

    def price(self, d, c, k):
        t = self.mk.trade.get((d, c), {}).get(k)
        return t[2] if t else self.mk.calls[d, c].get(k, [0])[0]

    def other_sales(self, sol, c, d, pv):
        up = am = 0
        for k, x in sol.items():
            if k == c or d not in x:
                continue
            p = x.get(pv, {})
            for K, q in x[d].items():
                g = q - p.get(K, 0)
                if g > 0:
                    up += g
                    am += g * self.price(d, k, K)
        return up, am

    def solve(self, c, cfg, sol, limit=16):
        cz, cy, cu, cw, sc = CONFIG[cfg]
        calls = self.mk.calls
        ds = [d for d in self.days if d in self.lots[c]]
        T = len(ds)
        Ks = sorted({k for d in ds for k, v in calls[d, c].items() if v[1] >= max(5, .01 * self.lots[c][d])})
        n = len(Ks)
        at = lambda b: (lambda t, i: b * T * n + t * n + i)
        X, Y, Z, E, UP, DN = (at(b) for b in range(6))
        S = lambda b, t: 6 * T * n + b * T + t
        nv = 6 * T * n + 3 * T
        rows, lo, hi = [], [], []
        cost, ub, integ = np.zeros(nv), np.zeros(nv), np.zeros(nv)

        def row(cf, l, h):
            rows.append(cf)
            lo.append(l)
            hi.append(h)

        neg = lambda m: {k: -v for k, v in m.items()}
        for t, d in enumerate(ds):
            Lt, G, pv, inst = self.lots[c][d], self.forward(d, c), self.prev(d), self.mk.trust[d]
            before = self.lots[c][ds[t - 1]] if t else 0
            # 加權 Delta
            dd = {X(t, i): official_delta(self.delta(d, c, k, G), sc) if k in calls[d, c] else 0 for i, k in enumerate(Ks)}
            tg, tol = self.target[c][d] / G, .02 * Lt
            ub[S(0, t)], cost[S(0, t)] = 1e6, cw / Lt
            row({**dd, S(0, t): -1}, -INF, tg + tol)
            row({**neg(dd), S(0, t): -1}, -INF, -tg + tol)
            row({X(t, i): 1 for i in range(n)}, Lt, Lt)
            # 減倉不超過投信買進
            ub[S(1, t)], cost[S(1, t)] = 1e6, 6 / Lt
            row({**{DN(t, i): 1 for i in range(n)}, S(1, t): -1}, -INF, inst["bq"])
            # 新增部位的成交金額
            if sol and pv:
                ou, oa = self.other_sales(sol, c, d, pv)
                net = Lt - self.lots[c].get(pv, 0)
                if inst["sq"] > 0 and net > 0 and inst["sq"] - ou - net <= .05 * inst["sq"] and net >= .1 * inst["sq"]:
                    am = inst["sa"] * 20
                    goal, tol = am * (net + ou) / inst["sq"] - oa, .04 * am
                    ub[S(2, t)], cost[S(2, t)] = 1e9, 6 / max(am, 1)
                    co = {UP(t, i): self.price(d, c, k) for i, k in enumerate(Ks)}
                    row({**co, S(2, t): -1}, -INF, goal + tol)
                    row({**neg(co), S(2, t): -1}, -INF, -goal + tol)
            avg = inst["sa"] * 20 / max(inst["sq"], 1)
            for i, k in enumerate(Ks):
                last = {X(t - 1, i): -1} if t else {}
                ub[UP(t, i)] = ub[DN(t, i)] = ub[E(t, i)] = 1e6
                cost[DN(t, i)] = .05 / Lt
                if avg > 0 and self.price(d, c, k) < .03 * avg:   # 價格遠低於投信均價的新部位不合理
                    cost[UP(t, i)] = 1.5 / Lt
                row({X(t, i): 1, **last, UP(t, i): -1, DN(t, i): 1}, 0, 0)
                _, oi, vol = calls[d, c].get(k, [0, 0, 0])
                was = calls.get((pv, c), {}).get(k, [0, 0, 0])[1] if pv else 0
                cap = min(oi, Lt)
                ub[X(t, i)] = cap
                ub[Y(t, i)] = integ[Y(t, i)] = ub[Z(t, i)] = integ[Z(t, i)] = 1
                row({X(t, i): 1, Y(t, i): -cap}, -INF, 0)
                row({X(t, i): 1, **last, Z(t, i): -vol}, -INF, 0)
                row({X(t, i): -1, **neg(last), Z(t, i): -vol}, -INF, 0)
                chg = oi - was
                B = abs(chg) + Lt + vol + before
                row({X(t, i): 1, **last, E(t, i): -1, Z(t, i): B}, -INF, chg + B)
                row({X(t, i): -1, **neg(last), E(t, i): -1, Z(t, i): B}, -INF, -chg + B)
                cost[Z(t, i)] += cz
                cost[E(t, i)] += 1 / Lt
                cost[Y(t, i)] += cy + cu * oi / Lt
                cost[X(t, i)] -= cu / Lt
        m = lil_matrix((len(rows), nv))
        for r, cf in enumerate(rows):
            for j, v in cf.items():
                m[r, j] = v
        res = milp(cost, constraints=LinearConstraint(m.tocsr(), lo, hi), bounds=Bounds(0, ub), integrality=integ,
                   options={"time_limit": limit, "mip_rel_gap": .01})
        if res.x is None:
            raise RuntimeError(f"{c} 反推無解：{res.message}")
        return {d: {k: round(float(res.x[X(t, i)]), 2) for i, k in enumerate(Ks) if res.x[X(t, i)] > .5}
                for t, d in enumerate(ds)}

    def run(self, contracts, state):
        """重算 contracts；state 是 {'A':{契約:{日:{履約價:口數}}},'B':…,'C':…}，就地更新。"""
        order = sorted(contracts, key=lambda c: min(self.lots[c]))
        for _ in range(2):                       # 兩輪，讓重疊的合約互相參照
            for c in order:
                state["A"][c] = self.solve(c, "A", state["A"])
        for g in "BC":
            tmp = dict(state["A"])
            for c in order:
                tmp[c] = self.solve(c, g, tmp)
            state[g].update({c: tmp[c] for c in order})

    def flow_test(self, sol, day):
        """推估新增部位 vs 投信當日賣出金額。回傳 (可檢驗, 通過, 誤差, 涉及合約)"""
        pv, inst = self.prev(day), self.mk.trust[day]
        up = am = lo = hi = 0
        who = set()
        for c, x in sol.items():
            if day not in x or not pv:
                continue
            for k, q in x[day].items():
                g = q - x.get(pv, {}).get(k, 0)
                if g > 1:
                    h, l, a = self.mk.trade.get((day, c), {}).get(k, (0, 0, 0))
                    up, am, lo, hi = up + g, am + g * a, lo + g * l, hi + g * h
                    who.add(c)
        if not (up > 300 and inst["sq"] - up <= .05 * inst["sq"]):
            return False, True, None, who
        s = inst["sa"] * 20
        if s <= 0:                               # 投信沒有賣出，卻推估出新增部位
            return True, False, None, who
        return True, lo * .97 <= s <= hi * 1.05, abs(am / s - 1), who

    def cheap_share(self, sol, c, day):
        """目前部位中，當初以明顯過低價格新增的比例"""
        cheap = set()
        for d in (x for x in self.days if x in sol[c] and x <= day):
            pv, inst = self.prev(d), self.mk.trust[d]
            avg = inst["sa"] * 20 / max(inst["sq"], 1)
            before = sol[c].get(pv, {}) if pv else {}
            cheap |= {k for k, q in sol[c][d].items() if q - before.get(k, 0) > 1 and avg > 0 and self.price(d, c, k) < .03 * avg}
        return sum(q for k, q in sol[c][day].items() if k in cheap) / self.lots[c][day]

    def grade(self, c, d, state, flow_bad):
        """回傳 (可信度, [[履約價, 口數, 全市場未平倉, 結算價], …])"""
        Lt, G, book = self.lots[c][d], self.forward(d, c), self.mk.calls[d, c]
        x = {g: state[g][c][d] for g in "ABC"}
        a = {k: round(v) for k, v in x["A"].items() if round(v) > 0}
        a[max(a, key=a.get)] += Lt - sum(a.values())
        same = min(sum(min(v, x[g].get(k, 0)) for k, v in x["A"].items()) / Lt for g in "BC")
        cover = Lt / sum(max(book[k][1], q) for k, q in a.items())
        err = abs(sum(q * official_delta(self.delta(d, c, k, G)) for k, q in a.items()) / Lt - self.target[c][d] / G / Lt)
        g = "H" if same >= .9 and cover >= .85 and err <= .04 else "M" if same >= .7 and cover >= .5 and err <= .07 else "L"
        if c in flow_bad or self.cheap_share(state["A"], c, d) > .05:
            g = "M" if g == "H" else "L"
        return g, [[k, q, book[k][1], book[k][0]] for k, q in sorted(a.items())]
