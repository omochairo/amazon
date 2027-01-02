// tests/js/gallery_ui.test.mjs — 画像の拡大 (lightbox)・画像の送り (slideshow)・関連商品の送り (carousel_swipe)。
import { test } from "node:test";
import assert from "node:assert/strict";
import { page, event } from "./_dom.mjs";

const show = (n) => `<div class="post-content"><figure class="product-hero-image"><img src="/hero.jpg" alt="本体"></figure>
<div class="product-slideshow" data-autoplay="5000"><div class="slideshow-stage">${
  Array.from({ length: n }, (_, i) => `<img src="/s${i + 1}.jpg" alt="画像${i + 1}" class="slide${i ? "" : " active"}">`).join("")}</div>
<button class="slide-prev"></button><button class="slide-next"></button>
<div>${Array.from({ length: n }, (_, i) => `<button class="slide-thumb${i ? "" : " active"}" data-idx="${i}"></button>`).join("")}</div>
<span class="slide-current">1</span></div></div>`;

// ---------------------------------------------------------------- 拡大
function zoomed(sel = ".slide", n = 3) {
  const p = page(show(n), { scripts: ["lightbox.js"] });
  p.$(sel).focus();
  p.$(sel).click();
  p.img = p.$(".lightbox-img");
  p.scale = () => Number(/scale\(([\d.]+)\)/.exec(p.img.style.transform)[1]);
  p.xy = () => /translate\((-?[\d.]+)px,(-?[\d.]+)px\)/.exec(p.img.style.transform).slice(1).map(Number);
  p.ptr = (type, id, x, y, pointerType = "touch") => p.img.dispatchEvent(event("pointer" + type, { pointerId: id, clientX: x, clientY: y, pointerType }));
  return p;
}

test("拡大: 送りは端で回り、枚数を出す。1 枚だけ (本体) なら送りを出さない", () => {
  const p = zoomed();
  assert.equal(p.$(".lightbox-counter").textContent, "1 / 3");
  p.key("ArrowLeft");
  assert.equal(p.img.src, "/s3.jpg");
  p.$(".lightbox-next").click();
  assert.equal(p.$(".lightbox-caption").textContent, "画像1");
  const one = zoomed(".product-hero-image img");
  assert.equal(one.$(".lightbox-next").hidden, true);
  one.key("ArrowRight");
  assert.equal(one.img.src, "/hero.jpg");
});

test("拡大: Esc・背景で閉じ、元の画像へフォーカスが戻り、後ろのページがまた動く", () => {
  for (const close of [(p) => p.key("Escape"), (p) => p.$(".lightbox-overlay").click()]) {
    const p = zoomed();
    assert.equal(p.body.classList.contains("lightbox-lock"), true);
    close(p);
    assert.equal(p.$(".lightbox-overlay").classList.contains("is-open"), false);
    assert.equal(p.body.classList.contains("lightbox-lock"), false);
    assert.equal(p.doc.activeElement, p.$(".slide"));
  }
});

test("拡大: Tab は出ているボタンの中だけを回る", () => {
  const p = zoomed();
  const names = [];
  for (let i = 0; i < 4; i++) { p.key("Tab"); names.push(p.doc.activeElement.className.split(" ").pop()); }
  assert.deepEqual(names, ["lightbox-prev", "lightbox-next", "lightbox-close", "lightbox-prev"]);
  const one = zoomed(".product-hero-image img");
  one.key("Tab", { shiftKey: true });
  assert.equal(one.doc.activeElement.className, "lightbox-close");
});

test("拡大: マウスのダブルクリックで 2 倍になり、もう一度で戻る", () => {
  const p = zoomed();
  const dbl = () => {
    for (let i = 0; i < 2; i++) { p.ptr("down", 1, 5, 5, "mouse"); p.ptr("up", 1, 5, 5, "mouse"); }
    p.img.dispatchEvent(event("dblclick"));
  };
  dbl();
  assert.equal(p.scale(), 2);
  p.time.tick(1000);
  dbl();
  assert.equal(p.scale(), 1);
});

test("拡大: 指の 2 度押しは、あとから dblclick が来ても 1 回だけ切り替わる", () => {
  const p = zoomed();
  p.ptr("down", 1, 5, 5); p.ptr("up", 1, 5, 5);
  p.time.tick(100);
  p.ptr("down", 1, 5, 5); p.ptr("up", 1, 5, 5);
  p.img.dispatchEvent(event("dblclick"));
  assert.equal(p.scale(), 2);
});

test("拡大: 2 本指で広げたあと 1 本離しても画像が飛ばず、残った指で動かせる", () => {
  const p = zoomed();
  p.ptr("down", 1, 100, 100); p.ptr("down", 2, 200, 100);
  p.ptr("move", 2, 300, 100);
  assert.equal(p.scale(), 2);
  p.ptr("up", 1, 100, 100);
  p.ptr("move", 2, 300, 100);
  assert.deepEqual(p.xy(), [0, 0]);
  p.ptr("move", 2, 310, 95);
  assert.deepEqual(p.xy(), [10, -5]);
});

test("拡大: 指を置いたまま閉じても、次に開いたとき 1 本指が 2 本指と数えられない", () => {
  const p = zoomed();
  p.ptr("down", 1, 100, 100);
  p.key("Escape");
  p.$(".slide").click();
  p.ptr("down", 2, 200, 100); p.ptr("move", 2, 400, 100);
  assert.equal(p.scale(), 1);
});

test("拡大: ホイールは 1〜4 倍に収まり、等倍に戻すと位置も戻る", () => {
  const p = zoomed();
  const wheel = (d, n) => { for (let i = 0; i < n; i++) p.img.dispatchEvent(event("wheel", { deltaY: d })); };
  wheel(-1, 20);
  assert.equal(p.scale(), 4);
  p.ptr("down", 1, 0, 0, "mouse"); p.ptr("move", 1, 30, 0, "mouse"); p.ptr("up", 1, 30, 0, "mouse");
  assert.deepEqual(p.xy(), [30, 0]);
  wheel(1, 20);
  assert.equal(p.scale(), 1);
  assert.deepEqual(p.xy(), [0, 0]);
});

// ---------------------------------------------------------------- 画像の送り
const now = (p) => p.$(".slide-current").textContent;

test("画像の送り: 自動・矢印・小さい画像で切り替わり、端で回る", () => {
  const p = page(show(3), { scripts: ["slideshow.js"] });
  p.time.tick(5000);
  assert.equal(now(p), "2");
  p.$(".slide-prev").click(); p.$(".slide-prev").click();
  assert.equal(now(p), "3");
  p.$$(".slide-thumb")[1].click();
  assert.deepEqual(p.$$(".active").map((e) => e.className), ["slide active", "slide-thumb active"]);
  assert.equal(now(p), "2");
});

test("画像の送り: マウスを載せている間は、矢印を押したあとも勝手に進まない", () => {
  const p = page(show(3), { scripts: ["slideshow.js"] });
  const root = p.$(".product-slideshow");
  root.dispatchEvent(event("mouseenter", { bubbles: false }));
  p.$(".slide-next").click();
  p.time.tick(20000);
  assert.equal(now(p), "2");
  root.dispatchEvent(event("mouseleave", { bubbles: false }));
  p.time.tick(5000);
  assert.equal(now(p), "3");
});

test("画像の送り: 1 枚だけなら矢印を隠して動かさず、動きを減らす設定では自動で進めない", () => {
  const one = page(show(1), { scripts: ["slideshow.js"] });
  assert.equal(one.$(".slide-next").hidden, true);
  assert.equal(one.time.pending(), 0);
  const calm = page(show(3), { scripts: ["slideshow.js"], reducedMotion: true });
  calm.time.tick(20000);
  assert.equal(now(calm), "1");
  calm.$(".slide-next").click();
  assert.equal(now(calm), "2");
});

// ---------------------------------------------------------------- 関連商品の送り
function carousel(opt = {}) {
  const p = page(`<section class="related-carousel-section"><button class="carousel-arrow prev"></button><button class="carousel-arrow next"></button>
    <div class="carousel-wrapper"><a href="/a">a</a></div></section>`, opt);
  const w = p.$(".carousel-wrapper");
  Object.assign(w, { scrollLeft: 0, scrollWidth: 1000, clientWidth: 400 });
  p.moves = [];
  const go = (to, behavior) => { w.scrollLeft = Math.max(0, Math.min(600, to)); p.moves.push(behavior); w.dispatchEvent(event("scroll")); };
  w.scrollTo = ({ left, behavior }) => go(left, behavior);
  w.scrollBy = ({ left, behavior }) => go(w.scrollLeft + left, behavior);
  p.load("carousel_swipe.js");
  p.sec = p.$(".related-carousel-section"); p.w = w;
  return p;
}

test("関連商品: 5 秒ごとに送り、端まで行ったら先頭へ戻る。矢印は端で止める", () => {
  const p = carousel();
  assert.equal(p.$(".prev").disabled, true);
  p.time.tick(5000);
  assert.equal(p.w.scrollLeft, 300);
  p.time.tick(5000);
  assert.equal(p.$(".next").disabled, true);
  p.time.tick(5000);
  assert.equal(p.w.scrollLeft, 0);
});

test("関連商品: マウスやキーボードで中にいる間は、矢印を押したあとも送らない", () => {
  for (const [on, off, at] of [["mouseenter", "mouseleave", "sec"], ["focusin", "focusout", "w"]]) {
    const p = carousel();
    p[at].dispatchEvent(event(on, { bubbles: false }));
    p.$(".next").click();
    p.time.tick(20000);
    assert.equal(p.w.scrollLeft, 300, on);
    p[at].dispatchEvent(event(off, { bubbles: false }));
    p.time.tick(5000);
    assert.equal(p.w.scrollLeft, 600, off);
  }
});

test("関連商品: フォーカスが中に残っていれば、マウスが離れても送らない", () => {
  const p = carousel();
  p.w.dispatchEvent(event("focusin"));
  p.sec.dispatchEvent(event("mouseenter", { bubbles: false }));
  p.sec.dispatchEvent(event("mouseleave", { bubbles: false }));
  p.time.tick(20000);
  assert.equal(p.w.scrollLeft, 0);
});

test("関連商品: 動きを減らす設定では自動で送らず、矢印はすぐ動く", () => {
  const p = carousel({ reducedMotion: true });
  p.time.tick(20000);
  assert.equal(p.w.scrollLeft, 0);
  p.$(".next").click();
  assert.deepEqual(p.moves, ["auto"]);
});

test("関連商品: 画面に入っている間だけ動く", () => {
  let seen;
  const p = carousel({ globals: { IntersectionObserver: class { constructor(cb) { seen = (v) => cb([{ isIntersecting: v }]); } observe() {} } } });
  p.time.tick(10000);
  assert.equal(p.w.scrollLeft, 0);
  seen(true); p.time.tick(5000);
  assert.equal(p.w.scrollLeft, 300);
  seen(false); p.time.tick(20000);
  assert.equal(p.w.scrollLeft, 300);
});

// ---------------------------------------------------------------- キーボード (amazon#14869)
test("拡大: 画像に Tab で止まれて、Enter と Space で開く。ほかのキーでは開かない", () => {
  for (const key of ["Enter", " "]) {
    const p = page(show(2), { scripts: ["lightbox.js"] });
    const img = p.$(".slide");
    assert.deepEqual([img.getAttribute("role"), img.getAttribute("tabindex"), img.getAttribute("aria-label")], ["button", "0", "画像1を拡大する"]);
    img.focus();
    assert.equal(p.key("a").defaultPrevented, false);
    assert.equal(p.$(".lightbox-overlay"), null);
    assert.equal(p.key(key).defaultPrevented, true);
    assert.equal(p.$(".lightbox-overlay").classList.contains("is-open"), true);
    p.key("Escape");
    assert.equal(p.doc.activeElement, img);
  }
});

test("画像の送り: キーボードで中にいる間は進まず、出たらまた進む。指で押したときは止めない", () => {
  const p = page(show(3), { scripts: ["slideshow.js"] });
  const next = p.$(".slide-next");
  const enter = (keyboard) => { p.doc.keyboard = keyboard; next.focus(); next.dispatchEvent(event("focusin")); };
  enter(true);
  p.time.tick(20000);
  assert.equal(now(p), "1");
  next.click();
  p.time.tick(20000);
  assert.equal(now(p), "2");
  next.dispatchEvent(event("focusout"));
  p.time.tick(5000);
  assert.equal(now(p), "3");
  enter(false);
  p.time.tick(5000);
  assert.equal(now(p), "1");
});

test("画像の送り: 拡大している間は後ろで進まない", () => {
  const p = page(show(3), { scripts: ["slideshow.js", "lightbox.js"] });
  p.$(".slide").click();
  p.time.tick(20000);
  assert.equal(now(p), "1");
  p.key("Escape");
  p.time.tick(5000);
  assert.equal(now(p), "2");
});
