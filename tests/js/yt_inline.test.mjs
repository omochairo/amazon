// tests/js/yt_inline.test.mjs — hugo/assets/js/yt_inline.js
//
// 動画のサムネイル (a.yt-thumb-link / a.cmp-video) を押したら、YouTube へ移さず
// その場で埋め込みプレイヤーに差し替える。固定すること:
//   A. 普通のクリックは遷移を止め、youtube-nocookie の iframe (autoplay・playsinline) に差し替える
//   B. 新しいタブで開く操作 (Ctrl/⌘/Shift/中ボタン) は止めない
//   C. 対象外のリンク・動画 ID が読めないリンクは触らない
//   D. gtag があれば video_play を送る
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const SRC = readFileSync(
  path.resolve(path.dirname(fileURLToPath(import.meta.url)),
               "../../hugo/assets/js/yt_inline.js"), "utf8");

function makeEl(tag) {
  const attrs = {};
  return {
    tagName: tag.toUpperCase(), className: "", textContent: "", children: [],
    setAttribute: (k, v) => { attrs[k] = v; },
    getAttribute: (k) => attrs[k],
    appendChild(c) { this.children.push(c); c.parentNode = this; return c; },
    attrs,
  };
}

function setup({ cls = "yt-thumb-link", href = "https://www.youtube.com/watch?v=abcDEF12345", title = "遊び方の動画", gtag = true } = {}) {
  const events = [];
  let handler = null;
  const parent = {
    replaced: null, inserted: null,
    replaceChild(n, o) { this.replaced = { n, o }; n.parentNode = this; },
    insertBefore(n) { this.inserted = n; },
  };
  const span = { textContent: title };
  const a = {
    parentNode: parent,
    getAttribute: (k) => (k === "href" ? href : null),
    classList: { contains: (c) => cls.split(" ").includes(c) },
    querySelector: (sel) => (sel === ".cmp-video-title" ? (cls === "cmp-video" ? span : null) : span),
  };
  const sandbox = {
    document: {
      createElement: makeEl,
      addEventListener: (type, fn) => { if (type === "click") handler = fn; },
    },
    window: {},
  };
  if (gtag) sandbox.window.gtag = (...args) => events.push(args);
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);
  const isTarget = ["yt-thumb-link", "cmp-video"].includes(cls);
  function click(extra = {}) {
    let prevented = false;
    const e = {
      button: 0, defaultPrevented: false,
      target: { closest: () => (isTarget ? a : null) },
      preventDefault: () => { prevented = true; },
      ...extra,
    };
    handler(e);
    return prevented;
  }
  return { click, parent, events };
}

test("A: 押すとその場の iframe に差し替える", () => {
  const { click, parent } = setup();
  assert.equal(click(), true);
  const box = parent.replaced.n;
  assert.match(box.className, /yt-embed/);
  const f = box.children[0];
  assert.equal(f.src, "https://www.youtube-nocookie.com/embed/abcDEF12345?autoplay=1&playsinline=1&rel=0");
  assert.match(f.attrs.allow, /autoplay/);
  assert.equal(f.title, "遊び方の動画");
  assert.equal(parent.inserted.textContent, "遊び方の動画");
});

test("A: 比較ページの動画 (cmp-video) も差し替え、題の前置きを外す", () => {
  const { click, parent } = setup({ cls: "cmp-video", title: "🎬 動画を再生：ドリームスイッチの紹介" });
  assert.equal(click(), true);
  assert.equal(parent.replaced.n.children[0].title, "ドリームスイッチの紹介");
});

test("B: 新しいタブで開く操作は止めない", () => {
  for (const extra of [{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { button: 1 }]) {
    const { click, parent } = setup();
    assert.equal(click(extra), false, JSON.stringify(extra));
    assert.equal(parent.replaced, null);
  }
});

test("C: 対象外・ID が読めないリンクは触らない", () => {
  let s = setup({ cls: "other-link" });
  assert.equal(s.click(), false);
  s = setup({ href: "https://www.youtube.com/channel/xyz" });
  assert.equal(s.click(), false);
  assert.equal(s.parent.replaced, null);
});

test("C: youtu.be・embed の形も読み、11 文字でない ID は触らない", () => {
  for (const href of ["https://youtu.be/abcDEF12345?t=3", "https://www.youtube.com/embed/abcDEF12345"]) {
    const s = setup({ href });
    assert.equal(s.click(), true, href);
    assert.match(s.parent.replaced.n.children[0].src, /\/embed\/abcDEF12345\?/);
  }
  const s = setup({ href: "https://www.youtube.com/watch?v=short" });
  assert.equal(s.click(), false);
});

test("A: 題の無い動画の代わりの文言はキャプションに出さない", () => {
  const { click, parent } = setup({ title: "動画を再生する" });
  click();
  assert.equal(parent.inserted, null);
  assert.equal(parent.replaced.n.children[0].title, "YouTube の動画");
});

test("D: gtag があれば video_play を送り、無くても再生する", () => {
  let s = setup({ cls: "cmp-video" });
  s.click();
  assert.equal(s.events.length, 1);
  assert.equal(s.events[0][1], "video_play");
  assert.equal(s.events[0][2].slot, "compare");
  s = setup({ gtag: false });
  assert.equal(s.click(), true);
});
