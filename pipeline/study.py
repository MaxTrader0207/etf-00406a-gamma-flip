"""驗證：基金動作之後的台指期表現，以及當天首次推估與後來結果的差距。

data/first.json：{日期: {"rt": 台指期近月當日漲跌（同一契約、結算價對結算價）,
                         "x": 首次推估 [[可信度, [[履約價, 口數], …]], …], "fx": 首次的剔除後 Flip}}
首次推估寫入後不再修改。
"""
import random
from statistics import mean, median

LEVELS = "HML"
MIN_DAYS = 20


def day_return(d, market):
    """近月契約當日報酬。轉倉日也用同一契約比較，不受近遠月價差影響。"""
    i = market.days.index(d)
    code, F = market.front[d][:2]
    before = market.settle[market.days[i - 1]].get(code) if i else None
    return round(F / before - 1, 6) if before else None


def first_look(rec, z, market):
    return {"rt": day_return(rec["d"], market), "x": [[g, [[k[0], k[1]] for k in ks]] for g, ks in rec["x"]], "fx": z["fx"]}


def _net(r):
    return sum(x[3] for x in r["f"] + r["o"])


def _lots(r):
    return sum(x[2] for x in r["f"])


def _held(r):
    return bool(r["f"] or r["o"])


def _moneyness(r):
    s = [k for _, ks in r["x"] for k in ks]
    return r["px"] / (sum(k[0] * k[1] for k in s) / sum(k[1] for k in s)) - 1 if s else None


# 門檻在查看報酬之前就固定，之後不因結果調整。p 是前一交易日，可能為 None
EVENTS = [
    ("淨方向單日增加 3 個百分點以上", lambda r, p, z: p and _net(r) - _net(p) >= 3),
    ("淨方向單日減少 3 個百分點以上", lambda r, p, z: p and _net(r) - _net(p) <= -3),
    ("由空翻多", lambda r, p, z: p and _net(p) < 0 < _net(r)),
    ("由多翻空", lambda r, p, z: p and _net(p) > 0 > _net(r)),
    ("淨方向偏空", lambda r, p, z: _net(r) < 0),
    ("期貨口數單日增加 3% 以上", lambda r, p, z: p and _lots(p) and _lots(r) / _lots(p) - 1 >= .03),
    ("台指期高於平均履約價 3% 以上", lambda r, p, z: (_moneyness(r) or 0) >= .03),
    ("占市場買權 Gamma 50% 以上", lambda r, p, z: r["o"] and -z["fg"] / z["cg"] >= .5),
]


def _p_value(a, b, rounds=4000):
    """兩組平均差的排列檢定（雙尾）"""
    if len(a) < 2 or len(b) < 2:
        return 1.0
    rnd, pool, n = random.Random(7), a + b, len(a)
    gap = abs(mean(a) - mean(b))
    total, hit = sum(pool), 0
    for _ in range(rounds):
        s = sum(rnd.sample(pool, n))
        hit += abs(s / n - (total - s) / len(b)) >= gap - 1e-15
    return (hit + 1) / (rounds + 1)


def events(records, gammas, first):
    base, span = [], [(z["hl"][1] - z["hl"][2]) / z["F"] for z in gammas]
    for i in range(len(records) - 1):
        r, nxt = records[i], gammas[i + 1]
        rt = first.get(records[i + 1]["d"], {}).get("rt")
        if not _held(r) or rt is None:
            continue
        p = records[i - 1] if i and _held(records[i - 1]) else None
        op, hi, lo, cl = nxt["hl"]
        prev = nxt["F"] / (1 + rt)
        past = span[max(0, i - 19):i + 1]          # 用當天以前的平均波幅當基準，排除大盤本來就劇烈波動的時期
        rel = (hi - lo) / prev / mean(past) if len(past) >= 5 else None
        base.append((r, p, gammas[i], rt * 100, (cl / op - 1) * 100, (hi - lo) / prev * 100, rel))

    rels = lambda rows: [x[6] for x in rows if x[6] is not None]

    def row(name, rows, rest=None):
        out = {"n": name, "c": len(rows)}
        if rows:
            out.update(r=round(mean(x[3] for x in rows), 3), o=round(mean(x[4] for x in rows), 3),
                       w=round(mean(x[3] > 0 for x in rows) * 100), v=round(mean(x[5] for x in rows), 3))
            if rels(rows):
                out["m"] = round(mean(rels(rows)), 3)
        if rest is not None and rows:
            out.update(pr=round(_p_value([x[3] for x in rows], [x[3] for x in rest]), 4),
                       pv=round(_p_value(rels(rows), rels(rest)), 4))
        return out

    out = [row("全部日子", base)]
    for name, test in EVENTS:
        yes = [x for x in base if test(*x[:3])]
        ids = {id(x) for x in yes}
        out.append(row(name, yes, [x for x in base if id(x) not in ids]))
    return out


def accuracy(records, gammas, first):
    """只比較已結束的合約，並排除合約的最後一天（之後沒有新資料可修正）。"""
    key = lambda o: (o[0], o[1])
    last = {key(o): r["d"] for r in records for o in r["o"]}
    end = records[-1]["d"]
    got = {g: [] for g in LEVELS}
    flips = []
    for r, z in zip(records, gammas):
        f = first.get(r["d"])
        if not f or not r["o"] or len(f["x"]) != len(r["o"]):
            continue
        settled = True
        for o, (g, a), (_, b) in zip(r["o"], f["x"], r["x"]):
            if last[key(o)] == end:
                settled = False
                continue
            if last[key(o)] == r["d"]:
                continue
            A, B = {k: q for k, q in a}, {k[0]: k[1] for k in b}
            n = sum(B.values())
            avg = lambda m: sum(k * q for k, q in m.items()) / sum(m.values())
            got[g].append((sum(min(q, B.get(k, 0)) for k, q in A.items()) / n, abs(avg(A) - avg(B))))
        if settled and f["fx"] and z["fx"]:
            flips.append(abs(f["fx"] - z["fx"]))
    rows = [{"g": g, "c": len(v), "s": round(mean(x[0] for x in v) * 100, 1), "h": round(mean(x[0] >= .9 for x in v) * 100),
             "k": round(mean(x[1] for x in v), 1)} if v else {"g": g, "c": 0} for g, v in got.items()]
    fl = {"c": len(flips), "m": round(median(flips), 1), "p": round(sorted(flips)[int(.9 * (len(flips) - 1))], 1)} if flips else {"c": 0}
    return {"g": rows, "f": fl}


def summary(records, gammas, first):
    return {"e": events(records, gammas, first), "a": accuracy(records, gammas, first)}
