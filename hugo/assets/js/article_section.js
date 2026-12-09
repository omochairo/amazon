/* navi-brain#165 R0: 記事のセクション (H2) への到達と、購入クリックの直前のセクションを GA4 へ送る。
 *
 * 記事の中盤まで読まれているか (到達率) と、どのセクションで購入が押されたかを見て、
 * 記事の構成の手直し (R1 / R3) の比重を決めるための計測。表示は何も変えない。
 *
 *   - article_section_view : 本文 (.post-single .post-content) の H2 が、画面内に
 *                            連続 2 秒とどまった。1 ページ 1 セクション 1 回だけ。
 *                            slot = "h2:NN" (NN = 本文中の H2 の通し番号。見出しの文言は送らない)
 *   - article_click_section: アフィリエイトのリンクが押された。slot = "h2:NN|<CTA の slot>"
 *                            (NN = 押されたリンクの位置より上にある最後の H2。最初の H2 より
 *                            上なら 00。画面下に固定の購入バーは、その時の画面の下端の位置になる)
 *
 * 内訳は slot 1 つに載せる (nav_click.js と同じ理由: GA4 Data API は未登録のカスタム
 * ディメンションを指定するとリクエスト全体が 400 になる。登録済みは slot / network / asin)。
 * 購入クリックそのもの (affiliate_click) は affiliate_click.js が数え、ここでは変えない。
 * 対象のリンクと CTA の slot の決め方は affiliate_click.js の networkOf / slotOf と同じ。
 *
 * 「連続 2 秒」: 画面から外れたら取り消す。タブが隠れている間は数えない (戻ったら数え直す)。
 * 番号は 2 桁のゼロ埋め (100 個以上なら桁が増える)。
 * gtag が無い (広告ブロッカー等) 場合は黙って何もしない。例外は外に出さない。遷移は止めない。
 */
(function () {
  'use strict';

  if (window.__omochaArticleSection) return;
  window.__omochaArticleSection = true;

  var DWELL_MS = 2000;
  var SLOT_MAX = 100;
  var H2_SELECTOR = '.post-single .post-content h2';

  /* affiliate_click.js の NETWORKS と同じ */
  var AFFILIATE_HOSTS = [
    'amazon.co.jp', 'amzn.to', 'amzn.asia',
    'rakuten.co.jp', 'hb.afl.rakuten.co.jp',
    'shopping.yahoo.co.jp', 'ck.jp.ap.valuecommerce.com', 'paypaymall.yahoo.co.jp'
  ];

  /* affiliate_click.js の SLOT_BY_CLASS と同じ */
  var SLOT_BY_CLASS = [
    ['m-sticky-buy', 'sticky'],
    ['buy-box-primary', 'buy-box'],
    ['competitor-cta', 'competitor'],
    ['price-card-cta', 'price-card'],
    ['price-search-fallback', 'price-search-fallback'],
    ['feature-cta-external', 'list-card'],
    ['ranking-cta-external', 'ranking'],
    ['review-cta', 'review'],
    ['baby-registry-cta', 'baby-registry']
  ];

  function send(name, slot) {
    if (typeof window.gtag !== 'function') return;
    try {
      window.gtag('event', name, { slot: String(slot).slice(0, SLOT_MAX) });
    } catch (e) {
      /* 計測の失敗で読む・買うを妨げない */
    }
  }

  function pad(n) {
    var s = String(n);
    return s.length < 2 ? '0' + s : s;
  }

  function isAffiliate(href) {
    var host;
    try {
      host = new URL(href, window.location.href).hostname;
    } catch (e) {
      return false;
    }
    for (var i = 0; i < AFFILIATE_HOSTS.length; i++) {
      var h = AFFILIATE_HOSTS[i];
      if (host === h || host.slice(-(h.length + 1)) === '.' + h) return true;
    }
    return false;
  }

  function slotOf(a) {
    var el = a;
    while (el && el !== document.body) {
      var slot = el.getAttribute && el.getAttribute('data-cta-slot');
      if (slot) return slot;
      el = el.parentElement;
    }
    var cls = a.className || '';
    if (typeof cls !== 'string') cls = '';
    for (var i = 0; i < SLOT_BY_CLASS.length; i++) {
      if (cls.indexOf(SLOT_BY_CLASS[i][0]) !== -1) return SLOT_BY_CLASS[i][1];
    }
    if (a.closest && a.closest('.sources-list')) return 'source';
    return 'body';
  }

  function topOf(el) {
    try {
      var r = el.getBoundingClientRect();
      return r && typeof r.top === 'number' ? r.top : null;
    } catch (e) {
      return null;
    }
  }

  var headings = [];

  function isHidden() {
    return document.visibilityState === 'hidden';
  }

  /* ---- 到達 (article_section_view) ---- */

  function start(h) {
    if (h.sent || h.timer || !h.inView || isHidden()) return;
    h.timer = setTimeout(function () {
      h.timer = null;
      if (h.sent || !h.inView || isHidden()) return;
      h.sent = true;
      if (h.io) h.io.unobserve(h.el);
      send('article_section_view', 'h2:' + pad(h.no));
    }, DWELL_MS);
  }

  function cancel(h) {
    if (h.timer) {
      clearTimeout(h.timer);
      h.timer = null;
    }
  }

  function observe() {
    if (typeof IntersectionObserver !== 'function') return;
    var io;
    try {
      io = new IntersectionObserver(function (entries) {
        for (var i = 0; i < entries.length; i++) {
          var h = entries[i].target.__omochaArticleH2;
          if (!h) continue;
          h.inView = !!entries[i].isIntersecting;
          if (h.inView) start(h); else cancel(h);
        }
      }, { threshold: 0 });
    } catch (e) {
      return;
    }
    for (var i = 0; i < headings.length; i++) {
      headings[i].io = io;
      io.observe(headings[i].el);
    }
    document.addEventListener('visibilitychange', function () {
      for (var j = 0; j < headings.length; j++) {
        if (isHidden()) cancel(headings[j]); else start(headings[j]);
      }
    });
  }

  /* ---- 購入クリックの直前のセクション (article_click_section) ---- */

  function sectionAt(y) {
    var no = 0;
    if (y === null) return no;
    for (var i = 0; i < headings.length; i++) {
      var t = topOf(headings[i].el);
      if (t === null || t > y) break;
      no = headings[i].no;
    }
    return no;
  }

  function onClick(ev) {
    try {
      if (typeof window.gtag !== 'function') return;
      var t = ev.target;
      var a = t && t.closest ? t.closest('a[href]') : null;
      if (!a) return;
      if (!isAffiliate(a.getAttribute('href') || '')) return;
      send('article_click_section', 'h2:' + pad(sectionAt(topOf(a))) + '|' + slotOf(a));
    } catch (e) {
      /* 何があっても遷移は止めない */
    }
  }

  function init() {
    if (!document.querySelectorAll) return;
    var list = document.querySelectorAll(H2_SELECTOR);
    if (!list || !list.length) return;
    for (var i = 0; i < list.length; i++) {
      var h = { el: list[i], no: i + 1, sent: false, inView: false, timer: null, io: null };
      list[i].__omochaArticleH2 = h;
      headings.push(h);
    }
    document.addEventListener('click', onClick, true);
    observe();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
