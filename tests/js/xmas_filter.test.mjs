// tests/js/xmas_filter.test.mjs — hugo/assets/js/xmas_filter.js (navi-brain#214 第 2 弾 3 章)。
//
// 固定したいのは:
//   A. 予算の境界 (10,000 円ちょうどは「〜10,000円」に入る) と、価格の分からない物は予算で絞ると出ない
//   B. 男女は並べ替えだけ (声の性別が合う物を先に、残りは元の順位のまま)
//   C. URL のクエリは知らないキー・値を捨て、ほかのクエリは残す
//   D. 診断へのリンクは診断の共有リンクの形 (w・a・i・b・p が揃う)
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const SRC = readFileSync(
  path.resolve(path.dirname(fileURLToPath(import.meta.url)),
               "../../hugo/assets/js/xmas_filter.js"), "utf8");

function load() {
  const sb = {};
  sb.window = sb;
  vm.createContext(sb);
  vm.runInContext(SRC, sb);
  return sb.OmochaXmasFilter;
}

const XF = load();

test("A. 予算の境界と価格不明", () => {
  assert.equal(XF.matches({ type: "build", price: 10000 }, { type: "", budget: "10000" }), true);
  assert.equal(XF.matches({ type: "build", price: 10001 }, { type: "", budget: "10000" }), false);
  assert.equal(XF.matches({ type: "build", price: 0 }, { type: "", budget: "3000" }), false);
  assert.equal(XF.matches({ type: "build", price: 0 }, { type: "", budget: "" }), true);
  assert.equal(XF.matches({ type: "think", price: 500 }, { type: "build", budget: "" }), false);
});

test("B. 男女は並べ替えだけ", () => {
  const rows = [
    { rank: 1, genders: ["girl"] },
    { rank: 2, genders: [""] },
    { rank: 3, genders: ["boy"] },
    { rank: 4, genders: ["boy", "girl"] },
  ];
  assert.deepEqual(Array.from(XF.order(rows, "boy"), (r) => r.rank), [3, 4, 1, 2]);
  assert.deepEqual(Array.from(XF.order(rows, ""), (r) => r.rank), [1, 2, 3, 4]);
  assert.equal(XF.order(rows, "girl").length, 4);
});

test("C. URL のクエリ", () => {
  const s = XF.readState("?type=build&budget=999&for=boy&x=1", ["build", "think"]);
  assert.equal(s.type, "build");
  assert.equal(s.budget, "");
  assert.equal(s.gender, "boy");
  assert.equal(XF.readState("?type=zzz&for=other", ["build"]).type, "");
  assert.equal(XF.readState("?q=100%", ["build"]).type, "");
  assert.equal(XF.writeState("?x=1&type=think", { type: "build", budget: "5000", gender: "" }),
               "?x=1&type=build&budget=5000");
  assert.equal(XF.writeState("", { type: "", budget: "", gender: "" }), "");
});

test("D. 診断へのリンク", () => {
  assert.equal(XF.diagUrl("3y", { type: "vehicle", budget: "" }, 10000),
               "/diagnosis/?w=gift&a=3y&i=vehicle&b=10000&p=balance");
  // 学年のページ (上限 1 万 5 千円) は診断の予算に無いので「こだわらない」
  assert.equal(XF.diagUrl("8y", { type: "", budget: "" }, 15000),
               "/diagnosis/?w=gift&a=8y&i=any&b=any&p=balance");
  assert.equal(XF.diagUrl("6-7y", { type: "", budget: "3000" }, 15000),
               "/diagnosis/?w=gift&a=6-7y&i=any&b=3000&p=balance");
});
