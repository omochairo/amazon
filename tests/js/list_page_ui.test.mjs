// tests/js/list_page_ui.test.mjs — 一覧・検索・お気に入り・比較・トップの部品を実際の HTML で動かす。
//
// 対象: favorites / compare / term_list (/posts/ と term) / fastsearch (Esc とボタン) / home_reco /
//       last_diagnosis / list_filter・games_filter・xmas_filter (画面側) / ranking_history_chart / sw_register / utils/age
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { page, storage, event, plain, settle } from "./_dom.mjs";

const read = (f) => readFileSync(new URL("../../hugo/" + f, import.meta.url), "utf8");
const FAV = "omcha:favorites:v1";
const CMP = "omcha:compare:asins";
const A = "B0AAAAAAAA", B = "B0BBBBBBBB", C = "B0CCCCCCCC";
const row = (asin, o = {}) => ({ permalink: `/products/${asin.toLowerCase()}/`, title: `${asin}はどこで買える？`, product_name: asin, ...o });
const net = (rows) => { const calls = []; return { calls, fetch: async (u) => { calls.push(u); return { ok: true, json: async () => plain(rows) }; } }; };

// ---------------------------------------------------------------- 一覧の ♡・比較
const CARDS = `<ul id="menu"></ul>
<a class="product-card" href="/products/b0aaaaaaaa/" data-asin="${A}" data-ivs100="80"><div>🧸</div><span class="product-card-score-price">最安 ¥1,980</span><h3 class="product-card-title">つみき</h3></a>
<li class="ranking-item feature-item" data-asin="${B}"><h2 class="ranking-title">パズル</h2></li>`;

test("一覧の ♡: 画像の無いカードでも商品名・点・最安値を記録し、件数に出る", () => {
  const p = page(CARDS, { scripts: ["favorites.js"] });
  assert.equal(p.$$(".fav-toggle").length, 2);
  p.$$(".fav-toggle").forEach((b) => b.click());
  const { snapshots } = JSON.parse(p.local.getItem(FAV));
  assert.deepEqual([snapshots[A].title, snapshots[A].score, snapshots[A].min_price], ["つみき", 80, 1980]);
  assert.equal(snapshots[B].title, "パズル");
  assert.equal(p.$(".fav-menu-count").textContent, "2");
  p.$(".fav-toggle").click();
  assert.equal(p.$(".fav-toggle").getAttribute("aria-label"), "お気に入りに追加");
});

test("一覧の ♡・比較: 商品ページで変えて「戻る」で復元されたとき、今の状態に描き直す", () => {
  const p = page(CARDS, { scripts: ["favorites.js", "compare.js"] });
  p.local.setItem(FAV, JSON.stringify({ asins: [A], snapshots: {} }));
  p.local.setItem(CMP, JSON.stringify([A, B]));
  p.emit("storage", { key: "ほかの記録" });
  assert.equal(p.$(".fav-toggle").classList.contains("is-on"), false);
  p.emit("pageshow", { persisted: true });
  assert.equal(p.$(".fav-toggle").classList.contains("is-on"), true);
  assert.equal(p.$(".fav-menu-count").textContent, "1");
  assert.equal(p.$(".compare-toggle").classList.contains("is-selected"), true);
  assert.match(p.$(".compare-floating-bar-cta").href, /asins=B0AAAAAAAA%2CB0BBBBBBBB/);
});

test("比較: 1 件では進めず、4 件で止まって理由を出し、解除で全部外れる", () => {
  const asins = ["B000000001", "B000000002", "B000000003", "B000000004", "B000000005"];
  const p = page(asins.map((a) => `<a class="product-card" data-asin="${a}">x</a>`).join(""), { scripts: ["compare.js"] });
  const btns = p.$$(".compare-toggle");
  btns[0].click();
  assert.equal(btns[0].getAttribute("aria-label"), "比較リストから外す");
  assert.equal(p.$(".compare-floating-bar-cta").getAttribute("aria-disabled"), "true");
  btns.slice(1).forEach((b) => b.click());
  assert.equal(p.win.OmochaCompare.count(), 4);
  assert.equal(p.$(".compare-floating-bar-count").textContent, "最大4件までです");
  btns[4].click();
  p.time.tick(1500);
  assert.match(p.$(".compare-floating-bar-count").textContent, /比較中 4 \/ 4/);
  p.$(".compare-floating-bar-clear").click();
  assert.equal(p.$("#compare-floating-bar"), null);
  assert.equal(p.$$(".is-selected").length, 0);
});

// ---------------------------------------------------------------- /favorites/
const favHtml = read("layouts/_default/favorites.html").replace(/{{-?\s*\/\*[\s\S]*?\*\/\s*-?}}/g, "").replace(/{{[^}]*}}/g, "");
const favPage = (data, { rows = [], url = "https://navi.omcha.jp/favorites/", ...o } = {}) =>
  page('<ul id="menu"></ul>' + favHtml, { url, local: storage({ [FAV]: data }), scripts: ["favorites.js"], globals: { fetch: net(rows).fetch, confirm: () => true, ...o.globals } });
const list = (...items) => ({ asins: items.map((i) => i[0]), snapshots: Object.fromEntries(items.map(([a, s]) => [a, s])) });

test("お気に入り: 題の記号は文字のまま出し、削除と「元に戻す」が効く", () => {
  const p = favPage(list([A, { title: '<i>"木"</i>', min_price: 1980, score: 80 }]));
  assert.equal(p.$(".favorites-card-title").textContent, '<i>"木"</i>');
  assert.match(p.$(".favorites-card-meta").textContent, /80点最安 ¥1,980/);
  p.$(".favorites-card-remove").click();
  assert.equal(p.$("#favorites-empty").style.display, "");
  p.$(".favorites-toast-undo").click();
  assert.equal(p.$(".favorites-card").getAttribute("data-asin"), A);
  assert.equal(p.$(".fav-menu-count").textContent, "1");
  p.$("#favorites-clear-btn").click();
  assert.equal(p.win.OmochaFavorites.count(), 0);
});

test("お気に入り: 登録時より 5% 以上安い品に印を付けて前に出す", async () => {
  const p = favPage(list([A, { title: "a", min_price: 1000 }], [B, { title: "b", min_price: 1000 }], [C, { title: "c" }]),
    { rows: [row(A, { price_amazon: 960 }), row(B, { price_amazon: 2000, price_rakuten: 800 }), row(C, { price_amazon: 1 })] });
  await settle();
  assert.deepEqual(p.$$(".favorites-card").map((e) => e.getAttribute("data-asin")), [B, A, C]);
  assert.equal(p.$(".price-drop-badge").textContent, "🔻 20% 値下げ");
  assert.equal(p.$$(".price-drop-badge").length, 1);
});

test("お気に入りの共有: 受け取った側は商品名で並び、1 件ずつ・まとめて足せる", async () => {
  const p = favPage(list(), { url: "https://navi.omcha.jp/favorites/?share=b0aaaaaaaa.x.b0bbbbbbbb", rows: [row(A, { product_name: "つみき", ivs_score_100: 80 }), row(B)] });
  await settle();
  assert.equal(p.$("#favorites-shared-title").textContent, "共有されたお気に入りリスト (2件)");
  assert.equal(p.$(".favorites-card-title").textContent, "つみき");
  p.$(".favorites-card-add").click();
  assert.equal(p.$(".favorites-card-add").disabled, true);
  p.$("#favorites-shared-addall").click();
  await settle();
  assert.equal(p.win.OmochaFavorites.count(), 2);
});

test("お気に入りの共有: リンクをコピーし、できなければ手で写せるようにする", async () => {
  const got = [];
  const run = async (writeText) => {
    const p = favPage(list([A, {}], [B, {}]), { globals: { navigator: { clipboard: { writeText } }, prompt: (_, u) => got.push("prompt " + u) } });
    p.$("#favorites-share-btn").click();
    await settle();
    return p;
  };
  const p = await run(async (u) => { got.push(u); });
  assert.equal(p.$("#favorites-toast").textContent, "リンクをコピーしました");
  p.time.tick(2000);
  assert.equal(p.$("#favorites-toast").hidden, true);
  await run(async () => { throw new Error("denied"); });
  const url = "https://navi.omcha.jp/favorites/?share=b0aaaaaaaa.b0bbbbbbbb";
  assert.deepEqual(got, [url, "prompt " + url]);
});

// ---------------------------------------------------------------- /posts/ と term の並び替え
const AGE = `<button id="age-toggle-match"></button><button id="age-toggle-all"></button><p id="age-filter-toggle-desc"></p><button id="age-filter-clear"></button>
<div class="age-filter-stage" data-min="0" data-max="11"><button class="age-filter-stage-trigger"></button><button class="age-btn" data-age="0"></button><button class="age-btn" data-age="6"></button></div>
<div class="age-filter-stage" data-min="12" data-max="35"><button class="age-filter-stage-trigger"></button><button class="age-btn" data-age="12"></button></div>`;
const POSTS = AGE + `<button class="sort-btn active" data-sort="date"></button><button class="sort-btn" data-sort="score"></button><button class="sort-btn" data-sort="price"></button>
<div id="posts-grid"><i>最初の並び</i></div><div id="list-pagination-container"></div>`;
async function posts(rows, html = POSTS) {
  const n = net(rows);
  const p = page(html, { globals: { fetch: n.fetch } });
  p.doc.readyState = "loading";
  ["utils/age.js", "utils/product-card.js", "compare.js", "favorites.js", "term_list.js"].forEach(p.load);
  p.doc.dispatchEvent(event("DOMContentLoaded"));
  p.press = async (e) => { (typeof e === "string" ? p.$(e) : e).click(); await settle(); };
  p.names = () => p.$$(".product-card-title").map((e) => e.textContent);
  p.index = () => n.calls.filter((u) => u === "/index.json").length;
  return p;
}
const three = [row(A, { age_min_months: 0, ivs_score_100: 60, price_amazon: 3000, unix_time: 3 }),
  row(B, { age_min_months: 6, ivs_score_100: 90, price_amazon: 5000, price_rakuten: 1000, unix_time: 2 }),
  row(C, { age_min_months: null, ivs_score_100: 70, unix_time: 1 })];

test("/posts/ は全記事を対象に並び替え、描き直したカードにも比較と ♡ を付ける", async () => {
  const p = await posts(three);
  assert.equal(p.names().length, 0); // 押すまでは最初の並びのまま
  await p.press('[data-sort="score"]');
  assert.deepEqual(p.names(), [B, C, A]);
  assert.equal(p.$$(".fav-toggle").length, 3);
  assert.equal(p.$$(".compare-toggle").length, 3);
  await p.press('[data-sort="price"]');
  assert.deepEqual(p.names(), [B, A, C]);
  assert.equal(p.index(), 1);
});

test("/posts/ は年齢で絞っても新着順のまま。0 か月も拾い、年齢の分からない品は出さない", async () => {
  const p = await posts(three);
  await p.press(".age-filter-stage-trigger");
  assert.deepEqual(p.names(), [A, B]);
  await p.press('[data-age="0"]');
  assert.deepEqual(p.names(), [A]);
  await p.press("#age-toggle-all");
  await p.press('[data-age="6"]');
  assert.deepEqual(p.names(), [A, B]);
  assert.match(p.$("#age-filter-toggle-desc").textContent, /対象年齢以下/);
});

test("/posts/ は、段を閉じるか解除すると絞り込みも消える", async () => {
  const p = await posts(three);
  for (const off of [".age-filter-stage-trigger", "#age-filter-clear"]) {
    await p.press(".age-filter-stage-trigger");
    await p.press('[data-age="6"]');
    await p.press(off);
    assert.equal(p.names().length, 3, off);
    assert.equal(p.$$(".is-open").length, 0);
  }
  await p.press(p.$$(".age-filter-stage-trigger")[1]);
  assert.match(p.$("#posts-grid").textContent, /見つかりませんでした/);
});

test("/posts/ は 20 件ずつ足し、足した分にも ♡ が付く。索引が取れなければ最初の並びを残す", async () => {
  const many = Array.from({ length: 25 }, (_, i) => row("B0" + String(i).padStart(8, "0"), { unix_time: 100 - i }));
  const p = await posts(many);
  await p.press('[data-sort="date"]');
  assert.equal(p.names().length, 20);
  await p.press("#load-more-btn");
  assert.equal(p.$$(".fav-toggle").length, 25);
  assert.equal(p.$("#load-more-btn"), null);
  const bad = await posts([]);
  bad.win.fetch = async () => { throw new Error("offline"); };
  bad.win.console = { error() {} };
  await bad.press('[data-sort="score"]');
  assert.equal(bad.$("#posts-grid").textContent, "最初の並び");
  // 案内を出し、やり直すと選んだ並びになって案内は消える (amazon#14869)
  assert.match(bad.$(".index-load-error").textContent, /読み込めなかった/);
  bad.win.fetch = async () => ({ ok: false, status: 503, json: async () => [] });
  const retry = bad.$(".index-load-retry");
  await bad.press(".index-load-retry");
  assert.equal(bad.$(".index-load-retry"), retry);   // 作り直すとフォーカスが消える
  assert.equal(bad.$$(".index-load-error").length, 1);
  assert.equal(bad.$(".index-load-error").hidden, false);
  bad.win.fetch = net(three).fetch;
  await bad.press(".index-load-retry");
  assert.deepEqual(bad.names(), [B, C, A]);
  assert.equal(bad.$(".index-load-error").hidden, true);
});

test("posts/list.html は並び替えの処理を自分で持たず term_list.js を読む", () => {
  const t = read("layouts/posts/list.html");
  assert.match(t, /resources\.Get "js\/term_list\.js"/);
  assert.doesNotMatch(t, /ensureItemsLoaded|<script>/);
});

// ---------------------------------------------------------------- 検索
async function search() {
  const p = page('<nav><a id="nav" href="/x">n</a></nav><input id="searchInput"><p id="searchSummary"></p><ul id="searchResults"></ul>', { globals: {
    Fuse: class { constructor(d) { this.d = d; } search(q) { return this.d.filter((x) => x.product_name.includes(q)).map((item, refIndex) => ({ item, refIndex })); } },
    XMLHttpRequest: class { open() {} send() { Object.assign(this, { readyState: 4, status: 200, responseText: JSON.stringify([row(A), row(B)]) }); this.onreadystatechange(); } },
  }, scripts: ["utils/age.js", "utils/product-card.js", "compare.js", "favorites.js"] });
  vm.runInContext(read("assets/js/fastsearch.js").replace(/^import .*$/m, "const params = {};"), p.win);
  p.win.onload();
  const input = p.$("#searchInput");
  input.value = "B0AA";
  input.focus();
  input.dispatchEvent(event("input"));
  p.count = () => p.$$("#searchResults .product-card").length;
  return p;
}

test("検索の結果にも比較と ♡ が付く", async () => {
  const p = await search();
  assert.equal(p.count(), 1);
  assert.equal(p.$$("#searchResults .fav-toggle").length, 1);
  assert.equal(p.$$("#searchResults .compare-toggle").length, 1);
});

test("検索: 変換中の Esc と、検索欄の外の Esc では結果を消さない", async () => {
  const p = await search();
  p.key("Escape", { isComposing: true });
  p.key("Escape", { keyCode: 229 });
  p.key("Escape", { target: p.$("#nav") });
  assert.equal(p.count(), 1);
  assert.equal(p.$("#searchInput").value, "B0AA");
  p.key("Escape");
  assert.equal(p.count(), 0);
  assert.equal(p.$("#searchInput").value, "");
});

// ---------------------------------------------------------------- トップ
const HOME = '<section class="home-reco-mount" hidden><div class="recently-viewed-grid"></div></section>';
const reco = (...items) => ({ ts: "2026-12-01T00:00:00Z", items: items.map((asin) => ({ asin, title: asin, url: "/x" })) });

test("あなたにおすすめ: 新しく見た商品の関連ほど前に出し、見た商品は除き、3 件に満たなければ出さない", () => {
  const recent = [{ asin: A }, { asin: B }];
  const data = { "omcha:recent:v1": recent, "omcha:reco:v1": { sources: { [A]: reco("X1", "X2", B), [B]: reco("X3", "X2") } } };
  const p = page(HOME, { local: storage(data), scripts: ["home_reco.js"] });
  assert.deepEqual(p.$$(".recently-viewed-item").map((e) => e.getAttribute("data-asin")), ["X2", "X1", "X3"]);
  p.local.setItem("omcha:recent:v1", JSON.stringify([{ asin: B }]));
  p.emit("pageshow", { persisted: true });
  assert.equal(p.$(".home-reco-mount").hidden, true);
});

test("あなたにおすすめ: 商品ページの関連商品だけを集め、12 商品分で古いものから捨てる", () => {
  const old = Object.fromEntries(Array.from({ length: 12 }, (_, i) => ["OLD" + i, { ts: new Date(Date.UTC(2026, 0, 1 + i)).toISOString(), items: [{ asin: "Z" }] }]));
  const card = (a) => `<a class="carousel-card" href="/products/${a.toLowerCase()}/"><h3 class="carousel-card-title">${a}</h3></a>`;
  const p = page(`<section class="related-carousel-section">${card(A)}${card(B)}${card(B)}</section>
    <section class="related-carousel-section future-age-section">${card(C)}</section>`,
  { url: "https://navi.omcha.jp/products/b0aaaaaaaa/", local: storage({ "omcha:reco:v1": { sources: old } }), scripts: ["home_reco.js"] });
  const { sources } = JSON.parse(p.local.getItem("omcha:reco:v1"));
  assert.deepEqual(sources[A].items.map((i) => i.asin), [B]);
  assert.equal(Object.keys(sources).length, 12);
  assert.equal(sources.OLD0, undefined);
});

const LAST = '<div data-last-diagnosis hidden><p class="last-diagnosis-summary"></p><p class="last-diagnosis-meta"></p><div class="last-diagnosis-top" hidden></div></div>';
const last = (saved) => page(LAST, { local: storage({ omcha_last_diagnosis: saved }), scripts: ["last_diagnosis.js"] });

test("前回の診断: 今の形も古い 5 問の形も要約にして出す", () => {
  const p = last({ v: 2, answers: { who: "child", age: "3y", interest: "build", budget: "5000" }, persona: { title: "つくる博士", emoji: "🧱" },
    ts: "2026-12-27T00:00:00Z", count: 5, top: { title: "<b>つみき", permalink: "/products/x/", image: "/a.jpg" } });
  assert.equal(p.$(".last-diagnosis-summary").textContent, "🧱 つくる博士｜わが子に・3歳・つくる・組み立てる・〜5,000円");
  assert.equal(p.$(".last-diagnosis-meta").textContent, "3日前 ・ おすすめ 5 件");
  assert.equal(p.$(".last-diagnosis-top-name").textContent, "<b>つみき");
  assert.equal(last({ v: 2, answers: { who: "birth", age: "3y", interest: "any", budget: "any" } }).$(".last-diagnosis-summary").textContent,
    "出産祝い・おまかせ・予算こだわらない");
  assert.equal(last({ answers: { q1: "3-4", q2: "language", q3: "indoor", q4: "3000" } }).$(".last-diagnosis-summary").textContent,
    "3〜4歳・言語・数・室内メイン・〜3,000円");
});

test("前回の診断: 保存が無い・壊れている・答えが足りないときは出さない", () => {
  for (const s of ["", "{", "null", { v: 2, answers: {} }, { answers: { q2: "language" } }]) {
    assert.equal(last(s).$("[data-last-diagnosis]").hidden, true, JSON.stringify(s));
  }
});

test("last_diagnosis.js の言葉は、診断の選択肢を取りこぼしていない", () => {
  const p = page(LAST, { scripts: ["diagnosis_core.js"] });
  const D = p.win.OmochaDiagnosis;
  const sum = (o) => last({ v: 2, answers: { who: "child", age: "3y", interest: "any", budget: "any", ...o } }).$(".last-diagnosis-summary").textContent.split("・").length;
  const base = sum({});
  for (const [k, opts] of [["age", D.AGES], ["budget", D.BUDGETS]]) for (const o of opts) assert.equal(sum({ [k]: o.value }), base, `${k}=${o.value}`);
  for (const o of D.INTERESTS) assert.ok(sum({ interest: o.value }) >= base, `interest=${o.value}`);
});

// ---------------------------------------------------------------- 絞り込みの画面側
test("値下げ・割引の一覧: 絞る・もう一度押して解除・続きを出す・条件を消す", () => {
  const li = (n, price, age) => `<li id="i${n}" data-price="${price}" data-age="${age}">x</li>`;
  const p = page(`<div data-list-filter data-list="l" data-page-size="2" hidden><button data-lf="budget" data-v=""></button><button data-lf="budget" data-v="u2000"></button>
    <button data-lf="age" data-v="3y"></button><span data-lf-count></span></div><button data-lf-reset hidden></button>
    <ul id="l">${li(1, 1000, 36)}${li(2, 1500, 0)}${li(3, 1900, 36)}${li(4, 9000, 36)}</ul>
    <p data-lf-empty data-list="l" hidden></p><button data-lf-more data-list="l"></button>`,
  { url: "https://navi.omcha.jp/deals/?utm=x&budget=u2000", scripts: ["list_filter.js"] });
  const shown = () => p.$$("li").filter((e) => !e.hidden).map((e) => e.id).join();
  assert.equal(shown(), "i1,i2");
  assert.equal(p.$("[data-lf-count]").textContent, "4 件中 3 件");
  p.$("[data-lf-more]").click();
  assert.equal(shown(), "i1,i2,i3");
  assert.equal(p.$("[data-lf-more]").hidden, true);
  p.$('[data-v="u2000"]').click();
  assert.equal(p.calls.history.at(-1)[1], "/deals/?utm=x");
  p.$('[data-v="3y"]').click();
  assert.equal(shown(), "i1,i3");
  p.$("[data-lf-reset]").click();
  assert.equal(p.$("[data-lf-count]").textContent, "全 4 件");
  assert.equal(p.$("[data-lf-reset]").hidden, true);
});

test("家族のゲーム: 種類と予算で絞り、無くなった年齢の段に「ありません」を出す", () => {
  const p = page(`<div class="feature-content"><div data-games-filter hidden><button data-gf-kind=""></button><button data-gf-kind="card"></button><button data-gf-budget="2000"></button><span data-gf-count></span></div>
    <section data-games-band><li data-games-row data-type="card" data-price="1500"></li><p data-gf-empty hidden></p></section>
    <section data-games-band><li data-games-row data-type="board" data-price="4000"></li><p data-gf-empty hidden></p></section></div>`,
  { url: "https://navi.omcha.jp/family-games/", scripts: ["games_filter.js"] });
  assert.equal(p.$("[data-games-filter]").hidden, false);
  p.$('[data-gf-kind="card"]').click();
  assert.deepEqual(p.$$("li").map((e) => e.hidden), [false, true]);
  assert.deepEqual(p.$$("[data-gf-empty]").map((e) => e.hidden), [true, false]);
  assert.equal(p.$("[data-gf-count]").textContent, "1件");
  assert.equal(p.calls.history.at(-1)[1], "/family-games/?kind=card");
  p.$('[data-gf-kind=""]').click();
  assert.equal(p.$("[data-gf-count]").textContent, "");
});

const xmas = (gender) => page(`<div class="feature-content"><div data-xmas-filter hidden><button data-xf-type="build" data-label="つくる"></button><button data-xf-budget="3000"></button>
  ${gender ? '<button data-xf-gender=""></button><button data-xf-gender="girl"></button>' : ""}<span data-xf-count></span><a data-xf-diag data-age="3y"></a><span data-xf-persona></span></div>
  <ol><li id="x1" data-xmas-row data-rank="1" data-type="build" data-price="2000" data-genders="boy"></li><li id="x2" data-xmas-row data-rank="2" data-type="art" data-price="2000" data-genders="girl"></li></ol><p data-xf-empty hidden></p></div>`,
{ url: "https://navi.omcha.jp/christmas-3/?for=girl", scripts: ["xmas_filter.js"] });
const order = (p) => p.$$("li").map((e) => e.id).join();

test("クリスマス: 男女のボタンが無いページでは URL の ?for= で並びを変えない", () => {
  assert.equal(order(xmas(true)), "x2,x1");
  assert.equal(order(xmas(false)), "x1,x2");
});

test("クリスマス: 種類で絞ると件数・診断のリンク・一言が付いてくる", () => {
  const p = xmas(true);
  p.$('[data-xf-type="build"]').click();
  assert.equal(p.$("[data-xf-count]").textContent, "1件");
  assert.equal(p.$("#x2").hidden, true);
  assert.match(p.$("[data-xf-diag]").href, /i=build/);
  assert.match(p.$("[data-xf-persona]").textContent, /つくる/);
  p.$('[data-xf-gender=""]').click();
  assert.equal(p.calls.history.at(-1)[1], "/christmas-3/?type=build");
});

// ---------------------------------------------------------------- 順位の推移・SW の登録・年齢の書き方
test("順位の推移: 2 点以上あるときだけ描き、上を 1 位にする", () => {
  const made = [];
  const canvas = (v) => `<canvas class="ranking-history-canvas" data-ranking-history='${v}'></canvas>`;
  const p = page(canvas('[{"d":"12/1","r":30},{"d":"12/2","r":3}]') + canvas('[{"d":"12/1","r":3}]') + canvas("{"));
  p.$$("canvas").forEach((c) => { c.getContext = () => ({}); });
  p.load("ranking_history_chart.js");
  p.win.Chart = class { constructor(_, o) { made.push(o); } };
  p.time.tick(100); // Chart.js が後から届いても描く
  assert.equal(made.length, 1);
  assert.deepEqual(plain(made[0].data.datasets[0].data), [30, 3]);
  assert.equal(made[0].options.scales.y.reverse, true);
  assert.equal(made[0].options.scales.y.max, 33);
  assert.equal(made[0].options.plugins.tooltip.callbacks.label({ parsed: { y: 3 } }), "3 位");
});

test("SW の登録: 最近見た商品の URL を渡す。?nocache=1 では登録しない", async () => {
  const sent = [];
  const reg = { active: { postMessage: (m) => sent.push(m) } };
  const run = async (url, r = reg) => {
    let n = 0;
    const p = page("", { url, scripts: ["sw_register.js"], globals: {
      location: { href: url }, OmochaRecent: { list: () => [{ url: "/products/a/" }, { asin: "B0X" }, {}] },
      navigator: { serviceWorker: { register: async () => { n++; return r; }, ready: Promise.resolve(reg) } } } });
    p.emit("load");
    await settle();
    return n;
  };
  assert.equal(await run("https://navi.omcha.jp/"), 0 + 1);
  assert.deepEqual(plain(sent), [{ type: "PRECACHE_URLS", urls: ["/products/a/", "/products/b0x/"] }]);
  await run("https://navi.omcha.jp/", {}); // 初めての訪問 (まだ動いていない) は用意ができてから渡す
  assert.equal(sent.length, 2);
  assert.equal(await run("https://navi.omcha.jp/?nocache=1"), 0);
});

test("対象年齢の書き方: 0 と不明を分け、age_label.html と同じ言葉にする", () => {
  const f = page("", { scripts: ["utils/age.js"] }).win.OmochaUtils.formatAgeMin;
  const want = [[null, ""], [undefined, ""], ["", ""], ["x", ""], [0, "0歳〜"], [6, "6ヶ月〜"], [12, "1歳〜"], [18, "1.5歳〜"], [20, "1.7歳〜"], ["36", "3歳〜"], [216, "大人向け"]];
  for (const [m, s] of want) assert.equal(f(m), s, String(m));
});

// ---------------------------------------------------------------- amazon#14869
test("一覧の ♡: /deals/ などの行は、画面の値段でなく data-min-price (商品ページと同じ最安) を記録する", () => {
  const p = page(`<li class="ranking-item feature-item" data-asin="${A}" data-price="5000" data-ivs100="82" data-min-price="4200"><h2 class="ranking-title">パズル</h2><p class="ranking-price">¥5,000</p></li>
<li class="ranking-item feature-item" data-asin="${B}" data-price="5000"><h2 class="ranking-title">つみき</h2><p class="ranking-price">¥5,000</p></li>`, { scripts: ["favorites.js"] });
  p.$$(".fav-toggle").forEach((b) => b.click());
  const { snapshots } = JSON.parse(p.local.getItem(FAV));
  assert.deepEqual([snapshots[A].score, snapshots[A].min_price], [82, 4200]);
  assert.equal(snapshots[B].min_price, null);   // 最安が分からない品は、違う値段を記録しない
});

test("一覧のテンプレートは、♡ の記録に要る点と最安値を行に出す", () => {
  for (const f of ["feature-item.html", "price_dashboard_item.html"]) {
    const t = read("layouts/partials/" + f);
    assert.match(t, /<li class="ranking-item[^\n]* data-ivs100="[^\n]*min_price_by_asin\.html[^\n]* data-min-price="/, f);
  }
  // 値下げの判定 (index.json) と同じ最安値であること
  assert.match(read("layouts/partials/min_price_by_asin.html"), /partial "cheapest_price\.html"/);
});

test("同じ商品のカードが 2 枚あれば両方に ♡・比較が付き、片方を押すと両方が変わる。呼び直しても増えない", () => {
  const card = `<a class="product-card" href="/products/b0aaaaaaaa/" data-asin="${A}"><h3 class="product-card-title">つみき</h3></a>`;
  const p = page(card + card, { scripts: ["favorites.js", "compare.js"] });
  p.win.OmochaFavorites.mountToggles();
  p.win.OmochaCompare.mountToggles();
  assert.deepEqual([p.$$(".fav-toggle").length, p.$$(".compare-toggle").length], [2, 2]);
  p.$$(".fav-toggle")[1].click();
  p.$$(".compare-toggle")[1].click();
  assert.deepEqual(p.$$(".fav-toggle").map((b) => b.getAttribute("aria-pressed")), ["true", "true"]);
  assert.deepEqual(p.$$(".compare-toggle").map((b) => b.getAttribute("aria-pressed")), ["true", "true"]);
});

test("カードの読み上げの名前に、点・最安値・対象年齢が入る。無いものは書かない", () => {
  const p = page("", { scripts: ["utils/age.js", "utils/product-card.js"], globals: { fetch: async () => ({ ok: false }) } });
  const label = (o) => p.win.OmochaUtils.renderProductCard(row(A, { product_name: "つみき", ...o })).getAttribute("aria-label");
  assert.equal(label({ ivs_score_100: 82, price_amazon: 1980, age_min_months: 36 }), "つみき の比較レビューを読む（知育スコア 82点・最安 1,980円・対象年齢 3歳〜）");
  assert.equal(label({ book_fun: "しかけを楽しむ", age_min_months: 0 }), "つみき の比較レビューを読む（しかけを楽しむ・対象年齢 0歳〜）");
  assert.equal(label({}), "つみき の比較レビューを読む");
  for (const f of ["product_card", "related_carousel", "future_age_carousel", "new_arrivals"]) {
    assert.match(read(`layouts/partials/${f}.html`), /aria-label="{{ partial "card_aria_label\.html"/, f);
  }
});

test("比較のページ: 索引が取れない・壊れているときは、選ばれていないとは言わず、読み込めなかったと出す", async () => {
  for (const res of [{ ok: false, status: 503, json: async () => [] }, { ok: true, json: async () => ({}) }]) {
    const p = page('<div id="compare-root"></div>', { url: `https://navi.omcha.jp/compare/?asins=${A},${B}`, scripts: ["compare.js"], globals: { fetch: async () => res } });
    await settle();
    assert.match(p.$("#compare-root").textContent, /読み込みに失敗/);
  }
});

test("前回の診断: 画像や題が文字列でなくても止まらない", () => {
  const p = page('<section data-last-diagnosis hidden><p class="last-diagnosis-summary"></p><div class="last-diagnosis-top" hidden></div></section>', {
    local: storage({ omcha_last_diagnosis: { v: 2, answers: { who: "child", age: "3y" }, top: { image: 1, title: {}, permalink: 2 } } }), scripts: ["last_diagnosis.js"] });
  assert.equal(p.$("[data-last-diagnosis]").hidden, false);
  assert.equal(p.$(".last-diagnosis-top").hidden, true);
});

test("年齢のボタンの月齢は、term_list.js の段と同じ", () => {
  const buttons = [...read("layouts/partials/age_filter.html").matchAll(/data-age="([0-9]+)"/g)].map((m) => Number(m[1]));
  const steps = JSON.parse(/AGE_STEPS = ([^;]+);/.exec(read("assets/js/term_list.js"))[1]);
  assert.deepEqual(buttons, steps);
});
