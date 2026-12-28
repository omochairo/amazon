// tests/js/product_card.test.mjs — hugo/assets/js/utils/product-card.js の「4 軸のバーと値段の図」。
//
// 固定する動作:
//   A. 4 軸の点がそろっていればバーを出し、1 つでも無ければ (点を付けない品) 出さない
//   B. 名前と点が先、バーが後 (CSS でバーが 1 段を使うので、名前と重ならない)
//   C. 並べ替えで描き直しても、最初から出ていたカードの値段の図が消えない
//   D. 初めて出てくる商品の図は小分けのファイルから足す。同じファイルは 1 回だけ取り、取れなくても落ちない
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const SRC = readFileSync(path.resolve(
  path.dirname(fileURLToPath(import.meta.url)), "../../hugo/assets/js/utils/product-card.js"), "utf8");

const HOLD = '<span class="cm-hold"></span>';
const AXES = { maker: 3, learn: 5, variety: 4, longevity: 2 };

// drawn: 最初から HTML にあるカード { ASIN: .card-metrics の中身 }。files: { "/card-charts/1.json": {...} }
function load(drawn = {}, files = {}) {
  const asked = [];
  const metrics = Object.entries(drawn).map(([asin, innerHTML]) => ({
    innerHTML, closest: () => ({ getAttribute: () => asin }),
  }));
  const window = {
    document: {
      querySelectorAll: (sel) => (sel.includes(".card-metrics") ? metrics : []),
      createElement: () => {
        const box = {
          added: "",
          insertAdjacentHTML(_, html) { box.added += html; },
          querySelector: () => ({ remove() { box.added = box.added.replace(HOLD, ""); } }),
        };
        return { box, setAttribute() {}, querySelector: (q) => (q === ".card-metrics" ? box : null), innerHTML: "" };
      },
    },
  };
  const fetch = async (url) => {
    asked.push(url);
    if (files[url] === "offline") throw new Error("offline");
    return { ok: url in files, json: async () => files[url] };
  };
  vm.runInNewContext(SRC, { window, document: window.document, fetch });
  return { ...window.OmochaUtils, asked };
}

test("4 軸がそろっている品だけバーが出る", () => {
  const { axisBars } = load();
  assert.equal(axisBars(AXES).match(/score-minichart-row/g).length, 4);
  for (const ax of [undefined, null, {}, { ...AXES, maker: 0 }, { learn: 5 }]) assert.equal(axisBars(ax), "");
});

test("バーの長さは点の 20% ずつ。名前と点のあとにバーが来る", () => {
  const html = load().axisBars(AXES);
  assert.deepEqual([...html.matchAll(/width:(\d+)%/g)].map((m) => m[1]), ["60", "100", "80", "40"]);
  const first = html.split("score-minichart-row")[1];
  assert.ok(first.indexOf("-label") < first.indexOf("-value") && first.indexOf("-value") < first.indexOf("-bar"));
});

const item = (asin, ivs_axes) => ({ permalink: `https://navi.omcha.jp/products/${asin}/`, title: "x", ivs_axes });

test("描き直したカードに、最初の値段の図を戻す。点を付けない品にはバーを出さない", () => {
  const { renderProductCard, asked } = load({ B0000000A1: "<figure>図</figure>" });
  assert.ok(renderProductCard(item("b0000000a1", AXES)).innerHTML.includes('<div class="card-metrics"><figure>図</figure></div>'));
  assert.deepEqual(asked, []);
  const other = renderProductCard(item("b0000000b1", AXES)).innerHTML;
  assert.ok(other.includes('<div class="card-metrics"><div class="score-minichart" role="group"') && !other.includes("図"));
  assert.ok(renderProductCard(item("b0000000c1", undefined)).innerHTML.includes('<div class="card-metrics"></div>'));
});

test("初めて出てくる商品の図を、最後の 1 文字のファイルから足す", async () => {
  const { renderProductCard, asked } = load({}, {
    "/card-charts/x.json": { B00000001X: "<figure>1</figure>", B00000002X: "<figure>2</figure>" }, "/card-charts/9.json": "offline",
  });
  const cards = ["b00000001x", "b00000002x", "b00000003x", "b000000009", "b000000007"].map((a) => renderProductCard(item(a, AXES)));
  assert.deepEqual(cards.map((c) => c.box.added), Array(5).fill(HOLD));     // 届くまで場所を取っておく
  await new Promise((r) => setTimeout(r, 5));
  assert.deepEqual(cards.map((c) => c.box.added), ["<figure>1</figure>", "<figure>2</figure>", "", "", ""]);
  assert.deepEqual(asked, ["/card-charts/x.json", "/card-charts/9.json", "/card-charts/7.json"]);
  renderProductCard(item("b000000009", AXES));    // 通信に失敗したファイルは、次に描くときに取り直す
  assert.equal(asked.length, 4);
});
