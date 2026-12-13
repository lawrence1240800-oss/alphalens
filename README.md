---
title: AlphaLens 美股基本面分析
emoji: 📈
colorFrom: blue
colorTo: cyan
sdk: docker
app_port: 7860
pinned: false
short_description: 美股基本面五力評分、Lawrence 雙週選股、SEC EDGAR 官方財報與 DCF 估值平台
---

# AlphaLens — 美股基本面分析與選股平台 v2

一套整合 **SEC EDGAR 官方一手財報（10-K / 10-Q / 20-F）** 與 **Yahoo Finance 即時市場報價及分析員共識** 的美股基本面研究平台，支援 Mac、Windows、iPhone 與平板電腦（可安裝為獨立 PWA App）。

## 核心功能

- **多條件純基本面選股篩選器**：支援 GICS 11 大產業、雙評分模型（AlphaLens 五力 + Lawrence 雙週模型）、批量匯入任意美股代號與自訂篩選條件儲存。
- **標準化財務口徑與來源溯源**：嚴格區分年度 / 季度 / TTM 營收與 GAAP Diluted EPS 增長、標準 FCF（OCF − CapEx）、平均投入資本 ROIC（Latest / 3Y / 5Y）、平均總資產 ROA、統一倍數 D/E 與 PEG 口徑。
- **AlphaLens 五力評分明細**：點擊任一評分可檢視指標數值、權重、門檻、扣分原因與淨回購／總股東回報率。
- **Lawrence Fundamental Score 雙週基本面選股模型**：8 項硬性初篩 + 100 分五維評分 + GICS 產業 Top 10 排名。
- **Earnings Revision Dashboard**：同財年 7/30/60/90 日 EPS 共識修正與分析員上調／下調廣度。
- **FCFF / FCFE DCF 估值實驗室**：支援 Bear / Base / Bull 三情景與 5×5 折現率 × 永續增長敏感度矩陣。
- **Data Quality Center & 雙週研究管理**：5 色數據品質狀態監控、雙週快照與 CSV / Excel / JSON 匯出。

## 本機啟動

```bash
./run.sh
```

## 部署至 Hugging Face Spaces（永久免費 HTTPS 網址）

```bash
./deploy_hf.sh <你的HF帳號> alphalens
```
