/* =========================================================================
   澳門日報 · 即時新聞（前端直連版）
   -------------------------------------------------------------------------
   資料來源：https://www.modaily.cn/col5.html（原文站，不帶 CORS 標頭）
   取數方式：經 r.jina.ai 讀取器取回「原站 HTML」（帶 x-respond-with: html），
             因此可直接沿用原站的 DOM 結構解析，不需伺服器端抓取。
   快取策略：localStorage
       · 清單快取  → 依「自動更新間隔」判斷，預設 60 分鐘
       · 文章正文  → 抓過就永久保存，同一篇不再重抓
       · 圖片      → 直接引用原站 URL（<img> 不受 CORS 限制），瀏覽器自行快取
   ========================================================================= */
(function () {
  'use strict';

  var BASE = 'https://www.modaily.cn';
  var LIST_URL = BASE + '/col5.html';
  var READER = 'https://r.jina.ai/';
  var MAX_PAGES = 10;          // 一次更新最多翻幾頁（保護讀取器配額）
  var PAGE_GAP_MS = 800;       // 翻頁間隔
  var LIST_TIMEOUT = 30000;
  var ARTICLE_TIMEOUT = 45000;
  var MAX_CARDS = 1500;
  var MAX_BODY_CHARS = 3200000; // localStorage 5MB 上限，正文約留 3.2M 字元

  var LS = {
    cards: 'modaily.v2.cards',
    bodies: 'modaily.v2.bodies',
    meta: 'modaily.v2.meta',
    ttl: 'modaily.v2.ttl',
    gate: 'modaily_gate_until',
    llm: 'modaily.v3.llm',
    sums: 'modaily.v3.sums'
  };

  /* 免費／低成本的 OpenAI 兼容服務預設值；全部可在「AI 設定」裡改 */
  var LLM_PRESETS = {
    qiniu: {
      label: '七牛雲 Conatus 免費（每日 1 億 Token）',
      base: 'https://openai.qiniu.com/v1',
      model: 'qiniu/conatus-free',
      keyHint: 'https://www.qiniu.com/ai/model/qiniu/conatus-free → 登入實名 → 控制台建立 API Key（活動到 2027-01-31）'
    },
    modelscope: {
      label: 'ModelScope 魔搭免費推理（每日 2000 次）',
      base: 'https://api-inference.modelscope.cn/v1',
      model: 'ZhipuAI/GLM-4.7-Flash',
      keyHint: 'https://www.modelscope.cn/my/myaccesstoken（用「個人訪問令牌」當 API Key）'
    },
    gemini: {
      label: 'Gemini 免費層',
      base: 'https://generativelanguage.googleapis.com/v1beta/openai',
      model: 'gemini-2.5-flash-lite',
      keyHint: 'https://aistudio.google.com/apikey'
    },
    siliconflow: {
      label: '硅基流動（僅部分型號免費）',
      base: 'https://api.siliconflow.cn/v1',
      model: 'THUDM/GLM-Z1-9B-0414',
      keyHint: 'https://cloud.siliconflow.cn/account/ak'
    },
    groq: {
      label: 'Groq 免費層（澳門／部分地區被攔）',
      base: 'https://api.groq.com/openai/v1',
      model: 'openai/gpt-oss-20b',
      keyHint: 'https://console.groq.com/keys'
    },
    openrouter: {
      label: 'OpenRouter :free',
      base: 'https://openrouter.ai/api/v1',
      model: 'deepseek/deepseek-chat-v3.1:free',
      keyHint: 'https://openrouter.ai/keys'
    },
    llm7: {
      label: 'llm7（可免 key，額度很緊）',
      base: 'https://api.llm7.io/v1',
      model: 'default',
      keyHint: 'https://token.llm7.io/'
    },
    custom: {
      label: '自訂（OpenAI 兼容）',
      base: '',
      model: '',
      keyHint: ''
    }
  };

  var state = {
    cards: [],       // [{link,title,time,image}]  依時間新→舊
    bodies: {},      // {link: {h: html, a: ts}}
    sums: {},        // {link: {summary, points, tags, model, at}}
    llm: { provider: 'qiniu', base: '', model: '', key: '' },
    meta: { lastOk: 0, lastTry: 0 },
    ttlMin: 60,
    activeLink: '',
    syncing: false,
    openMonths: null,
    bodyToken: 0,
    sumToken: 0
  };

  /* ---------------- 小工具 ---------------- */
  function $(id) { return document.getElementById(id); }
  function pad(n) { return n < 10 ? '0' + n : '' + n; }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function absUrl(u) {
    if (!u) return '';
    try { return new URL(u, BASE).href; } catch (e) { return u; }
  }

  function cardTime(c) {
    var m = /(\d{4})-(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})/.exec(c.time || '');
    if (!m) return 0;
    return new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]).getTime();
  }

  function fmtClock(ts) {
    if (!ts) return '—';
    var d = new Date(ts);
    return pad(d.getHours()) + ':' + pad(d.getMinutes());
  }

  function fmtAgo(ts) {
    if (!ts) return '—';
    var s = Math.max(0, Math.floor((Date.now() - ts) / 1000));
    if (s < 60) return '剛剛';
    if (s < 3600) return Math.floor(s / 60) + ' 分鐘前';
    if (s < 86400) return Math.floor(s / 3600) + ' 小時前';
    return Math.floor(s / 86400) + ' 天前';
  }

  function isMobile() { return window.innerWidth <= 900; }

  /* ---------------- 儲存 ---------------- */
  function readJSON(key, dflt) {
    try {
      var raw = localStorage.getItem(key);
      if (!raw) return dflt;
      return JSON.parse(raw);
    } catch (e) { return dflt; }
  }

  function writeJSON(key, val) {
    try {
      localStorage.setItem(key, JSON.stringify(val));
      return true;
    } catch (e) {
      return false;   // 配額不足由呼叫端處理
    }
  }

  function loadState() {
    var cards = readJSON(LS.cards, []);
    if (!Array.isArray(cards)) cards = [];
    state.cards = cards;
    var bodies = readJSON(LS.bodies, {});
    state.bodies = (bodies && typeof bodies === 'object') ? bodies : {};
    state.meta = readJSON(LS.meta, { lastOk: 0, lastTry: 0 }) || { lastOk: 0, lastTry: 0 };
    var ttl = parseInt(localStorage.getItem(LS.ttl) || '', 10);
    state.ttlMin = (ttl === 0 || ttl === 30 || ttl === 60) ? ttl : 60;

    var sums = readJSON(LS.sums, {});
    state.sums = (sums && typeof sums === 'object') ? sums : {};

    var llm = readJSON(LS.llm, null);
    if (llm && typeof llm === 'object') {
      state.llm = {
        provider: LLM_PRESETS[llm.provider] ? llm.provider : 'custom',
        base: llm.base || '',
        model: llm.model || '',
        key: llm.key || ''
      };
    }
  }

  function saveSums() {
    var json = JSON.stringify(state.sums);
    if (json.length <= 400000) {
      if (writeJSON(LS.sums, state.sums)) return;
    }
    var keys = Object.keys(state.sums).sort(function (a, b) {
      return (state.sums[a].at || 0) - (state.sums[b].at || 0);
    });
    while (keys.length && json.length > 300000) {
      delete state.sums[keys.shift()];
      json = JSON.stringify(state.sums);
    }
    writeJSON(LS.sums, state.sums);
  }

  function saveLlm() {
    writeJSON(LS.llm, state.llm);
  }

  function saveCards() {
    if (state.cards.length > MAX_CARDS) state.cards.length = MAX_CARDS;
    if (!writeJSON(LS.cards, state.cards)) {
      // 極端情況：只保留最近 300 篇
      state.cards = state.cards.slice(0, 300);
      writeJSON(LS.cards, state.cards);
    }
  }

  function saveBodies() {
    var json = JSON.stringify(state.bodies);
    if (json.length <= MAX_BODY_CHARS) {
      if (writeJSON(LS.bodies, state.bodies)) return;
    }
    // 超額：按時間由舊到新丟棄正文，直到寫得進去
    var keys = Object.keys(state.bodies).sort(function (a, b) {
      return (state.bodies[a].a || 0) - (state.bodies[b].a || 0);
    });
    while (keys.length && json.length > MAX_BODY_CHARS * 0.75) {
      var k = keys.shift();
      delete state.bodies[k];
      json = JSON.stringify(state.bodies);
    }
    writeJSON(LS.bodies, state.bodies);
  }

  /* ---------------- 取數（經讀取器取原站 HTML） ---------------- */
  function readerFetch(url, opts) {
    opts = opts || {};
    var timeout = opts.timeout || LIST_TIMEOUT;
    var ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, timeout);
    var headers = { 'x-respond-with': 'html' };
    if (opts.noCache) headers['x-no-cache'] = 'true';

    return fetch(READER + url, {
      method: 'GET',
      headers: headers,
      cache: 'no-store',
      signal: ctrl ? ctrl.signal : undefined
    }).then(function (res) {
      clearTimeout(timer);
      if (!res.ok) {
        var err = new Error('HTTP ' + res.status);
        err.status = res.status;
        throw err;
      }
      return res.text();
    }, function (e) {
      clearTimeout(timer);
      throw e;
    });
  }

  /* ---------------- 解析：清單 ---------------- */
  function parseList(html) {
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var out = [];
    var nodes = doc.querySelectorAll('.channel-large-card');
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      var a = el.querySelector('a.channel-large-card-link');
      if (!a) continue;
      var href = a.getAttribute('href');
      if (!href) continue;

      var img = el.querySelector('img.channel-large-card-image');
      var src = img ? (img.getAttribute('src') || img.getAttribute('data-src') || '') : '';

      var h2 = el.querySelector('.channel-large-card-copy h2');
      var tm = el.querySelector('.channel-large-card-copy time');

      out.push({
        link: absUrl(href),
        image: absUrl(src),
        title: h2 ? h2.textContent.replace(/\s+/g, ' ').trim() : '',
        time: tm ? tm.textContent.replace(/\s+/g, ' ').trim() : ''
      });
    }
    return out;
  }

  function parseMaxPage(html) {
    var max = 1, m;
    var re = /col5_(\d+)\.html/g;
    while ((m = re.exec(html))) {
      var n = parseInt(m[1], 10);
      if (n > max) max = n;
    }
    return max;
  }

  /* ---------------- 解析：正文 ---------------- */
  function extractBody(html) {
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var body = doc.querySelector('.article-body');
    if (!body) return null;

    Array.prototype.forEach.call(body.querySelectorAll('script,style,noscript'), function (n) {
      n.parentNode.removeChild(n);
    });
    Array.prototype.forEach.call(body.querySelectorAll('img'), function (img) {
      var src = img.getAttribute('src') || img.getAttribute('data-src') || img.getAttribute('data-original');
      if (src) img.setAttribute('src', absUrl(src));
      img.setAttribute('loading', 'lazy');
      img.removeAttribute('width');
      img.removeAttribute('height');
      img.removeAttribute('mam');
      img.removeAttribute('url');
    });
    Array.prototype.forEach.call(body.querySelectorAll('a[href]'), function (a) {
      var h = a.getAttribute('href');
      if (h && h.indexOf('javascript:') !== 0) {
        a.setAttribute('href', absUrl(h));
        a.setAttribute('target', '_blank');
        a.setAttribute('rel', 'noopener noreferrer');
      }
    });
    return body.innerHTML.trim();
  }

  /* ---------------- 更新清單 ---------------- */
  function pageUrl(n) {
    return n <= 1 ? LIST_URL : (BASE + '/col5_' + n + '.html');
  }

  function mergeCards(fresh) {
    if (!fresh.length) return 0;
    var known = {};
    for (var i = 0; i < state.cards.length; i++) known[state.cards[i].link] = 1;

    var added = [];
    for (var j = 0; j < fresh.length; j++) {
      if (known[fresh[j].link]) continue;
      known[fresh[j].link] = 1;
      added.push(fresh[j]);
    }
    if (!added.length) return 0;

    state.cards = added.concat(state.cards);
    state.cards.sort(function (a, b) { return cardTime(b) - cardTime(a); });
    return added.length;
  }

  function setStatus(text, cls, busy) {
    var el = $('syncState');
    if (!el) return;
    el.className = 'st' + (cls ? ' ' + cls : '');
    el.innerHTML = (busy ? '<span class="pulse"></span>' : '') + escapeHtml(text);
  }

  function sync(force) {
    if (state.syncing) return Promise.resolve(false);

    var age = Date.now() - (state.meta.lastOk || 0);
    var ttlMs = state.ttlMin * 60 * 1000;
    if (!force && state.meta.lastOk && ttlMs > 0 && age < ttlMs) {
      setStatus('本地快取 · 更新於 ' + fmtClock(state.meta.lastOk) + '（' + fmtAgo(state.meta.lastOk) + '）', '', false);
      return Promise.resolve(false);
    }

    state.syncing = true;
    var btn = $('refreshBtn');
    if (btn) btn.disabled = true;
    setStatus('正在更新最新消息…', 'busy', true);

    var page = 1;
    var addedTotal = 0;

    function step() {
      if (page > MAX_PAGES) return Promise.resolve();
      var url = pageUrl(page);
      return readerFetch(url, { noCache: true, timeout: LIST_TIMEOUT }).then(function (html) {
        var cards = parseList(html);
        if (!cards.length) return;

        var knownOnPage = 0;
        for (var i = 0; i < cards.length; i++) {
          for (var j = 0; j < state.cards.length; j++) {
            if (state.cards[j].link === cards[i].link) { knownOnPage++; break; }
          }
        }
        // 只在「本頁全是沒見過的」時才繼續翻頁，避免重複抓舊聞
        addedTotal += mergeCards(cards);

        if (knownOnPage > 0) return;                 // 已接上既有資料
        var maxPage = parseMaxPage(html);
        if (page >= maxPage) return;
        page++;
        return sleep(PAGE_GAP_MS).then(step);
      });
    }

    state.meta.lastTry = Date.now();

    return step().then(function () {
      state.meta.lastOk = Date.now();
      writeJSON(LS.meta, state.meta);
      saveCards();
      renderList();
      setStatus('已更新 · ' + fmtClock(state.meta.lastOk) + '（' + state.cards.length + ' 篇）', '', false);
      return true;
    }).catch(function (e) {
      writeJSON(LS.meta, state.meta);
      var msg = (e && e.status === 429)
        ? '更新過於頻繁，稍後會自動重試'
        : (e && e.name === 'AbortError' ? '更新逾時' : '暫時取不到最新消息');
      var tail = state.meta.lastOk
        ? ' · 顯示 ' + fmtClock(state.meta.lastOk) + ' 的資料'
        : '';
      setStatus(msg + tail, 'warn', false);
      if (!state.cards.length) showContentError('目前取不到新聞列表（' + msg + '）。請檢查網絡後重試。');
      return false;
    }).then(function (r) {
      state.syncing = false;
      if (btn) btn.disabled = false;
      return r;
    });
  }

  /* ---------------- 清單渲染 ---------------- */
  function groupByMonth() {
    var groups = [];
    var index = {};
    for (var i = 0; i < state.cards.length; i++) {
      var c = state.cards[i];
      var m = /(\d{4})-(\d{1,2})/.exec(c.time || '');
      var key = m ? (m[1] + '-' + pad(+m[2])) : 'unknown';
      var label = m ? (m[1] + '年' + (+m[2]) + '月') : '未知日期';
      if (!index[key]) {
        index[key] = { key: key, label: label, items: [] };
        groups.push(index[key]);
      }
      index[key].items.push(c);
    }
    return groups;
  }

  function rememberOpenMonths() {
    var els = document.querySelectorAll('#listBox .month-group.open');
    if (!els.length) return;
    state.openMonths = Array.prototype.map.call(els, function (e) { return e.dataset.month; });
  }

  function renderList() {
    var box = $('listBox');
    if (!box) return;
    if (!state.cards.length) { box.innerHTML = ''; return; }

    if (!state.openMonths) {
      var d = new Date();
      state.openMonths = [d.getFullYear() + '-' + pad(d.getMonth() + 1)];
    }

    var groups = groupByMonth();
    var hasCurrent = false;
    for (var k = 0; k < groups.length; k++) {
      if (state.openMonths.indexOf(groups[k].key) !== -1) { hasCurrent = true; break; }
    }
    var html = [];
    for (var g = 0; g < groups.length; g++) {
      var grp = groups[g];
      var open = hasCurrent ? (state.openMonths.indexOf(grp.key) !== -1) : (g === 0);
      html.push('<div class="month-group' + (open ? ' open' : '') + '" data-month="' + grp.key + '">');
      html.push('  <div class="month-header"><span class="left"><span>' + escapeHtml(grp.label) +
        '</span><span class="count">' + grp.items.length + '</span></span><span class="arrow">▶</span></div>');
      html.push('  <div class="month-body">');
      for (var i = 0; i < grp.items.length; i++) {
        var c = grp.items[i];
        var act = (c.link === state.activeLink) ? ' active' : '';
        html.push('    <div class="card' + act + '" data-link="' + escapeHtml(c.link) + '">');
        html.push('      <img src="' + escapeHtml(c.image) + '" alt="" loading="lazy"' +
          (c.image ? '' : ' style="visibility:hidden"') + '>');
        html.push('      <div><div class="card-title">' + escapeHtml(c.title) + '</div>' +
          '<div class="card-time">' + escapeHtml(c.time) + '</div></div>');
        html.push('    </div>');
      }
      html.push('  </div></div>');
    }
    box.innerHTML = html.join('');
  }

  /* ---------------- 正文顯示 ---------------- */
  function findCard(link) {
    for (var i = 0; i < state.cards.length; i++) {
      if (state.cards[i].link === link) return state.cards[i];
    }
    return null;
  }

  function footerHtml(link) {
    var f = '<div class="article-footer">';
    f += '<p class="article-source">原文網址：<a href="' + escapeHtml(link) +
      '" target="_blank" rel="noopener noreferrer">' + escapeHtml(link) + '</a></p>';
    f += '<div class="article-disclaimer">' +
      '<p>本內容僅供個人非營利閱讀、技術研究與教學參考使用，版權歸原著作權人所有。' +
      '使用者應遵守相關著作權法規，未經授權不得轉載、散布、修改或商用。</p><br>' +
      '<p>This content is for personal non-profit reading, technical research and educational reference only. ' +
      'All copyrights belong to the original copyright holders. Users shall comply with relevant copyright laws and regulations. ' +
      'Reproduction, distribution, modification or commercial use without authorization is prohibited.</p><br>' +
      '<p>Este conteúdo destina-se apenas à leitura pessoal sem fins lucrativos, investigação técnica e referência educacional. ' +
      'Todos os direitos de autor pertencem aos respetivos titulares. O utilizador deve cumprir as leis e regulamentos de direitos de autor aplicáveis. ' +
      'É proibida a reprodução, distribuição, alteração ou utilização comercial sem autorização.</p>' +
      '</div></div>';
    return f;
  }

  function renderArticleShell(card, bodyHtml) {
    var content = $('content');
    var header = '<h1 class="article-title">' + escapeHtml(card.title) + '</h1>' +
      '<div class="article-meta">' +
        '<span class="article-time">' + escapeHtml(card.time) + '</span>' +
        '<button id="aiSummaryBtn" class="ai-btn" type="button" data-ai="' + escapeHtml(card.link) + '">✦ AI 摘要</button>' +
      '</div>' +
      '<div id="sumBox"></div>';
    content.innerHTML = header + bodyHtml + footerHtml(card.link);
  }

  function showContentError(msg, retryLink) {
    var content = $('content');
    var html = '<div class="act-error">' + escapeHtml(msg);
    if (retryLink) {
      html += '<br><button data-retry="' + escapeHtml(retryLink) + '">重試</button>';
    }
    html += '</div>';
    if (retryLink) {
      html += footerHtml(retryLink);
    }
    content.innerHTML = html;
  }

  function markActive(link) {
    var cards = document.querySelectorAll('#listBox .card');
    for (var i = 0; i < cards.length; i++) {
      cards[i].classList.toggle('active', cards[i].getAttribute('data-link') === link);
    }
  }

  function scrollContentTop() {
    if (isMobile()) {
      var content = $('content');
      var top = content.getBoundingClientRect().top + window.pageYOffset;
      window.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
    } else {
      $('content').scrollTop = 0;
    }
  }

  function openArticle(link) {
    var card = findCard(link);
    if (!card) return;

    state.activeLink = link;
    state.openMonths = null;
    rememberOpenMonths();
    markActive(link);

    if (isMobile() && $('sidebar').classList.contains('sheet-open')) closeSheet();
    scrollContentTop();

    if (state.bodies[link]) {
      renderArticleShell(card, '<div class="article-body">' + state.bodies[link].h + '</div>');
      paintSummary(link);
      updateGoTop();
      return;
    }

    var token = ++state.bodyToken;
    renderArticleShell(card, '<div class="act-loading"><span class="spin"></span>正在載入正文…</div>');

    readerFetch(link, { timeout: ARTICLE_TIMEOUT }).then(function (html) {
      if (token !== state.bodyToken) return;
      var body = extractBody(html);
      if (!body) throw new Error('no-body');
      state.bodies[link] = { h: body, a: Date.now() };
      saveBodies();
      renderArticleShell(card, '<div class="article-body">' + body + '</div>');
      paintSummary(link);
      updateGoTop();
    }).catch(function (e) {
      if (token !== state.bodyToken) return;
      var msg = (e && e.status === 429)
        ? '讀取太頻繁，稍等一會再試。'
        : '這篇正文暫時取不到（可能是網絡或來源站限制）。';
      showContentError(msg, link);
      updateGoTop();
    });
  }

  /* ---------------- AI 摘要（免費 OpenAI 兼容服務，key 只存本機） ---------------- */
  var SUMMARY_SYSTEM = '你是澳門日報的新聞編輯助手。請用繁體中文（澳門用語）提煉這篇新聞，' +
    '只輸出一個 JSON 物件，不要任何解釋或 Markdown 標記，格式為：' +
    '{"summary":"核心摘要，100 字內，客觀陳述事實",' +
    '"points":["關鍵重點1","關鍵重點2","關鍵重點3"],"tags":["分類標籤","地區或機構"]}' +
    '。要點每條 25 字內；標籤 3 至 5 個，每個 2 至 6 字。不要編造原文沒有的數字或人物。';

  function llmBase() { return (state.llm.base || '').replace(/\/+$/, ''); }
  function llmReady() { return !!llmBase() && (!!state.llm.key || state.llm.provider === 'llm7'); }

  function articlePlainText(limit) {
    var body = document.querySelector('#content .article-body');
    var title = document.querySelector('#content .article-title');
    if (!body) return '';
    var txt = (body.innerText || body.textContent || '').replace(/[ \t]+/g, ' ');
    txt = txt.replace(/\n{3,}/g, '\n\n').trim();
    var head = title ? title.textContent.trim() + '\n' : '';
    return (head + txt).slice(0, limit || 6000);
  }

  function parseModelJson(text) {
    if (!text) return null;
    var t = String(text).trim().replace(/^```(?:json)?/i, '').replace(/```$/, '').trim();
    try { return JSON.parse(t); } catch (e) {}
    var m = t.match(/\{[\s\S]*\}/);
    if (!m) return null;
    try { return JSON.parse(m[0]); } catch (e) { return null; }
  }

  function normalizeSummary(data) {
    if (!data || typeof data !== 'object') return null;
    var summary = String(data.summary || '').trim();
    if (!summary) return null;
    var points = (data.points || []).map(function (p) { return String(p).trim(); })
      .filter(Boolean).slice(0, 4);
    var tags = (data.tags || []).map(function (t) { return String(t).trim().replace(/^#+/, ''); })
      .filter(Boolean).slice(0, 6);
    return { summary: summary.slice(0, 220), points: points, tags: tags };
  }

  function providerLabel() {
    var p = LLM_PRESETS[state.llm.provider];
    return (p && p.label) ? p.label : '這個服務';
  }

  function retryDelayFrom(body, headerValue) {
    var head = parseFloat(String(headerValue || '').trim());
    if (!isNaN(head) && head > 0) return Math.round(head);
    var m = /retry in\s*([\d.]+)\s*s/i.exec(body || '') ||
      /try again in\s*([\d.]+)\s*s/i.exec(body || '') ||
      /after\s*([\d.]+)\s*s(?:ec|econd)/i.exec(body || '');
    if (m) {
      var sec = parseFloat(m[1]);
      if (!isNaN(sec) && sec > 0) return Math.round(sec);
    }
    var mm = /wait\s*([\d.]+)\s*min/i.exec(body || '');
    if (mm) {
      var mins = parseFloat(mm[1]);
      if (!isNaN(mins) && mins > 0) return Math.round(mins * 60);
    }
    return 0;
  }

  function fmtWait(sec) {
    if (!sec) return '';
    if (sec < 90) return Math.round(sec) + ' 秒';
    if (sec < 5400) return Math.round(sec / 60) + ' 分鐘';
    return Math.round(sec / 3600) + ' 小時';
  }

  function errorTextFor(status, raw, retryAfter) {
    var body = String(raw || '');
    var who = providerLabel();
    if (/api[\s_-]?key[\s\S]{0,30}(invalid|not valid|required|missing)|(invalid|valid|no|pass)[\s\S]{0,12}api[\s_-]?key|incorrect api key|unauthenticated|invalid authentication/i.test(body)) {
      return 'API Key 無效或已停用（' + status + '），可按「⚙ 改設定」重填 Key';
    }
    if (/location is not supported|not available in your (country|region)|unsupported_country|failed_precondition/i.test(body)) {
      return who + ' 在此地區不可用（' + status + '），可按「⚙ 改設定」改用七牛 Conatus 或 ModelScope';
    }
    if (status === 429 || /quota|rate limit|too many requests|exceeded/i.test(body)) {
      var daily = /per day|daily|rpd|requests per day|今天|每日/i.test(body);
      var minute = /per minute|rpm|per min\b/i.test(body);
      var scope = daily ? '今日免費額度' : (minute ? '每分鐘頻率' : '免費額度或頻率');
      var tail = retryAfter
        ? '，約 ' + fmtWait(retryAfter) + '後可再試'
        : '，稍後再試';
      return who + ' ' + scope + '到上限（' + status + '）' + tail +
        (retryAfter > 120 || !retryAfter ? '；急用的話按「⚙ 改設定」換另一個平台' : '');
    }
    if (status === 401 || status === 403) return 'API Key 無效或沒有權限（' + status + '）';
    if (/model[\s\S]{0,30}(not found|not exist|does not exist|is not supported|no longer available|invalid|unsupported)/i.test(body)) {
      return '模型「' + (state.llm.model || '') + '」不存在或已下架（' + status + '），按「⚙ 改設定」→「測試連線」自動挑一個';
    }
    if (status === 400) return '請求被拒（400），模型名稱可能不對，可按「⚙」再測試連線';
    if (status === 404) return '找不到接口（404），檢查 API 位址是否包含 /v1';
    return 'AI 服務回應錯誤（' + status + '）' + (body ? '：' + body.slice(0, 120) : '');
  }

  function chatCompletion(messages, opts) {
    opts = opts || {};
    var base = llmBase();
    if (!base) return Promise.reject(new Error('尚未設定 API 位址。'));

    var headers = { 'Content-Type': 'application/json' };
    if (state.llm.key) headers.Authorization = 'Bearer ' + state.llm.key;

    var payload = {
      model: state.llm.model || 'default',
      messages: messages,
      temperature: 0.3,
      max_tokens: opts.maxTokens || 600
    };

    var ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, opts.timeout || 45000);

    return fetch(base + '/chat/completions', {
      method: 'POST',
      headers: headers,
      body: JSON.stringify(payload),
      signal: ctrl ? ctrl.signal : undefined
    }).then(function (res) {
      clearTimeout(timer);
      return res.text().then(function (raw) {
        if (!res.ok) {
          var wait = retryDelayFrom(raw, res.headers.get('retry-after'));
          var err = new Error(errorTextFor(res.status, raw, wait));
          err.status = res.status;
          err.retryAfter = wait;
          throw err;
        }
        var data = null;
        try { data = JSON.parse(raw); } catch (e) {}
        var msg = data && data.choices && data.choices[0] && data.choices[0].message;
        return (msg && msg.content) || '';
      });
    }, function (e) {
      clearTimeout(timer);
      if (e && e.name === 'AbortError') throw new Error('生成逾時，請重試。');
      throw new Error('連不上 AI 服務：可能是 Key 不對、平台擋了瀏覽器直連（CORS），或地區／網絡不通。' +
        '先按「⚙ 改設定」→「測試連線」確認，或換七牛 Conatus／ModelScope。');
    });
  }

  function paintSummary(link) {
    var box = $('sumBox');
    if (!box) return;
    var s = state.sums[link];
    if (!s) { box.innerHTML = ''; return; }

    var h = '<div class="article-summary">';
    h += '<div class="as-head"><span class="as-badge">✦ AI 摘要</span>';
    if (s.model) h += '<span class="as-model">' + escapeHtml(s.model) + '</span>';
    h += '<button class="as-regen" type="button" data-ai-regen="' + escapeHtml(link) + '">重新生成</button></div>';
    if (s.summary) h += '<p class="as-text">' + escapeHtml(s.summary) + '</p>';
    if (s.points && s.points.length) {
      h += '<ul class="as-points">';
      for (var i = 0; i < s.points.length; i++) h += '<li>' + escapeHtml(s.points[i]) + '</li>';
      h += '</ul>';
    }
    if (s.tags && s.tags.length) {
      h += '<div class="as-tags">';
      for (var j = 0; j < s.tags.length; j++) h += '<span>#' + escapeHtml(s.tags[j]) + '</span>';
      h += '</div>';
    }
    h += '</div>';
    box.innerHTML = h;
  }

  function setSumBox(html) {
    var box = $('sumBox');
    if (box) box.innerHTML = html;
  }

  function runSummary(link, force, auto) {
    var card = findCard(link);
    if (!card) return;

    if (state.sums[link] && !force) { paintSummary(link); return; }

    if (!llmReady()) {
      setSumBox('<div class="as-note">要先設定一個免費平台的 API Key 才能生成摘要。<br>' +
        '<button class="as-open-cfg" type="button">⚙ 打開 AI 設定</button></div>');
      return;
    }

    var text = articlePlainText();
    if (!text) { setSumBox('<div class="as-error">這篇正文還沒載入，稍後再試。</div>'); return; }

    var token = ++state.sumToken;
    setSumBox('<div class="as-loading"><span class="spin"></span>AI 正在讀這篇…</div>');

    chatCompletion([
      { role: 'system', content: SUMMARY_SYSTEM },
      { role: 'user', content: text }
    ]).then(function (content) {
      if (token !== state.sumToken) return;
      var parsed = normalizeSummary(parseModelJson(content));
      if (!parsed) {
        var raw = String(content || '').trim();
        if (!raw) throw new Error('模型沒有回內容');
        parsed = { summary: raw.slice(0, 220), points: [], tags: [] };
      }
      parsed.model = state.llm.model || '';
      parsed.at = Date.now();
      state.sums[link] = parsed;
      saveSums();
      paintSummary(link);
    }).catch(function (e) {
      if (token !== state.sumToken) return;
      // 429 且平台告知短時間可再試：等夠時間自動重試一次，不必自己按
      var wait = (e && e.status === 429 && e.retryAfter) ? e.retryAfter : 0;
      if (wait > 0 && wait <= 60 && !auto) {
        setSumBox('<div class="as-loading"><span class="spin"></span>平台忙（429），約 ' + wait + ' 秒後自動重試…</div>');
        setTimeout(function () {
          if (state.activeLink === link) runSummary(link, true);
        }, (wait + 1) * 1000);
        return;
      }
      setSumBox('<div class="as-error">' + escapeHtml(e && e.message ? e.message : '生成失敗') +
        ' <button class="as-retry" type="button" data-ai-retry="' + escapeHtml(link) + '">重試</button>' +
        ' <button class="as-open-cfg" type="button">⚙ 改設定</button></div>');
    });
  }

  /* ---------------- AI 設定面板 ---------------- */
  function fillSettings() {
    var p = state.llm.provider;
    var preset = LLM_PRESETS[p] || LLM_PRESETS.custom;
    $('llmProvider').value = LLM_PRESETS[p] ? p : 'custom';
    $('llmBase').value = state.llm.base || preset.base || '';
    $('llmModel').value = state.llm.model || preset.model || '';
    $('llmKey').value = state.llm.key || '';
    var out = $('llmTestOut');
    out.className = 'llm-out';
    out.textContent = '';
  }

  function openSettings(note) {
    if (!$('llmModal')) return;
    fillSettings();
    if ($('llmKey')) $('llmKey').type = 'password';
    if ($('llmKeyEye')) $('llmKeyEye').textContent = '顯示';
    $('llmNote').textContent = note || '';
    $('llmModal').classList.add('visible');
  }
  function closeSettings() {
    if ($('llmModal')) $('llmModal').classList.remove('visible');
  }

  function applyPreset(name) {
    var preset = LLM_PRESETS[name];
    if (!preset) return;
    $('llmBase').value = preset.base || '';
    $('llmModel').value = preset.model || '';
    var out = $('llmTestOut');
    out.className = 'llm-out';
    out.textContent = preset.keyHint ? '可在此申請 key：' + preset.keyHint : '';
  }

  function pickModel(ids) {
    var free = ids.filter(function (id) { return /(:free|conatus-free)$/i.test(id); });
    var pool = free.length ? free : ids.filter(function (id) {
      return /(flash|mini|lite|7b|8b|qwen|glm|gpt-oss)/i.test(id);
    });
    if (!pool.length) pool = ids;
    // 摘要這種短任務：優先挑每日額度較寬的免費／lite／小模型
    var pref = pool.filter(function (id) { return /conatus-free$/i.test(id); })[0] ||
      pool.filter(function (id) { return /lite/i.test(id); })[0] ||
      pool.filter(function (id) { return /flash/i.test(id); })[0] ||
      pool.filter(function (id) { return /glm|qwen|gpt-oss|mini/i.test(id); })[0] ||
      pool[0];
    return pref || '';
  }

  /* 真的發一個 1 token 的請求，才驗得出 key／模型／CORS 是否都通 */
  function probeChat(base, key, model) {
    var headers = { 'Content-Type': 'application/json' };
    if (key) headers.Authorization = 'Bearer ' + key;
    var ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, 25000);
    return fetch(base + '/chat/completions', {
      method: 'POST',
      headers: headers,
      body: JSON.stringify({
        model: model,
        messages: [{ role: 'user', content: 'ping' }],
        max_tokens: 1,
        temperature: 0
      }),
      signal: ctrl ? ctrl.signal : undefined
    }).then(function (res) {
      clearTimeout(timer);
      return res.text().then(function (raw) {
        if (!res.ok) {
          var wait = retryDelayFrom(raw, res.headers.get('retry-after'));
          var err = new Error(errorTextFor(res.status, raw, wait));
          err.status = res.status;
          err.retryAfter = wait;
          throw err;
        }
        return true;
      });
    }, function (e) {
      clearTimeout(timer);
      if (e && e.name === 'AbortError') throw new Error('測試逾時（25 秒）');
      throw new Error('連不上（Key 不對、平台擋瀏覽器直連或網絡不通）');
    });
  }

  function testConnection() {
    var out = $('llmTestOut');
    var base = ($('llmBase').value || '').trim().replace(/\/+$/, '');
    var key = ($('llmKey').value || '').trim();
    var model = ($('llmModel').value || '').trim();
    if (!base) { out.className = 'llm-out err'; out.textContent = '先填 API 位址'; return; }

    out.className = 'llm-out busy';
    out.textContent = '測試中…';

    var picked = model;
    var count = 0;

    // 模型清單只是「順手拿」，8 秒不回來就跳過，不要拖住整個測試
    var mctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    var mtimer = setTimeout(function () { if (mctrl) mctrl.abort(); }, 8000);

    fetch(base + '/models', {
      headers: key ? { Authorization: 'Bearer ' + key } : {},
      signal: mctrl ? mctrl.signal : undefined
    })
      .then(function (r) { clearTimeout(mtimer); return r.ok ? r.json() : null; })
      .catch(function () { clearTimeout(mtimer); return null; })   // 有些平台 /models 要 key、不開放或很慢，取不到不算失敗
      .then(function (d) {
        var ids = (d && d.data ? d.data : []).map(function (m) { return m.id || m.name; })
          .filter(Boolean);
        count = ids.length;
        if (ids.length) {
          picked = ids.indexOf(model) >= 0 ? model : pickModel(ids);
          if (picked && picked !== model) $('llmModel').value = picked;
        }
        if (!picked) throw new Error('先填模型名稱（或留空讓它自動挑）');
        return probeChat(base, key, picked);
      })
      .then(function () {
        out.className = 'llm-out ok';
        out.textContent = '連線成功：模型 ' + picked + ' 可用' +
          (count ? '（平台共 ' + count + ' 個模型）' : '') + '，已實際發過一次請求';
      })
      .catch(function (e) {
        out.className = 'llm-out err';
        out.textContent = '測試失敗：' + (e && e.message ? e.message : '未知錯誤');
      });
  }

  function saveSettings() {
    var box = $('sumBox');
    var hadProblem = !!(box && box.querySelector('.as-error, .as-note'));
    state.llm = {
      provider: $('llmProvider').value,
      base: ($('llmBase').value || '').trim(),
      model: ($('llmModel').value || '').trim(),
      key: ($('llmKey').value || '').trim()
    };
    saveLlm();
    closeSettings();
    if (state.activeLink && hadProblem && llmReady() && !state.sums[state.activeLink]) {
      runSummary(state.activeLink, false);
    } else if (state.activeLink) {
      paintSummary(state.activeLink);
    }
    setStatus(llmReady() ? 'AI 摘要已就緒（' + (state.llm.model || '預設模型') + '）'
      : 'AI 摘要未設定 key', '', false);
    setTimeout(function () {
      var meta = state.meta.lastOk;
      if (!state.syncing && meta) {
        setStatus('本地快取 · 更新於 ' + fmtClock(meta) + '（' + fmtAgo(meta) + '）', '', false);
      }
    }, 2600);
  }

  /* ---------------- Bottom Sheet ---------------- */
  function openSheet() {
    if (!isMobile()) return;
    $('sidebar').classList.add('sheet-open');
    $('sheetBackdrop').classList.add('visible');
    document.body.classList.add('sheet-active');
  }
  function closeSheet() {
    var s = $('sidebar'), b = $('sheetBackdrop');
    if (s) s.classList.remove('sheet-open');
    if (b) b.classList.remove('visible');
    document.body.classList.remove('sheet-active');
  }

  /* ---------------- GoTop ---------------- */
  function getScrollTop() {
    if (isMobile()) return window.pageYOffset || document.documentElement.scrollTop || 0;
    var c = $('content');
    return c ? c.scrollTop : 0;
  }
  function goTop() {
    if (isMobile()) window.scrollTo({ top: 0, behavior: 'smooth' });
    else $('content').scrollTo({ top: 0, behavior: 'smooth' });
  }
  function updateGoTop() {
    var btn = $('goTopBtn');
    if (!btn) return;
    btn.classList.toggle('visible', getScrollTop() > 200);
  }

  /* ---------------- 門禁 ---------------- */
  /* 頁面不含明文密碼：只在 site/auth.json 放 salt + PBKDF2 加鹽雜湊，
     使用者輸入後在瀏覽器用同樣參數派生一次再比對。
     改密碼：本機跑 python tools/make_auth.py（該工具不進 git）。 */
  function initGate() {
    var overlay = $('gateOverlay');
    if (!overlay) return;
    var TTL = 7 * 24 * 60 * 60 * 1000;
    var configPromise = null;

    function unlockedRecently() {
      try {
        var until = localStorage.getItem(LS.gate);
        return until && Date.now() < parseInt(until, 10);
      } catch (e) { return false; }
    }
    function unlock() {
      overlay.classList.add('hidden');
      document.documentElement.classList.remove('gate-locked');
      document.body.classList.remove('gate-locked');
    }

    function loadConfig() {
      if (!configPromise) {
        configPromise = fetch('auth.json', { cache: 'no-store' }).then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return r.json();
        }).then(function (cfg) {
          if (!cfg || !cfg.salt_b64 || !cfg.hash_b64) throw new Error('auth.json 格式不正確');
          return cfg;
        });
        configPromise.catch(function () { configPromise = null; });  // 允許稍後重試
      }
      return configPromise;
    }

    function b64ToBytes(b64) {
      var raw = atob(b64), out = new Uint8Array(raw.length);
      for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
      return out;
    }
    function bytesToB64(buf) {
      var bytes = new Uint8Array(buf), s = '';
      for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
      return btoa(s);
    }

    function verify(password, cfg) {
      if (!window.crypto || !window.crypto.subtle) {
        return Promise.reject(new Error('此環境不支援加密驗證，請改用 HTTPS 或 localhost 開啟。'));
      }
      return crypto.subtle.importKey(
        'raw', new TextEncoder().encode(password), 'PBKDF2', false, ['deriveBits']
      ).then(function (key) {
        return crypto.subtle.deriveBits({
          name: 'PBKDF2',
          salt: b64ToBytes(cfg.salt_b64),
          iterations: cfg.iterations || 310000,
          hash: 'SHA-256'
        }, key, 256);
      }).then(function (bits) {
        return bytesToB64(bits) === cfg.hash_b64;
      });
    }

    function submit() {
      var input = $('gateInput'), err = $('gateError'), btn = $('gateBtn');
      if (!input || !btn) return;
      var pw = input.value;
      if (!pw) { if (err) err.textContent = '請輸入密碼'; return; }

      btn.disabled = true;
      if (err) err.textContent = '';

      loadConfig().then(function (cfg) {
        return verify(pw, cfg);
      }).then(function (ok) {
        if (!ok) {
          if (err) err.textContent = '密碼不正確，請重試。';
          input.value = '';
          input.focus();
          return;
        }
        try { localStorage.setItem(LS.gate, String(Date.now() + TTL)); } catch (e) {}
        unlock();
      }).catch(function (e) {
        if (err) err.textContent = (e && e.message) ? e.message : '驗證失敗，請重試。';
      }).then(function () {
        btn.disabled = false;
      });
    }

    $('gateBtn').addEventListener('click', submit);

    if (unlockedRecently()) {
      unlock();
    } else {
      document.documentElement.classList.add('gate-locked');
      document.body.classList.add('gate-locked');
      var input = $('gateInput');
      if (input) {
        input.addEventListener('keydown', function (e) { if (e.key === 'Enter') submit(); });
        setTimeout(function () { input.focus(); }, 100);
      }
      loadConfig().catch(function () {});   // 預熱，失敗不影響畫面
    }
  }

  /* ---------------- PWA ---------------- */
  function initPWA() {
    var deferredPrompt = null;
    window.addEventListener('beforeinstallprompt', function (e) {
      e.preventDefault();
      deferredPrompt = e;
      var btn = $('installBtn');
      if (btn) btn.classList.add('show');
    });
    $('installBtn').addEventListener('click', function () {
      if (!deferredPrompt) return;
      deferredPrompt.prompt();
      deferredPrompt.userChoice.then(function () {
        deferredPrompt = null;
        $('installBtn').classList.remove('show');
      });
    });
    window.addEventListener('appinstalled', function () {
      $('installBtn').classList.remove('show');
      deferredPrompt = null;
    });
    if ('serviceWorker' in navigator) {
      window.addEventListener('load', function () {
        navigator.serviceWorker.register('sw.js').catch(function (e) {
          console.log('SW registration failed:', e);
        });
      });
    }
  }

  /* ---------------- 初始化 ---------------- */
  function seedFromSnapshot() {
    if (state.cards.length) return Promise.resolve();
    return fetch('snapshot.json', { cache: 'no-cache' }).then(function (r) {
      if (!r.ok) return;
      return r.json();
    }).then(function (data) {
      if (!data || !Array.isArray(data.cards)) return;
      state.cards = data.cards;
      if (data.bodies && typeof data.bodies === 'object') {
        state.bodies = Object.assign({}, data.bodies, state.bodies);
      }
      state.cards.sort(function (a, b) { return cardTime(b) - cardTime(a); });
      saveCards();
      saveBodies();
      renderList();
    }).catch(function () { /* 快照不存在或失敗，忽略 */ });
  }

  function bindUI() {
    document.addEventListener('click', function (e) {
      var card = e.target.closest ? e.target.closest('.card') : null;
      if (card && card.getAttribute('data-link')) {
        openArticle(card.getAttribute('data-link'));
        return;
      }
      var mh = e.target.closest ? e.target.closest('.month-header') : null;
      if (mh) {
        mh.parentElement.classList.toggle('open');
        rememberOpenMonths();
        return;
      }
      var retry = e.target.closest ? e.target.closest('[data-retry]') : null;
      if (retry) {
        var link = retry.getAttribute('data-retry');
        delete state.bodies[link];
        openArticle(link);
        return;
      }

      /* --- AI 摘要相關按鈕 --- */
      var aiBtn = e.target.closest ? e.target.closest('[data-ai]') : null;
      if (aiBtn) { runSummary(aiBtn.getAttribute('data-ai'), false); return; }

      var regen = e.target.closest ? e.target.closest('[data-ai-regen]') : null;
      if (regen) { runSummary(regen.getAttribute('data-ai-regen'), true); return; }

      var aiRetry = e.target.closest ? e.target.closest('[data-ai-retry]') : null;
      if (aiRetry) { runSummary(aiRetry.getAttribute('data-ai-retry'), true); return; }

      if (e.target.closest && e.target.closest('.as-open-cfg')) { openSettings(''); return; }
    });

    $('menuBtn').addEventListener('click', openSheet);
    $('sheetClose').addEventListener('click', closeSheet);
    $('sheetBackdrop').addEventListener('click', closeSheet);
    $('goTopBtn').addEventListener('click', goTop);

    $('refreshBtn').addEventListener('click', function () {
      sync(true).then(function () { updateGoTop(); });
    });

    /* --- AI 設定面板 --- */
    if ($('aiCfgBtn')) {
      $('aiCfgBtn').addEventListener('click', function () { openSettings(''); });
      $('llmProvider').addEventListener('change', function () {
        applyPreset($('llmProvider').value);
      });
      $('llmTest').addEventListener('click', testConnection);
      $('llmSave').addEventListener('click', saveSettings);
      $('llmCancel').addEventListener('click', closeSettings);
      if ($('llmKeyEye')) {
        $('llmKeyEye').addEventListener('click', function () {
          var input = $('llmKey');
          var show = input.type === 'password';
          input.type = show ? 'text' : 'password';
          $('llmKeyEye').textContent = show ? '隱藏' : '顯示';
        });
      }
      $('llmModal').addEventListener('click', function (ev) {
        if (ev.target === $('llmModal')) closeSettings();
      });
    }

    var sel = $('ttlSel');
    sel.value = String(state.ttlMin);
    sel.addEventListener('change', function () {
      state.ttlMin = parseInt(sel.value, 10) || 0;
      try { localStorage.setItem(LS.ttl, String(state.ttlMin)); } catch (e) {}
      if (state.ttlMin > 0) sync(false);
      else setStatus('已關閉自動更新' + (state.meta.lastOk ? ' · 上次 ' + fmtClock(state.meta.lastOk) : ''), '', false);
    });

    window.addEventListener('resize', function () {
      if (!isMobile()) closeSheet();
      updateGoTop();
    });
    window.addEventListener('scroll', updateGoTop, { passive: true });
    var c = $('content');
    if (c) c.addEventListener('scroll', updateGoTop, { passive: true });

    // 從背景切回前台且快取過期時，自動補一次
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState !== 'visible') return;
      if (state.ttlMin <= 0) return;
      var age = Date.now() - (state.meta.lastOk || 0);
      if (age > state.ttlMin * 60000) sync(false);
    });
  }

  function boot() {
    initGate();
    loadState();
    initPWA();
    bindUI();

    if (state.cards.length) {
      renderList();
      setStatus('本地快取 · 更新於 ' + fmtClock(state.meta.lastOk) + '（' + fmtAgo(state.meta.lastOk) + '）', '', false);
    } else {
      setStatus('首次載入…', 'busy', true);
    }

    seedFromSnapshot().then(function () {
      if (!state.cards.length) setStatus('正在取回新聞…', 'busy', true);
      return sync(false);
    }).then(function (updated) {
      if (!updated && state.cards.length && !state.meta.lastOk) {
        setStatus('已載入內建快照（' + state.cards.length + ' 篇）', 'warn', false);
      }
      if (state.cards.length && !state.activeLink) {
        // 桌面寬度預設顯示第一篇，與舊版一致
        openArticle(state.cards[0].link);
      }
      updateGoTop();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
