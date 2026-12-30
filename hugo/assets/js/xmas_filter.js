// hugo/assets/js/xmas_filter.js
// クリスマス × 年齢ページ (navi-brain#214 第 2 弾 3 章) の比較表とランキングを、
// 遊びのタイプと予算で絞り込む。学年のページは、贈る相手 (男の子・女の子) で並べ替える。
//
// 全件はサーバー側で描いておき (クローラーと JS 無効の閲覧者は全件を見る)、この JS は
// [data-xmas-row] の data-type (遊びのタイプ) / data-price (最安値) / data-genders (声の性別) を読む。
// 男女は絞り込みにしない (外すと件数が減りすぎる。#214 5 章: 並べ替えのフィルター)。
// 「迷ったらこの 3 つ」は絞らない。選んだ条件は URL のクエリ (?type=&budget=&for=) に残す。
// 選んだタイプと予算で、おもちゃ診断へのリンク ([data-xf-diag]) の回答を埋める。
(function (global) {
  "use strict";

  // 上限 (円、この値ちょうどを含む)。値は診断の BUDGETS の value と同じ
  var BUDGETS = { "3000": 3000, "5000": 5000, "10000": 10000 };
  var GENDERS = ["boy", "girl"];

  function dec(s) {
    try { return decodeURIComponent(s); } catch (e) { return s; }
  }

  function matches(row, state) {
    if (state.type && row.type !== state.type) return false;
    if (state.budget) {
      var max = BUDGETS[state.budget];
      if (max !== undefined && (!(row.price > 0) || row.price > max)) return false;
    }
    return true;
  }

  // 声の性別が合う物を先に。それ以外は元の順 (data-rank) のまま
  function order(rows, gender) {
    var list = rows.slice();
    list.sort(function (a, b) {
      if (gender) {
        var ha = a.genders.indexOf(gender) >= 0 ? 0 : 1;
        var hb = b.genders.indexOf(gender) >= 0 ? 0 : 1;
        if (ha !== hb) return ha - hb;
      }
      return a.rank - b.rank;
    });
    return list;
  }

  function readState(search, types) {
    var state = { type: "", budget: "", gender: "" };
    var q = (search || "").replace(/^\?/, "").split("&");
    for (var i = 0; i < q.length; i++) {
      var kv = q[i].split("=");
      var k = dec(kv[0] || ""), v = dec(kv[1] || "");
      if (k === "type" && types.indexOf(v) >= 0) state.type = v;
      if (k === "budget" && Object.prototype.hasOwnProperty.call(BUDGETS, v)) state.budget = v;
      if (k === "for" && GENDERS.indexOf(v) >= 0) state.gender = v;
    }
    return state;
  }

  function writeState(search, state) {
    var keep = [];
    var q = (search || "").replace(/^\?/, "").split("&");
    for (var i = 0; i < q.length; i++) {
      if (!q[i]) continue;
      var k = dec(q[i].split("=")[0] || "");
      if (k !== "type" && k !== "budget" && k !== "for") keep.push(q[i]);
    }
    if (state.type) keep.push("type=" + encodeURIComponent(state.type));
    if (state.budget) keep.push("budget=" + encodeURIComponent(state.budget));
    if (state.gender) keep.push("for=" + encodeURIComponent(state.gender));
    return keep.length ? "?" + keep.join("&") : "";
  }

  // 診断の共有リンクの形 (diagnosis_core.js fromParams): w・a・i・b・p が揃うと結果を出す
  function diagUrl(age, state, maxBudget) {
    var b = state.budget || (maxBudget && BUDGETS[String(maxBudget)] ? String(maxBudget) : "any");
    return "/diagnosis/?w=gift&a=" + encodeURIComponent(age) + "&i=" + encodeURIComponent(state.type || "any") +
      "&b=" + encodeURIComponent(b) + "&p=balance";
  }

  function init(root, doc, win) {
    var page = root.closest ? (root.closest(".feature-content") || doc) : doc;
    var chips = root.querySelectorAll("[data-xf-type], [data-xf-budget], [data-xf-gender]");
    var types = [];
    for (var i = 0; i < chips.length; i++) {
      var tk = chips[i].getAttribute("data-xf-type");
      if (tk) types.push(tk);
    }
    var els = page.querySelectorAll("[data-xmas-row]");
    var count = root.querySelector("[data-xf-count]");
    var diag = root.querySelector("[data-xf-diag]");
    var persona = root.querySelector("[data-xf-persona]");
    var empty = page.querySelector("[data-xf-empty]");
    var state = readState(win.location ? win.location.search : "", types);
    // 男女のボタンを出していないページでは ?for= を受けない (並びだけ変わり、解除する手段が無い)
    if (state.gender && !root.querySelector("[data-xf-gender]")) state.gender = "";

    function render() {
      for (var c = 0; c < chips.length; c++) {
        var ch = chips[c];
        var key = ch.hasAttribute("data-xf-type") ? "type" : ch.hasAttribute("data-xf-budget") ? "budget" : "gender";
        var on = state[key] === ch.getAttribute("data-xf-" + key);
        ch.setAttribute("aria-pressed", on ? "true" : "false");
        ch.classList.toggle("is-active", on);
      }
      var shown = 0;
      var groups = [];
      for (var r = 0; r < els.length; r++) {
        var el = els[r];
        var row = { el: el, type: el.getAttribute("data-type") || "",
                    price: Number(el.getAttribute("data-price") || "0"),
                    rank: Number(el.getAttribute("data-rank") || "0"),
                    genders: (el.getAttribute("data-genders") || "").split(" ") };
        var ok = matches(row, state);
        if (ok) el.removeAttribute("hidden"); else el.setAttribute("hidden", "");
        if (ok && el.tagName === "LI") shown++;
        var parent = el.parentNode;
        var g = null;
        for (var x = 0; x < groups.length; x++) if (groups[x].parent === parent) g = groups[x];
        if (!g) { g = { parent: parent, rows: [] }; groups.push(g); }
        g.rows.push(row);
      }
      for (var gi = 0; gi < groups.length; gi++) {
        var sorted = order(groups[gi].rows, state.gender);
        for (var s = 0; s < sorted.length; s++) groups[gi].parent.appendChild(sorted[s].el);
      }
      if (count) count.textContent = (state.type || state.budget) ? shown + "件" : "";
      if (empty) { if (shown || !(state.type || state.budget)) empty.setAttribute("hidden", ""); else empty.removeAttribute("hidden"); }
      if (diag) diag.setAttribute("href", diagUrl(diag.getAttribute("data-age") || "", state,
                                                  Number(diag.getAttribute("data-budget-max") || "0")));
      if (persona) {
        var label = "";
        for (var p = 0; p < chips.length; p++) {
          if (state.type && chips[p].getAttribute("data-xf-type") === state.type) label = chips[p].getAttribute("data-label") || "";
        }
        persona.textContent = label ? "「" + label + "」が好きな子なら、" : "";
      }
    }

    function commit() {
      render();
      if (win.history && win.history.replaceState && win.location) {
        win.history.replaceState(null, "", win.location.pathname + writeState(win.location.search, state) + win.location.hash);
      }
    }

    for (var j = 0; j < chips.length; j++) {
      chips[j].addEventListener("click", function (ev) {
        var t = ev.currentTarget;
        if (t.hasAttribute("data-xf-type")) state.type = t.getAttribute("data-xf-type");
        else if (t.hasAttribute("data-xf-budget")) state.budget = t.getAttribute("data-xf-budget");
        else state.gender = t.getAttribute("data-xf-gender");
        commit();
      });
    }
    root.removeAttribute("hidden");
    render();
  }

  function boot() {
    var doc = global.document;
    if (!doc) return;
    var roots = doc.querySelectorAll("[data-xmas-filter]");
    for (var i = 0; i < roots.length; i++) init(roots[i], doc, global);
  }

  global.OmochaXmasFilter = { BUDGETS: BUDGETS, matches: matches, order: order, readState: readState,
                              writeState: writeState, diagUrl: diagUrl };

  if (global.document) {
    if (global.document.readyState === "loading") {
      global.document.addEventListener("DOMContentLoaded", boot);
    } else {
      boot();
    }
  }
})(typeof window !== "undefined" ? window : globalThis);
