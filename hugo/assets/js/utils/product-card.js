// hugo/assets/js/utils/product-card.js
// product-card 描画ロジックの共通実装 (Issue #745 Phase 2)。
// 旧: list.html#renderCards, term.html#renderCards, diagnosis.js#createProductCardHtml
// (JS 3 箇所重複) → ここに集約。SSR (layouts/partials/product_card.html) と
// HTML 構造を完全一致させ、検索/並べ替え/絞込/診断の全クライアント経路で同じカードを描画する。
// 依存: window.OmochaUtils.formatAgeMin (utils/age.js)
(function (global) {
  var UNKNOWN_BRANDS = [
    "不明", "不明 / 不明", "Unknown", "N/A", "なし", "—", "-",
    "ノーブランド", "ノーブランド品", "NoBrand", "No Brand", "Generic"
  ];

  function scoreTierClass(score100) {
    if (score100 >= 90) return "score-gold";
    if (score100 >= 75) return "score-silver";
    return "score-bronze";
  }

  function minNonZero(values) {
    var min = 99999999;
    for (var i = 0; i < values.length; i++) {
      var v = values[i];
      if (v && v > 0 && v < min) min = v;
    }
    return min === 99999999 ? 0 : min;
  }

  function formatYen(n) {
    return n.toLocaleString("ja-JP");
  }

  function escapeAttr(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/"/g, "&quot;")
      .replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function escapeText(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  // 知育スコアの 4 軸。partials/score_minichart.html と同じ形 (名前が上の段、バーが下の段)。
  // 名前・キーの正本は scripts/score_calculator.py の AXES (test_score_calculator.py が確かめる)
  function axisBars(ax) {
    ax = ax || {};
    var rows = [
      ["maker", "🛡️", "作り手の確かさ", ax.maker],
      ["learn", "📚", "学べる", ax.learn],
      ["variety", "🎨", "遊びの幅", ax.variety],
      ["longevity", "🕰️", "長く遊べる", ax.longevity]
    ];
    if (!rows.every(function (r) { return Number(r[3]) > 0; })) return "";   // 点を付けない品 (navi-brain#291)
    return rows.map(function (r) {
      var v = Number(r[3]);
      return '<div class="score-minichart-row" data-axis="' + r[0] + '">' +
        '<span class="score-minichart-label">' + r[1] + " " + r[2] + '</span>' +
        '<span class="score-minichart-value">' + v + '</span>' +
        '<span class="score-minichart-bar" role="meter" aria-label="' + r[2] + '" aria-valuemin="0" aria-valuemax="5" aria-valuenow="' + v + '">' +
        '<i style="width:' + v * 20 + '%"></i></span></div>';
    }).join("");
  }

  // 最初から出ているカードの「4 軸と値段の図」を ASIN ごとに覚えておく。並べ替え・絞り込みは
  // カードを全部描き直すので、同じ商品ならここから戻す。描き直しは一覧を空にしてから始まるので、
  // 読み込んだときに覚える (defer なのでカードはもう在る)
  var saved = {};
  if (global.document && global.document.querySelectorAll) {
    global.document.querySelectorAll(".product-card[data-asin] .card-metrics").forEach(function (m) {
      saved[m.closest(".product-card").getAttribute("data-asin")] = m;
    });
  }

  // 初めて出てくる商品の値段の図は、小分けのファイルから取る (partials/card_charts.html が書く)。
  // 取れなくても、図が無いだけでカードは使える。待つ間は同じ高さの場所を取っておき、下のカードを動かさない
  var files = {};
  function addChart(box, asin) {
    if (!asin || !box || typeof fetch !== "function") return;
    var name = asin.slice(-1).toLowerCase();
    files[name] = files[name] || fetch("/card-charts/" + name + ".json", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : {}; })
      .catch(function () { delete files[name]; return {}; });   // 次に描くときに取り直す
    box.insertAdjacentHTML("beforeend", '<span class="cm-hold"></span>');
    files[name].then(function (charts) {
      box.querySelector(".cm-hold").remove();
      if (charts[asin]) box.insertAdjacentHTML("beforeend", charts[asin]);
    });
  }

  // item -> <a class="product-card"> 要素を返す。
  // 入力 item は /index.json のエントリ形 (permalink, image, title, product_name,
  // brand, age_min_months, ivs_score, ivs_score_100, price_*, tags[], date, unix_time)。
  function renderProductCard(item) {
    var ns = global.OmochaUtils || {};
    var formatAgeMin = ns.formatAgeMin || function () { return ""; };

    var score100 = item.ivs_score_100 || 0;
    var score5 = item.ivs_score || 0;
    var tierClass = scoreTierClass(score100);
    var minPrice = minNonZero([item.price_amazon, item.price_rakuten, item.price_yahoo]);
    var ageStr = formatAgeMin(item.age_min_months);
    var displayName = item.product_name || item.title || "";
    var brand = item.brand || "";
    if (UNKNOWN_BRANDS.indexOf(brand) !== -1) brand = "";

    var imgHtml = item.image
      ? '<img src="' + escapeAttr(item.image) + '" alt="' + escapeAttr(displayName) +
        '" loading="lazy" decoding="async" referrerpolicy="no-referrer">'
      : '<div class="product-card-image-fallback">&#129528;</div>';

    var scoreHtml = "";
    var priceSuffix = minPrice > 0
      ? '<span class="product-card-score-price">最安 &yen;' + formatYen(minPrice) + '</span>'
      : "";
    if (score100) {
      scoreHtml =
        '<div class="product-card-badges">' +
          '<span class="product-card-score ' + tierClass + '" title="知育スコア (50〜96点)">' +
            '🏆 <strong>' + score100 + '</strong>' +
            '<span class="product-card-score-suffix">点</span>' +
            priceSuffix +
          '</span>' +
        '</div>';
    } else if (score5) {
      scoreHtml =
        '<div class="product-card-badges">' +
          '<span class="product-card-score score-bronze" title="知育スコア (5点満点)">' +
            '🏆 <strong>' + score5.toFixed(1) + '</strong>' +
            '<span class="product-card-score-suffix">/5</span>' +
            priceSuffix +
          '</span>' +
        '</div>';
    } else if (item.book_fun) {
      // 紙の絵本は点を付けず、楽しみ方を出す (navi-brain#291)
      scoreHtml =
        '<div class="product-card-badges">' +
          '<span class="product-card-score score-book" title="この絵本の楽しみ方">' +
            escapeText(item.book_fun) +
            priceSuffix +
          '</span>' +
        '</div>';
    } else if (item.no_score && priceSuffix) {
      // おもちゃではない品は最安値だけ (navi-brain#291)
      scoreHtml = '<div class="product-card-badges"><span class="product-card-score score-book">' +
        priceSuffix + '</span></div>';
    }

    var ageHtml = ageStr
      ? '<span class="product-card-age" title="対象年齢">&#128118; ' + escapeText(ageStr) + '</span>'
      : "";
    var brandHtml = brand
      ? '<div class="product-card-brand">' + escapeText(brand) + '</div>'
      : "";

    var tagsHtml = "";
    if (item.tags && item.tags.length > 0) {
      var tagSpans = item.tags.slice(0, 2).map(function (t) {
        return '<span class="product-card-tag">#' + escapeText(t) + '</span>';
      }).join("");
      tagsHtml = '<span class="product-card-tags">' + tagSpans + '</span>';
    }

    var dateStr = item.date || "";
    var reasonHtml = item.card_reason
      ? '<p class="card-reason">&#128161; ' + escapeText(item.card_reason) + '</p>'
      : "";

    var asin = ((item.permalink || "").match(/\/products\/([a-z0-9]+)\//i) || ["", ""])[1].toUpperCase();
    var bars = axisBars(item.ivs_axes);
    var before = asin && saved[asin] ? saved[asin].innerHTML : "";
    var metricsHtml = '<div class="card-metrics">' +
      (before || (bars && '<div class="score-minichart" role="group" aria-label="知育スコア内訳">' + bars + '</div>')) + '</div>';

    var a = document.createElement("a");
    a.className = "product-card";
    a.href = item.permalink || "#";
    // aria-label は中の文字を読み上げから隠すので、選ぶのに要るものを入れる (partials/card_aria_label.html と同じ)
    var facts = [
      score100 ? "知育スコア " + score100 + "点" : (item.book_fun || ""),
      minPrice > 0 ? "最安 " + formatYen(minPrice) + "円" : "",
      ageStr ? "対象年齢 " + ageStr : ""
    ].filter(Boolean).join("・");
    a.setAttribute("aria-label", displayName + " の比較レビューを読む" + (facts ? "（" + facts + "）" : ""));
    a.setAttribute("data-ivs", score5 || 0);
    a.setAttribute("data-ivs100", score100 || 0);
    // 不明 (null) は空にする。0 は「0か月〜」の意味だけに使う (#9186)
    a.setAttribute("data-age-min", item.age_min_months == null ? "" : item.age_min_months);
    a.innerHTML =
      '<div class="product-card-image">' +
        imgHtml + scoreHtml + ageHtml +
      '</div>' +
      '<div class="product-card-body">' +
        brandHtml +
        '<h3 class="product-card-title">' + escapeText(displayName) + '</h3>' +
        reasonHtml +
        metricsHtml +
        '<div class="product-card-meta">' +
          '<time datetime="' + escapeAttr(dateStr) + '">' + escapeText(dateStr) + '</time>' +
          tagsHtml +
        '</div>' +
      '</div>';
    if (!before) addChart(a.querySelector(".card-metrics"), asin);
    return a;
  }

  var ns = global.OmochaUtils || (global.OmochaUtils = {});
  ns.axisBars = axisBars;
  ns.renderProductCard = renderProductCard;
  ns.scoreTierClass = scoreTierClass;
})(typeof window !== "undefined" ? window : this);
