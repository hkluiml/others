# GU × UNIQLO 男裝

一個合併 GU 香港同 UNIQLO 香港男裝商品嘅靜態網站，只顯示男裝，
唔使入 Muse，打開 GitHub Pages 連結就睇到。

網站：https://hkluiml.github.io/others/gu-uniqlo-men/

## 功能

- 品牌篩選（全部 / GU / UNIQLO）、分類篩選、搜尋、只睇減價
- 按價錢或折扣排序
- 收藏心水商品（存喺瀏覽器 localStorage）
- 撳商品會去返官方產品頁落單

## 資料來源

商品資料嚟自兩個品牌香港官方網店嘅公開商品搜尋 API：

- GU 香港：`https://d.gu-global.com/hk/p/search/products/by-category`
  （官網：https://www.gu-global.com/hk/zh_HK/men.html ）
- UNIQLO 香港：`https://d.uniqlo.com.hk/p/search/products/by-category`
  （官網：https://www.uniqlo.com.hk/zh_HK/men.html ）

每件商品包括品牌、名稱、港幣價錢、原價（減價時）、分類、官方圖片、
官方產品連結、尺碼同商品編號。價錢同庫存以官方網站為準。

## 每日自動更新

GitHub Actions workflow `.github/workflows/update-gu-uniqlo-men.yml`
每日香港時間早上約 09:50 自動執行更新程式；如果商品資料有變，
就會 commit 新嘅 `gu-uniqlo-men/data/products.json`，
GitHub Pages 隨即顯示最新目錄。亦可以喺 Actions 頁面手動
「Run workflow」即時更新。

為免官網暫時出問題令目錄縮水，如果一次抓到嘅商品太少
（總數少過 80 件，或者任何一個品牌少過 30 件），更新程式會
失敗退出，唔會覆蓋現有資料。

## 手動執行更新程式

只需要 Python 3（標準函式庫，唔使安裝任何套件）：

```sh
python3 scripts/update_gu_uniqlo_men.py
```

程式會重新抓取兩個品牌嘅男裝分類，寫入
`gu-uniqlo-men/data/products.json`。
