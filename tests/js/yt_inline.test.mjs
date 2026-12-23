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

// ---- 出典の欄 (.sources-list / .source-highlights__cite) の YouTube ----
function setupSource({ href = "https://www.youtube.com/watch?v=abcDEF12345", text = "YouTube「遊び方」" } = {}) {
  let handler = null;
  const events = [];
  function el(tag) {
    const attrs = {}; const listeners = {};
    const node = {
      tagName: tag.toUpperCase(), className: "", textContent: "", children: [], open: false,
      setAttribute: (k, v) => { attrs[k] = v; }, getAttribute: (k) => attrs[k],
      addEventListener: (t, fn) => { listeners[t] = fn; },
      fire(t) { listeners[t] && listeners[t]({ currentTarget: node }); },
      appendChild(c) { node.children.push(c); c.parentNode = node; return c; },
      removeChild(c) { node.children = node.children.filter((x) => x !== c); },
      get firstChild() { return node.children[0] || null; },
      querySelector(sel) {
        const want = sel.replace(/^details/, "").replace(/^\./, "");
        const walk = (n) => { for (const c of n.children || []) { if ((c.className || "").split(" ").includes(want.replace(/^\./, ""))) return c; const r = walk(c); if (r) return r; } return null; };
        return walk(node);
      },
      attrs,
    };
    return node;
  }
  const li = el("li");
  const a = { textContent: text, parentNode: li, getAttribute: (k) => (k === "href" ? href : null),
              closest: (s) => (s === "li" ? li : null), classList: { contains: () => false } };
  const sandbox = { document: { createElement: el, addEventListener: (t, fn) => { if (t === "click") handler = fn; } },
                    window: { gtag: (...x) => events.push(x) } };
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);
  const click = () => { let p = false; handler({ button: 0, target: { closest: (s) => (s.includes("sources-list") ? a : null) }, preventDefault: () => { p = true; } }); return p; };
  return { click, li, events };
}

test("S: 出典の YouTube は出典の下に開いた状態のプレイヤーを足す (出典の文字は残す)", () => {
  const { click, li, events } = setupSource();
  assert.equal(click(), true);
  const d = li.children[0];
  assert.equal(d.className, "yt-source-player");
  assert.equal(d.open, true);
  assert.match(d.children[0].textContent, /動画/);  // summary
  assert.equal(d.children[1].children[0].src, "https://www.youtube-nocookie.com/embed/abcDEF12345?autoplay=1&playsinline=1&rel=0");
  assert.equal(events[0][2].slot, "source");
});

test("S: 閉じると iframe を外して止め、開くと作り直す。2 回目のクリックは開閉だけ", () => {
  const { click, li } = setupSource();
  click();
  const d = li.children[0];
  const box = d.children[1];
  d.open = false; d.fire("toggle");
  assert.equal(box.children.length, 0);
  d.open = true; d.fire("toggle");
  assert.equal(box.children.length, 1);
  click();
  assert.equal(li.children.length, 1);
  assert.equal(d.open, false);
});

test("S: 作った直後に届く toggle (open=true) でプレイヤーを二重に作らない", () => {
  const { click, li } = setupSource();
  click();
  const d = li.children[0];
  d.fire("toggle");
  assert.equal(d.children[1].children.length, 1);
});

test("S: YouTube 以外の出典リンクは触らない", () => {
  for (const href of ["https://ja.wikipedia.org/wiki/x?v=abcDEF12345", "https://kakaku.com/item/1"]) {
    const { click, li } = setupSource({ href });
    assert.equal(click(), false, href);
    assert.equal(li.children.length, 0);
  }
});

// ---- 削除・非公開になった動画 ----
function goneImg({ width = 120, src = "https://i.ytimg.com/vi/abcDEF12345/mqdefault.jpg", wrap = true, complete = false } = {}) {
  const item = { style: {} };
  const a = { style: {}, closest: (s) => (s === ".yt-thumb-item" && wrap ? item : null) };
  const img = { tagName: "IMG", naturalWidth: width, complete, getAttribute: () => src, closest: () => a };
  let onLoad = null;
  const sandbox = { document: { images: [img], addEventListener: (t, fn) => { if (t === "load") onLoad = fn; } }, window: {} };
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);
  return { item, a, load: () => onLoad({ target: img }) };
}

test("G: 代替画像 (120px) なら欄ごと隠す。比較ページはリンクを隠す", () => {
  let s = goneImg(); s.load();
  assert.equal(s.item.style.display, "none");
  s = goneImg({ wrap: false }); s.load();
  assert.equal(s.a.style.display, "none");
});

test("G: スクリプトより先に読み終えた画像も隠す", () => {
  assert.equal(goneImg({ complete: true }).item.style.display, "none");
});

test("G: 本物のサムネイル・読めていない画像・YouTube 以外の画像は隠さない", () => {
  for (const o of [{ width: 320 }, { width: 0 }, { src: "https://m.media-amazon.com/images/I/x.jpg" }]) {
    const s = goneImg(o); s.load();
    assert.equal(s.item.style.display, undefined, JSON.stringify(o));
  }
});

test("G: 折りたたみの本数を残りに合わせ、0 本なら欄ごと隠す", () => {
  for (const alive of [1, 0]) {
    const item = { style: {} };
    const summary = { textContent: `ほかの関連動画を見る（${alive + 1} 本）` };
    const d = {
      style: {},
      querySelector: () => summary,
      querySelectorAll: (s) => (s === ".yt-thumb-item" ? [item, ...Array.from({ length: alive }, () => ({ style: {} }))] : []),
    };
    const a = { style: {}, closest: (s) => (s === ".yt-thumb-item" ? item : s === "details.videos-more" ? d : null) };
    const img = { tagName: "IMG", naturalWidth: 120, complete: true, closest: () => a,
                  getAttribute: () => "https://i.ytimg.com/vi/abcDEF12345/mqdefault.jpg" };
    const sandbox = { document: { images: [img], addEventListener: () => {} }, window: {} };
    vm.createContext(sandbox);
    vm.runInContext(SRC, sandbox);
    if (alive) assert.equal(summary.textContent, "ほかの関連動画を見る（1 本）");
    else assert.equal(d.style.display, "none");
  }
});
