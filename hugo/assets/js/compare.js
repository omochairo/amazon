// hugo/assets/js/compare.js
// #588 比較モード: 一覧カードに「比較」トグルを付与し、選択中アイテムを
// localStorage で永続化、/compare/ ページで横並び比較表をクライアントレンダリング。
//
// 公開: window.OmochaCompare = { add, remove, clear, list, count, MAX }
// 自動マウント: DOMContentLoaded で
//   1. mountToggles()  — .product-card / .feature-item にチェックボタンを inject
//   2. mountFloatingBar() — 選択中があれば画面下に固定バー表示
//   3. hydrateComparePage() — pathname が /compare/ の場合に table を描画
//
// 仕様: 最大 4 件 / 比較は 2 件以上から / localStorage 不可環境 (Safari Private 等)
//       でも sessionStorage に fallback / どちらも不可ならインメモリで動作。
(function (global) {
  var KEY = "omcha:compare:asins";
  var MAX = 4;
  var MIN_TO_COMPARE = 2;

  // ------- storage (graceful fallback) -------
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
      return raw ? JSON.parse(raw) : [];
    } catch (e) {
      return memStore ? memStore.slice() : [];
    }
  }
  function _write(arr) {
    memStore = arr.slice();
    try {
      var s = JSON.stringify(arr);
      try { localStorage.setItem(KEY, s); } catch (e) { sessionStorage.setItem(KEY, s); }
    } catch (e) { /* private mode etc — memStore only */ }
  }

  function list() { return _read(); }
  function count() { return _read().length; }
  function has(asin) { return _read().indexOf(asin) !== -1; }
  function add(asin) {
    if (!asin) return false;
    var arr = _read();
    if (arr.indexOf(asin) !== -1) return false;
    if (arr.length >= MAX) return false;
    arr.push(asin);
    _write(arr);
    return true;
  }
  function remove(asin) {
    var arr = _read();
    var i = arr.indexOf(asin);
    if (i === -1) return false;
    arr.splice(i, 1);
    _write(arr);
    return true;
  }
  function clear() { _write([]); }

  // ------- selection toggle UI on list cards -------
  function _extractAsin(el) {
    if (el.dataset && el.dataset.asin) return el.dataset.asin.toUpperCase();
    // product-card は href="/products/<asin>/" を持つ
    var href = el.getAttribute && el.getAttribute("href");
    if (href) {
      var m = href.match(/\/products\/([a-z0-9]+)\/?/i);
      if (m) return m[1].toUpperCase();
    }
    return null;
  }

  function _makeToggle(asin) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "compare-toggle";
    btn.setAttribute("data-asin", asin);
    btn.setAttribute("aria-label", "比較リストに追加");
    btn.setAttribute("aria-pressed", String(has(asin)));
    btn.innerHTML = '<span class="compare-toggle-check" aria-hidden="true">' +
                    (has(asin) ? "✓" : "+") + "</span>" +
                    '<span class="compare-toggle-text">比較</span>';
    btn.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      var picked = has(asin);
      if (picked) {
        remove(asin);
      } else {
        if (!add(asin)) {
          _flashLimit(btn);
          _flashBarLimit();
          return;
        }
      }
      _syncAllToggles();
      _renderBar();
    });
    return btn;
  }

  function _flashLimit(btn) {
    btn.classList.add("compare-toggle--limit");
    setTimeout(function () { btn.classList.remove("compare-toggle--limit"); }, 800);
  }

  // 上限到達時、既に表示されている浮動バーのカウント文言を一時的に
  // 「最大N件までです」に切り替えて理由を伝える。連打で退避元を
  // 上書きしないよう、退避 HTML とタイマーはバー生成時点の値を使い回す。
  var _limitTimer = null;
  var _limitOriginalHtml = null;
  function _flashBarLimit() {
    var bar = document.getElementById("compare-floating-bar");
    if (!bar) return;
    var countEl = bar.querySelector(".compare-floating-bar-count");
    if (!countEl) return;
    if (_limitTimer) {
      clearTimeout(_limitTimer);
    } else {
      _limitOriginalHtml = countEl.innerHTML;
    }
    countEl.textContent = "最大" + MAX + "件までです";
    countEl.classList.add("compare-floating-bar-count--limit");
    _limitTimer = setTimeout(function () {
      countEl.innerHTML = _limitOriginalHtml;
      countEl.classList.remove("compare-floating-bar-count--limit");
      _limitTimer = null;
      _limitOriginalHtml = null;
    }, 1500);
  }

  function _syncAllToggles() {
    var nodes = document.querySelectorAll(".compare-toggle");
    for (var i = 0; i < nodes.length; i++) {
      var btn = nodes[i];
      var asin = btn.getAttribute("data-asin");
      var on = has(asin);
      btn.setAttribute("aria-pressed", String(on));
      btn.classList.toggle("is-selected", on);
      var mark = btn.querySelector(".compare-toggle-check");
      if (mark) mark.textContent = on ? "✓" : "+";
    }
  }

  function mountToggles(root) {
    root = root || document;
    var selectors = [".product-card", ".feature-item", ".ranking-item"];
    var seen = {};
    for (var s = 0; s < selectors.length; s++) {
      var nodes = root.querySelectorAll(selectors[s]);
      for (var i = 0; i < nodes.length; i++) {
        var card = nodes[i];
        if (card.querySelector(":scope > .compare-toggle")) continue;
        var asin = _extractAsin(card);
        if (!asin) continue;
        if (seen[asin]) continue;
        seen[asin] = true;
        var btn = _makeToggle(asin);
        // 先頭に挿入 (画像/タイトルより前) → カードヘッダ右上に absolute 配置
        if (card.firstChild) card.insertBefore(btn, card.firstChild);
        else card.appendChild(btn);
      }
    }
  }

  // ------- floating action bar -------
  function _renderBar() {
    var bar = document.getElementById("compare-floating-bar");
    // バーの中身を作り直すたびに退避中の限度表示状態を破棄する。
    // 残したままだと、退避元の HTML が古い (既に detach された) ものになる。
    if (_limitTimer) {
      clearTimeout(_limitTimer);
      _limitTimer = null;
      _limitOriginalHtml = null;
    }
    var n = count();
    if (n === 0) {
      if (bar) bar.remove();
      return;
    }
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "compare-floating-bar";
      bar.className = "compare-floating-bar";
      bar.setAttribute("role", "region");
      bar.setAttribute("aria-label", "比較リスト");
      document.body.appendChild(bar);
    }
    var canCompare = n >= MIN_TO_COMPARE;
    var asins = list();
    var url = "/compare/?asins=" + encodeURIComponent(asins.join(","));
    var hintText = !canCompare ? ' <span class="compare-floating-bar-hint">あと1件追加で比較</span>' : '';
    bar.innerHTML =
      '<div class="compare-floating-bar-inner">' +
      '  <div class="compare-floating-bar-count">' +
      '    🆚 比較中 <strong>' + n + '</strong> / ' + MAX + hintText +
      '  </div>' +
      '  <button type="button" class="compare-floating-bar-clear" aria-label="比較リストをすべて解除">解除</button>' +
      '  <a class="compare-floating-bar-cta' + (canCompare ? "" : " is-disabled") + '"' +
            (canCompare ? ' href="' + url + '"' : ' aria-disabled="true"') +
        '>比較する →</a>' +
      "</div>";
    var clearBtn = bar.querySelector(".compare-floating-bar-clear");
    clearBtn.addEventListener("click", function () {
      clear();
      _syncAllToggles();
      _renderBar();
    });
  }

  function mountFloatingBar() { _renderBar(); }

  // ------- /compare/ page hydration -------
  function _readUrlAsins() {
    var params = new URLSearchParams(global.location.search || "");
    var raw = params.get("asins") || "";
    return raw
      .split(",")
      .map(function (s) { return s.trim().toUpperCase(); })
      // 書籍の ASIN は ISBN-10 由来 (数字 9 桁 + 数字/X) で B0 始まりではない (#9781)。
      // カード側 (/products/<asin>/ からの抽出) と同じく英数字 10 桁なら通す。
      .filter(function (s) { return /^[A-Z0-9]{10}$/.test(s); })
      .slice(0, MAX);
  }

  // index.json 由来の文字列を innerHTML に入れる前に通す (#9781)。
  // utils/product-card.js の escapeAttr / escapeText と同じ規則。
  function _escapeAttr(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/"/g, "&quot;")
      .replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }
  function _escapeText(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function _scoreTierClass(s) {
    if (s >= 90) return "score-gold";
    if (s >= 75) return "score-silver";
    return "score-bronze";
  }

  function _formatPrice(n) {
    if (!n) return "—";
    return "¥" + Number(n).toLocaleString("ja-JP");
  }

  function _minPrice(item) {
    var ps = [item.price_amazon, item.price_rakuten, item.price_yahoo];
    var min = 0;
    for (var i = 0; i < ps.length; i++) {
      var v = Number(ps[i] || 0);
      if (v > 0 && (min === 0 || v < min)) min = v;
    }
    return min;
  }

  // index.json は age_range が空文字のことが多い。product_card.html と同じ規則で
  // age_min_months から「Nヶ月〜 / N歳〜 / N.5歳〜」を組み立てる。
  function _formatAge(item) {
    var range = (item.age_range || "").trim();
    if (range) return range;
    // 不明は null で来る (#9186)。Number(null) は 0 になるので先に弾く
    if (item.age_min_months === null || item.age_min_months === undefined || item.age_min_months === "") return "—";
    var m = Number(item.age_min_months);
    if (isNaN(m)) return "—";
    if (m <= 0) return "0歳〜";
    if (m >= 216) return "大人向け"; // 18 歳以上 (#9186)
    if (m < 12) return m + "ヶ月〜";
    var years = Math.floor(m / 12);
    var rem = m % 12;
    if (rem === 0) return years + "歳〜";
    if (rem === 6) return years + ".5歳〜";
    return (m / 12).toFixed(1) + "歳〜";
  }

  // #9781: 狭い列で切れないよう、<wbr> の位置でだけ 2 段に折り返す (score_minichart.html と同じ)
  var AXIS_LABEL_WRAP = { "長く遊べる": "長く<wbr>遊べる" };

  function _axisBar(label, icon, value) {
    if (!value && value !== 0) return "";
    var pct = Math.round((value / 5) * 100);
    return '<div class="score-minichart-row" data-axis="' + label + '">' +
           '  <span class="score-minichart-label">' + icon + " " + (AXIS_LABEL_WRAP[label] || label) + "</span>" +
           '  <span class="score-minichart-bar" role="meter" aria-valuemin="0" aria-valuemax="5" aria-valuenow="' + value.toFixed(1) + '">' +
           '    <span class="score-minichart-bar-fill" style="width: ' + pct + '%"></span>' +
           "  </span>" +
           '  <span class="score-minichart-value">' + value.toFixed(1) + "</span>" +
           "</div>";
  }

  function _renderCompareTable(items) {
    if (!items.length) {
      return '<p class="compare-empty">比較する商品が選択されていません。商品一覧から「比較」ボタンで追加してください。</p>';
    }
    var rows = [];
    rows.push('<tr class="compare-row compare-row--image"><th scope="row">画像</th>');
    items.forEach(function (it) {
      rows.push('<td><a href="' + _escapeAttr(it.permalink) + '">' +
                (it.image ? '<img src="' + _escapeAttr(it.image) + '" alt="' + _escapeAttr(it.product_name || it.title || "") + '" loading="lazy">' : "🧸") +
                "</a></td>");
    });
    rows.push("</tr>");

    rows.push('<tr class="compare-row compare-row--name"><th scope="row">商品名</th>');
    items.forEach(function (it) {
      rows.push('<td><a class="compare-name-link" href="' + _escapeAttr(it.permalink) + '">' +
                (it.brand ? '<span class="compare-brand">' + _escapeText(it.brand) + "</span>" : "") +
                _escapeText(it.product_name || it.title || "") + "</a>" +
                '<button type="button" class="compare-remove" data-asin="' + _escapeAttr(it.asin || "") + '" aria-label="この商品を比較から外す">×</button></td>');
    });
    rows.push("</tr>");

    rows.push('<tr class="compare-row compare-row--score"><th scope="row">知育スコア</th>');
    items.forEach(function (it) {
      var s = Number(it.ivs_score_100 || 0);
      if (!s) {
        rows.push('<td><span class="compare-score-empty">—</span></td>');
        return;
      }
      rows.push('<td><span class="compare-score-badge ' + _scoreTierClass(s) + '">🏆 ' +
                "<strong>" + s + "</strong><span class=\"compare-score-suffix\">/100</span></span></td>");
    });
    rows.push("</tr>");

    rows.push('<tr class="compare-row compare-row--axes"><th scope="row">スコア内訳</th>');
    items.forEach(function (it) {
      var ax = it.ivs_axes || {};
      if (!Object.keys(ax).length) { // 点を付けない品 (紙の絵本など。navi-brain#291)
        rows.push('<td><span class="compare-score-empty">—</span></td>');
        return;
      }
      var html = "";
      html += _axisBar("知育", "📚", Number(ax.education || 0));
      html += _axisBar("長く遊べる", "🧸", Number(ax.longevity || 0));
      html += _axisBar("コスパ", "💴", Number(ax.cost_performance || 0));
      html += _axisBar("安全性", "🛡️", Number(ax.safety || 0));
      rows.push('<td><div class="score-minichart compare-axes">' + html + "</div></td>");
    });
    rows.push("</tr>");

    rows.push('<tr class="compare-row compare-row--price"><th scope="row">最安値</th>');
    items.forEach(function (it) {
      rows.push("<td>" + _formatPrice(_minPrice(it)) + "</td>");
    });
    rows.push("</tr>");

    rows.push('<tr class="compare-row compare-row--age"><th scope="row">対象年齢</th>');
    items.forEach(function (it) {
      rows.push("<td>" + _escapeText(_formatAge(it)) + "</td>");
    });
    rows.push("</tr>");

    rows.push('<tr class="compare-row compare-row--cta"><th scope="row">詳細</th>');
    items.forEach(function (it) {
      rows.push('<td><a class="compare-cta" href="' + _escapeAttr(it.permalink) + '">📝 詳しく読む →</a></td>');
    });
    rows.push("</tr>");

    var cols = items.length;
    return '<div class="compare-table-wrap"><table class="compare-table" data-cols="' + cols + '"><tbody>' +
           rows.join("") + "</tbody></table></div>";
  }

  // /index.json の Promise キャッシュ (favorites.js の _fetchIndexRows と同様)。
  // 失敗時は reject して呼び出し元の .catch (エラー表示) に処理を委譲する
  // (キャッシュ導入前の挙動を維持。次回呼び出しで再試行できるようキャッシュも捨てる)。
  var _indexPromise = null;
  function _fetchIndex() {
    if (_indexPromise) return _indexPromise;
    _indexPromise = fetch("/index.json", { credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .catch(function (err) { _indexPromise = null; throw err; });
    return _indexPromise;
  }

  function hydrateComparePage() {
    var root = document.getElementById("compare-root");
    if (!root) return;
    // #588 follow-up: 共有 URL の全件削除後は ?asins= を空のまま残す (下の
    // 削除ハンドラ参照)。ここで「asins パラメータ自体が無い (素の /compare/
    // 直接アクセス)」と「?asins= はあるが 0 件 (全部削除済み)」を区別しないと、
    // 後者をリロードしたときに localStorage の無関係なリストが復元されてしまう。
    var hasAsinsParam = new URLSearchParams(global.location.search || "").has("asins");
    var asins = _readUrlAsins();
    if (!asins.length && !hasAsinsParam) {
      // URL に asins パラメータ自体が無い → localStorage から復元
      asins = _read();
      if (asins.length && global.history && global.history.replaceState) {
        var u = global.location.pathname + "?asins=" + encodeURIComponent(asins.join(","));
        global.history.replaceState(null, "", u);
      }
    }
    if (!asins.length) {
      root.innerHTML = _renderCompareTable([]);
      return;
    }
    root.innerHTML = '<p class="compare-loading">読み込み中...</p>';
    // /index.json から該当 ASIN のメタを引く (キャッシュして削除の度の再フェッチを防ぐ)
    _fetchIndex()
      .then(function (index) {
        var byAsin = {};
        for (var i = 0; i < index.length; i++) {
          var entry = index[i];
          var m = (entry.permalink || "").match(/\/products\/([a-z0-9]+)\/?/i);
          if (m) {
            var k = m[1].toUpperCase();
            entry.asin = k;
            byAsin[k] = entry;
          }
        }
        var ordered = [];
        for (var j = 0; j < asins.length; j++) {
          if (byAsin[asins[j]]) ordered.push(byAsin[asins[j]]);
        }
        root.innerHTML = _renderCompareTable(ordered);
        // remove buttons
        var rms = root.querySelectorAll(".compare-remove");
        for (var k = 0; k < rms.length; k++) {
          rms[k].addEventListener("click", function (e) {
            var a = e.currentTarget.getAttribute("data-asin");
            if (!a) return;
            // #588 follow-up: 共有 URL (?asins=A,B) で開いたページは localStorage の
            // 保存済みリストと無関係な ASIN 集合を表示していることがある。ここで
            // list()/remove() (= localStorage 側) から rest を作ると、閲覧者自身の
            // 保存済みリスト (無関係、または空) で URL の残り ASIN が丸ごと上書き
            // されてしまっていた。今表示中の asins から直接減らす。
            // 保存済みリストにも入っている ASIN なら、そちらも合わせて外して整合させる。
            if (has(a)) remove(a);
            asins = asins.filter(function (x) { return x !== a; });
            // 0件になっても "?asins=" 自体は残す (空値でも key は残す)。
            // 消して pathname 単体に戻すと、この後リロードされたときに
            // hydrateComparePage() が「パラメータ自体が無い」と区別できず、
            // 閲覧者自身の (無関係な) 保存済みリストが復元されてしまう。
            var u = global.location.pathname + "?asins=" + encodeURIComponent(asins.join(","));
            if (global.history && global.history.replaceState) {
              global.history.replaceState(null, "", u);
            }
            if (asins.length === 0) {
              // #588 follow-up: hydrateComparePage() をそのまま呼び直すと
              // _readUrlAsins() が空配列を返し「復元」分岐と誤認しかねないため、
              // ここは呼ばず直接空表示にする (URL 自体は上で ?asins= のまま残す)。
              root.innerHTML = _renderCompareTable([]);
            } else {
              hydrateComparePage();
            }
            _syncAllToggles();
            _renderBar();
          });
        }
      })
      .catch(function () {
        root.innerHTML = '<p class="compare-error">比較データの読み込みに失敗しました。時間を置いてお試しください。</p>';
      });
  }

  // ------- expose + auto-mount -------
  global.OmochaCompare = {
    MAX: MAX,
    MIN_TO_COMPARE: MIN_TO_COMPARE,
    add: add, remove: remove, clear: clear, list: list, count: count, has: has,
    mountToggles: mountToggles,
    mountFloatingBar: mountFloatingBar,
    hydrateComparePage: hydrateComparePage,
  };

  function onReady(fn) {
    if (document.readyState !== "loading") fn();
    else document.addEventListener("DOMContentLoaded", fn);
  }
  onReady(function () {
    mountToggles();
    mountFloatingBar();
    if (global.location && /\/compare\/?$/.test(global.location.pathname)) {
      hydrateComparePage();
    }
  });
})(window);
