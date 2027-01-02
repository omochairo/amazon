// tests/js/product_page_ui.test.mjs — 商品ページの部品を実際の HTML で動かす。
//
// 対象: article_actions / mobile_sticky_cta / recently_viewed / article_feedback / score_explain /
//       wiki_tooltip (開閉) / price_chart。HTML は posts/single.html・mobile_sticky_cta.html・
//       post.md.j2・price_box.j2 が出す形を縮めたもの。
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { page, storage, event, plain, settle } from "./_dom.mjs";

const ASIN = "B0AAAAAAAA";
const URL_ = "https://navi.omcha.jp/products/b0aaaaaaaa/";
const FAV = "omcha:favorites:v1";
const CMP = "omcha:compare:asins";

// 関連商品のカードは自分とは別の点を持つ
const product = ({ score = ' data-ivs100="82"', off = "", buy = "" } = {}) => `
<ul id="menu"></ul>
<article class="post-single"><header class="post-header">
  <h1 class="post-title" data-product-name="つみき"${score}>つみきはどこで買える？</h1>
  <div class="article-actions" data-asin="${ASIN}">
    <button class="article-action-btn article-action-fav" aria-pressed="false"><span class="article-action-icon">♡</span><span class="article-action-label">お気に入り</span></button>
    <button class="article-action-btn article-action-compare" aria-pressed="false" aria-label="比較リストに追加"><span class="article-action-label">比較に追加</span></button>
  </div></header>
  <div class="post-content"><figure class="product-hero-image"><img src="/hero.jpg" alt="つみき"></figure>${buy}</div>
  <a class="product-card" href="/products/b0bbbbbbbb/" data-asin="B0BBBBBBBB" data-ivs100="55"><h3 class="product-card-title">別の品</h3></a>
</article>
<aside id="mobile-sticky-cta" data-asin="${ASIN}" data-min-price="2980" hidden>
  <button class="m-sticky-btn m-sticky-share"><span class="m-sticky-label">シェア</span></button>
  <button class="m-sticky-btn m-sticky-fav" aria-label="お気に入りに追加"><span class="m-sticky-icon">♡</span><span class="m-sticky-label">気になる</span></button>
  <button class="m-sticky-btn m-sticky-compare" aria-label="比較リストに追加"><span class="m-sticky-label">比較</span></button>
  <a class="m-sticky-btn m-sticky-buy" href="https://www.amazon.co.jp/dp/${ASIN}/"><span class="m-sticky-label"><span class="m-sticky-buy-label">最安値で見る</span>
    <span class="m-sticky-buy-price-row"><span class="m-sticky-buy-price">¥2,980</span>${off}</span></span></a>
</aside>`;
const ALL = ["favorites.js", "compare.js", "mobile_sticky_cta.js", "article_actions.js"];
const open = (html, opt = {}) => page(html, { url: URL_, scripts: ALL, ...opt });
const saved = (p) => JSON.parse(p.local.getItem(FAV)).snapshots[ASIN];

// ---------------------------------------------------------------- 点の取り違え
test("♡ (PC・スマホ) と「最近見た商品」は、関連カードではなく自分の点を記録する", () => {
  for (const btn of [".article-action-fav", ".m-sticky-fav"]) {
    const p = open(product());
    p.$(btn).click();
    assert.equal(saved(p).score, 82, btn);
    assert.equal(saved(p).title, "つみき");
    assert.equal(saved(p).min_price, 2980);
  }
  const r = page(product(), { url: URL_, scripts: ["recently_viewed.js"] });
  assert.equal(r.win.OmochaRecent.list()[0].score, 82);
});

test("点を付けていない商品は、関連カードの点を自分の点にしない", () => {
  const p = open(product({ score: "" }));
  p.$(".article-action-fav").click();
  assert.equal(saved(p).score, null);
  const r = page(product({ score: "" }), { url: URL_, scripts: ["recently_viewed.js"] });
  assert.equal(r.win.OmochaRecent.list()[0].score, null);
});

test("posts/single.html の題は自分の点を data-ivs100 に出す", () => {
  const t = readFileSync(new URL("../../hugo/layouts/posts/single.html", import.meta.url), "utf8");
  assert.match(t, /<h1 class="post-title[^\n]*with \.Params\.ivs_score_100 }} data-ivs100="{{ \. }}"/);
});

// ---------------------------------------------------------------- ボタンの同期
test("PC の ♡・比較を押すと、下メニュー・件数・読み上げの名前まで揃い、もう一度押すと戻る", () => {
  const p = open(product());
  p.$(".article-action-fav").click();
  p.$(".article-action-compare").click();
  assert.equal(p.$(".article-action-label").textContent, "保存済み");
  assert.equal(p.$(".m-sticky-fav .m-sticky-label").textContent, "保存済");
  assert.equal(p.$(".fav-menu-count").textContent, "1");
  assert.equal(p.$(".article-action-compare .article-action-label").textContent, "比較中 1/4");
  assert.equal(p.$(".article-action-compare").getAttribute("aria-label"), "比較リストから外す");
  assert.equal(p.$(".m-sticky-compare").getAttribute("aria-label"), "比較リストから外す");
  assert.equal(p.$(".m-sticky-fav").getAttribute("aria-label"), "お気に入りから外す");
  p.$(".article-action-fav").click();
  p.$(".article-action-compare").click();
  assert.equal(p.$(".article-action-label").textContent, "お気に入り");
  assert.equal(p.$(".article-action-compare").getAttribute("aria-label"), "比較リストに追加");
  assert.deepEqual(plain(p.win.OmochaCompare.list()), []);
});

test("下メニューの ♡・比較も押すたびに切り替わり、読み上げの名前が付いてくる", () => {
  const p = open(product());
  const fav = p.$(".m-sticky-fav"), cmp = p.$(".m-sticky-compare");
  fav.click(); cmp.click();
  assert.equal(fav.getAttribute("aria-label"), "お気に入りから外す");
  assert.equal(cmp.getAttribute("aria-label"), "比較リストから外す");
  assert.equal(p.$(".fav-menu-count").textContent, "1");
  fav.click(); cmp.click();
  assert.equal(fav.getAttribute("aria-label"), "お気に入りに追加");
  assert.equal(cmp.getAttribute("aria-pressed"), "false");
});

test("比較が 4 件埋まっているときは足さず、合図だけ出して消す", () => {
  const full = ["B000000001", "B000000002", "B000000003", "B000000004"];
  for (const [btn, cls] of [[".article-action-compare", "article-action-flash"], [".m-sticky-compare", "m-sticky-flash"]]) {
    const p = open(product(), { local: storage({ [CMP]: full }) });
    p.$(btn).click();
    assert.deepEqual(plain(p.win.OmochaCompare.list()), full);
    assert.equal(p.$(btn).classList.contains(cls), true);
    p.time.tick(800);
    assert.equal(p.$(btn).classList.contains(cls), false);
  }
});

test("「戻る」で復元されたとき・別のタブで変わったときは、保存されている状態に合わせ直す", () => {
  const p = open(product());
  const put = (asins) => p.local.setItem(FAV, JSON.stringify({ asins, snapshots: {} }));
  put([ASIN]);
  p.emit("pageshow", { persisted: false });
  assert.equal(p.$(".m-sticky-fav").getAttribute("aria-pressed"), "false");
  p.emit("pageshow", { persisted: true });
  assert.equal(p.$(".m-sticky-fav").getAttribute("aria-pressed"), "true");
  assert.equal(p.$(".article-action-fav").getAttribute("aria-pressed"), "true");
  assert.equal(p.$(".fav-menu-count").textContent, "1");
  put([]);
  p.emit("storage", { key: FAV });
  assert.equal(p.$(".article-action-fav").getAttribute("aria-pressed"), "false");
  assert.equal(p.$(".fav-menu-count").textContent, "0");
});

// ---------------------------------------------------------------- 下の購入ボタン
const box = (site, kind, price) => `<div class="buy-box"><a class="buy-box-primary" href="https://shop.example/x" data-buy-site="${site}" data-buy-kind="${kind}" data-buy-price="${price}">買う</a></div>`;
const OFF = '<span class="m-sticky-off">30%OFF</span>';

test("OFF% は Amazon の最安の横にだけ出し、楽天・Yahoo の価格や金額の無い行き先には出さない", () => {
  const off = (...a) => !!open(product({ off: OFF, buy: box(...a) })).$(".m-sticky-off");
  assert.equal(off("Amazon", "cheapest", 2980), true);
  assert.equal(off("楽天市場", "cheapest", 2500), false);
  assert.equal(off("Yahoo!ショッピング", "cheapest", 2500), false);
  assert.equal(off("Amazon", "search", 0), false);
  assert.equal(!!open(product({ off: OFF })).$(".m-sticky-off"), true); // 箱が無ければ Amazon 直リンクのまま
});

test("下の購入ボタンは主ボタンの行き先・店名・金額に揃う", () => {
  const p = open(product({ buy: box("楽天市場", "cheapest", 2500) }));
  const a = p.$(".m-sticky-buy");
  assert.equal(a.href, "https://shop.example/x");
  assert.equal(p.$(".m-sticky-buy-label").textContent, "楽天市場 最安");
  assert.equal(p.$(".m-sticky-buy-price").textContent, "¥2,500");
  assert.equal(a.getAttribute("aria-label"), "楽天市場で購入する（最安 2,500円）");
  const s = open(product({ buy: box("Amazon", "search", 0) }));
  assert.equal(s.$(".m-sticky-buy-label").textContent, "Amazonで検索");
  assert.equal(s.$(".m-sticky-buy-price-row").style.display, "none");
});

test("シェア: 共有機能 → コピー → 手で写す、の順に使えるものを使う", async () => {
  const shared = [];
  const a = open(product(), { globals: { navigator: { share: async (d) => { shared.push(d); } } } });
  a.$(".m-sticky-share").click(); await settle();
  assert.equal(shared[0].url, URL_);
  assert.equal(a.$(".m-sticky-share .m-sticky-label").textContent, "シェア済");
  a.time.tick(1600);
  assert.equal(a.$(".m-sticky-share .m-sticky-label").textContent, "シェア");
  const copied = [];
  const b = open(product(), { globals: { navigator: { clipboard: { writeText: async (t) => { copied.push(t); } } } } });
  b.$(".m-sticky-share").click(); await settle();
  assert.deepEqual(copied, [URL_]);
  const asked = [];
  const deny = { clipboard: { writeText: async () => { throw new Error("denied"); } } };
  const c = open(product(), { globals: { navigator: deny, prompt: (_, u) => asked.push(u) } });
  c.$(".m-sticky-share").click(); await settle();
  assert.deepEqual(asked, [URL_]);
});

// ---------------------------------------------------------------- 最近見た商品
const RECENT = "omcha:recent:v1";
const MOUNT = '<section class="recently-viewed-mount" hidden><div class="recently-viewed-grid"></div></section>';
const rec = (asin, o = {}) => ({ asin, title: asin, url: `/products/${asin.toLowerCase()}/`, ...o });

test("最近見た商品: 今の商品を除いて並べ、× で 1 件ずつ消え、0 件で欄ごと隠れる", () => {
  const local = storage({ [RECENT]: [rec(ASIN), rec("B0BBBBBBBB", { score: 70, min_price: 1200 }), rec("B0CCCCCCCC")] });
  const p = page(MOUNT, { url: URL_, local, scripts: ["recently_viewed.js"] });
  assert.deepEqual(p.$$(".recently-viewed-item").map((e) => e.getAttribute("data-asin")), ["B0BBBBBBBB", "B0CCCCCCCC"]);
  assert.match(p.$(".recently-viewed-meta").textContent, /70点.*¥1,200/);
  p.$(".recently-viewed-remove").click();
  assert.equal(p.$$(".recently-viewed-item").length, 1);
  p.$(".recently-viewed-remove").click();
  assert.equal(p.$(".recently-viewed-mount").hidden, true);
});

test("最近見た商品: 題の < や \" は文字のまま出し、「戻る」で復元されたら描き直す", () => {
  const p = page(MOUNT, { local: storage({ [RECENT]: [rec("B0BBBBBBBB", { title: '<b>"木"</b>', image: '/a.jpg" onerror="x' })] }), scripts: ["recently_viewed.js"] });
  assert.equal(p.$(".recently-viewed-title").textContent, '<b>"木"</b>');
  assert.equal(p.$(".recently-viewed-image").getAttribute("onerror"), null);
  p.local.setItem(RECENT, JSON.stringify([rec("B0CCCCCCCC")]));
  p.emit("pageshow", { persisted: true });
  assert.equal(p.$(".recently-viewed-title").textContent, "B0CCCCCCCC");
});

// ---------------------------------------------------------------- 感想のボタン
for (const [name, html, btn, thanks, key, ev] of [
  ["article_feedback.js", '<div class="post-content"></div>', ".article-fb-btn", ".article-fb-thanks", "omcha_article_feedback", "article_feedback"],
  ["score_explain.js", '<div><div class="score-breakdown-doc"></div></div>', ".score-fb-btn", ".score-fb-thanks", "omcha_score_feedback", "score_feedback"],
]) {
  test(`${name}: 1 回だけ数え、次に来たときは押した状態で出す`, () => {
    const p = page(html, { url: URL_, scripts: [name] });
    p.$(btn).click();
    p.$(btn).click();
    assert.equal(p.calls.gtag.filter((c) => c[1] === ev).length, 1);
    assert.equal(p.$(thanks).hidden, false);
    assert.equal(p.doc.activeElement, p.$(thanks));   // 押したボタンは無効になるので、フォーカスはお礼へ
    assert.ok(JSON.parse(p.local.getItem(key))["/products/b0aaaaaaaa/"].v);
    const again = page(html, { url: URL_, local: p.local, scripts: [name] });
    assert.equal(again.$(btn).disabled, true);
    assert.equal(again.$(btn).classList.contains("is-chosen"), true);
    assert.equal(again.doc.activeElement, again.body);   // 開いただけではフォーカスを動かさない
    const other = page(html, { url: "https://navi.omcha.jp/products/b0bbbbbbbb/", local: p.local, scripts: [name] });
    assert.equal(other.$(btn).disabled, false);
  });
  test(`${name}: 保存が壊れている・保存できない・計測が無いときも動く`, () => {
    const p = page(html, { url: URL_, local: storage({ [key]: "{" }), scripts: [name], globals: { gtag: undefined } });
    p.local.setItem = () => { throw new Error("QuotaExceededError"); };
    p.$(btn).click();
    assert.equal(p.$(thanks).hidden, false);
  });
  test(`${name}: 2 度読み込んでも 1 つ、置き場所が無いページには出さない`, () => {
    const p = page(html, { url: URL_, scripts: [name, name] });
    assert.equal(p.$$(thanks).length, 1);
    assert.equal(page("<p></p>", { scripts: [name] }).$(btn), null);
  });
}

test("score_explain.js: 点を付けていない品には出さず、説明へのリンクは押した数を送る", () => {
  assert.equal(page('<p class="no-score-item"></p><div class="hero-score"></div>', { scripts: ["score_explain.js"] }).$(".score-explain-cta"), null);
  const p = page('<div><div class="hero-score"></div></div>', { scripts: ["score_explain.js"] });
  p.$(".score-explain-link").click();
  assert.equal(p.calls.gtag[0][2].content_type, "about_score");
});

// ---------------------------------------------------------------- 用語の解説
async function wiki() {
  const p = page('<div class="post-content"><p><button class="wiki-term" data-term="知育">知育</button></p></div>', { scripts: ["wiki_tooltip.js"],
    globals: { fetch: async () => ({ ok: false }) } });
  await settle();
  p.win.__wikiTooltip.state.cache = { entries: { 知育: { type: "wikipedia", title: "知育", url: "https://ja.wikipedia.org/x", extract: "説明" } } };
  p.$(".wiki-term").focus();
  p.$(".wiki-term").click();
  p.time.tick(60);
  return p;
}

test("解説: 開くと題・説明・出典が出て、× にフォーカスが移る", async () => {
  const p = await wiki();
  assert.equal(p.$(".wiki-sheet__title").textContent, "知育");
  assert.equal(p.$(".wiki-sheet__extract").textContent, "説明");
  assert.match(p.$(".wiki-sheet__license").textContent, /CC BY-SA/);
  assert.equal(p.doc.activeElement, p.$(".wiki-sheet__close"));
  assert.deepEqual(p.calls.history, [["push", undefined]]);
});

test("解説: × でも背景でも Esc でも、開くときに積んだ履歴を 1 つ戻す", async () => {
  for (const how of [(p) => p.$(".wiki-sheet__close").click(), (p) => p.$(".wiki-overlay").click(), (p) => p.key("Escape")]) {
    const p = await wiki();
    how(p);
    assert.deepEqual(p.calls.history.at(-1), ["back"]);
    p.time.tick(240);
    assert.equal(p.$(".wiki-sheet"), null);
    assert.equal(p.doc.activeElement, p.$(".wiki-term"));
  }
});

test("解説: 「戻る」で閉じたときは、もう 1 つ戻らない", async () => {
  const p = await wiki();
  p.emit("popstate");
  p.time.tick(240);
  assert.equal(p.$(".wiki-sheet"), null);
  assert.equal(p.calls.history.filter(([k]) => k === "back").length, 0);
});

test("解説: つまみを引くときは CSS の中央寄せ (transform) を上書きせず、50px を超えたら閉じる", async () => {
  const p = await wiki();
  const sheet = p.$(".wiki-sheet"), handle = p.$(".wiki-sheet__handle");
  handle.dispatchEvent(event("mousedown", { clientY: 100 }));
  p.doc.dispatchEvent(event("mousemove", { clientY: 130 }));
  assert.equal(sheet.style.transform, undefined);
  assert.equal(sheet.style.translate, "0 30px");
  p.doc.dispatchEvent(event("mouseup"));
  assert.equal(sheet.style.translate, "");
  handle.dispatchEvent(event("mousedown", { clientY: 100 }));
  p.doc.dispatchEvent(event("mousemove", { clientY: 160 }));
  p.doc.dispatchEvent(event("mouseup"));
  p.time.tick(240);
  assert.equal(p.$(".wiki-sheet"), null);
});

test("解説: Tab はシートの中で回る", async () => {
  const p = await wiki();
  const close = p.$(".wiki-sheet__close"), link = p.$(".wiki-sheet__link");
  p.key("Tab", { shiftKey: true });
  assert.equal(p.doc.activeElement, link);
  p.key("Tab");
  assert.equal(p.doc.activeElement, close);
});

// ---------------------------------------------------------------- 値段の動き
const chart = (cls = "pc--flip") => `<div class="price-history-block ${cls}">
  <input id="pc-own" type="radio"><div class="pc-switch"></div><div class="pc-more"></div>
  <div class="pc-face--keepa"><span class="pc-keepa"><img src="https://graph.keepa.com/pricehistory.png?asin=x"></span></div>
  <div class="pc-plot" data-from="2026-12-01" data-to="2026-12-11" data-low="1000" data-high="2000">
    <div class="pc-area"></div><i class="pc-oos"></i></div>
  <table class="price-history-table"><tbody>
    <tr><td>2026-12-06</td><td>1,500 円</td></tr><tr><td>2026-12-01</td><td>2,000 円</td></tr><tr><td>2026-12-08</td><td>—</td></tr>
  </tbody></table></div>`;
function openChart(cls) {
  const p = page(chart(cls));
  p.$(".pc-oos").style = { left: "90%", width: "10%" };
  p.$$("tr").forEach((tr) => { tr.cells = tr.children; });
  Object.assign(p.$(".pc-area"), { clientWidth: 200, getBoundingClientRect: () => ({ left: 0, width: 200 }) });
  p.load("price_chart.js");
  p.at = (x) => { p.$(".pc-area").dispatchEvent(event("pointermove", { clientX: x })); return p.$(".pc-tip").textContent; };
  return p;
}

test("値段の図: なぞった日の値段を出し、在庫切れの帯では値段を出さない", () => {
  const p = openChart();
  assert.equal(p.at(20), "2,000 円　12/2");
  assert.equal(p.at(120), "1,500 円　12/7");
  assert.equal(p.$(".pc-hair").querySelector("b").style.top, "50%");
  assert.equal(p.at(190), "在庫切れ　12/10");
  assert.equal(p.$(".pc-hair").querySelector("b").hidden, true);
});

test("値段の図: 矢印キーで 1 日ずつ動き、端で止まり、離れると消える", () => {
  const p = openChart();
  const area = p.$(".pc-area");
  p.at(0);
  p.key("ArrowRight", { target: area });
  assert.equal(area.getAttribute("aria-valuetext"), "12月2日 2,000 円");
  p.key("ArrowLeft", { target: area }); p.key("ArrowLeft", { target: area });
  assert.equal(area.getAttribute("aria-valuenow"), "0");
  area.dispatchEvent(event("blur"));
  assert.equal(p.$(".pc-tip").hidden, true);
});

test("値段の図: Keepa に記録が無い品 (幅 500 の画像) は、Keepa の側だけを隠す", () => {
  const p = openChart();
  const img = p.$(".pc-keepa img");
  img.naturalWidth = 720; img.dispatchEvent(event("load"));
  assert.equal(p.$(".pc-switch").hidden, false);
  img.naturalWidth = 500; img.dispatchEvent(event("load"));
  assert.equal(p.$(".pc-switch").hidden, true);
  assert.equal(p.$("#pc-own").checked, true);
  assert.equal(p.$(".price-history-block").hidden, false);
  const flat = openChart("pc--flat");
  flat.$(".pc-keepa img").dispatchEvent(event("error"));
  assert.equal(flat.$(".pc-more").hidden, true);
  const only = openChart("pc--keepa");
  only.$(".pc-keepa img").dispatchEvent(event("error"));
  assert.equal(only.$(".price-history-block").hidden, true);
});

// ---------------------------------------------------------------- 保存の中身が想定外の形 (amazon#14869)
const ODD = ["null", "[]", "{}", "1", '"x"', "[null]", '{"asins":null,"snapshots":null}', '{"asins":{},"snapshots":["x"]}', '{"sources":{"A":null}}', "{"];

test("保存の中身がどんな形でも、♡・比較・最近見た商品・おすすめは止まらず、次の記録も残る", () => {
  for (const raw of ODD) {
    const keys = ["omcha:favorites:v1", "omcha:compare:asins", "omcha:recent:v1", "omcha:reco:v1"];
    const p = page('<ul id="menu"></ul>', { local: storage(Object.fromEntries(keys.map((k) => [k, raw]))),
      scripts: ["favorites.js", "compare.js", "recently_viewed.js", "home_reco.js"] });
    const { OmochaFavorites: f, OmochaCompare: c, OmochaRecent: r, OmochaReco: o } = p.win;
    assert.deepEqual([f.count(), c.count(), r.list().length, o.list().length], [0, 0, 0, 0], raw);
    assert.equal(p.$(".fav-menu-count").textContent, "0", raw);
    f.add("B0AAAAAAAA", { title: "つみき" });
    c.add("B0AAAAAAAA");
    r.push({ asin: "B0AAAAAAAA" });
    assert.equal(f.snapshot("B0AAAAAAAA").title, "つみき", raw);
    assert.deepEqual([f.count(), c.count(), r.list().length], [1, 1, 1], raw);
  }
});

test("感想: 保存が配列や文字列になっていても、押した評価が残る", () => {
  for (const raw of ["[]", '"x"', "null", "1"]) {
    for (const [name, html, btn, key] of [["article_feedback.js", '<div class="post-content"></div>', ".article-fb-btn", "omcha_article_feedback"],
      ["score_explain.js", '<div><div class="score-breakdown-doc"></div></div>', ".score-fb-btn", "omcha_score_feedback"]]) {
      const p = page(html, { url: URL_, local: storage({ [key]: raw }), scripts: [name] });
      p.$(btn).click();
      assert.ok(JSON.parse(p.local.getItem(key))["/products/b0aaaaaaaa/"].v, name + raw);
    }
  }
});
