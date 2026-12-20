// tests/js/recently_viewed.test.mjs — hugo/assets/js/recently_viewed.js の2つの回帰防止。
//
// A. compare.js / favorites.js と同じ (localStorage || sessionStorage) 読み込みバグ。
// B. 商品ページ経由で自動記録される「最近見た商品」の min_price が常に null の
//    ままで、最安値ラベルが一切表示されなかった問題。#mobile-sticky-cta の
//    data-min-price から拾うように直した。
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const SRC = readFileSync(
  path.resolve(path.dirname(fileURLToPath(import.meta.url)),
               "../../hugo/assets/js/recently_viewed.js"), "utf8");

function memStorage() {
  const data = new Map();
  return { getItem: (k) => (data.has(k) ? data.get(k) : null), setItem: (k, v) => data.set(k, v) };
}
function throwingStorage() {
  return { getItem() { return null; }, setItem() { throw new Error("QuotaExceededError"); } };
}

function bootIdle(storage) {
  // readyState を "loading" にして boot() (自動 push / render) を走らせず
  // push/list を直接呼んで検証する (ストレージ fallback のテスト用)。
  const sandbox = {
    document: { readyState: "loading", addEventListener() {} },
    window: { location: { pathname: "/" } },
    localStorage: storage.local,
    sessionStorage: storage.session,
    console,
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);
  return sandbox;
}

test("A: localStorage.setItem が失敗しても、ページ再読み込み後に sessionStorage から読み戻せる", () => {
  const session = memStorage();
  const page1 = bootIdle({ local: throwingStorage(), session });
  assert.equal(page1.window.OmochaRecent.push({ asin: "B0AAAAAAAA" }), true);

  const page2 = bootIdle({ local: throwingStorage(), session });
  const list = Array.from(page2.window.OmochaRecent.list());
  assert.equal(list.length, 1);
  assert.equal(list[0].asin, "B0AAAAAAAA");
});

test("B: 商品ページ訪問時、#mobile-sticky-cta の data-min-price から最安値を拾って記録する", () => {
  const stickyBar = { getAttribute: (n) => (n === "data-min-price" ? "2980" : null) };
  const sandbox = {
    document: {
      readyState: "complete",
      title: "テスト商品ページ",
      addEventListener() {},
      querySelector: () => null, // .post-title / img / [data-ivs100] は無し
      querySelectorAll: () => [], // .recently-viewed-mount 無し (render は no-op)
      getElementById: (id) => (id === "mobile-sticky-cta" ? stickyBar : null),
    },
    window: {
      location: { pathname: "/products/b0aaaaaaaa/" },
      dispatchEvent() {},
    },
    Event: class { constructor(type) { this.type = type; } },
    localStorage: memStorage(),
    sessionStorage: memStorage(),
    console,
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);

  const list = Array.from(sandbox.window.OmochaRecent.list());
  assert.equal(list.length, 1);
  assert.equal(list[0].asin, "B0AAAAAAAA");
  assert.equal(list[0].min_price, 2980, "data-min-price から最安値が入る (回帰防止)");
});

function bootArticle(h1) {
  const sandbox = {
    document: {
      readyState: "complete",
      title: "テスト商品ページ",
      addEventListener() {},
      querySelector: (sel) => (sel === ".post-title" ? h1 : null),
      querySelectorAll: () => [],
      getElementById: () => null,
    },
    window: {
      location: { pathname: "/products/b0aaaaaaaa/" },
      dispatchEvent() {},
    },
    Event: class { constructor(type) { this.type = type; } },
    localStorage: memStorage(),
    sessionStorage: memStorage(),
    console,
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);
  return Array.from(sandbox.window.OmochaRecent.list());
}

test("C: H1 に data-product-name があれば、それを題として記録する", () => {
  const h1 = {
    textContent: "  レゴ クラシックはどこで買える？在庫と価格を毎日チェック  ",
    getAttribute: (n) => (n === "data-product-name" ? "レゴ クラシック" : null),
  };
  const list = bootArticle(h1);
  assert.equal(list[0].title, "レゴ クラシック");
});

test("D: data-product-name が無ければ従来どおり H1 の文字を記録する", () => {
  const h1 = { textContent: "  長い題  ", getAttribute: () => null };
  const list = bootArticle(h1);
  assert.equal(list[0].title, "長い題");
});

function bootWithStored(pathname, stored, notFound) {
  const local = memStorage();
  local.setItem("omcha:recent:v1", JSON.stringify(stored));
  const sandbox = {
    document: {
      readyState: "complete",
      title: notFound ? NOT_FOUND_TITLE : "テスト商品ページ",
      addEventListener() {},
      querySelector: (sel) => (notFound && sel === ".not-found-page" ? {} : null),
      querySelectorAll: () => [],
      getElementById: () => null,
    },
    window: { location: { pathname }, dispatchEvent() {} },
    Event: class { constructor(type) { this.type = type; } },
    localStorage: local,
    sessionStorage: memStorage(),
    console,
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);
  return Array.from(sandbox.window.OmochaRecent.list(), (r) => r.asin);
}
const NOT_FOUND_TITLE = "404 Page not found | おもちゃいろ 比較ナビ";
const OK = { asin: "B0BBBBBBBB", title: "ある商品", url: "/products/b0bbbbbbbb/" };

test("E: 404 ページは /products/<asin>/ でも記録しない", () => {
  assert.deepEqual(bootWithStored("/products/b0aaaaaaaa/", [OK], true), ["B0BBBBBBBB"]);
});

test("F: 記録済みの商品が 404 になっていたら、その商品だけ消す", () => {
  const gone = { asin: "B0AAAAAAAA", title: "外した商品", url: "/products/b0aaaaaaaa/" };
  assert.deepEqual(bootWithStored("/products/b0aaaaaaaa/", [gone, OK], true), ["B0BBBBBBBB"]);
});

test("G: 以前の版が 404 から記録した分は、どのページを開いても消える", () => {
  const bad = { asin: "B0AAAAAAAA", title: NOT_FOUND_TITLE, url: "/products/b0aaaaaaaa/" };
  const noTitle = { asin: "B0CCCCCCCC", title: null };
  assert.deepEqual(bootWithStored("/", [bad, OK, noTitle], false), ["B0BBBBBBBB", "B0CCCCCCCC"]);
});

test("H: 404 の目印がテンプレートの実物と一致する", () => {
  const tpl = readFileSync(
    path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../hugo/layouts/404.html"), "utf8");
  assert.match(tpl, /class="not-found-page"/);
  assert.match(SRC, /querySelector\("\.not-found-page"\)/);
});
