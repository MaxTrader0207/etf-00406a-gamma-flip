# 00406A × Gamma Flip

每個交易日自動更新主動中信台灣收益（00406A）的期貨與選擇權留倉，反推賣出買權的履約價，並計算市場 Gamma Flip 與 00406A 的影響。

- 留倉 Dashboard：<https://maxtrader0207.github.io/etf-00406a-gamma-flip/>
- Gamma Flip 獨立版：<https://maxtrader0207.github.io/etf-00406a-gamma-flip/gamma.html>

兩個網頁都是單一檔案，下載後可離線開啟。僅供研究參考，非投資建議。

## 每日流程

`.github/workflows/update.yml` 在台北時間 18:23、22:37，以及隔天 07:41、12:17 執行。沒有新資料就直接結束；漏掉的交易日會自動補上。

1. 下載期交所最近三週的選擇權、期貨、投信買賣與大額交易人資料
2. 向中信投信官網讀取尚缺日期的 00406A 投資組合（每次請求至少間隔 3 秒，被拒絕就停止，留待下一班次）
3. 檢查官方數字
4. 重算仍持有合約的履約價，已到期的合約不再變動
5. 計算 Gamma 與情境，記錄期交所公布的到期日，產生網頁並發布

## 什麼時候不會發布

任何一項檢查不過，流程會以錯誤結束，網頁保留前一版，GitHub 會寄通知信：

- 淨資產與「淨值×單位數」不符，或期貨口數與權重用期交所結算價回算不符
- 口數增減超過全體投信的買賣量，或總口數超過投信未平倉
- 出現本專案假設以外的部位，例如賣權、買進選擇權、小型台指
- 推估權利金超過全體投信總額，或分類 Gamma 相加不等於合計
- 連續 3 天以上補不到資料

出現新的部位種類時需要修改程式，不能直接略過，否則 Gamma 會算錯。

## 檔案

| 位置 | 內容 |
|---|---|
| `pipeline/ctbc.py` | 投信官網讀取與解析 |
| `pipeline/taifex.py` | 期交所下載與整理 |
| `pipeline/infer.py` | 履約價反推與可信度 |
| `pipeline/gamma.py` | Gamma Flip 計算 |
| `pipeline/study.py` | 驗證頁：隔日表現統計、首次推估與後來結果的差距 |
| `data/first.json` | 每天首次公布的推估，寫入後不再修改（2026/12/30 以前為重演） |
| `pipeline/txo_gex.py` | 取自 TXO_Gamma_Flip，維持口徑一致 |
| `pipeline/checks.py` | 發布前檢查 |
| `pipeline/update.py`、`build.py` | 主流程、產生網頁 |
| `template/` | 網頁模板 |
| `data/` | 每日紀錄、Gamma 結果、求解狀態 |
| `docs/` | GitHub Pages 發布的網頁 |

## 手動操作

```
pip install -r requirements.txt
python -m unittest discover -s tests   # 測試
python -m pipeline.build               # 只重新產生網頁
python -m pipeline.update              # 執行一次更新
```

## 資料限制

官網只公布每種合約的總口數與權重，**不公布履約價**。履約價、權利金市值與基金 Gamma 都是推估，網頁上以「推估」標示並附可信度。
