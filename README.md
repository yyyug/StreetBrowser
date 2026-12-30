# StreetBrowser — 香港文字街道瀏覽器

以文字瀏覽全香港街道：搜尋街道、門牌、建築同店名，按地區瀏覽，
逐段睇左右邊項目同路口，轉入連接道路；港鐵同輕鐵按線路、車站、
出口瀏覽，出口跳去所在街道段，距離由出口起計；街道走向；
沉浸模式以環境聲、腳步聲同廣東話朗讀行街。為讀屏用戶設計。

網站：https://streetbrowser.inclu.si

## 結構

- `public/` — 靜態網站（`index.html` + `assets/*.json.gz` 地區分片、
  鐵路同街道走向數據），Cloudflare Workers 靜態資產部署。
- `scripts/` — 數據生成腳本（`all_hk.py`、`pipeline.py`、`rail_data.py`）。
- `wrangler.toml` — Cloudflare 設定，route `streetbrowser.inclu.si`。

## 部署

```sh
npx wrangler deploy
```

或推送到 `master`，GitHub Actions 會自動部署（需喺 repo secrets
設定 `CLOUDFLARE_API_TOKEN` 同 `CLOUDFLARE_ACCOUNT_ID`）。

## 資料來源

OpenStreetMap（ODbL，須標明來源）、地政總署 CSDI、數字政策辦公室
ALS 地址、食物環境衞生署食肆牌照、運輸署公共交通資料、
香港天文台開放數據。距離與左右側為座標投影估算；無記錄不代表不存在。

舊 AlaVia 項目內容保留喺 git 歷史。
