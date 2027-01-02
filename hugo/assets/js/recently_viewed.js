// hugo/assets/js/recently_viewed.js
// #1367 最近見た商品: 商品ページ訪問時に自動で localStorage 記録 (最大 12 件)、
// ホーム下部 + 商品ページ脇に carousel として表示。
//
// 公開: window.OmochaRecent = { push, list, clear, render }
// 自動:
//   1. 商品ページ (/products/<asin>/) を開いたら _autoPush で記録
//   2. .recently-viewed-mount (hidden) があれば render
//
// 仕様:
// - 最大 12 件、重複 ASIN は viewed_at 更新で先頭へ
// - 自分自身は除外
// - 404 ページは記録しない。記録済みならその商品を消す (カードから再び 404 へ行くのを防ぐ)
// - localStorage 不可なら sessionStorage / memory fallback
(function (global) {
  var KEY = "omcha:recent:v1";
  var MAX = 12;
  var NOT_FOUND_TITLE = "404 Page not found"; // Hugo の 404 ページの <title> の先頭
  var memStore = null;

  function _read() {
    try {
      // (localStorage || sessionStorage) は localStorage オブジェクト自体への
      // アクセスが例外を投げない限り常に localStorage 側になる (setItem が失敗する
      // 環境でも参照自体は成功することが多い)。そのため _write() が sessionStorage
      // に書いた内容がここで一切読めていなかった。両方を明示的に試す。
      var raw = null;
      try { raw = localStorage.getItem(KEY); } catch (e) { raw = null; }
      if (raw == null) {
        try { raw = sessionStorage.getItem(KEY); } catch (e) { /* ignore */ }
      }
      if (raw == null && memStore != null) return memStore.slice();
      var arr = raw ? JSON.parse(raw) : [];
      // 保存の中身が想定外の形 (null など) でも止まらないように、使える分だけにする
      return Array.isArray(arr) ? arr.filter(function (r) { return r && typeof r.asin === "string" && r.asin; }) : [];
    } catch (e) {
      return memStore ? memStore.slice() : [];
    }
  }
  function _write(arr) {
    memStore = arr.slice();
    try {
      var s = JSON.stringify(arr);
      try { localStorage.setItem(KEY, s); } catch (e) { sessionStorage.setItem(KEY, s); }
    } catch (e) { /* memory only */ }
  }

  function list() { return _read(); }
  function clear() { _write([]); }

  function remove(asin) {
    if (!asin) return false;
    var arr = _read();
    var next = arr.filter(function (r) { return r.asin !== asin; });
    if (next.length === arr.length) return false;
    _write(next);
    return true;
  }

  function push(record) {
    if (!record || !record.asin) return false;
    var arr = _read();
    // remove existing same ASIN
    for (var i = arr.length - 1; i >= 0; i--) {
      if (arr[i].asin === record.asin) arr.splice(i, 1);
    }
    arr.unshift({
      asin: record.asin,
      title: record.title || null,
      image: record.image || null,
      score: record.score || null,
      min_price: record.min_price || null,
      url: record.url || ("/products/" + record.asin.toLowerCase() + "/"),
      viewed_at: new Date().toISOString()
    });
    if (arr.length > MAX) arr = arr.slice(0, MAX);
    _write(arr);
    return true;
  }

  function _currentAsin() {
    var m = global.location.pathname.match(/\/products\/([a-z0-9]+)\/?/i);
    return m ? m[1].toUpperCase() : null;
  }

  function _autoPushFromArticle() {
    var asin = _currentAsin();
    if (!asin) return;
    // メタデータを記事ページから extract
    var title = document.querySelector(".post-title");
    var image = document.querySelector(".post-content img, .cover img, article img");
    var meta = {
      asin: asin,
      // 商品名 (data-product-name) を優先。無ければ従来どおり H1 の文字
      title: title ? ((title.getAttribute("data-product-name") || title.textContent || "").trim()) : document.title,
      image: image ? image.getAttribute("src") : null,
      score: null,
      min_price: null,
      url: global.location.pathname
    };
    // 点は題の要素 (posts/single.html) から読む。ページ全体から探すと、関連商品のカードの点を拾う
    var s = title ? parseInt(title.getAttribute("data-ivs100"), 10) : 0;
    if (s > 0) meta.score = s;
    // min_price は元々ハードコードで null のままだったため、記事ページ経由で
    // 記録された「最近見た商品」には最安値ラベルが一切出なかった。
    // #mobile-sticky-cta (mobile_sticky_cta.html) が data-min-price に商品ページ
    // 共通の最安値を既に埋めているので、それを流用する (新規スクレイピング不要)。
    var stickyBar = document.getElementById("mobile-sticky-cta");
    if (stickyBar) {
      var mp = parseInt(stickyBar.getAttribute("data-min-price") || "0", 10);
      if (mp > 0) meta.min_price = mp;
    }
    push(meta);
  }

  // 404 ページも URL は /products/<asin>/ のままなので、URL だけでは商品ページと区別できない。
  // 目印は layouts/404.html の .not-found-page。
  function _isNotFoundPage() {
    return !!document.querySelector(".not-found-page");
  }

  // 以前の版が 404 ページから記録した分を消す。404 には .post-title が無く
  // document.title が題に入っているので、それで見分ける。
  function _purgeNotFound() {
    var arr = _read();
    var next = arr.filter(function (r) {
      return !(r && typeof r.title === "string" && r.title.indexOf(NOT_FOUND_TITLE) === 0);
    });
    if (next.length !== arr.length) _write(next);
  }

  // 記録した文字列を innerHTML に入れる前に通す (utils/product-card.js の escapeAttr と同じ規則)
  function _esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/"/g, "&quot;")
      .replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function _renderTo(mount) {
    var arr = _read();
    var current = _currentAsin();
    // 自分自身は除外
    if (current) arr = arr.filter(function (r) { return r.asin !== current; });
    if (arr.length === 0) {
      mount.setAttribute("hidden", "");
      return;
    }
    mount.removeAttribute("hidden");
    var grid = mount.querySelector(".recently-viewed-grid");
    if (!grid) return;
    grid.innerHTML = "";
    arr.forEach(function (r) {
      // item = card (<a>) + 個別削除 (×) ボタン。× は anchor の外側 sibling に置き
      // (anchor 内 button は HTML 不正・遷移する) absolute 配置で右上に重ねる。
      var item = document.createElement("div");
      item.className = "recently-viewed-item";
      item.setAttribute("data-asin", r.asin);

      var card = document.createElement("a");
      card.className = "recently-viewed-card";
      card.href = r.url || ("/products/" + r.asin.toLowerCase() + "/");
      var price = r.min_price ? ('<span class="recently-viewed-price">最安 ¥' + Number(r.min_price).toLocaleString() + '</span>') : "";
      var score = r.score ? ('<span class="recently-viewed-score">🏆 ' + r.score + '点</span>') : "";
      card.innerHTML =
        (r.image ? '<img class="recently-viewed-image" src="' + _esc(r.image) + '" alt="" loading="lazy" referrerpolicy="no-referrer">' : '<div class="recently-viewed-image-fallback">🧸</div>') +
        '<div class="recently-viewed-body">' +
        '<div class="recently-viewed-title">' + _esc(r.title || r.asin) + '</div>' +
        '<div class="recently-viewed-meta">' + score + price + '</div>' +
        '</div>';

      var del = document.createElement("button");
      del.type = "button";
      del.className = "recently-viewed-remove";
      del.setAttribute("aria-label", "最近見た商品から削除");
      del.setAttribute("data-asin", r.asin);
      del.textContent = "×";

      item.appendChild(card);
      item.appendChild(del);
      grid.appendChild(item);
    });

    // × クリックの delegated handler は mount ごとに 1 回だけ束ねる
    if (!mount._rvBound) {
      mount._rvBound = true;
      mount.addEventListener("click", function (ev) {
        var btn = ev.target.closest ? ev.target.closest(".recently-viewed-remove") : null;
        if (!btn) return;
        ev.preventDefault();
        ev.stopPropagation();
        var asin = btn.getAttribute("data-asin");
        if (remove(asin)) render(document);
      });
    }
  }

  function render(root) {
    root = root || document;
    var mounts = root.querySelectorAll(".recently-viewed-mount");
    for (var i = 0; i < mounts.length; i++) {
      _renderTo(mounts[i]);
    }
    // carousel_swipe.js (同居) の矢印 disabled 状態を再計算させる。
    // 件数変化や × 削除後に scrollWidth が変わるため resize を擬似発火。
    try { global.dispatchEvent(new Event("resize")); } catch (e) { /* noop */ }
  }

  function boot() {
    try {
      _purgeNotFound();
      // 商品ページなら自動 push (render 前に実行して当該 ASIN を先頭に)
      if (/^\/products\/[a-z0-9]+\/?$/i.test(global.location.pathname)) {
        if (_isNotFoundPage()) {
          remove(_currentAsin());
        } else {
          _autoPushFromArticle();
        }
      }
      render(document);
    } catch (e) { /* never break page */ }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  // 「戻る」で復元されたページは boot が走らないので、その間に見た商品をここで反映する
  if (global.addEventListener) global.addEventListener("pageshow", function (e) { if (e.persisted) render(document); });

  global.OmochaRecent = { push: push, list: list, clear: clear, remove: remove, render: render };
})(typeof window !== "undefined" ? window : this);
