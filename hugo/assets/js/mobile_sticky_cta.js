// hugo/assets/js/mobile_sticky_cta.js
// #1368 モバイル sticky CTA bar (epic #1365 Layer 2-①)
// 商品ページの画面下端に ♡ / 📊 / 🛒 最安値 の 3 ボタン bar を固定表示。
//
// 動作:
//   1. mount: #mobile-sticky-cta が存在し viewport ≤ 720px のとき表示
//   2. buy URL 抽出: 記事内 .buy-box の主ボタン (無ければ .price-card.is-cheapest
//      .price-card-cta) の href を 🛒 ボタンに反映 (見つからなければ partial の Amazon 直リンク)
//   3. ♡ / 📊 は OmochaFavorites / OmochaCompare と双方向同期
//   4. IntersectionObserver で footer / 関連商品セクションが見えたら hide
//   5. ヒーロー (記事冒頭) が見えている時は非表示、スクロールで本文に入ったら表示
(function (global) {
  function _byId(id) { return document.getElementById(id); }
  function _q(sel, root) { return (root || document).querySelector(sel); }

  // #3568 E8: 下メニュー4ボタンのタップ計測。has_off で「OFF%表示の有無で
  // 購入タップ率が変わるか」の自然コホート比較ができる (#2051 と同じ集計手順)。
  function _track(bar, action) {
    try {
      if (typeof global.gtag !== "function") return;
      global.gtag("event", "m_sticky_tap", {
        action: action,
        asin: bar.getAttribute("data-asin"),
        has_off: !!_q(".m-sticky-off", bar)
      });
    } catch (e) { /* analytics 失敗でボタン動作を止めない */ }
  }

  function _extractBuyUrl() {
    // 0. navi-brain#165: 記事の購入ボタンの箱 (.buy-box) の主ボタンを最優先する。
    //    行き先は build_post._resolve_buy_offer が「同一商品と確認できた最安」で選んで
    //    いる。.price-card.is-cheapest は未確認 (※確度低) の楽天/Yahoo を指すことがある。
    var primary = _q(".buy-box .buy-box-primary[href]");
    if (primary && primary.getAttribute("href") && !/^#/.test(primary.getAttribute("href"))) {
      return {
        url: primary.getAttribute("href"),
        label: primary.getAttribute("data-buy-site") || "",
        kind: primary.getAttribute("data-buy-kind") || "",
        price: parseInt(primary.getAttribute("data-buy-price") || "0", 10) || 0
      };
    }
    // 1. .price-card.is-cheapest の CTA
    var cheapest = _q(".price-card.is-cheapest .price-card-cta[href]");
    if (cheapest && cheapest.getAttribute("href") && !/^#/.test(cheapest.getAttribute("href"))) {
      return {
        url: cheapest.getAttribute("href"),
        label: (_q(".price-card.is-cheapest .price-card-label") || {}).textContent || ""
      };
    }
    // 2. fallback: 任意の amazon CTA
    var amazon = _q(".price-card-cta--amazon[href]");
    if (amazon && amazon.getAttribute("href") && !/^#/.test(amazon.getAttribute("href"))) {
      // 販売終了の商品では Amazon の検索リンク (/s?k=) しか無い。「最安」と書かない (#165)
      var isSearch = /amazon\.co\.jp\/s\?/.test(amazon.getAttribute("href"));
      return { url: amazon.getAttribute("href"), label: "Amazon", kind: isSearch ? "search" : "" };
    }
    return null;
  }

  function _buildMeta(bar) {
    var asin = bar.getAttribute("data-asin");
    var titleEl = _q(".post-title");
    // 商品名 (data-product-name) を優先。無ければ従来どおり H1 の文字
    var title = (titleEl && titleEl.getAttribute("data-product-name")) || (titleEl || {}).textContent || "";
    var img = _q(".post-content img, .cover img, article img");
    var image = img ? img.getAttribute("src") : null;
    // 点は題の要素 (posts/single.html) から読む。ページ全体から探すと、関連商品のカードの点を拾う
    var s = titleEl ? parseInt(titleEl.getAttribute("data-ivs100"), 10) : 0;
    var score = s > 0 ? s : null;
    var minPrice = parseInt(bar.getAttribute("data-min-price") || "0", 10);
    return {
      asin: asin,
      title: (title || "").trim(),
      image: image,
      score: score,
      min_price: minPrice || null,
      url: global.location.pathname
    };
  }

  function _syncFavState(bar) {
    var btn = _q(".m-sticky-fav", bar);
    if (!btn) return;
    var asin = bar.getAttribute("data-asin");
    var on = global.OmochaFavorites && global.OmochaFavorites.has(asin);
    btn.setAttribute("aria-pressed", String(!!on));
    btn.classList.toggle("is-on", !!on);
    var icon = btn.querySelector(".m-sticky-icon");
    if (icon) icon.textContent = on ? "♥" : "♡";
    var label = btn.querySelector(".m-sticky-label");
    if (label) label.textContent = on ? "保存済" : "気になる";
    btn.setAttribute("aria-label", on ? "お気に入りから外す" : "お気に入りに追加");
  }

  function _syncCompareState(bar) {
    var btn = _q(".m-sticky-compare", bar);
    if (!btn) return;
    var asin = bar.getAttribute("data-asin");
    var arr = (global.OmochaCompare && global.OmochaCompare.list()) || [];
    var on = arr.indexOf(asin) !== -1;
    btn.setAttribute("aria-pressed", String(!!on));
    btn.classList.toggle("is-on", !!on);
    var label = btn.querySelector(".m-sticky-label");
    if (label) label.textContent = on ? ("比較中 " + arr.length + "/4") : "比較";
    btn.setAttribute("aria-label", on ? "比較リストから外す" : "比較リストに追加");
  }

  function _wireFav(bar) {
    var btn = _q(".m-sticky-fav", bar);
    if (!btn) return;
    btn.addEventListener("click", function (e) {
      e.preventDefault();
      _track(bar, "fav");
      if (!global.OmochaFavorites) return;
      var asin = bar.getAttribute("data-asin");
      var meta = _buildMeta(bar);
      global.OmochaFavorites.toggle(asin, meta);
      _syncFavState(bar);
      // 既存カードの ♡ も同期 (favorites.js _syncAllToggles 相当)
      var nodes = document.querySelectorAll(".fav-toggle[data-asin='" + asin + "']");
      for (var i = 0; i < nodes.length; i++) {
        var on = global.OmochaFavorites.has(asin);
        nodes[i].classList.toggle("is-on", on);
        nodes[i].setAttribute("aria-pressed", String(on));
        nodes[i].setAttribute("aria-label", on ? "お気に入りから外す" : "お気に入りに追加");
        var ic = nodes[i].querySelector(".fav-toggle-icon");
        if (ic) ic.textContent = on ? "♥" : "♡";
      }
      // ヘッダバッジ
      var badge = _q("#menu .fav-menu-count");
      if (badge && global.OmochaFavorites) {
        var n = global.OmochaFavorites.count();
        badge.textContent = String(n);
        var link = _q("#menu .fav-menu-link");
        if (link) link.classList.toggle("has-items", n > 0);
      }
    });
  }

  function _wireCompare(bar) {
    var btn = _q(".m-sticky-compare", bar);
    if (!btn) return;
    btn.addEventListener("click", function (e) {
      e.preventDefault();
      _track(bar, "compare");
      if (!global.OmochaCompare) return;
      var asin = bar.getAttribute("data-asin");
      var arr = global.OmochaCompare.list();
      if (arr.indexOf(asin) !== -1) {
        global.OmochaCompare.remove(asin);
      } else {
        if (!global.OmochaCompare.add(asin)) {
          btn.classList.add("m-sticky-flash");
          setTimeout(function () { btn.classList.remove("m-sticky-flash"); }, 800);
          return;
        }
      }
      _syncCompareState(bar);
      // 既存 compare-toggle 同期
      var nodes = document.querySelectorAll(".compare-toggle[data-asin='" + asin + "']");
      var on = global.OmochaCompare.list().indexOf(asin) !== -1;
      for (var i = 0; i < nodes.length; i++) {
        nodes[i].classList.toggle("is-selected", on);
        nodes[i].setAttribute("aria-pressed", String(on));
        nodes[i].setAttribute("aria-label", on ? "比較リストから外す" : "比較リストに追加");
        var mark = nodes[i].querySelector(".compare-toggle-check");
        if (mark) mark.textContent = on ? "✓" : "+";
      }
    });
  }

  function _wireShare(bar) {
    var btn = _q(".m-sticky-share", bar);
    if (!btn) return;
    btn.addEventListener("click", function (e) {
      e.preventDefault();
      _track(bar, "share");
      var meta = _buildMeta(bar);
      var title = meta.title || document.title || "おもちゃいろ 比較ナビ";
      var url = global.location.origin + meta.url;
      var text = title + " — おもちゃいろ 比較ナビでスコア・最安値をチェック";

      // 1. Web Share API (mobile native) を優先
      if (navigator.share) {
        navigator.share({ title: title, text: text, url: url }).then(function () {
          _flashLabel(btn, "シェア済", "シェア");
        }).catch(function () { /* user cancelled, no-op */ });
        return;
      }

      // 2. fallback: clipboard コピー
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(url).then(function () {
          _flashLabel(btn, "URLコピー済", "シェア");
        }).catch(function () {
          _fallbackPrompt(url);
        });
        return;
      }

      // 3. 最終 fallback: prompt
      _fallbackPrompt(url);
    });
  }

  function _flashLabel(btn, msg, original) {
    var label = btn.querySelector(".m-sticky-label");
    if (!label) return;
    label.textContent = msg;
    btn.classList.add("is-flash");
    setTimeout(function () {
      label.textContent = original;
      btn.classList.remove("is-flash");
    }, 1600);
  }

  function _fallbackPrompt(url) {
    try { global.prompt("URL をコピーしてください:", url); }
    catch (e) { /* ignore */ }
  }

  function _wireBuy(bar) {
    var anchor = _q(".m-sticky-buy", bar);
    if (!anchor) return;
    anchor.addEventListener("click", function () { _track(bar, "buy"); });
    var info = _extractBuyUrl();
    // info が取れたら最安サイトの URL に上書き、なければ partial が埋めた
    // Amazon フォールバック URL をそのまま使う (preventDefault しない)。
    if (info && info.url) {
      anchor.setAttribute("href", info.url);
      anchor.setAttribute("target", "_blank");
      anchor.setAttribute("rel", "noopener nofollow sponsored");
      var price = parseInt(bar.getAttribute("data-min-price") || "0", 10);
      var suffix = " 最安";
      if (info.kind) {
        // .buy-box の主ボタン: 金額は front matter の最安 (未確認の価格も含む) ではなく
        // 主ボタンの金額に合わせる。最安でない行き先 (商品ページ / 検索) は金額を出さない。
        price = info.kind === "cheapest" ? info.price : 0;
        suffix = info.kind === "cheapest" ? " 最安" : (info.kind === "search" ? "で検索" : "で見る");
        var priceEl = anchor.querySelector(".m-sticky-buy-price");
        if (priceEl && price > 0) priceEl.textContent = "¥" + price.toLocaleString("ja-JP");
        var rowEl = anchor.querySelector(".m-sticky-buy-price-row");
        if (rowEl && rowEl.style && !(price > 0)) rowEl.style.display = "none";
      }
      // OFF% は Amazon の参考価格に対する値引き率 (discounts.json)。行き先が Amazon の最安で
      // ないとき (楽天・Yahoo の価格の横、金額を出さない行き先) は、別の店の割引に見えるので外す。
      var offEl = _q(".m-sticky-off", anchor);
      var amazonPrice = info.label.trim() === "Amazon" && (!info.kind || info.kind === "cheapest");
      if (offEl && !amazonPrice) offEl.remove();
      if (info.label) {
        var labelEl = anchor.querySelector(".m-sticky-buy-label");
        if (labelEl) labelEl.textContent = info.label + suffix;
      }
      // #9781: 固定の aria-label が見えている店名・価格を読み上げから隠していた。
      // リンク先が決まったここで、店名と価格を含めて付け直す。
      anchor.setAttribute("aria-label", _buyAriaLabel((info.label || "").trim(), price, info.kind));
    }
  }

  function _buyAriaLabel(store, price, kind) {
    if (kind === "search") return (store || "販売サイト") + "で検索する";
    var head = store ? store + "で購入する" : "最安値の店で購入する";
    if (!(price > 0)) return head;
    return head + "（最安 " + price.toLocaleString("ja-JP") + "円）";
  }

  function _setupVisibility(bar) {
    // ヒーロー (post-header) を抜けるまで非表示、抜けたら表示
    // 末尾セクション (post-footer / sources / related) が見えたら非表示
    var topSentinel = _q(".post-header");
    var bottomSentinels = [
      _q(".post-footer"),
      _q(".recently-viewed-mount--post"),
      _q(".ranking-history-chart")
    ].filter(Boolean);

    var topPassed = !topSentinel;
    var bottomVisible = false;

    function update() {
      var shouldShow = topPassed && !bottomVisible;
      bar.toggleAttribute("hidden", !shouldShow);
    }

    if (topSentinel && "IntersectionObserver" in global) {
      new IntersectionObserver(function (entries) {
        entries.forEach(function (en) {
          topPassed = !en.isIntersecting && en.boundingClientRect.top < 0;
          // ヘッダがビューポート上方にスクロールアウトしたら topPassed = true
          if (en.boundingClientRect.bottom < 0) topPassed = true;
          update();
        });
      }, { threshold: 0 }).observe(topSentinel);
    } else {
      topPassed = true;
    }

    if (bottomSentinels.length && "IntersectionObserver" in global) {
      // entries には「今回状態が変化した要素」しか来ない (IntersectionObserver 仕様)。
      // bottomSentinels は複数 (post-footer / recently-viewed / ranking-history) あり、
      // どれか1つが変化しても他の要素は entries に含まれないため、entries だけで
      // anyVisible を決めると「表示中の要素が別にある」状態を見失って sticky CTA が
      // 誤って再表示されていた。要素ごとの最新状態を保持し、その総和で判定する。
      var bottomState = new Map();
      bottomSentinels.forEach(function (el) { bottomState.set(el, false); });
      var bottomObserver = new IntersectionObserver(function (entries) {
        entries.forEach(function (en) {
          bottomState.set(en.target, en.isIntersecting);
        });
        bottomVisible = Array.from(bottomState.values()).some(Boolean);
        update();
      }, { threshold: 0 });
      bottomSentinels.forEach(function (el) { bottomObserver.observe(el); });
    }

    update();
  }

  // 「ここにもボタンがある」の合図: 冒頭の購入ボタンが画面に無く、このバーが出ている間に、カートを
  // 1 回 1.3 秒だけ走らせる。最初は約 1 秒後、次からは 15 秒おき、1 ページで 3 回まで。押したら終わり
  function _setupNudge(bar) {
    var buy = _q(".m-sticky-buy", bar);
    if (!buy || !("IntersectionObserver" in global)) return;
    if (global.matchMedia && global.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    var mainVisible = false;
    var main = _q(".buy-box .buy-box-primary");
    if (main) {
      new IntersectionObserver(function (entries) {
        mainVisible = entries[entries.length - 1].isIntersecting;
      }, { threshold: 0 }).observe(main);
    }
    var wait = 1;
    var left = 3;
    var timer = null;
    function check() {
      // offsetWidth が 0 = PC 幅でバー自体が出ていない
      if (mainVisible || bar.hasAttribute("hidden") || document.hidden || !buy.offsetWidth) return;
      if (--wait > 0) return;
      wait = 15;
      buy.classList.remove("is-nudge");
      void buy.offsetWidth; // 付け直しで最初から動かす
      buy.classList.add("is-nudge");
      if (--left <= 0) stop();
    }
    function stop() { clearInterval(timer); timer = null; }
    // バーが出る幅 (custom.css の .mobile-sticky-cta と同じ) のときだけ回す。PC では 1 度も回さない
    var narrow = global.matchMedia ? global.matchMedia("(max-width: 720px)") : { matches: true };
    function sync() {
      if (!narrow.matches || left <= 0) stop();
      else if (!timer) timer = setInterval(check, 1000);
    }
    if (narrow.addEventListener) narrow.addEventListener("change", sync);
    sync();
    buy.addEventListener("click", function () { left = 0; stop(); });
  }

  function boot() {
    try {
      var bar = _byId("mobile-sticky-cta");
      if (!bar) return;
      _wireShare(bar);
      _wireBuy(bar);
      _wireFav(bar);
      _wireCompare(bar);
      // initial sync (favorites.js / compare.js が boot 後の場合があるので少し待つ)
      function syncAll() {
        _syncFavState(bar);
        _syncCompareState(bar);
      }
      syncAll();
      setTimeout(syncAll, 200);
      // 「戻る」で復元されたとき・別のタブで変えたときも今の状態に合わせる
      if (global.addEventListener) {
        global.addEventListener("pageshow", function (e) { if (e.persisted) syncAll(); });
        global.addEventListener("storage", syncAll);
      }
      _setupVisibility(bar);
      _setupNudge(bar);
    } catch (e) { /* never break page */ }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})(typeof window !== "undefined" ? window : this);
