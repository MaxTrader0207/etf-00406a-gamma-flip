"""
選擇權行情解析與 Black-76 計算。

原封不動取自 MaxTrader0207/TXO_Gamma_Flip 的 scripts/txo_gex.py，
讓兩個專案的 GEX 與 Gamma Flip 口徑一致。那邊改算法時，這裡要同步。
"""
import csv
import io
import math
import re
from datetime import date, datetime, timedelta, timezone

TPE = timezone(timedelta(hours=8))
MULT, TX_MULT, RATE = 50, 200, 0.015


def read_csv(txt):
    rows = list(csv.reader(io.StringIO(txt)))
    hi = next((i for i, r in enumerate(rows) if any("到期月份" in c for c in r)), None)
    if hi is None:
        return [], []
    head = [c.strip() for c in rows[hi]]
    return head, [[c.strip() for c in r] for r in rows[hi + 1:] if len(r) >= len(head) - 3]


def col(head, *keys, exact=False):
    for i, h in enumerate(head):
        for k in keys:
            if (h == k) if exact else (k in h):
                return i
    return -1


def num(s):
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return float("nan")


def ymd(s):
    d = re.sub(r"\D", "", s or "")
    return date(int(d[:4]), int(d[4:6]), int(d[6:8])) if len(d) == 8 else None


def nth_weekday(y, m, wd, n):  # wd: Mon=0
    d = date(y, m, 1)
    return d + timedelta(days=(wd - d.weekday()) % 7 + 7 * (n - 1))


def expiry_from_code(code):
    m = re.match(r"^(\d{4})(\d{2})(?:([WF])(\d))?$", code)
    if not m:
        return None
    y, mo = int(m[1]), int(m[2])
    if not m[3]:
        return nth_weekday(y, mo, 2, 3)
    return nth_weekday(y, mo, 2 if m[3] == "W" else 4, int(m[4]))


def group_of(code):
    return "F" if re.search(r"F\d$", code) else "W" if re.search(r"W\d$", code) else "M"


def q(r, i):
    """最後最佳買／賣價；沒有掛單時為 None"""
    if i < 0 or i >= len(r):
        return None
    v = num(r[i])
    return round(v, 2) if v and v > 0 else None


def parse_options(txt, keep_zero_oi=False):
    head, rows = read_csv(txt)
    if not head:
        return {}
    c = dict(
        d=col(head, "交易日期"), prod=col(head, "契約", "商品代號", exact=True), mon=col(head, "到期月份"),
        exp=col(head, "契約到期日"), k=col(head, "履約價"), cp=col(head, "買賣權"),
        settle=col(head, "結算價"), close=col(head, "收盤價"), oi=col(head, "未沖銷"), sess=col(head, "交易時段"),
        bid=col(head, "最後最佳買價"), ask=col(head, "最後最佳賣價"), opn=col(head, "開盤價"),
    )
    out = {}
    for r in rows:
        if c["prod"] >= 0 and "TXO" not in r[c["prod"]].upper():
            continue
        if c["sess"] >= 0 and r[c["sess"]] and "一般" not in r[c["sess"]]:
            continue
        code = re.sub(r"\s", "", r[c["mon"]])
        if not re.match(r"^\d{6}([WF]\d)?$", code):
            continue
        k, oi = num(r[c["k"]]), num(r[c["oi"]])
        if not (k > 0) or (not (oi > 0) and not keep_zero_oi):
            continue
        oi = oi if oi > 0 else 0
        px = num(r[c["settle"]])
        if not (px > 0) and c["close"] >= 0:
            px = num(r[c["close"]])
        exp = ymd(r[c["exp"]]) if c["exp"] >= 0 else None
        exp = exp or expiry_from_code(code)
        td = ymd(r[c["d"]])
        if not exp or not td:
            continue
        out.setdefault(td, []).append(
            [code, exp.isoformat(), k, "C" if ("買" in r[c["cp"]] or "call" in r[c["cp"]].lower()) else "P",
             round(px, 2) if px > 0 else None, int(oi),
             q(r, c["bid"]), q(r, c["ask"]), q(r, c["opn"])]
        )
    return out


def parse_futures(txt, session="一般"):
    """session：一般（日盤）或 盤後（夜盤）"""
    head, rows = read_csv(txt)
    if not head:
        return {}
    c = dict(d=col(head, "交易日期"), prod=col(head, "契約", "商品代號", exact=True), mon=col(head, "到期月份"),
             settle=col(head, "結算價"), close=col(head, "收盤價"), sess=col(head, "交易時段"),
             o=col(head, "開盤價"), h=col(head, "最高價"), l=col(head, "最低價"))
    best = {}
    for r in rows:
        if c["prod"] >= 0 and r[c["prod"]].upper() != "TX":
            continue
        if c["sess"] >= 0 and r[c["sess"]] and session not in r[c["sess"]]:
            continue
        if c["sess"] < 0 and session != "一般":
            continue
        code = re.sub(r"\s", "", r[c["mon"]])
        if not re.match(r"^\d{6}$", code):  # 只取月契約，排除價差
            continue
        px = num(r[c["settle"]])
        if not (px > 0):
            px = num(r[c["close"]])
        td = ymd(r[c["d"]])
        if td and px > 0 and (td not in best or code < best[td][0]):
            ohlc = [num(r[c[k]]) if c[k] >= 0 else float("nan") for k in ("o", "h", "l", "close")]
            best[td] = (code, px, *ohlc)
    return best


def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def b76(F, K, T, s, call):
    sq = s * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * s * s * T) / sq
    d2 = d1 - sq
    df = math.exp(-RATE * T)
    return df * (F * ncdf(d1) - K * ncdf(d2)) if call else df * (K * ncdf(-d2) - F * ncdf(-d1))


def gamma(F, K, T, s):
    sq = s * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * s * s * T) / sq
    return math.exp(-RATE * T) * math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (F * sq)


def implied_vol(px, F, K, T, call):
    if px is None or px <= 0:
        return None
    intr = math.exp(-RATE * T) * max(F - K if call else K - F, 0)
    if px <= intr + 0.05 or b76(F, K, T, 3.0, call) < px:
        return None
    lo, hi = 0.01, 3.0
    for _ in range(70):
        m = (lo + hi) / 2
        lo, hi = (lo, m) if b76(F, K, T, m, call) > px else (m, hi)
    return (lo + hi) / 2


def year_frac(exp_iso, val):
    e = datetime.fromisoformat(exp_iso).replace(hour=13, minute=30, tzinfo=TPE)
    return max((e - val).total_seconds() / 86400, 0.15) / 365


def enrich(rows, F, val, fallback=0.18):
    """回傳 [(code, grp, K, call, T, iv, oi)]，與儀表板相同的 IV 補值規則"""
    by = {}
    for code, exp, k, cp, px, oi, *_ in rows:
        T = year_frac(exp, val)
        call = cp == "C"
        by.setdefault(code, []).append(dict(code=code, K=k, call=call, T=T, oi=oi, iv=implied_vol(px, F, k, T, call)))
    out = []
    for code, lst in by.items():
        otm = lambda x: (x["call"] and x["K"] >= F) or (not x["call"] and x["K"] <= F)  # noqa: E731
        pool = [x for x in lst if x["iv"] and otm(x)] or [x for x in lst if x["iv"]]
        for x in lst:
            iv = x["iv"] if (x["iv"] and otm(x)) else None
            if iv is None:
                iv = min(pool, key=lambda p: abs(p["K"] - x["K"]))["iv"] if pool else fallback
            out.append((code, group_of(code), x["K"], x["call"], x["T"], iv, x["oi"]))
    return out
