// tests/js/scroll_reveal.test.mjs — hugo/assets/js/scroll_reveal.js の図と購入ボタンの動き (navi-brain#293)
//
// 固定する不変条件:
//   A. 図は画面に入るまで .dp-wait、入ったら .dp-play になり、2 度目の交差では動かし直さない
//   B. レーダーを押すと、もう一度動く
//   C. 動きを減らす設定・IntersectionObserver の無い環境では .dp-wait を付けない (図が隠れたままにならない)
//   E. 一覧のカードのバーと値段の線も A・C と同じ (.cm-wait → .cm-play)
//   D. 購入ボタンは画面に入るたびに .is-shine が付き、出ると外れる
//
// 実行: node --test tests/js/
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const SRC = readFileSync(path.resolve(
  path.dirname(fileURLToPath(import.meta.url)), "../../hugo/assets/js/scroll_reveal.js"), "utf8");

function makeEl(radar = null) {
  const names = new Set();
  const el = {
    plays: 0,
    clicks: [],
    classList: {
      add: (...n) => n.forEach((x) => { names.add(x); if (x === "dp-play") el.plays += 1; }),
      remove: (...n) => n.forEach((x) => names.delete(x)),
      toggle: (n, on) => (on ? names.add(n) : names.delete(n)),
    },
    has: (n) => names.has(n),
    getBoundingClientRect: () => ({}),
    querySelector: () => radar,
    addEventListener: (_type, fn) => el.clicks.push(fn),
  };
  return el;
}

function load({ reduced = false, withIO = true, article = false } = {}) {
  const radar = makeEl();
  const panel = makeEl(radar);
  const button = makeEl();
  const card = makeEl();
  const heading = makeEl();
  const observers = [];
  class IO {
    constructor(cb) { this.cb = cb; this.targets = new Set(); observers.push(this); }
    observe(t) { this.targets.add(t); }
    unobserve(t) { this.targets.delete(t); }
  }
  const see = (target, isIntersecting) => observers.forEach((o) => {
    if (o.targets.has(target)) o.cb([{ target, isIntersecting }], o);
  });
  const sandbox = {
    document: {
      readyState: "complete",
      currentScript: { hasAttribute: (name) => article && name === "data-reveal" },
      querySelectorAll: (sel) => (sel.includes(".post-content h2") ? [heading] : sel.includes(".dp-axes") ? [panel] : sel.includes(".card-metrics") ? [card] : sel.includes(".buy-box-primary") ? [button] : []),
    },
    matchMedia: () => ({ matches: reduced }),
  };
  if (withIO) sandbox.IntersectionObserver = IO;
  sandbox.window = sandbox;
  vm.runInNewContext(SRC, sandbox);
  return { panel, radar, button, card, heading, see };
}

test("見出しのフェードインは商品ページだけ", () => {
  assert.ok(load({ article: true }).heading.has("scroll-reveal"));
  assert.ok(!load().heading.has("scroll-reveal"));
});

test("図は画面に入ったときに 1 回だけ動く", () => {
  const { panel, see } = load();
  assert.ok(panel.has("dp-wait") && !panel.has("dp-play"));
  see(panel, false);
  assert.ok(panel.has("dp-wait"));
  see(panel, true);
  assert.ok(panel.has("dp-play") && !panel.has("dp-wait"));
  see(panel, true);
  assert.equal(panel.plays, 1);
});

test("レーダーを押すともう一度動く", () => {
  const { panel, radar, see } = load();
  see(panel, true);
  radar.clicks.forEach((fn) => fn());
  assert.equal(panel.plays, 2);
});

test("動きを減らす設定・IntersectionObserver 無しでは図を隠さない", () => {
  for (const opts of [{ reduced: true }, { withIO: false }]) {
    const { panel } = load(opts);
    assert.ok(!panel.has("dp-wait") && !panel.has("dp-play"));
  }
});

test("購入ボタンは画面に入るたびに光る", () => {
  const { button, see } = load();
  see(button, true);
  assert.ok(button.has("is-shine"));
  see(button, false);
  assert.ok(!button.has("is-shine"));
  see(button, true);
  assert.ok(button.has("is-shine"));
});

test("カードのバーと値段の線は、画面に入ったときに 1 回だけ動く", () => {
  const { card, see } = load();
  assert.ok(card.has("cm-wait"));
  see(card, false);
  assert.ok(card.has("cm-wait") && !card.has("cm-play"));
  see(card, true);
  assert.ok(card.has("cm-play") && !card.has("cm-wait"));
  for (const opts of [{ reduced: true }, { withIO: false }]) assert.ok(!load(opts).card.has("cm-wait"));
});
