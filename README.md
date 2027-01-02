本內容僅供個人非營利閱讀、技術研究與教學參考使用，版權歸原著作權人所有。使用者應遵守相關著作權法規，未經授權不得轉載、散布、修改或商用。

This content is for personal non-profit reading, technical research and educational reference only. All copyrights belong to the original copyright holders. Users shall comply with relevant copyright laws and regulations. Reproduction, distribution, modification or commercial use without authorization is prohibited.

Este conteúdo destina-se apenas à leitura pessoal sem fins lucrativos, investigação técnica e referência educacional. Todos os direitos de autor pertencem aos respetivos titulares. O utilizador deve cumprir as leis e regulamentos de direitos de autor aplicáveis. É proibida a reprodução, distribuição, alteração ou utilização comercial sem autorização.

---

# 澳門日報 · 即時新聞（前端直連版）

線上：https://markwong20211010.github.io/modaily/

## 架構

以前：GitHub Actions 每 4 小時跑一次 `fetch_news.py`，抓列表 + 全部正文 + 下載圖片，再把整頁 `index.html` 發佈到 Pages。排程不穩就整站停更。

現在：**沒有排程**。Pages 上只放一個靜態殼，打開頁面時才由瀏覽器自己去取最新消息。

```
site/
  index.html     外殼（樣式、門禁、版面）
  app.js         取數 / 快取 / 渲染
  snapshot.json  首屏墊底資料（清單 + 頭幾篇正文）
  manifest.json  sw.js  icon-192.png  icon-512.png
```

### 取數方式

來源站 `https://www.modaily.cn/col5.html` 不帶 CORS 標頭，瀏覽器直連會被擋，
所以走公開讀取器 `https://r.jina.ai/` 取回**原站 HTML**：

```js
fetch('https://r.jina.ai/https://www.modaily.cn/col5.html', {
  headers: { 'x-respond-with': 'html', 'x-no-cache': 'true' }
});
```

拿到的就是原站 DOM，因此解析規則沿用舊版：`.channel-large-card`、`.article-body`。

### 快取與增量

| 內容 | 存放 | 有效期 |
| --- | --- | --- |
| 新聞清單 | `localStorage: modaily.v2.cards` | 由「自動更新間隔」控制，預設 60 分（可選 30 分 / 不自動） |
| 文章正文 | `localStorage: modaily.v2.bodies` | **永久**，同一篇抓過就不再抓 |
| 圖片 | 直接引用原站 URL | 交給瀏覽器快取 |

- 清單只會翻到「出現看過的舊聞」為止，不會重抓整份歷史。
- 正文只在使用者點開時抓一次，之後重看完全離線。
- 更新失敗時不清空資料，狀態列會顯示「暫時取不到最新消息 · 顯示 HH:MM 的資料」。
- 首次開啟（localStorage 為空）先讀 `snapshot.json`，再由背景更新，不會白畫面。

### 更新墊底快照（可選）

```bash
python tools/build_snapshot.py        # 3 頁清單 + 10 篇正文
python tools/build_snapshot.py 5 20   # 5 頁 + 20 篇
```

只用標準庫，不需要 requests / bs4。腳本故意不偽裝瀏覽器 UA（讀取器前面的 Cloudflare 會回 403）。

### 發佈

`.github/workflows/update.yml` 只剩「push 到 main → 上傳 `site/` → 部署 Pages」，
`schedule` 已移除，Actions 不會再自己跑。

### 密碼門（PBKDF2 雜湊，倉庫不含明文）

`site/auth.json` 只放 `algorithm / iterations / salt_b64 / hash_b64 / updated_at`，
瀏覽器輸入密碼後用 `crypto.subtle` 以相同參數派生 32 bytes 再與 `hash_b64` 比對；
驗證通過才寫 `localStorage: modaily_gate_until`（7 天免輸入）。
`site/` 內沒有任何明文密碼，也不是用 JS 假裝加密後硬比對字串。

改密碼（只在這一台機器做）：

```bash
python tools/make_auth.py           # 互動輸入兩次，寫入 site/auth.json
python tools/make_auth.py "新密碼"
```

`tools/make_auth.py` 已在 `.gitignore` 內，不會進倉庫；提交的只有新產生的 `site/auth.json`。
Service Worker 也刻意不攔截 `/auth.json`，確保改密碼後不會拿到舊雜湊。

### AI 摘要（瀏覽器即時生成，key 只在本機）

文章標題下有「✦ AI 摘要」按鈕，按下去用前端直接呼叫 OpenAI 兼容的 `chat/completions`，
生成 100 字摘要、3–4 個要點與 3–5 個標籤；結果寫入 `localStorage: modaily.v3.sums`（永久，可「重新生成」覆蓋）。

- 設定入口：狀態列的「⚙」按鈕；面板內選服務、貼上 API Key（只存這部裝置的 localStorage，不進倉庫、不上傳到本站）。
- 內建服務（按澳門／中國網絡實測可用性排序）：
  1. **七牛雲 Conatus**（`https://openai.qiniu.com/v1`，模型 `qiniu/conatus-free`）— 實名後每日 1 億 Token 共享額度，活動到 2027-01-31；瀏覽器可直連。
  2. **ModelScope 魔搭**（`https://api-inference.modelscope.cn/v1`，模型 `ZhipuAI/GLM-4.7-Flash`）— 每日約 2000 次免費推理；瀏覽器可直連。
  3. Gemini 免費層、硅基流動（僅部分型號免費）、OpenRouter `:free`、llm7、自訂（任何 OpenAI 兼容端點）。
  4. Groq 保留但標註「澳門／部分地區被攔」（Cloudflare 403），不要當首選。
- 按「測試連線」會**真的發一個 1 token 的請求**（比對 `/models` 準：七牛的 `/models` 免 key 也回 200），`/models` 只作順手挑模型且 8 秒不回來就跳過。
- 錯誤會出中文提示（key 無效、額度用完、模型名不對、位址少 `/v1`、地區不支援、CORS 擋住），不會靜默失敗。
- 沒有 key 時按鈕只會提示去設定，不會報錯；摘要失敗不影響正文。

### 已知限制

- 讀取器免費額度約每分鐘 20 次，正常使用（每次開站 1–2 次請求）不會碰到；連續快速點開很多篇會短暫 429，稍等即可。
- 來源站改版（class 名或 `<!--enpcontent-->` 標記）會令解析失效，到時改 `app.js` 的 `parseList` / `extractBody` 即可。
- 正文與圖片仍屬原著作權人，頁面底部保留三語免責聲明。

## 舊版工具（已不需要，留作備份）

`tools/fetch_news.py`：原本由 Actions 執行的伺服器端版本，能生成整站離線副本；現在只作參考。
