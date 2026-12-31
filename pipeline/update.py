"""每日更新主流程。

python -m pipeline.update [--records 檔案] [--cache 目錄] [--until 日期]
  沒有新資料：正常結束，不改任何檔案
  檢查不過、或超過 3 天補不到資料：以錯誤結束，網頁保留前一版
"""
import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta

from . import build, checks, ctbc, gamma, infer, study, taifex
from .taifex import contract
from .txo_gex import TPE

ROOT = os.path.join(os.path.dirname(__file__), "..")
DATA = os.path.join(ROOT, "data")
STALE_DAYS = 3
WINDOW = 21      # 合約最長存續約一週，三週的行情足夠重算
KEEP_STATE = 30


def load(name):
    with open(os.path.join(DATA, name), encoding="utf-8") as f:
        return json.load(f)


def save(name, obj):
    path = os.path.join(DATA, name)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def load_state():
    raw = load("solver_state.json")
    return {g: {c: {d: {int(k): v for k, v in ks.items()} for d, ks in x.items()} for c, x in raw[g].items()} for g in "ABC"}


def trim_state(state, last):
    cut = str(date.fromisoformat(last) - timedelta(KEEP_STATE))
    return {g: {c: x for c, x in state[g].items() if max(x) >= cut} for g in "ABC"}


def collect(pending, prev, market, fetch):
    """依序讀取官方資料；遇到尚未公布或讀不到就停在那一天。"""
    new, why = [], None
    for d in pending:
        try:
            rec = fetch(d)
        except ctbc.Unavailable as e:
            why = f"投信官網讀取失敗：{e}"
            break
        if rec is None:
            why = f"投信官網尚未公布 {d}"
            break
        bad = checks.official(rec, prev, market)
        if bad:
            raise ctbc.Unexpected(f"{d} 官方資料檢查不過：" + "；".join(bad))
        new.append(rec)
        prev = rec
        print(f"{d} 官方資料通過檢查：期貨 {sum(x[2] for x in rec['f'])} 口，選擇權 {sum(x[2] for x in rec['o'])} 口")
    return new, why


def process(records, new, state, market):
    """反推履約價並計算 Gamma。回傳 {日期: (紀錄, gamma)}，含需要重算的舊日期。"""
    new_days = {r["d"] for r in new}
    recent = [r for r in records if r["d"] >= market.days[0]] + new
    pb = infer.Problem(recent, market)
    todo = {c for c, x in pb.lots.items() if new_days & set(x)}
    print("重算合約：", sorted(todo))
    if todo:
        pb.run(todo, state)
    touched = new_days | {d for c in todo for d in pb.lots[c]}
    out = {}
    for r in (dict(x) for x in recent if x["d"] in touched):
        d, t = r["d"], market.trust[r["d"]]
        main = max(r["f"], key=lambda x: x[2])[1] if r["f"] else min(market.settle[d])
        weekly = -sum(o[2] for o in r["o"] if o[0] != "TXO")
        tested, ok, err, who = pb.flow_test(state["A"], d)
        old = {contract(o): x for o, x in zip(r["o"], r.get("x", []))}
        r["px"], r["t"] = market.settle[d][main], [t["oi"], t["oa"]]
        r["x"] = [list(pb.grade(contract(o), d, state, set() if ok else who)) if contract(o) in todo else old[contract(o)] for o in r["o"]]
        r["q"] = int(weekly > 0 and market.top5.get(d) == weekly)
        r["ft"] = [int(tested), int(ok), None if err is None else round(err, 4)]
        z = gamma.compute(r, market)
        bad = checks.result(r, z)
        if bad:
            raise ctbc.Unexpected(f"{d} 計算結果檢查不過：" + "；".join(bad))
        out[d] = (r, z)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--records", help="改讀本機的官方紀錄 JSON（測試用）")
    ap.add_argument("--cache", help="期交所下載檔的暫存目錄（測試用）")
    ap.add_argument("--until", help="只處理到這一天")
    a = ap.parse_args(argv)
    records, gammas = load("positions.json"), load("gamma.json")
    last = records[-1]["d"]
    today = date.fromisoformat(a.until) if a.until else datetime.now(TPE).date()
    if str(today) <= last:
        print(f"已是最新（{last}）")
        return 0
    market = taifex.Market(taifex.download(date.fromisoformat(last) - timedelta(WINDOW), today, a.cache))
    pending, why = [], None
    for d in (x for x in market.days if x > last):
        if not market.ready(d):
            why = f"期交所 {d} 盤後資料尚未齊全"
            break
        pending.append(d)
    if a.records:
        local = {r["d"]: r for r in json.load(open(a.records, encoding="utf-8"))}
        fetch = local.get
    else:
        fetch = ctbc.Client().fetch
    new, stop = collect(pending, records[-1], market, fetch)
    why = stop or why
    if why:
        print(why)
    if new:
        state = load_state()
        done = process(records, new, state, market)
        z = {r["d"]: g for r, g in zip(records, gammas)}
        merged = {r["d"]: r for r in records}
        for d, (r, g) in done.items():
            merged[d], z[d] = r, g
        days = sorted(merged)
        records, gammas = [merged[d] for d in days], [z[d] for d in days]
        expiry, first = load("expiry.json"), load("first.json")
        for r in new:
            expiry.update(taifex.held_expiry(r, market))
            first.setdefault(r["d"], study.first_look(*done[r["d"]], market))   # 首次推估，之後不覆寫
        updated = datetime.now(TPE).strftime("%Y-%m-%d %H:%M")
        build.site(records, gammas, expiry, first, updated)          # 先確認網頁做得出來，再寫資料
        save("positions.json", records)
        save("gamma.json", gammas)
        save("expiry.json", expiry)
        save("first.json", first)
        save("solver_state.json", trim_state(state, days[-1]))
        save("status.json", {"last": days[-1], "updated": updated})
        print(f"完成：更新到 {days[-1]}，新增 {len(new)} 天")
    else:
        print(f"沒有新資料，維持 {last}")
    missing = [d for d in market.days if d > records[-1]["d"]]
    if missing and (datetime.now(TPE).date() - date.fromisoformat(missing[0])).days >= STALE_DAYS and not a.until:
        print(f"::error::{missing[0]} 起的資料已超過 {STALE_DAYS} 天補不到：{why}")
        return 2 if not new else 0
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ctbc.Unexpected as e:
        print(f"::error::{e}")
        print("需要人工確認，網頁保留前一版")
        sys.exit(1)
