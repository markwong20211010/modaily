import requests
from datetime import datetime, timedelta, timezone
from bs4 import BeautifulSoup
from urllib.parse import urljoin
import html
import json
import time
import os
import re
import hashlib
import zlib
import struct
from collections import OrderedDict

BASE_URL = "https://www.modaily.cn"

try:
    SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
except NameError:
    SCRIPT_DIR = os.getcwd()

OUT_DIR = os.path.join(SCRIPT_DIR, "site")
DATA_DIR = os.path.join(SCRIPT_DIR, "data")
IMAGES_DIR = os.path.join(OUT_DIR, "data", "images")
OUTPUT_FILE = os.path.join(OUT_DIR, "index.html")
DATA_FILE = os.path.join(DATA_DIR, "news_data.json")
IMAGE_REL_PREFIX = "data/images/"

HTML_NAME = os.path.basename(OUTPUT_FILE)
MANIFEST_NAME = "manifest.json"

os.makedirs(IMAGES_DIR, exist_ok=True)
os.makedirs(OUT_DIR, exist_ok=True)

FORCE_REFRESH = False
STOP_ON_NO_NEW_PAGE = False
SLEEP_BETWEEN_PAGES = 0.5
SLEEP_BETWEEN_ARTICLES = 0.2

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


# ================= PWA：圖標 / manifest / service worker =================
def _png_chunk(typ, data):
    c = struct.pack(">I", len(data)) + typ + data
    c += struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)
    return c


def make_icon_png(size, path):
    lines = [
        ((0.28, 0.72), (0.28, 0.30)),
        ((0.28, 0.30), (0.50, 0.58)),
        ((0.50, 0.58), (0.72, 0.30)),
        ((0.72, 0.30), (0.72, 0.72)),
    ]
    stroke = 0.09
    radius = 0.20
    bg = (30, 58, 95)
    fg = (255, 255, 255)

    def dist_to_seg(px, py, x1, y1, x2, y2):
        dx, dy = x2 - x1, y2 - y1
        if dx == 0 and dy == 0:
            return ((px - x1) ** 2 + (py - y1) ** 2) ** 0.5
        t = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)
        t = max(0.0, min(1.0, t))
        nx, ny = x1 + t * dx, y1 + t * dy
        return ((px - nx) ** 2 + (py - ny) ** 2) ** 0.5

    def inside_rounded(nx, ny):
        r = radius
        if nx < r and ny < r:
            return (nx - r) ** 2 + (ny - r) ** 2 <= r * r
        if nx > 1 - r and ny < r:
            return (nx - (1 - r)) ** 2 + (ny - r) ** 2 <= r * r
        if nx < r and ny > 1 - r:
            return (nx - r) ** 2 + (ny - (1 - r)) ** 2 <= r * r
        if nx > 1 - r and ny > 1 - r:
            return (nx - (1 - r)) ** 2 + (ny - (1 - r)) ** 2 <= r * r
        return True

    raw = bytearray()
    for y in range(size):
        raw.append(0)
        for x in range(size):
            nx = (x + 0.5) / size
            ny = (y + 0.5) / size
            if not inside_rounded(nx, ny):
                raw.extend((0, 0, 0, 0))
                continue
            d = min(dist_to_seg(nx, ny, *l[0], *l[1]) for l in lines)
            if d <= stroke / 2:
                raw.extend((fg[0], fg[1], fg[2], 255))
            else:
                raw.extend((bg[0], bg[1], bg[2], 255))

    compressed = zlib.compress(bytes(raw), 9)
    png = b"\x89PNG\r\n\x1a\n"
    png += _png_chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
    png += _png_chunk(b"IDAT", compressed)
    png += _png_chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def generate_pwa_files():
    print("檢查 PWA 資源...")
    for size, name in [(192, "icon-192.png"), (512, "icon-512.png")]:
        p = os.path.join(OUT_DIR, name)
        if not os.path.exists(p):
            print(f"  生成圖標 {name} ({size}x{size})")
            make_icon_png(size, p)

    manifest_path = os.path.join(OUT_DIR, MANIFEST_NAME)
    manifest = {
        "name": "澳門日報即時新聞",
        "short_name": "即時新聞",
        "description": "澳門日報即時新聞離線閱讀",
        "start_url": "./" + HTML_NAME,
        "scope": "./",
        "display": "standalone",
        "orientation": "portrait-primary",
        "background_color": "#ffffff",
        "theme_color": "#1e3a5f",
        "lang": "zh-Hant",
        "icons": [
            {"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"  寫入 {MANIFEST_NAME}")

    sw_path = os.path.join(OUT_DIR, "sw.js")
    sw_content = """const CACHE = 'modaily-v1';
const ASSETS = ['./%s', './icon-192.png', './icon-512.png', './%s'];

self.addEventListener('install', function (e) {
  e.waitUntil(
    caches.open(CACHE).then(function (c) {
      return c.addAll(ASSETS).catch(function () {});
    }).then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener('activate', function (e) {
  e.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) { return k !== CACHE; })
        .map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener('fetch', function (e) {
  if (e.request.method !== 'GET') return;
  if (e.request.mode === 'navigate') {
    e.respondWith(
      fetch(e.request).then(function (r) {
        var clone = r.clone();
        caches.open(CACHE).then(function (c) { c.put(e.request, clone).catch(function(){}); });
        return r;
      }).catch(function () { return caches.match(e.request); })
    );
  } else {
    e.respondWith(
      caches.match(e.request).then(function (r) { return r || fetch(e.request); })
    );
  }
});
""" % (HTML_NAME, MANIFEST_NAME)
    with open(sw_path, "w", encoding="utf-8") as f:
        f.write(sw_content)
    print("  寫入 sw.js")
# ================= PWA 資源生成結束 =================


def generate_html(cards, articles):
    groups = group_cards_by_month(cards)

    parts = []
    parts.append(f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>即時新聞 - 澳門日報</title>

<!-- ===== 門禁：早期檢測，已驗證則不渲染覆蓋層 ===== -->
<script>
(function(){{
  try {{
    var until = localStorage.getItem('modaily_gate_until');
    if (until && Date.now() < parseInt(until, 10)) {{
      document.documentElement.classList.add('gate-ok');
    }}
  }} catch(e){{}}
}})();
</script>

<!-- ===== favicon / PWA ===== -->
<link rel="icon" type="image/png" sizes="192x192" href="icon-192.png">
<link rel="apple-touch-icon" href="icon-192.png">
<link rel="manifest" href="{MANIFEST_NAME}">
<meta name="theme-color" content="#1e3a5f">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="即時新聞">

<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Microsoft JhengHei", sans-serif;
    display: flex; height: 100vh; background: #fafafa;
  }}

  /* ===== 門禁 ===== */
  html.gate-ok #gateOverlay {{ display: none; }}
  html.gate-locked, body.gate-locked {{ overflow: hidden; }}

  #gateOverlay {{
    position: fixed; inset: 0; z-index: 9999;
    background: #f5f5f5;
    display: flex; align-items: center; justify-content: center;
    padding: 20px;
    transition: opacity 0.3s, visibility 0.3s;
  }}
  #gateOverlay.hidden {{
    opacity: 0; visibility: hidden; pointer-events: none;
  }}
  .gate-card {{
    background: #fff; border-radius: 16px; padding: 32px 28px;
    width: 100%; max-width: 380px;
    box-shadow: 0 8px 32px rgba(0, 0, 0, 0.12);
    text-align: center;
  }}
  .gate-card h2 {{ margin: 0 0 8px; font-size: 22px; color: #1a1a1a; }}
  .gate-hint {{ margin: 0 0 20px; font-size: 14px; color: #888; }}
  .gate-card input {{
    width: 100%; padding: 14px 16px; font-size: 18px;
    border: 1px solid #ddd; border-radius: 10px; outline: none;
    margin-bottom: 8px; text-align: center;
    letter-spacing: 2px;
  }}
  .gate-card input:focus {{
    border-color: #1e3a5f;
    box-shadow: 0 0 0 3px rgba(30, 58, 95, 0.15);
  }}
  .gate-error {{
    color: #d32f2f; font-size: 14px;
    min-height: 20px; margin-bottom: 12px;
  }}
  #gateBtn {{
    width: 100%; padding: 14px; font-size: 17px; font-weight: 600;
    background: #1e3a5f; color: #fff;
    border: none; border-radius: 10px;
    cursor: pointer; transition: background 0.15s;
  }}
  #gateBtn:hover {{ background: #2a5298; }}
  #gateBtn:active {{ background: #16304d; }}

  /* ===== 左側欄 ===== */
  #sidebar {{
    width: 420px; min-width: 360px; overflow-y: auto;
    background: #fff; border-right: 1px solid #e0e0e0;
    padding: 10px;
  }}
  #sheetHeader {{ display: none; }}

  .month-group {{ margin-bottom: 8px; }}
  .month-header {{
    display: flex; align-items: center; justify-content: space-between;
    padding: 12px 14px;
    font-size: 16.25px; font-weight: 600; color: #444;
    background: #f3f4f6; border-radius: 8px;
    cursor: pointer; user-select: none;
    transition: background 0.15s;
  }}
  .month-header:hover {{ background: #e9ebee; }}
  .month-header .left {{ display: flex; align-items: center; gap: 10px; }}
  .month-header .count {{
    font-weight: 400; font-size: 13.75px; color: #888;
    background: #fff; padding: 2px 9px; border-radius: 12px;
  }}
  .month-header .arrow {{
    font-size: 12.5px; color: #999;
    transition: transform 0.2s;
    transform: rotate(0deg);
  }}
  .month-group.open .month-header .arrow {{ transform: rotate(90deg); }}
  .month-body {{ display: none; padding-top: 5px; }}
  .month-group.open .month-body {{ display: block; }}

  .card {{
    display: flex; align-items: center; padding: 12px;
    border-bottom: 1px solid #f0f0f0; cursor: pointer;
    border-radius: 8px; transition: background 0.15s;
  }}
  .card:hover {{ background: #f5f5f5; }}
  .card.active {{ background: #e8f0fe; }}
  .card img {{
    width: 112px; height: 80px; object-fit: cover;
    margin-right: 15px; border-radius: 5px;
    flex-shrink: 0; background: #eee;
  }}
  .card-title {{
    font-size: 17.5px; line-height: 1.45; color: #222;
    overflow: hidden; display: -webkit-box;
    -webkit-line-clamp: 3; -webkit-box-orient: vertical;
  }}
  .card-time {{ font-size: 13.75px; color: #999; margin-top: 5px; }}

  /* ===== 右側內容 ===== */
  #content {{
    flex: 1; overflow-y: auto; padding: 0px 0px; background: #fff;
  }}
  #content .article-title {{
    max-width: 100%; margin: 0 auto 10px; padding: 15px 20px;
    font-size: 32.5px; line-height: 1.35; color: #1a1a1a;
    position: sticky; top: 0; background: #fff; z-index: 1000;
  }}
  #content .article-time {{
    max-width: 100%; margin: 0 auto 35px;
    font-size: 16.25px; color: #999;
    padding: 0px 20px;
  }}
  #content .article-body {{
    max-width: 100%; margin: 10px auto; padding: 0 20px;
    line-height: 1.8; font-size: 20px; color: #333;
  }}
  #content .article-body img {{
    max-width: 100%; height: auto; display: block;
    margin: 25px auto; border-radius: 8px;
  }}
  #content .article-body p {{ margin: 0 0 20px; }}

  /* ===== 文章底部：原文連結 + 三語免責聲明 ===== */
  #content .article-footer {{
    max-width: 100%; margin: 30px auto 50px; padding: 0 20px;
  }}
  #content .article-source {{
    font-size: 16.25px; line-height: 1.6; color: #555;
    margin: 0 0 20px; word-break: break-all;
  }}
  #content .article-source a {{
    color: #1e3a5f; text-decoration: underline;
  }}
  #content .article-source a:hover {{ color: #2a5298; }}

  #content .article-disclaimer {{
    font-size: 14px; line-height: 1.7; color: #999;
    border-top: 1px solid #eee; padding-top: 16px; margin: 0;
  }}
  #content .article-disclaimer p {{ margin: 0; }}

  .placeholder {{ color: #aaa; text-align: center; margin-top: 150px; font-size: 18.75px; }}

  /* ===== GoTop ===== */
  #goTopBtn {{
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
  }}
  #goTopBtn.visible {{ opacity: 1; visibility: visible; }}
  #goTopBtn:hover {{ background: #222; transform: translateY(-2px); }}
  #goTopBtn:active {{ transform: translateY(0); }}

  /* ===== PWA 安裝按鈕 ===== */
  #installBtn {{
    position: fixed; top: 16px; right: 16px;
    display: none;
    align-items: center; gap: 6px;
    padding: 10px 18px;
    border-radius: 24px;
    background: #1e3a5f; color: #fff;
    border: none; cursor: pointer;
    font-size: 15px; font-weight: 600;
    box-shadow: 0 3px 12px rgba(0, 0, 0, 0.22);
    z-index: 2200;
    transition: background 0.15s, transform 0.15s;
  }}
  #installBtn.show {{ display: inline-flex; }}
  #installBtn:hover {{ background: #2a5298; transform: translateY(-1px); }}
  #installBtn:active {{ transform: translateY(0); }}

  /* ===== Bottom Sheet ===== */
  #menuBtn {{ display: none; }}
  #sheetBackdrop {{
    position: fixed; inset: 0;
    background: rgba(0, 0, 0, 0.4);
    opacity: 0; visibility: hidden;
    transition: opacity 0.3s, visibility 0.3s;
    z-index: 2400;
  }}
  #sheetBackdrop.visible {{ opacity: 1; visibility: visible; }}

  /* ===== Mobile ===== */
  @media (max-width: 900px) {{
    body {{
      flex-direction: column;
      height: auto;
      min-height: 100vh;
    }}
    #content {{
      order: 1;
      flex: none;
      width: 100%;
      overflow-y: visible;
      min-height: 100vh;
      padding-bottom: 90px;
    }}
    #content .article-title {{ padding: 15px 16px; }}
    #content .article-time  {{ padding: 0 16px; }}
    #content .article-body  {{ padding: 0 16px; }}
    #content .article-footer {{ padding: 0 16px; }}

    #sidebar {{
      position: fixed;
      left: 0; right: 0; bottom: 0; top: auto;
      width: 100%; min-width: 0;
      height: 80vh; max-height: 80vh;
      overflow-y: auto;
      background: #fff;
      border-right: none;
      border-top: 1px solid #e0e0e0;
      border-radius: 16px 16px 0 0;
      box-shadow: 0 -6px 28px rgba(0, 0, 0, 0.18);
      padding: 0;
      transform: translateY(100%);
      transition: transform 0.3s ease;
      z-index: 2500;
      -webkit-overflow-scrolling: touch;
    }}
    #sidebar.sheet-open {{ transform: translateY(0); }}

    #sheetHeader {{
      display: flex; align-items: center; justify-content: space-between;
      position: sticky; top: 0;
      padding: 12px 16px;
      background: #fff;
      border-bottom: 1px solid #eee;
      z-index: 100;
      border-radius: 16px 16px 0 0;
    }}
    #sheetHeader .title {{ font-weight: 600; font-size: 16.25px; color: #333; }}
    #sheetClose {{
      border: none; background: #f0f0f0; color: #666;
      width: 32px; height: 32px; border-radius: 50%;
      font-size: 16px; cursor: pointer; line-height: 1;
    }}
    #sheetClose:hover {{ background: #e0e0e0; }}

    #sheetContent {{ padding: 10px; }}

    #menuBtn {{
      display: block;
      position: fixed;
      left: 50%; bottom: 20px;
      transform: translateX(-50%);
      padding: 14px 26px;
      border-radius: 30px;
      background: #222; color: #fff;
      border: none;
      font-size: 16.25px; font-weight: 600;
      cursor: pointer;
      box-shadow: 0 4px 16px rgba(0, 0, 0, 0.3);
      z-index: 2300;
      white-space: nowrap;
    }}
    #menuBtn:active {{ background: #000; }}

    body.sheet-active {{ overflow: hidden; }}
    body.sheet-active #menuBtn {{ display: none; }}
    body.sheet-active #goTopBtn.visible {{ opacity: 0; visibility: hidden; }}

    #goTopBtn {{ right: 15px; bottom: 15px; width: 48px; height: 48px; font-size: 22px; }}

    #installBtn {{ top: 10px; right: 10px; padding: 8px 14px; font-size: 14px; }}
  }}
</style>
</head>
<body>

<!-- ===== 門禁覆蓋層 ===== -->
<div id="gateOverlay">
  <div class="gate-card">
    <h2>請輸入密碼</h2>
    <p class="gate-hint">驗證後此設備 7 天內免輸入</p>
    <input type="password" id="gateInput" placeholder="密碼" autocomplete="current-password">
    <div id="gateError" class="gate-error"></div>
    <button id="gateBtn" onclick="checkGate()">進入</button>
  </div>
</div>

<div id="sidebar">
  <div id="sheetHeader">
    <span class="title">新聞菜單</span>
    <button id="sheetClose" onclick="closeSheet()" aria-label="關閉">✕</button>
  </div>
  <div id="sheetContent">
""")

    for key, group in groups.items():
        label = group["label"]
        items = group["items"]
        parts.append(f'<div class="month-group" data-month="{key}">')
        parts.append(
            f'  <div class="month-header" onclick="toggleMonth(this)">'
            f'<span class="left"><span>{html.escape(label)}</span>'
            f'<span class="count">{len(items)}</span></span>'
            f'<span class="arrow">▶</span>'
            f'  </div>'
        )
        parts.append('  <div class="month-body">')
        for idx, card in items:
            parts.append(f'    <div class="card" data-index="{idx}" data-link="{html.escape(card["link"])}" onclick="showArticle({idx})">')
            parts.append(f'      <img src="{html.escape(card["image"])}" alt="" loading="lazy">')
            parts.append('      <div>')
            parts.append(f'        <div class="card-title">{html.escape(card["title"])}</div>')
            parts.append(f'        <div class="card-time">{html.escape(card["time"])}</div>')
            parts.append('      </div>')
            parts.append('    </div>')
        parts.append('  </div>')
        parts.append('</div>')

    parts.append('  </div>\n</div>\n<div id="content">')
    parts.append('<div class="placeholder">← 點擊左側新聞查看內容</div>')
    parts.append('</div>\n')

    parts.append('<div id="sheetBackdrop" onclick="closeSheet()"></div>\n')
    parts.append('<button id="menuBtn" onclick="openSheet()" aria-label="打開新聞菜單">☰ 新聞菜單</button>\n')
    parts.append('<button id="goTopBtn" onclick="goTop()" title="回到頂部" aria-label="回到頂部">↑</button>\n')
    parts.append('<button id="installBtn" onclick="installPWA()" title="安裝到桌面" aria-label="安裝到桌面">⬇ 安裝</button>\n')

    articles_json = json.dumps(articles, ensure_ascii=False).replace("</", "<\\/")
    parts.append(f"<script>\nvar articles = {articles_json};\n")
    parts.append("""
// ===== 門禁 =====
var GATE_KEY = 'modaily_gate_until';
var GATE_TTL = 7 * 24 * 60 * 60 * 1000;   // 7 天
var _pwd = String.fromCharCode(87, 115, 49, 50, 51, 52, 53, 54); // Ws123456

function gateValid() {
  try {
    var until = localStorage.getItem(GATE_KEY);
    return until && Date.now() < parseInt(until, 10);
  } catch (e) { return false; }
}

function unlockGate() {
  var overlay = document.getElementById('gateOverlay');
  if (overlay) overlay.classList.add('hidden');
  document.documentElement.classList.remove('gate-locked');
  document.body.classList.remove('gate-locked');
}

function checkGate() {
  var input = document.getElementById('gateInput');
  var err = document.getElementById('gateError');
  if (!input) return;
  if (input.value === _pwd) {
    try {
      localStorage.setItem(GATE_KEY, String(Date.now() + GATE_TTL));
    } catch (e) {}
    if (err) err.textContent = '';
    unlockGate();
  } else {
    if (err) err.textContent = '密碼錯誤，請重試';
    input.value = '';
    input.focus();
  }
}

(function initGate() {
  var overlay = document.getElementById('gateOverlay');
  if (!overlay) return;
  if (gateValid()) {
    overlay.classList.add('hidden');
    document.documentElement.classList.remove('gate-locked');
    document.body.classList.remove('gate-locked');
  } else {
    document.documentElement.classList.add('gate-locked');
    document.body.classList.add('gate-locked');
    var input = document.getElementById('gateInput');
    if (input) {
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') checkGate();
      });
      setTimeout(function () { input.focus(); }, 100);
    }
  }
})();

// ===== 斷點判斷 =====
function isMobile() { return window.innerWidth <= 900; }

// ===== HTML 轉義 =====
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, function (c) {
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

// ===== 手風琴 =====
function toggleMonth(headerEl) {
  headerEl.parentElement.classList.toggle('open');
}

// ===== Bottom Sheet =====
function openSheet() {
  if (!isMobile()) return;
  document.getElementById('sidebar').classList.add('sheet-open');
  document.getElementById('sheetBackdrop').classList.add('visible');
  document.body.classList.add('sheet-active');
}
function closeSheet() {
  var s = document.getElementById('sidebar');
  var b = document.getElementById('sheetBackdrop');
  if (s) s.classList.remove('sheet-open');
  if (b) b.classList.remove('visible');
  document.body.classList.remove('sheet-active');
}

// ===== 切換到桌面寬度時強制關閉 sheet =====
window.addEventListener('resize', function () {
  if (!isMobile()) closeSheet();
});
window.addEventListener('orientationchange', function () {
  if (!isMobile()) closeSheet();
});

// ===== 滾動位置 =====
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
  var sourceLink = cardEl ? (cardEl.getAttribute('data-link') || '') : '';

  var header = '';
  if (titleEl) header += '<h1 class="article-title">' + titleEl.textContent + '</h1>';
  if (timeEl)  header += '<div class="article-time">' + timeEl.textContent + '</div>';

  // 文章底部：原文連結 + 三語免責聲明
  var footer = '<div class="article-footer">';
  if (sourceLink) {
    footer += '<p class="article-source">原文網址：'
            + '<a href="' + escapeHtml(sourceLink) + '" target="_blank" rel="noopener noreferrer">'
            + escapeHtml(sourceLink)
            + '</a></p>';
  }
  footer += '<div class="article-disclaimer">'
          + '<p>本內容僅供個人非營利閱讀、技術研究與教學參考使用，版權歸原著作權人所有。'
          + '使用者應遵守相關著作權法規，未經授權不得轉載、散布、修改或商用。</p>'
          + '<br>'
          + '<p>This content is for personal non-profit reading, technical research and educational reference only. '
          + 'All copyrights belong to the original copyright holders. Users shall comply with relevant copyright laws and regulations. '
          + 'Reproduction, distribution, modification or commercial use without authorization is prohibited.</p>'
          + '<br>'
          + '<p>Este conteúdo destina-se apenas à leitura pessoal sem fins lucrativos, investigação técnica e referência educacional. '
          + 'Todos os direitos de autor pertencem aos respetivos titulares. O utilizador deve cumprir as leis e regulamentos de direitos de autor aplicáveis. '
          + 'É proibida a reprodução, distribuição, alteração ou utilização comercial sem autorização.</p>'
          + '</div>';
  footer += '</div>';

  content.innerHTML = header + '<div class="article-body">' + articleHTML + '</div>' + footer;

  if (isMobile()) {
    var sidebar = document.getElementById('sidebar');
    if (sidebar.classList.contains('sheet-open')) closeSheet();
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

// ===== 預設展開當月 =====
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

// ===== PWA 安裝 =====
var deferredPrompt = null;
window.addEventListener('beforeinstallprompt', function (e) {
  e.preventDefault();
  deferredPrompt = e;
  var btn = document.getElementById('installBtn');
  if (btn) btn.classList.add('show');
});

function installPWA() {
  if (!deferredPrompt) return;
  deferredPrompt.prompt();
  deferredPrompt.userChoice.then(function (choice) {
    deferredPrompt = null;
    var btn = document.getElementById('installBtn');
    if (btn) btn.classList.remove('show');
  });
}
window.addEventListener('appinstalled', function () {
  var btn = document.getElementById('installBtn');
  if (btn) btn.classList.remove('show');
  deferredPrompt = null;
});

// ===== 註冊 Service Worker =====
if ('serviceWorker' in navigator) {
  window.addEventListener('load', function () {
    navigator.serviceWorker.register('sw.js').catch(function (e) {
      console.log('SW registration failed:', e);
    });
  });
}

// 預設顯示第一篇
if (articles.length > 0) showArticle(0);
</script>
</body>
</html>
""")
    return "\n".join(parts)
def main():
    print(f"腳本目錄: {SCRIPT_DIR}")
    print(f"資料目錄: {DATA_DIR}\n")

    generate_pwa_files()
    print()

    cache = load_cache()
    if FORCE_REFRESH:
        print("FORCE_REFRESH=True，忽略快取，全部重抓\n")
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

    data = {
        "fetched_at": (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S"),
        "source": f"{BASE_URL}/col5.html",
        "count": len(cards),
        "cards": cards,
        "articles": articles,
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"\n資料已保存: {DATA_FILE}")

    html_output = generate_html(cards, articles)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(html_output)

    print(f"\n完成！")
    print(f"  頁面: {OUTPUT_FILE}")
    print(f"  資料: {DATA_FILE}")
    print(f"  圖片目錄檔案數: {len(os.listdir(IMAGES_DIR))}")
    print(f"  總文章數: {len(cards)}")


if __name__ == "__main__":
    main()