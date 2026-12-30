"""市場 Gamma Flip、剔除 00406A 後的 Flip，以及基金自身的 Gamma。"""
import math
from datetime import datetime

import numpy as np

from . import txo_gex as tg
from .taifex import contract

_cdf = np.vectorize(lambda x: .5 * (1 + math.erf(x / math.sqrt(2))))
SPAN = .08


def _d1(S, K, T, iv):
    sq = iv * np.sqrt(T)
    return (np.log(S / K) + .5 * sq * sq) / sq, sq


def _gamma(S, K, T, iv):
    d1, sq = _d1(S, K, T, iv)
    return np.exp(-tg.RATE * T) * np.exp(-.5 * d1 * d1) / math.sqrt(2 * math.pi) / (S * sq)


def _gex(S, A, w):
    return (_gamma(S[:, None], *A) * w).sum(1) * 50 * S * S * .01 / 1e8


def _grid(F, n):
    return F * (1 - SPAN + 2 * SPAN * np.arange(n + 1) / n)


def _flip(F, A, w):
    g = _grid(F, 400)
    v, best = _gex(g, A, w), None
    for i in np.where((v[:-1] <= 0) & (v[1:] > 0) | (v[:-1] >= 0) & (v[1:] < 0))[0]:
        x = g[i] + (g[i + 1] - g[i]) * -v[i] / (v[i + 1] - v[i])
        if best is None or abs(x - F) < abs(best - F):
            best = x
    return None if best is None else round(float(best), 1)


def _profile(F, K, cp, oi, q, g, nd):
    b = {}
    for k, s, o, own, x in zip(K, cp, oi, q, g):
        if abs(k / F - 1) <= .06:
            y = b.setdefault(int(round(k / 200) * 200), [0, 0, 0])
            if s > 0:
                y[0] += x * (o - own)
                y[2] += x * own
            else:
                y[1] -= x * o
    return [[k] + [round(float(x), nd) for x in v] for k, v in sorted(b.items())]


def _block(F, A, cp, oi, q, curve):
    s0 = np.array([F])
    w = cp * oi
    return {
        "g": round(float(_gex(s0, A, w)[0]), 3), "fl": _flip(F, A, w),
        "gx": round(float(_gex(s0, A, w - q)[0]), 3), "fx": _flip(F, A, w - q),
        "cg": round(float(_gex(s0, A, (cp > 0) * oi)[0]), 3), "fg": round(-float(_gex(s0, A, q)[0]), 3),
        "c": [[round(float(x), 2) for x in _gex(curve, A, v)] for v in (w, w - q)],
    }


def compute(rec, market):
    d = rec["d"]
    code, F, op, hi, lo, cl = market.front[d]
    val = datetime.fromisoformat(d + "T13:45:00+08:00")
    cs = tg.enrich([x for x in market.rows[d] if x[1] > d and abs(x[2] - F) / F <= .15], F, val)
    K, T, iv, oi = (np.array([c[i] for c in cs], float) for i in (2, 4, 5, 6))
    cp = np.array([1 if c[3] else -1 for c in cs])
    group = np.array([c[1] for c in cs])
    where = {(c[0], c[2]): i for i, c in enumerate(cs) if c[3]}
    q = np.zeros(len(cs))
    for o, (_, strikes) in zip(rec["o"], rec["x"]):
        for k, lots, _, _ in strikes:
            i = where.get((contract(o), float(k)))
            if i is None:
                print(f"{d} {contract(o)} {k} 超出現價 ±15%，未計入 Gamma（{lots} 口）")
            else:
                q[i] += lots
    A, s0, curve = (K, T, iv), np.array([F]), _grid(F, 32)
    z = {"F": F, **_block(F, A, cp, oi, q, curve)}
    own, fut = q > 0, sum(x[2] for x in rec["f"])
    B, qq = (K[own], T[own], iv[own]), q[own]

    def net(S):
        if not own.any():
            return fut * 200 * S / 1e8
        return (fut * 200 - (_cdf(_d1(S[:, None], *B)[0]) * qq).sum(1) * 50) * S / 1e8

    z["nd"] = round(float(net(s0)[0]), 3)
    g = _grid(F, 400)
    v = net(g)
    cross = np.where((v[:-1] > 0) & (v[1:] <= 0))[0]
    z["df"] = round(float(g[cross[0]]), 1) if len(cross) and fut else None
    z["cap"] = int(qq.sum() / 4 > fut)
    if own.any():
        gm = _gamma(s0[:, None], *B)[0]
        theta = (.5 * gm * F * F * B[2] ** 2 / 365 * qq).sum() * 50
        z["th"] = round(float(theta / 1e8), 3)
        z["be"] = round(float(math.sqrt(2 * theta / ((gm * qq).sum() * 50)) / F * 100), 3)
    z["c"].append([round(float(x), 1) for x in net(curve)])
    unit = _gamma(s0[:, None], *A)[0] * 50 * F * F * .01 / 1e8
    z["b"] = _profile(F, K, cp, oi, q, unit, 3)
    z["s"] = {}
    for w in "WFM":
        j = group == w
        if j.any():
            z["s"][w] = {**_block(F, (K[j], T[j], iv[j]), cp[j], oi[j], q[j], curve), "q": int(q[j].sum()),
                         "b": _profile(F, K[j], cp[j], oi[j], q[j], unit[j], 2)}
    z["hl"] = [op, hi, lo, cl]
    return z
