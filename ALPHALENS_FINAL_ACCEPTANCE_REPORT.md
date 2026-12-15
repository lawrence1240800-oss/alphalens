# AlphaLens 最終一輪修正與雙週研究驗收報告

**日期**：2026-12-14  
**專案路徑**：`/Users/lawrencechung/.gemini/antigravity/scratch/us-stock-fundamental-app`  
**Git 基準**：`main` @ `03b6070`（本輪未主動 push 至遠端，保留現有 128 隻股票、4 筆自選、2 輪雙週快照、110 筆私人連結及 Lawrence 100 分評分制度）  
**安全備份**：`backups/pre_final_20261214/`（SQLite 實體檔 + `logical_backup_private.json`，已於 `/tmp` 隔離環境驗證完整還原 128 股／110 私人連結／2 週期／4 自選）

---

## 一、環境狀態對照（嚴格區分本機與 Render 正式版）

| 項目 | 本機（Local Final Build） | Render 正式版（`alphalens-us-stocks.onrender.com`） |
|---|---|---|
| **程式版本** | V2.4 Final（含本輪全部 P0 + P1 修正） | **V2.3.0**（尚未部署本輪改動，新版列作**未驗證**） |
| **資料庫／持久性** | SQLite WAL（`data_version=114`，已驗證備份還原） | Neon PostgreSQL（`persistent=true`，`data_version=290`） |
| **股票池／獨立公司** | 128 代號 → **127 間獨立公司**（GOOG/GOOGL 合併） | 128 代號（未去重，GOOG 與 GOOGL 並列） |
| **SEC 覆蓋／平均完整度** | 124/128 · 平均原始完整度 **96.2%** · 初篩覆蓋 **96.7%** | 124/128 · 平均完整度 **96.2%** |
| **8/8 合資格數** | **16 間獨立公司**（17 合資格代號去重） | 17 個代號（通訊服務含 TTD、GOOGL、GOOG） |
| **FCF 口徑提示（原 91 隻）** | **0 筆誤報**（全部 91 筆重分類為「不同口徑供參考」） | 仍為 V2.3 舊口徑提示（待部署更新） |
| **LLY FY2025 FCF** | `16,813 − 7,841 = 8,972` 百萬美元（正負號不變性通過） | `16,813 − 7,841 = 8,972` 百萬美元（HTTP 200 通過） |
| **私隱保護** | 公開備份零 `notion.com` 洩漏 | `/api/private-link/NVDA` 無 Token 回傳 **HTTP 403**；CSV 零洩漏 |
| **自動化測試結果** | `unittest discover`: **31/31 OK**（exit 0，4.83s）；`app.js` 語法 **OK**（exit 0） | `scripts/verify_render_v23.py`: **全部通過**（exit 0，僅驗證 V2.3） |

---

## 二、根因、改動與前後對照（P0 五項 + P1 四項）

1. **P0-1 EPS CAGR 七種情境與四類加總 = 8**（`backend/sec_edgar.py`, `backend/lawrence_score.py`, `frontend/js/app.js`）
   - 修正 `0 → 4`（`zero_base` 零基期）、`-2 → 4`（`turnaround` 虧轉盈）、`-2 → -1`（`persistent_loss` 持續虧損）均歸類 `not_meaningful` 且 `retryable=False`；`2 → 0` 計 `-100%`（`failed`）；`2 → -1` 標「由盈轉虧，未達正增長門檻」（`failed`，不顯示虛假 CAGR）。
   - 修正浮點與四捨五入漂移：嚴格 `>` 門檻直接以端點未四捨五入值計算（`10.000%` 不過關、`10.003%` 過關）。
   - 修正分桶：「待補 1 項／補齊即入榜」全部改為「**待核實 1 項**」，僅 `7 通過 + 0 未達 + 0 N/M + 1 真缺值` 方可出現。
2. **P0-2 完整度、初篩、評分與雙週進度統一**（`backend/lawrence_score.py`, `backend/main.py`）
   - 分開顯示原始完整度（96.2%）與初篩覆蓋率（96.7%）；Lawrence 評分保留 `已得/已評權重`（如 `72.7/80`）與明確 `尚欠催化 10、護城河 10` 及草稿名次標示，絕不自動放大至 100 分。
   - `/api/biweekly` 同時顯示全池初篩（111/128）、合資格公司覆核（0/16）及 11 板塊狀態（0 合資格且已初篩板塊顯示「今輪無合資格公司」），不再要求人手評晒 128 隻。
3. **P0-3 公司去重與股類切換防誤報**（`backend/fundamental_monitor.py`, `backend/main.py`）
   - 依已核實 `SEC CIK` 分組，代表股類依序採「使用者指定（`POST /api/company-primary-class`）→ 上輪仍合資格代表 → 字母順序預設」，附上展開用 `share_classes` 清單；跨輪比對同時檢查同公司兄弟代號，切換 `GOOG ↔ GOOGL` 不會誤報 `NEW`/`OUT`。
4. **P0-4 統一年度 FCF 與 91 筆重分類**（`backend/main.py`, `backend/lawrence_score.py`）
   - 初篩強制採同一財年 `OCF − abs(CapEx)`；原 91 隻因 Yahoo Levered FCF 定義不同產生之警告已全數重分類至 `vendor_diff_note`（「不同口徑供參考」），不當成取數失敗。
5. **P0-5 保存、還原與私隱**（`tests/test_final_acceptance.py`）
   - 隔離 DB 實測寫入明確 `0.0` 分、筆記、自選、私人連結 → SHA-256 校驗 → 刪庫重啟 → 還原後 100% 吻合，且公開備份零 `notion.so` 洩漏。
6. **P1-A～D 雙週研究四項功能補強**（`backend/ai_research.py`, `backend/fundamental_monitor.py`, `backend/main.py`）
   - **AI 輔助**：標示「AI 未連接（SEC 證據彙整模式）」並附可複製研究指令及驗證條件，7 日內重用未過期草稿；採納／修改確認保留前值、確認時間與來源，拒絕不改分。
   - **基本面變化監察**：覆蓋權重不同時僅比較共同已評維度，新增評分標「補齊資料」，同步失敗標「待核對」不計業務惡化。
   - **基本面警報**：6 項警報全部補齊 `rule`、`period`、`prev_value`、`curr_value`、`source`、`threshold_status`，純覆核不改權重（本機偵測 59/127 間觸發至少 1 項）。
   - **一鍵雙週報告與防重複封存**：報告置頂單一最高優先動作 `top_action`；`POST /api/biweekly/snapshot` 加入同日同版本防重複封存機制。

---

## 三、關鍵名單對帳（本機 128 股實況）

- **原 13 隻（完整度 100% 但初篩缺項）**：全數 13 隻（`MU, NEM, PLTR, RCL, SE, SPOT, AMZN, PINS, CELH, CEG, VST, CVNA, VTR`）皆為 3 年前 EPS 為負轉正（**Turnaround N/M，非缺資料、不列入重試**）。其中 **`MU, PLTR, CVNA`** 其餘 7 項全過，已獨立列為「Turnaround 觀察（待覆核）」；其餘 10 隻另有 1–2 項硬性指標明確未達。
- **原 4 隻未見完整 SEC 來源**：`ANT`（CIK `0002130357`）、`AEM`（`0000002809`，加拿大外國發行人 40-F）、`XOM`（`0002115436`）均走 Yahoo 財報 + SEC 10-Q 股數補齊（完整度 66.7%–83.3%）；`ROKU`（無 CIK 快取）走 Yahoo Finance（66.7%），待下輪線上手動同步 SEC。
- **原 3 隻缺 30 日修正**：`ROKU` 為真缺值（`資料不足`）；`RKLB`（`-0.275 → -0.308`）與 `UEC`（`-0.234 → -0.232`）均屬基期與當期皆為負之 `N/M`（非取數失敗）。

---

## 四、本機 11 板塊 Top 10（去重後共 16 間獨立合資格公司）

| GICS 板塊 | 獨立公司數 | 合資格 Top 10 | 備註 |
|---|---:|---|---|
| 資訊科技 (IT) | 18 | **7**：`NVDA, TSM, LRCX, ANET, AVGO, MSFT, ASML` | Turnaround 觀察 2 |
| 醫療保健 (Health Care) | 13 | **4**：`NBIX, LLY, VEEV, ISRG` | LLY 已有 AI 草稿待確認 |
| 通訊服務 (Comm. Services) | 10（原 11 檔） | **2**：`TTD, GOOG(+GOOGL)` | GOOG/GOOGL 已合併為 1 席 |
| 金融 (Financials) | 11 | **1**：`MA` | — |
| 工業 (Industrials) | 11 | **1**：`FIX` | — |
| 原物料 (Materials) | 10 | **1**：`SCCO` | — |
| 其餘 5 板塊（非必需／必需消費、能源、房地產、公用事業） | 54 | **0** | 今輪無合資格公司 |

---

## 五、還原方法與部署指令

- **本機還原**：`.venv/bin/python scripts/db_backup_restore.py restore --in backups/pre_final_20261214/logical_backup_private.json --mode replace`
- **部署至 Render（需 Lawrence 確認後執行）**：`git add -A && git commit -m "AlphaLens V2.4 Final: P0 fixes + Biweekly Research acceptance" && git push origin main`，待 Render 自動建置完成後重跑 `.venv/bin/python scripts/verify_render_v23.py` 驗證線上正式版。

## 六、Lawrence 下一步只需做嘅一件事

**確認並將本機 `main` 推送部署至 Render，部署完成後打開「雙週研究」確認 `LLY` 及首批 16 間合資格公司嘅催化劑與護城河分數，隨即進入四星期功能凍結試用期。**
