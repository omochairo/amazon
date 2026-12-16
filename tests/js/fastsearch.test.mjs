// tests/js/fastsearch.test.mjs — hugo/assets/js/fastsearch.js (サイト内検索)
//
// 以前は (1) keyup でしか動かず、貼り付け・音声入力・変換候補のタップで結果が出ない、
// (2)「4歳 パズル」のような 2 語がほぼ 0 件、(3) 24 件で切った数を総数として出す、
// の 3 つがあった。Fuse はテーマ側の部品なので、部分一致だけの代役で試す。
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const SRC = readFileSync(
  path.resolve(path.dirname(fileURLToPath(import.meta.url)),
               "../../hugo/assets/js/fastsearch.js"), "utf8")
  .replace(/^import .*$/m, "const params = { fuseOpts: { limit: 3 } };");

const item = (title, content = "") => ({ title, content });

function boot(items, { value = "" } = {}) {
  const el = () => ({
    textContent: "", innerHTML: "", value: "", cards: [], handlers: {},
    addEventListener(t, f) { (this.handlers[t] ||= []).push(f); },
    appendChild(frag) { this.cards = frag.cards; },
    focus() {},
  });
  const els = { searchResults: el(), searchSummary: el(), searchInput: el() };
  els.searchInput.value = value;
  class Fuse {
    constructor(data) { this.data = data; }
    search(q) {
      if (q.length < 2) return [];
      return this.data.map((it, refIndex) => ({ item: it, refIndex }))
        .filter(r => (r.item.title + r.item.content).includes(q));
    }
  }
  class XMLHttpRequest {
    open() {}
    send() {
      Object.assign(this, { readyState: 4, status: 200, responseText: JSON.stringify(items) });
      this.onreadystatechange();
    }
  }
  const window = { location: { search: "" }, OmochaUtils: { renderProductCard: it => it.title } };
  const sandbox = {
    window, Fuse, XMLHttpRequest, URLSearchParams, console,
    document: {
      getElementById: id => els[id],
      addEventListener() {},
      createDocumentFragment: () => ({ cards: [], appendChild(c) { this.cards.push(c); } }),
    },
  };
  vm.runInContext(SRC, vm.createContext(sandbox));
  window.onload();
  const input = els.searchInput;
  return {
    type(q) { input.value = q; (input.handlers.input || []).forEach(f => f.call(input)); },
    cards: () => [...els.searchResults.cards],
    summary: () => els.searchSummary.textContent,
  };
}

test("キーを離さない入力 (貼り付け・音声・候補のタップ) でも検索する", () => {
  const p = boot([item("レゴ デュプロ"), item("積み木")]);
  p.type("レゴ");
  assert.deepEqual(p.cards(), ["レゴ デュプロ"]);
});

test("複数の語は、全部に当たる記事だけを出す (全角の空白も区切り)", () => {
  const p = boot([item("日本地図パズル", "5歳から"), item("動物パズル", "4歳から"), item("積み木", "4歳から")]);
  p.type("4歳　パズル");
  assert.deepEqual(p.cards(), ["動物パズル"]);
  assert.equal(p.summary(), "「4歳 パズル」の検索結果: 1 件");
});

test("1 文字の語は、含む記事があれば絞り込み、無ければ無視する", () => {
  const p = boot([item("プラレール 車両"), item("プラレール 大きな駅")]);
  p.type("プラレール 駅");
  assert.deepEqual(p.cards(), ["プラレール 大きな駅"]);
  p.type("プラレール 海");
  assert.equal(p.cards().length, 2);
});

test("語の重なりが無ければ、全体を 1 つの文字列として探す", () => {
  const p = boot([item("レゴ デュプロ"), item("積み木")]);
  p.type("レゴ 積み木");
  assert.match(p.summary(), /見つかりませんでした/);
});

test("半角カナをそろえて探す", () => {
  const p = boot([item("レゴ デュプロ")]);
  p.type("ﾚｺﾞ");
  assert.deepEqual(p.cards(), ["レゴ デュプロ"]);
});

test("表示の上限で切ったときは、総数と表示した数の両方を出す", () => {
  const p = boot([1, 2, 3, 4, 5].map(n => item(`レゴ ${n}`)));
  p.type("レゴ");
  assert.equal(p.cards().length, 3);
  assert.equal(p.summary(), "「レゴ」の検索結果: 5 件 (近い順に 3 件を表示)");
});

test("読み込み前に打っていた語は、準備ができた時点で検索する", () => {
  const p = boot([item("レゴ デュプロ")], { value: "レゴ" });
  assert.deepEqual(p.cards(), ["レゴ デュプロ"]);
});
