"""中國信託投信官網：00406A 每日投資組合。

只在需要的日期各讀一次，請求之間至少間隔 3 秒；被拒絕（HTTP 403 等）就停止，
留到下一個班次再試，不重試也不換路徑。
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://www.ctbcinvestments.com.tw/API"
ETF = "00406A"
GAP = 3


class Unavailable(Exception):
    """官網暫時讀不到（被拒絕、逾時、回應格式不對）。"""


class Unexpected(Exception):
    """讀到了，但內容超出本專案的假設，需要人工確認。"""


def num(x):
    return float(str(x if x not in (None, "") else 0).replace(",", ""))


class Client:
    def __init__(self):
        self.last = 0.0
        self.token = self.fid = None

    def _post(self, path, token, body):
        wait = GAP - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(
            f"{BASE}/{path}?token={urllib.parse.quote(token)}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Referer": "https://www.ctbcinvestments.com.tw/"},
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                res = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise Unavailable(f"{path} HTTP {e.code}") from e
        except (OSError, ValueError) as e:
            raise Unavailable(f"{path} {e!r}") from e
        finally:
            self.last = time.time()
        if res.get("ResultCode") != 0 or res.get("Data") is None:
            raise Unavailable(f"{path} ResultCode={res.get('ResultCode')} {res.get('ResultMsg')}")
        return res["Data"]

    def _open(self):
        self.token = self._post("home/AuthToken", "www.ctbcinvestments.com", {})["token"]
        rows = self._post("etf/ETFList", self.token, {"token": self.token})
        rows = rows["Data"] if isinstance(rows, dict) else rows
        hit = [x["FID"] for x in rows if str(x.get("ETF_ID", "")).strip().upper() == ETF]
        if len(hit) != 1:
            raise Unexpected(f"官方清單找不到唯一的 {ETF}：{hit}")
        self.fid = hit[0]

    def fetch(self, day):
        """回傳 day 當天的紀錄；官網尚未公布該日時回傳 None。"""
        if not self.token:
            self._open()
        data = self._post("etf/ETFHoldingWeight", self.token,
                          {"FID": self.fid, "StartDate": f"{day}T00:00:00.000Z", "token": self.token})
        return parse(data, day)


def parse(data, day):
    if not data.get("FundAssets"):
        return None
    fa = data["FundAssets"][0]
    # 查詢尚未公布或休市的日期時，官網會回傳較早的資料
    if str(fa["NAV_DT"])[:10] != day:
        return None
    groups = {str(g.get("Code")).upper(): g for g in data.get("FundAssetsDetail") or []}
    unknown = set(groups) - {"STOCK", "FUTURE", "OPTION", "MARGIN", "CASH", "ETF", "BOND"}
    if unknown:
        raise Unexpected(f"{day} 出現沒看過的資產類別：{sorted(unknown)}")

    def rows(code):
        return (groups.get(code) or {}).get("Data") or []

    fut, opt = [], []
    for x in rows("FUTURE"):
        code = x["code_"].strip()
        if code != "TX":
            raise Unexpected(f"{day} 出現台指期以外的期貨：{code} {x.get('name_')}")
        fut.append([code, x["ym_"].strip(), int(num(x["qty_"])), num(x["weights_"])])
    for x in rows("OPTION"):
        code, cp = x["code_"].strip(), str(x.get("ename_", "")).strip().upper()
        lots = int(num(x["qty_"]))
        if cp != "C" or lots >= 0:
            raise Unexpected(f"{day} 出現賣出買權以外的部位：{code} {cp} {lots} 口")
        opt.append([code, x["ym_"].strip(), lots, num(x["weights_"])])
    return {
        "d": day,
        "aum": int(num(fa["基金淨資產"])),
        "nav": num(fa["基金每單位淨值"]),
        "u": int(num(fa["基金在外流通單位數"])),
        "st": num((groups.get("STOCK") or {}).get("Sum")),
        "f": fut,
        "m": int(sum(num(x["amount_"]) for x in rows("MARGIN"))),
        "o": opt,
    }
