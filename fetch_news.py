import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
import html
import json
import time
import os
import re
import hashlib
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

# 澳門時間（UTC+8）：GitHub Actions runner 預設為 UTC，顯示需手動換算
TZ_MACAU = timezone(timedelta(hours=8))


def now_macau(fmt="%Y-%m-%d %H:%M"):
    return datetime.now(timezone.utc).astimezone(TZ_MACAU).strftime(fmt)

BASE_URL = "https://www.modaily.cn"

try:
    SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
except NameError:
    SCRIPT_DIR = os.getcwd()

# ===== 輸出結構（供 GitHub Pages 發佈）=====
# site/index.html        <- 頁面
# site/data/images/*     <- 圖片
# data/news_data.json    <- 快取（保留已抓文章，避免重複抓取）
OUT_DIR = os.path.join(SCRIPT_DIR, "site")
DATA_DIR = os.path.join(SCRIPT_DIR, "data")
IMAGES_DIR = os.path.join(OUT_DIR, "data", "images")
OUTPUT_FILE = os.path.join(OUT_DIR, "index.html")
DATA_FILE = os.path.join(DATA_DIR, "news_data.json")
IMAGE_REL_PREFIX = "data/images/"

os.makedirs(IMAGES_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)

FORCE_REFRESH = os.environ.get("FORCE_REFRESH", "0") == "1"
STOP_ON_NO_NEW_PAGE = False
SLEEP_BETWEEN_PAGES = 0.5
SLEEP_BETWEEN_ARTICLES = 0.2
# 0 = 抓全部頁；測試時可設上限
MAX_PAGES = int(os.environ.get("MAX_PAGES", "0") or 0)

STATS = {"new_articles": 0, "reused_articles": 0,
         "images_downloaded": 0, "images_skipped": 0,
         "failed_articles": 0, "failed_images": 0}

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/120.0 Safari/537.36")
})


def fetch(url):
    resp = SESSION.get(url, timeout=20)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    return resp.text


def extract_cards(html_content):
    soup = BeautifulSoup(html_content, "html.parser")
    cards = []
    for article in soup.select(".channel-large-card"):
        link_tag = article.select_one("a.channel-large-card-link")
        if not link_tag:
            continue
        link = link_tag.get("href")
        if not link:
            continue
        link = urljoin(BASE_URL, link)

        img_tag = article.select_one("img.channel-large-card-image")
        img_url = ""
        if img_tag:
            img_url = img_tag.get("src") or img_tag.get("data-src") or ""
            img_url = urljoin(BASE_URL, img_url)

        title_tag = article.select_one(".channel-large-card-copy h2")
        title = title_tag.get_text(strip=True) if title_tag else ""

        time_tag = article.select_one(".channel-large-card-copy time")
        time_str = time_tag.get_text(strip=True) if time_tag else ""

        cards.append({"link": link, "image": img_url,
                      "title": title, "time": time_str})
    return cards


def get_max_page(html_content):
    soup = BeautifulSoup(html_content, "html.parser")
    max_page = 1
    for a in soup.select("a[href*='col5']"):
        href = a.get("href", "")
        text = a.get_text(strip=True)
        if text.isdigit():
            max_page = max(max_page, int(text))
        if "col5_" in href:
            try:
                num = href.split("col5_")[1].split(".html")[0]
                max_page = max(max_page, int(num))
            except (ValueError, IndexError):
                pass
    return max_page


def fetch_all_cards(cache_keys):
    print("正在抓取第 1 頁...")
    first_html = fetch(f"{BASE_URL}/col5.html")
    all_cards = extract_cards(first_html)
    max_page = get_max_page(first_html)
    if MAX_PAGES:
        max_page = min(max_page, MAX_PAGES)

    seen = {c["link"] for c in all_cards}
    new_on_first = sum(1 for c in all_cards if c["link"] not in cache_keys)
    print(f"  第 1 頁: {len(all_cards)} 篇，其中 {new_on_first} 篇是新的")
    print(f"偵測到共 {max_page} 頁")

    if STOP_ON_NO_NEW_PAGE and cache_keys and new_on_first == 0:
        print("  第 1 頁沒有新文章，停止翻頁")
        return all_cards

    for page in range(2, max_page + 1):
        url = f"{BASE_URL}/col5_{page}.html"
        print(f"正在抓取第 {page} 頁: {url}")
        try:
            page_cards = extract_cards(fetch(url))
        except Exception as e:
            print(f"  第 {page} 頁抓取失敗: {e}")
            continue

        new_count = 0
        for c in page_cards:
            if c["link"] not in seen:
                all_cards.append(c)
                seen.add(c["link"])
                if c["link"] not in cache_keys:
                    new_count += 1
        print(f"  第 {page} 頁: {len(page_cards)} 篇，其中 {new_count} 篇是新的")

        if STOP_ON_NO_NEW_PAGE and new_count == 0:
            print(f"  第 {page} 頁沒有新文章，停止翻頁")
            break

        time.sleep(SLEEP_BETWEEN_PAGES)

    print(f"列表共 {len(all_cards)} 篇")
    return all_cards


def extract_article_content(html_content, base_url):
    soup = BeautifulSoup(html_content, "html.parser")
    body = soup.select_one(".article-body")
    if not body:
        return "<p>（未找到正文內容）</p>"

    for tag in body.find_all(["script", "style"]):
        tag.decompose()

    for img in body.find_all("img"):
        src = img.get("src") or img.get("data-src")
        if src:
            img["src"] = urljoin(base_url, src)
            if img.get("data-src"):
                del img["data-src"]
    for a in body.find_all("a"):
        href = a.get("href")
        if href:
            a["href"] = urljoin(base_url, href)

    return str(body)


def download_image(url):
    if not url or not url.startswith("http"):
        return url

    path = url.split("?")[0]
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg"):
        ext = ".jpg"
    filename = hashlib.md5(url.encode("utf-8")).hexdigest() + ext
    local_path = os.path.join(IMAGES_DIR, filename)

    if os.path.exists(local_path):
        STATS["images_skipped"] += 1
        return IMAGE_REL_PREFIX + filename

    try:
        r = SESSION.get(url, timeout=20)
        r.raise_for_status()
        with open(local_path, "wb") as f:
            f.write(r.content)
        STATS["images_downloaded"] += 1
        return IMAGE_REL_PREFIX + filename
    except Exception as e:
        STATS["failed_images"] += 1
        print(f"    [圖片下載失敗] {url} -> {e}")
        return url


def localize_html_images(html_str):
    soup = BeautifulSoup(html_str, "html.parser")
    for img in soup.find_all("img"):
        src = img.get("src")
        if src:
            img["src"] = download_image(src)
    return str(soup)


def load_cache():
    if FORCE_REFRESH or not os.path.exists(DATA_FILE):
        return {}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        cards = data.get("cards", [])
        articles = data.get("articles", [])
        cache = {}
        for i, card in enumerate(cards):
            link = card.get("link")
            if not link:
                continue
            article = articles[i] if i < len(articles) else None
            if article:
                cache[link] = article
        return cache
    except Exception as e:
        print(f"讀取快取失敗（將全部重抓）: {e}")
        return {}


def group_cards_by_month(cards):
    groups = OrderedDict()
    for i, card in enumerate(cards):
        t = card.get("time", "") or ""
        m = re.search(r"(\d{4})[-/年](\d{1,2})", t)
        if m:
            year, month = int(m.group(1)), int(m.group(2))
            key = f"{year}-{month:02d}"
            label = f"{year}年{month}月"
        else:
            key = "unknown"
            label = "未知日期"
        groups.setdefault(key, {"label": label, "items": []})["items"].append((i, card))
    return groups


def write_pwa_assets():
    """生成 manifest、Service Worker 與主畫面圖示，令頁面可安裝到手機。"""
    manifest = {
        "name": "澳門日報即時新聞（個人版）",
        "short_name": "即時新聞",
        "description": "個人自用閱讀頁；內容版權屬澳門日報及其原作者所有。",
        "start_url": "./",
        "scope": "./",
        "display": "standalone",
        "background_color": "#fafafa",
        "theme_color": "#2c6fb0",
        "icons": [
            {"src": "icons/icon-192.png", "sizes": "192x192",
             "type": "image/png", "purpose": "any maskable"},
            {"src": "icons/icon-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "any maskable"},
        ],
    }
    with open(os.path.join(OUT_DIR, "manifest.webmanifest"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    sw = """// 網絡優先：有新內容就更新，斷網時回退快取
const CACHE = 'modaily-v1';

self.addEventListener('install', () => self.skipWaiting());

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  if (e.request.method !== 'GET') return;
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy)).catch(() => {});
        return res;
      })
      .catch(() => caches.match(e.request))
  );
});
"""
    with open(os.path.join(OUT_DIR, "sw.js"), "w", encoding="utf-8") as f:
        f.write(sw)

    icons_dir = os.path.join(OUT_DIR, "icons")
    os.makedirs(icons_dir, exist_ok=True)
    try:
        from PIL import Image, ImageDraw

        def make_icon(size, path):
            img = Image.new("RGB", (size, size), "#2c6fb0")
            d = ImageDraw.Draw(img)
            s = size / 512.0
            pad = int(92 * s)
            top, bottom = int(118 * s), size - int(118 * s)
            d.rounded_rectangle((pad, top, size - pad, bottom),
                                radius=int(26 * s), fill="#ffffff")
            # 報頭色塊
            d.rounded_rectangle((pad + int(22 * s), top + int(22 * s),
                                 size - pad - int(22 * s), top + int(52 * s)),
                                radius=int(9 * s), fill="#2c6fb0")
            # 內文線條
            line_x2 = size - pad - int(22 * s)
            for i in range(4):
                y = top + int(74 * s) + i * int(36 * s)
                x2 = line_x2 - (int(56 * s) if i == 3 else 0)
                d.rounded_rectangle((pad + int(22 * s), y, x2, y + int(13 * s)),
                                    radius=int(6 * s), fill="#c9d6e4")
            img.save(path, "PNG")

        make_icon(512, os.path.join(icons_dir, "icon-512.png"))
        make_icon(192, os.path.join(icons_dir, "icon-192.png"))
        make_icon(180, os.path.join(icons_dir, "apple-touch-icon.png"))
        print("主畫面圖示已生成")
    except Exception as e:
        print(f"圖示生成失敗（略過，頁面仍可安裝但無圖示）: {e}")


def generate_html(cards, articles, fetched_at):
    groups = group_cards_by_month(cards)

    parts = []
    parts.append("""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>即時新聞 - 澳門日報</title>
<meta name="description" content="個人自用閱讀頁；內容版權屬澳門日報及其原作者所有。">
<meta name="theme-color" content="#2c6fb0">
<link rel="manifest" href="manifest.webmanifest">
<link rel="icon" type="image/png" sizes="192x192" href="icons/icon-192.png">
<link rel="apple-touch-icon" href="icons/apple-touch-icon.png">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="即時新聞">
<style>
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Microsoft JhengHei", sans-serif;
    display: flex; height: 100vh; background: #fafafa;
  }
  body.locked { overflow: hidden; }
  body.locked > #sidebar, body.locked > #content, body.locked > #goTopBtn { display: none; }

  /* ===== 驗證碼門 ===== */
  #gate {
    position: fixed; inset: 0; z-index: 3000;
    display: none; align-items: center; justify-content: center;
    background: #fafafa; padding: 20px;
  }
  body.locked #gate { display: flex; }
  .gate-card {
    width: 100%; max-width: 340px;
    background: #fff; border: 1px solid #e3e6ea; border-radius: 14px;
    padding: 26px 24px; box-shadow: 0 12px 40px rgba(20,30,50,.12);
  }
  .gate-card h2 { margin: 0 0 6px; font-size: 17px; color: #1f2733; }
  .gate-card p { margin: 0 0 16px; font-size: 13px; color: #6b7480; line-height: 1.6; }
  .gate-card input {
    width: 100%; padding: 11px 12px; font-size: 15px; font-family: inherit;
    border: 1px solid #d9dde3; border-radius: 9px; margin-bottom: 11px;
  }
  .gate-card input:focus { outline: none; border-color: #2c6fb0; }
  .gate-card button {
    width: 100%; padding: 11px; font-size: 14.5px; font-family: inherit;
    color: #fff; background: #2c6fb0; border: 0; border-radius: 9px; cursor: pointer;
  }
  .gate-card button:active { background: #245a92; }
  .gate-err { min-height: 18px; margin-top: 9px; font-size: 12.5px; color: #b8342a; }
  .gate-hint { margin-top: 12px; font-size: 12px; color: #8a9099; line-height: 1.6; }
  .gate-legal {
    margin-top: 14px; padding-top: 12px; border-top: 1px solid #eef0f3;
    font-size: 11.5px; color: #9299a3; line-height: 1.65;
  }

  /* ===== 安裝到主畫面 ===== */
  #installBtn {
    display: none; width: 100%; align-items: center; justify-content: center; gap: 6px;
    margin-bottom: 8px; padding: 10px 12px;
    border: 1px solid #d9dde3; background: #fff; border-radius: 8px;
    font-size: 13px; font-family: inherit; color: #2c6fb0; cursor: pointer;
  }
  #installBtn:active { background: #f0f5fb; }
  .legal-note {
    margin-top: 14px; padding: 12px 14px;
    background: #fbfbfc; border: 1px solid #eceef2; border-radius: 8px;
    font-size: 12px; color: #7b8490; line-height: 1.75;
  }
  .legal-note .t { display: block; margin-bottom: 4px; font-size: 12.5px; font-weight: 600; color: #5b6572; }

  /* ===== 左側欄 ===== */
  #sidebar {
    width: 420px; min-width: 360px; overflow-y: auto;
    background: #fff; border-right: 1px solid #e0e0e0;
    padding: 10px;
  }
  #updateBar {
    display: flex; align-items: center; justify-content: space-between;
    gap: 8px; padding: 8px 12px; margin-bottom: 8px;
    font-size: 12.5px; color: #7b8490;
    background: #f7f8fa; border-radius: 8px;
  }
  #updateBar a { color: #2c6fb0; text-decoration: none; }
  #updateBar a:hover { text-decoration: underline; }

  .month-group { margin-bottom: 8px; }
  .month-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 12px 14px;
    font-size: 16.25px; font-weight: 600; color: #444;
    background: #f3f4f6; border-radius: 8px;
    cursor: pointer; user-select: none;
    transition: background 0.15s;
  }
  .month-header:hover { background: #e9ebee; }
  .month-header .left { display: flex; align-items: center; gap: 10px; }
  .month-header .count {
    font-weight: 400; font-size: 13.75px; color: #888;
    background: #fff; padding: 2px 9px; border-radius: 12px;
  }
  .month-header .arrow {
    font-size: 12.5px; color: #999;
    transition: transform 0.2s;
    transform: rotate(0deg);
  }
  .month-group.open .month-header .arrow { transform: rotate(90deg); }
  .month-body { display: none; padding-top: 5px; }
  .month-group.open .month-body { display: block; }

  .card {
    display: flex; align-items: center; padding: 12px;
    border-bottom: 1px solid #f0f0f0; cursor: pointer;
    border-radius: 8px; transition: background 0.15s;
  }
  .card:hover { background: #f5f5f5; }
  .card.active { background: #e8f0fe; }
  .card img {
    width: 112px; height: 80px; object-fit: cover;
    margin-right: 15px; border-radius: 5px;
    flex-shrink: 0; background: #eee;
  }
  .card-title {
    font-size: 17.5px; line-height: 1.45; color: #222;
    overflow: hidden; display: -webkit-box;
    -webkit-line-clamp: 3; -webkit-box-orient: vertical;
  }
  .card-time { font-size: 13.75px; color: #999; margin-top: 5px; }

  /* ===== 右側內容 ===== */
  #content {
    flex: 1; overflow-y: auto; padding: 0px 0px; background: #fff;
  }
  #content .article-title {
    max-width: 100%; margin: 0 auto 10px; padding: 15px 20px;
    font-size: 32.5px; line-height: 1.35; color: #1a1a1a;
    position: sticky; top: 0; background: #fff; z-index: 1000;
  }
  #content .article-time {
    max-width: 100%; margin: 0 auto 35px;
    font-size: 16.25px; color: #999;
    padding: 0px 20px;
  }
  #content .article-body {
    max-width: 100%; margin: 10px auto; padding: 0 20px;
    line-height: 1.8; font-size: 20px; color: #333;
  }
  #content .article-body img {
    max-width: 100%; height: auto; display: block;
    margin: 25px auto; border-radius: 8px;
  }
  #content .article-body p { margin: 0 0 20px; }
  .placeholder { color: #aaa; text-align: center; margin-top: 150px; font-size: 18.75px; }

  /* ===== GoTop 按鈕 ===== */
  #goTopBtn {
    position: fixed; right: 24px; bottom: 24px;
    width: 52px; height: 52px;
    border-radius: 50%; border: none;
    background: #444; color: #fff;
    font-size: 24px; line-height: 1; padding: 0;
    cursor: pointer;
    box-shadow: 0 3px 12px rgba(0, 0, 0, 0.25);
    opacity: 0; visibility: hidden;
    transition: opacity 0.2s, visibility 0.2s, background 0.15s, transform 0.15s;
    z-index: 2000;
  }
  #goTopBtn.visible { opacity: 1; visibility: visible; }
  #goTopBtn:hover { background: #222; transform: translateY(-2px); }
  #goTopBtn:active { transform: translateY(0); }

  /* ===== Mobile：content 上、menu 下 ===== */
  @media (max-width: 900px) {
    body {
      flex-direction: column;
      height: auto;
      min-height: 100vh;
    }
    #sidebar {
      order: 2;
      width: 100%;
      min-width: 0;
      overflow-y: visible;
      border-right: none;
      border-top: 1px solid #e0e0e0;
      padding: 10px;
    }
    #content {
      order: 1;
      flex: none;
      overflow-y: visible;
      min-height: 50vh;
    }
    #content .article-title { padding: 15px 16px; }
    #content .article-time  { padding: 0 16px; }
    #content .article-body  { padding: 0 16px; }

    #goTopBtn { right: 15px; bottom: 15px; width: 48px; height: 48px; font-size: 22px; }
    body.locked { overflow: auto; }
  }
</style>
</head>
<body class="locked">

<div id="gate">
  <div class="gate-card">
    <h2>私人新聞本</h2>
    <p>此頁僅供本人閱讀，請輸入驗證碼進入。</p>
    <input type="password" id="gatePwd" placeholder="請輸入驗證碼" autocomplete="off" inputmode="text">
    <button type="button" id="gateBtn">進入</button>
    <div class="gate-err" id="gateErr"></div>
    <div class="gate-hint" id="gateHint" style="display:none">此裝置已記住驗證狀態。</div>
    <div class="gate-legal">本頁為個人自用。內容（文字與圖片）版權屬澳門日報及其原作者所有，僅供本人閱讀，不作轉載或公開傳播。</div>
  </div>
</div>

<div id="sidebar">
  <button id="installBtn" type="button">＋ 加到手機主畫面</button>
""")

    label = "更新時間 " + html.escape(fetched_at) + "（每 4 小時自動更新）"
    parts.append(
        f'  <div id="updateBar"><span>{label}</span>'
        f'<a href="javascript:location.reload()">重整</a></div>\n'
    )

    for key, group in groups.items():
        mlabel = group["label"]
        items = group["items"]
        parts.append(f'<div class="month-group" data-month="{key}">')
        parts.append(
            f'  <div class="month-header" onclick="toggleMonth(this)">'
            f'<span class="left"><span>{html.escape(mlabel)}</span>'
            f'<span class="count">{len(items)}</span></span>'
            f'<span class="arrow">▶</span>'
            f'  </div>'
        )
        parts.append('  <div class="month-body">')
        for idx, card in items:
            parts.append(f'    <div class="card" data-index="{idx}" onclick="showArticle({idx})">')
            parts.append(f'      <img src="{html.escape(card["image"])}" alt="" loading="lazy">')
            parts.append('      <div>')
            parts.append(f'        <div class="card-title">{html.escape(card["title"])}</div>')
            parts.append(f'        <div class="card-time">{html.escape(card["time"])}</div>')
            parts.append('      </div>')
            parts.append('    </div>')
        parts.append('  </div>')
        parts.append('</div>')

    parts.append(
        '<div class="legal-note">'
        '<span class="t">版權與使用聲明</span>'
        '本頁由本人自行建立，僅供個人閱讀。澳門日報官方手機應用程式的閱讀體驗不便，故以自建頁面方式瀏覽同一批公開內容，'
        '不對原文作任何改寫或演繹。頁內所有新聞文字、圖片之版權均屬澳門日報及其原作者所有，本頁不主張任何權利，'
        '亦不用於轉載、公開傳播或商業用途。如權利人認為不妥，請告知，本人將即時停止抓取並移除頁面。'
        '請勿分享本頁網址或驗證碼。'
        '</div>'
    )
    parts.append('</div>\n<div id="content">')
    parts.append('<div class="placeholder">← 點擊左側新聞查看內容</div>')
    parts.append('</div>\n')
    parts.append('<button id="goTopBtn" onclick="goTop()" title="回到頂部" aria-label="回到頂部">↑</button>\n')

    articles_json = json.dumps(articles, ensure_ascii=False).replace("</", "<\\/")
    parts.append(f"<script>\nvar articles = {articles_json};\n")

    parts.append("""
// ===== 驗證碼門（本裝置記住，下次免輸入）=====
var AUTH_KEY = 'modaily-auth-v1';
var ACCESS_CODE = 'Ws123456';

function unlockPage() {
  document.body.classList.remove('locked');
  try { localStorage.setItem(AUTH_KEY, '1'); } catch (e) {}
}

function tryUnlock() {
  var input = document.getElementById('gatePwd');
  var err = document.getElementById('gateErr');
  var v = (input.value || '').trim();
  if (v === ACCESS_CODE) {
    err.textContent = '';
    unlockPage();
  } else {
    err.textContent = '驗證碼不正確，請再試一次。';
    input.value = '';
    input.focus();
  }
}

document.getElementById('gateBtn').addEventListener('click', tryUnlock);
document.getElementById('gatePwd').addEventListener('keydown', function (e) {
  if (e.key === 'Enter') tryUnlock();
});

(function initAuth() {
  var cached = null;
  try { cached = localStorage.getItem(AUTH_KEY); } catch (e) {}
  if (cached === '1') {
    document.body.classList.remove('locked');
  } else {
    document.getElementById('gateHint').style.display = 'block';
    document.getElementById('gateHint').textContent = '驗證成功後，此裝置下次會自動進入。';
    var box = document.getElementById('gatePwd');
    if (box) box.focus();
  }
})();

// ===== 安裝到主畫面（PWA）=====
(function initPWA() {
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () {
      navigator.serviceWorker.register('sw.js').catch(function () {});
    });
  }
  var deferred = null;
  var btn = document.getElementById('installBtn');
  var standalone = (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
                   window.navigator.standalone;
  var isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
              (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  if (btn && standalone) btn.style.display = 'none';
  // iOS 不支援 beforeinstallprompt，直接顯示按鈕，點擊時給手動步驟
  if (btn && !standalone && isIOS) btn.style.display = 'flex';
  window.addEventListener('beforeinstallprompt', function (e) {
    e.preventDefault();
    deferred = e;
    if (btn) btn.style.display = 'flex';
  });
  if (btn) btn.addEventListener('click', function () {
    if (deferred) {
      deferred.prompt();
      deferred = null;
      btn.style.display = 'none';
    } else {
      alert('iOS：用 Safari 打開本頁，按「分享」→「加到主畫面」。\\nAndroid：瀏覽器右上角選單 →「安裝應用程式」或「加到主畫面」。');
    }
  });
})();

// ===== 斷點判斷（與 CSS media query 一致） =====
function isMobile() { return window.innerWidth <= 900; }

// ===== 手風琴切換 =====
function toggleMonth(headerEl) {
  headerEl.parentElement.classList.toggle('open');
}

// ===== 取得目前滾動位置（desktop 看 #content，mobile 看 window） =====
function getScrollTop() {
  if (isMobile()) {
    return window.pageYOffset || document.documentElement.scrollTop || 0;
  }
  var c = document.getElementById('content');
  return c ? c.scrollTop : 0;
}

// ===== 顯示文章 =====
function showArticle(index) {
  var content = document.getElementById('content');
  var articleHTML = articles[index];

  var cardEl = document.querySelector('.card[data-index="' + index + '"]');
  var titleEl = cardEl ? cardEl.querySelector('.card-title') : null;
  var timeEl  = cardEl ? cardEl.querySelector('.card-time')  : null;

  var header = '';
  if (titleEl) header += '<h1 class="article-title">' + titleEl.textContent + '</h1>';
  if (timeEl)  header += '<div class="article-time">' + timeEl.textContent + '</div>';

  content.innerHTML = header + '<div class="article-body">' + articleHTML + '</div>';

  if (isMobile()) {
    var top = content.getBoundingClientRect().top + window.pageYOffset;
    window.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
  } else {
    content.scrollTop = 0;
  }

  document.querySelectorAll('.card').forEach(function (c) { c.classList.remove('active'); });
  if (cardEl) cardEl.classList.add('active');
  updateGoTop();
}

// ===== GoTop =====
function goTop() {
  if (isMobile()) {
    window.scrollTo({ top: 0, behavior: 'smooth' });
  } else {
    document.getElementById('content').scrollTo({ top: 0, behavior: 'smooth' });
  }
}

function updateGoTop() {
  var btn = document.getElementById('goTopBtn');
  if (!btn) return;
  if (getScrollTop() > 200) btn.classList.add('visible');
  else                      btn.classList.remove('visible');
}

(function bindScroll() {
  var c = document.getElementById('content');
  if (c) c.addEventListener('scroll', updateGoTop, { passive: true });
  window.addEventListener('scroll', updateGoTop, { passive: true });
  window.addEventListener('resize', updateGoTop);
})();

// ===== 預設展開當月（找不到當月則展開最新月份） =====
(function initMonths() {
  var now = new Date();
  var ym = now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0');
  var opened = false;
  document.querySelectorAll('.month-group').forEach(function (g) {
    if (g.dataset.month === ym) { g.classList.add('open'); opened = true; }
  });
  if (!opened) {
    var first = document.querySelector('.month-group');
    if (first) first.classList.add('open');
  }
})();

// 預設顯示第一篇
if (articles.length > 0) showArticle(0);
</script>
</body>
</html>
""")
    return "\n".join(parts)


def main():
    print(f"腳本目錄: {SCRIPT_DIR}")
    print(f"輸出目錄: {OUT_DIR}\n")

    cache = load_cache()
    if FORCE_REFRESH:
        print("FORCE_REFRESH=1，忽略快取，全部重抓\n")
    else:
        print(f"快取: {len(cache)} 篇已抓文章\n")

    cards = fetch_all_cards(set(cache.keys()))

    articles = []
    for idx, card in enumerate(cards):
        link = card["link"]
        if link in cache:
            articles.append(cache[link])
            STATS["reused_articles"] += 1
        else:
            print(f"[{idx + 1}/{len(cards)}] 新文章: {card['title'][:40]}")
            try:
                article_html = fetch(link)
                content = extract_article_content(article_html, BASE_URL)
                articles.append(content)
                STATS["new_articles"] += 1
                time.sleep(SLEEP_BETWEEN_ARTICLES)
            except Exception as e:
                STATS["failed_articles"] += 1
                print(f"   失敗: {e}")
                articles.append(f"<p>（無法載入內容：{html.escape(str(e))}）</p>")

    print(f"\n文章：新抓 {STATS['new_articles']} 篇，"
          f"快取復用 {STATS['reused_articles']} 篇，"
          f"失敗 {STATS['failed_articles']} 篇")

    print("\n正在處理圖片（已存在的會跳過）...")
    for i, card in enumerate(cards):
        card["image"] = download_image(card["image"])
        if (i + 1) % 20 == 0:
            print(f"  縮圖 {i + 1}/{len(cards)}")

    for i, article in enumerate(articles):
        articles[i] = localize_html_images(article)
        if (i + 1) % 20 == 0:
            print(f"  正文 {i + 1}/{len(articles)}")

    print(f"圖片：新下載 {STATS['images_downloaded']} 張，"
          f"跳過 {STATS['images_skipped']} 張，"
          f"失敗 {STATS['failed_images']} 張")

    fetched_at = now_macau()

    data = {
        "fetched_at": now_macau("%Y-%m-%d %H:%M:%S"),
        "source": f"{BASE_URL}/col5.html",
        "count": len(cards),
        "cards": cards,
        "articles": articles,
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"\n資料已保存: {DATA_FILE}")

    html_output = generate_html(cards, articles, fetched_at)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(html_output)

    write_pwa_assets()

    print(f"\n完成！")
    print(f"  頁面: {OUTPUT_FILE}")
    print(f"  資料: {DATA_FILE}")
    print(f"  圖片目錄檔案數: {len(os.listdir(IMAGES_DIR))}")
    print(f"  總文章數: {len(cards)}")


if __name__ == "__main__":
    main()
