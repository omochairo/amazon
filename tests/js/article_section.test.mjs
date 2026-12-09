// tests/js/article_section.test.mjs — hugo/assets/js/article_section.js の単体テスト
//
// navi-brain#165 R0: 記事の H2 の到達 (article_section_view) と購入クリックの直前のセクション
// (article_click_section)。このテストが固定する不変条件:
//   A. H2 が画面内に連続 2 秒とどまったら slot = "h2:NN" を 1 回だけ送る
//   B. 2 秒に満たずに画面から外れた・タブが隠れたら送らない。戻ったら数え直す
//   C. アフィリエイトのリンクの押下で slot = "h2:NN|<CTA の slot>"。最初の H2 より上は 00
//   D. アフィリエイトでないリンクでは送らない
//   E. gtag が無くても・例外を投げても外に出さない
//   F. 本文の H2 が無いページでは何も登録しない。二重に読み込んでも 1 回だけ
//   G. パラメータは slot だけ (未登録のカスタムディメンションを作らない)
//
// 実行: node --test tests/js/
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const SRC = readFileSync(path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../hugo/assets/js/article_section.js"
), "utf8");
const ORIGIN = "https://navi.omcha.jp";

function makeEl({ tag = "a", attrs = {}, parent = null, top = 0, cls = "" } = {}) {
  const el = {
    tagName: tag.toUpperCase(),
    parentElement: parent,
    className: cls,
    top,
    getAttribute: (n) => (n in attrs ? attrs[n] : null),
    getBoundingClientRect: () => ({ top: el.top }),
    closest(sel) {
      let node = el;
      while (node) {
        if (sel === "a[href]" && node.tagName === "A" && node.getAttribute("href") !== null) return node;
        if (sel === ".sources-list" && (node.className || "").split(" ").includes("sources-list")) return node;
        node = node.parentElement;
      }
      return null;
    },
  };
  return el;
}

function load({ h2 = [], withGtag = true, withIO = true, gtagThrows = false, sandbox: existing = null } = {}) {
  const events = [];
  const listeners = [];
  const observed = [];
  const unobserved = [];
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  let ioCallback = null;
  const sandbox = existing || {
    window: { location: { href: ORIGIN + "/products/b0bsh34yr8/", origin: ORIGIN, pathname: "/products/b0bsh34yr8/" } },
    document: {
      readyState: "interactive",
      visibilityState: "visible",
      body: null,
      addEventListener: (type, fn, capture) => listeners.push({ type, fn, capture }),
      querySelectorAll: (sel) => (sel === ".post-single .post-content h2" ? h2 : []),
    },
    URL,
    setTimeout: (fn, ms) => { const id = nextId++; timers.set(id, { fn, at: now + ms }); return id; },
    clearTimeout: (id) => { timers.delete(id); },
  };
  if (!existing) {
    if (withGtag) {
      sandbox.window.gtag = (kind, name, params) => {
        if (gtagThrows) throw new Error("boom");
        events.push({ kind, name, params });
      };
    }
    if (withIO) {
      sandbox.IntersectionObserver = function (cb) {
        ioCallback = cb;
        this.observe = (t) => observed.push(t);
        this.unobserve = (t) => unobserved.push(t);
      };
    }
    sandbox.globalThis = sandbox;
    vm.createContext(sandbox);
  }
  vm.runInContext(SRC, sandbox);
  const advance = (ms) => {
    now += ms;
    for (const [id, t] of [...timers]) {
      if (t.at <= now) { timers.delete(id); t.fn(); }
    }
  };
  const intersect = (target, isIntersecting = true) => ioCallback([{ target, isIntersecting }]);
  const setVisibility = (state) => {
    sandbox.document.visibilityState = state;
    for (const l of listeners.filter((x) => x.type === "visibilitychange")) l.fn();
  };
  const click = (target) => {
    const l = listeners.find((x) => x.type === "click");
    assert.ok(l, "click listener was not registered");
    l.fn({ target });
  };
  return { events, listeners, observed, unobserved, sandbox, advance, intersect, setVisibility, click };
}

const h2s = (n) => Array.from({ length: n }, (_, i) => makeEl({ tag: "h2", top: 500 * (i + 1) }));

test("A: 連続 2 秒で h2:NN を 1 回だけ送る", () => {
  const h = h2s(3);
  const { events, advance, intersect, observed, unobserved } = load({ h2: h });
  assert.equal(observed.length, 3);
  intersect(h[1]);
  advance(1999);
  assert.equal(events.length, 0);
  advance(1);
  assert.equal(events.length, 1);
  assert.equal(events[0].name, "article_section_view");
  assert.deepEqual(Object.keys(events[0].params), ["slot"]); // G
  assert.equal(events[0].params.slot, "h2:02");
  assert.deepEqual(unobserved, [h[1]]);
  // また入っても 2 回目は送らない
  intersect(h[1], false);
  intersect(h[1]);
  advance(5000);
  assert.equal(events.length, 1);
});

test("A: 番号は 2 桁ゼロ埋め、100 個以上は桁が増える", () => {
  const h = h2s(120);
  const { events, advance, intersect } = load({ h2: h });
  intersect(h[0]);
  intersect(h[9]);
  intersect(h[109]);
  advance(2000);
  assert.deepEqual(events.map((e) => e.params.slot).sort(), ["h2:01", "h2:10", "h2:110"]);
});

test("B: 2 秒に満たずに画面から外れたら送らない。入り直すと数え直す", () => {
  const h = h2s(2);
  const { events, advance, intersect } = load({ h2: h });
  intersect(h[0]);
  advance(1500);
  intersect(h[0], false);
  advance(5000);
  assert.equal(events.length, 0);
  intersect(h[0]);
  advance(1500);
  assert.equal(events.length, 0);
  advance(500);
  assert.equal(events.length, 1);
});

test("B: タブが隠れたら取り消し、隠れている間は数えない。戻ったら数え直す", () => {
  const h = h2s(1);
  const { events, advance, intersect, setVisibility } = load({ h2: h });
  intersect(h[0]);
  advance(1500);
  setVisibility("hidden");
  advance(5000);
  assert.equal(events.length, 0);
  setVisibility("visible");
  advance(1999);
  assert.equal(events.length, 0);
  advance(1);
  assert.equal(events.length, 1);
});

test("B: 隠れたタブで画面に入っても数えない", () => {
  const h = h2s(1);
  const { events, advance, intersect, setVisibility } = load({ h2: h });
  setVisibility("hidden");
  intersect(h[0]);
  advance(5000);
  assert.equal(events.length, 0);
});

test("C: 購入リンクの押下で直前のセクションと CTA の slot を送る", () => {
  const h = h2s(3); // top: 500, 1000, 1500
  const { events, click } = load({ h2: h });
  const box = makeEl({ tag: "div", attrs: { "data-cta-slot": "price-card" } });
  click(makeEl({ attrs: { href: "https://www.amazon.co.jp/dp/B0BSH34YR8/?tag=x-22" }, parent: box, top: 1200 }));
  click(makeEl({ attrs: { href: "https://item.rakuten.co.jp/shop/x/" }, top: 100, cls: "competitor-cta" }));
  click(makeEl({ attrs: { href: "https://amzn.to/abc" }, top: 1500 }));
  const list = makeEl({ tag: "ul", cls: "sources-list" });
  click(makeEl({ attrs: { href: "https://store.shopping.yahoo.co.jp/s/x.html" }, parent: list, top: 9999 }));
  assert.deepEqual(events.map((e) => e.name), Array(4).fill("article_click_section"));
  assert.deepEqual(events.map((e) => e.params.slot),
    ["h2:02|price-card", "h2:00|competitor", "h2:03|body", "h2:03|source"]);
  assert.ok(events.every((e) => Object.keys(e.params).length === 1)); // G
});

test("C: リンクの中の要素を押しても拾う", () => {
  const h = h2s(1);
  const { events, click } = load({ h2: h });
  const a = makeEl({ attrs: { href: "https://www.amazon.co.jp/dp/B0BSH34YR8/" }, top: 800, cls: "m-sticky-buy" });
  click(makeEl({ tag: "span", parent: a, top: 0 }));
  assert.equal(events[0].params.slot, "h2:01|sticky");
});

test("D: アフィリエイトでないリンク・リンク以外では送らない", () => {
  const h = h2s(2);
  const { events, click } = load({ h2: h });
  for (const href of ["/products/b0bsh34yr8/", "https://omcha.jp/", "https://notamazon.co.jp.evil.com/", "mailto:a@b"]) {
    click(makeEl({ attrs: { href }, top: 800 }));
  }
  click(makeEl({ tag: "div" }));
  click(null);
  assert.equal(events.length, 0);
});

test("E: gtag が無くても例外を出さない", () => {
  const h = h2s(1);
  const { advance, intersect, click } = load({ h2: h, withGtag: false });
  assert.doesNotThrow(() => { intersect(h[0]); advance(3000); });
  assert.doesNotThrow(() => click(makeEl({ attrs: { href: "https://www.amazon.co.jp/dp/B0BSH34YR8/" } })));
});

test("E: gtag が例外を投げても外に出さない", () => {
  const h = h2s(1);
  const { advance, intersect, click } = load({ h2: h, gtagThrows: true });
  assert.doesNotThrow(() => { intersect(h[0]); advance(3000); });
  assert.doesNotThrow(() => click(makeEl({ attrs: { href: "https://www.amazon.co.jp/dp/B0BSH34YR8/" } })));
});

test("E: IntersectionObserver が無くてもクリックは数える", () => {
  const h = h2s(1);
  const { events, click } = load({ h2: h, withIO: false });
  click(makeEl({ attrs: { href: "https://www.amazon.co.jp/dp/B0BSH34YR8/" }, top: 900 }));
  assert.equal(events[0].params.slot, "h2:01|body");
});

test("F: 本文の H2 が無いページでは何も登録しない", () => {
  const { listeners, observed } = load({ h2: [] });
  assert.equal(listeners.length, 0);
  assert.equal(observed.length, 0);
});

test("F: 二重に読み込んでもリスナーは 1 本", () => {
  const h = h2s(1);
  const first = load({ h2: h });
  load({ sandbox: first.sandbox });
  assert.equal(first.listeners.filter((l) => l.type === "click").length, 1);
});
