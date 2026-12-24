// tests/js/bot_mark.test.mjs — hugo/layouts/partials/extend_head.html の bot-mark 区間の単体テスト
//
// 自動アクセスに GA4 の traffic_type = bot を付ける判定。
// 固定する不変条件:
//   A. 画面 375x812 / 600x800 (縦横どちらも) かつ言語に日本語が無いときだけ目印を付ける
//   B. 目印は config より前に dataLayer に入る (自動の page_view にも載る)
//   C. 日本語 (ja / ja-XX、大文字も) が 1 つでもある・言語が取れない・画面が違う ときは付けない
//   D. 例外を出さない
//
// 実行: node --test tests/js/
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const HEAD = readFileSync(path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../hugo/layouts/partials/extend_head.html"), "utf8");

// GA4 の inline script を丸ごと取り出し、config まで含めて動かす
function gaScript() {
  const i = HEAD.indexOf("bot-mark:start");
  assert.ok(i > 0, "bot-mark 区間が無い");
  const open = HEAD.lastIndexOf("<script>", i);
  const close = HEAD.indexOf("</script>", i);
  return HEAD.slice(open + "<script>".length, close);
}

function run(nav, screen) {
  const window = { navigator: nav, screen };
  const ctx = { window, Date };
  ctx.dataLayer = undefined;
  vm.createContext(ctx);
  // inline script は window.dataLayer と裸の dataLayer を両方使うので、同じものを指させる
  vm.runInContext("var dataLayer; window.dataLayer = window.dataLayer || []; dataLayer = window.dataLayer;", ctx);
  vm.runInContext(gaScript(), ctx);
  const dl = ctx.window.dataLayer.map((a) => Array.from(a)).map((a) => [a[0], a[1]]);
  return { mark: ctx.window.omchaBotMark, dl };
}

const EN = { language: "en-US", languages: ["en-US", "en"] };

test("A/B: ボットは config より前に traffic_type = bot", () => {
  for (const sc of [{ width: 375, height: 812 }, { width: 812, height: 375 },
    { width: 800, height: 600 }, { width: 600, height: 800 }]) {
    const r = run(EN, sc);
    assert.equal(r.mark, 1);
    const set = r.dl.findIndex((a) => a[0] === "set");
    const cfg = r.dl.findIndex((a) => a[0] === "config");
    assert.ok(set >= 0 && cfg > set, JSON.stringify(r.dl));
    assert.equal(JSON.stringify(r.dl[set][1]), JSON.stringify({ traffic_type: "bot" }));
  }
});

test("C: 人には付けない", () => {
  const cases = [
    [{ language: "ja", languages: ["ja"] }, { width: 375, height: 812 }],
    [{ language: "en-US", languages: ["en-US", "JA-jp"] }, { width: 375, height: 812 }],
    [EN, { width: 390, height: 844 }],
    [{ language: "", languages: [] }, { width: 375, height: 812 }],
    [{}, {}],
    [EN, {}],
    [{ language: "ja", languages: ["ja"] }, { width: 800, height: 600 }],
    [EN, { width: 1280, height: 800 }],
    [EN, { width: 375, height: 600 }],
    [EN, { width: 800, height: 812 }],
    [{ language: "ja_JP" }, { width: 375, height: 812 }],
    [{ languages: [" ja "] }, { width: 375, height: 812 }],
  ];
  for (const [nav, sc] of cases) {
    const r = run(nav, sc);
    assert.equal(r.mark, 0, JSON.stringify(nav));
    assert.ok(!r.dl.some((a) => a[0] === "set"), JSON.stringify(nav));
    assert.ok(r.dl.some((a) => a[0] === "config"));
  }
});

test("A: languages が無く language だけ英語でも付ける", () => {
  assert.equal(run({ language: "en-GB" }, { width: 375, height: 812 }).mark, 1);
});

test("C: ja で始まる別の言語 (jav) は日本語ではない", () => {
  assert.equal(run({ language: "jav", languages: ["jav"] }, { width: 375, height: 812 }).mark, 1);
});

test("D: navigator が壊れていても config まで進む", () => {
  const bad = { get languages() { throw new Error("x"); } };
  const r = run(bad, { width: 375, height: 812 });
  assert.equal(r.mark, 0);
  assert.ok(r.dl.some((a) => a[0] === "config"));
});
