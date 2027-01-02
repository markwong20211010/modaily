#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成 site/snapshot.json —— 前端「首次載入 / 讀取器暫不可用」時的第一屏資料。

頁面本身已改為開啟即向來源站取數（經 r.jina.ai 讀取器回傳原站 HTML），
這個快照只是墊底：清單 + 頭幾篇正文，讓第一次打開或連線失敗時不至於空白。

用法：
    python tools/build_snapshot.py            # 預設 3 頁清單、10 篇正文
    python tools/build_snapshot.py 5 20       # 5 頁清單、20 篇正文

只依賴標準庫（urllib），不需要 requests / bs4。
"""

import html
import json
import os
import re
import sys
import time
import urllib.request

BASE = "https://www.modaily.cn"
READER = "https://r.jina.ai/"
LIST_URL = BASE + "/col5.html"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_FILE = os.path.join(ROOT, "site", "snapshot.json")

MAX_PAGES = int(sys.argv[1]) if len(sys.argv) > 1 else 3
BODY_COUNT = int(sys.argv[2]) if len(sys.argv) > 2 else 10
GAP = 3.0  # 讀取器免費額度約每分鐘 20 次，慢一點比較安全

def reader(url, timeout=60):
    # 注意：不要偽裝瀏覽器 UA（讀取器前面的 Cloudflare 會回 403），
    # 用 urllib 預設 UA 最穩。
    req = urllib.request.Request(
        READER + url,
        headers={
            "x-respond-with": "html",
            "x-no-cache": "true",
            "Accept": "*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return raw.decode("utf-8", "replace")


CARD_RE = re.compile(r'<article class="channel-large-card">([\s\S]*?)</article>')
HREF_RE = re.compile(r'href="([^"]+)"')
IMG_TAG_RE = re.compile(r'<img[^>]*class="channel-large-card-image[^"]*"[^>]*>')
SRC_RE = re.compile(r'(?:data-src|src)="([^"]+)"')
H2_RE = re.compile(r"<h2>([\s\S]*?)</h2>")
TIME_RE = re.compile(r"<time[^>]*>([\s\S]*?)</time>")
MAXPAGE_RE = re.compile(r"col5_(\d+)\.html")


def parse_cards(page_html):
    cards = []
    for block in CARD_RE.findall(page_html):
        m = HREF_RE.search(block)
        if not m:
            continue
        link = m.group(1)
        if link.startswith("/"):
            link = BASE + link

        img = ""
        tag = IMG_TAG_RE.search(block)
        if tag:
            s = SRC_RE.search(tag.group(0))
            if s:
                img = s.group(1)
                if img.startswith("/"):
                    img = BASE + img

        h2 = H2_RE.search(block)
        title = html.unescape(re.sub(r"<[^>]+>", "", h2.group(1))).strip() if h2 else ""

        tm = TIME_RE.search(block)
        when = html.unescape(re.sub(r"\s+", " ", tm.group(1))).strip() if tm else ""

        cards.append({"link": link, "image": img, "title": title, "time": when})
    return cards


ATTR_DROP = re.compile(r'\s(?:mam|url|width|height|id|title)="[^"]*"')


def extract_body(page_html):
    start = page_html.find("<!--enpcontent-->")
    if start < 0:
        return None
    end = page_html.find("<!--/enpcontent-->", start)
    if end < 0:
        return None
    body = page_html[start + len("<!--enpcontent-->"):end]

    body = re.sub(r"<(script|style)[\s\S]*?</\1>", "", body, flags=re.I)
    body = body.replace('style="max-width:100%;height:auto;"', "")
    body = ATTR_DROP.sub("", body)

    def fix_img(m):
        tag = m.group(0)
        s = SRC_RE.search(tag)
        if not s:
            return tag
        src = s.group(1)
        if src.startswith("/"):
            src = BASE + src
        return '<img src="%s" loading="lazy" alt="">' % src

    body = re.sub(r"<img[^>]*>", fix_img, body, flags=re.I)
    body = body.strip()
    return body or None


def main():
    cards, seen = [], set()

    for page in range(1, MAX_PAGES + 1):
        url = LIST_URL if page == 1 else "%s/col5_%d.html" % (BASE, page)
        print("清單第 %d 頁…" % page)
        try:
            page_html = reader(url)
        except Exception as exc:  # noqa: BLE001
            print("  失敗：%s" % exc)
            break
        fresh = 0
        for card in parse_cards(page_html):
            if card["link"] in seen:
                continue
            seen.add(card["link"])
            cards.append(card)
            fresh += 1
        print("  %d 篇（新增 %d）" % (len(parse_cards(page_html)), fresh))
        if page < MAX_PAGES:
            time.sleep(GAP)

    if not cards:
        print("沒有取到任何新聞，未生成快照。")
        return 1

    bodies = {}
    for card in cards[:BODY_COUNT]:
        print("正文：%s" % card["title"][:24])
        try:
            bodies[card["link"]] = {"h": extract_body(reader(card["link"])) or "", "a": int(time.time() * 1000)}
        except Exception as exc:  # noqa: BLE001
            print("  失敗：%s" % exc)
        time.sleep(GAP)

    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": LIST_URL,
        "count": len(cards),
        "cards": cards,
        "bodies": {k: v for k, v in bodies.items() if v["h"]},
    }

    os.makedirs(os.path.dirname(OUT_FILE), exist_ok=True)
    with open(OUT_FILE, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))

    print("\n已寫入 %s（%d 篇清單，%d 篇正文，%.1f KB）"
          % (OUT_FILE, len(cards), len(payload["bodies"]), os.path.getsize(OUT_FILE) / 1024))
    return 0


if __name__ == "__main__":
    sys.exit(main())
