# modaily

澳門日報即時新聞的個人閱讀頁，每 4 小時自動抓取更新。

- 頁面: https://markwong20211010.github.io/modaily/
- 抓取腳本: `fetch_news.py`
- 定時任務: `.github/workflows/update.yml`（UTC 0/4/8/12/16/20，對應澳門時間 08/12/16/20/00/04）
- 生成物 (`site/`、`data/`) 不進版本庫，由 Actions 快取保存文章與圖片
