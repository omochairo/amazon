// tests/js/_dom.mjs — 画面の部品 (hugo/assets/js/*.js) を実際の HTML で動かすための小さな DOM。
//
// CI の node テストは npm install をしない (44-unit-tests.yml) ので jsdom は使えない。以前は
// テストごとに要素の代役を手書きしていて、クリックや描画を通る経路はほとんど検証されていなかった。
// ここにあるのは部品が使う分だけ。レイアウト・CSS・画像の読み込みは無い (実ブラウザで確かめる)。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const JS_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../hugo/assets/js");
const VOID = new Set(["img", "br", "hr", "input", "meta", "link", "source"]);
const ENT = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&yen;": "¥" };
const unescape = (s) => s.replace(/&(?:amp|lt|gt|quot|yen);/g, (m) => ENT[m])
  .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)));
const escape = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

class EventTarget {
  constructor() { this._on = {}; }
  addEventListener(type, fn, opt) {
    const capture = opt === true || !!(opt && opt.capture);
    (this._on[type] ||= []).push({ fn, capture, once: !!(opt && opt.once) });
  }
  removeEventListener(type, fn) { this._on[type] = (this._on[type] || []).filter((l) => l.fn !== fn); }
  _run(ev, capture) {
    if (capture !== true && typeof this["on" + ev.type] === "function") this["on" + ev.type](ev);
    for (const l of [...(this._on[ev.type] || [])]) {
      if (capture !== undefined && l.capture !== capture) continue;
      if (l.once) this.removeEventListener(ev.type, l.fn);
      ev.currentTarget = this;
      l.fn.call(this, ev);
    }
  }
}

class Node extends EventTarget {
  constructor(doc) { super(); this.ownerDocument = doc; this.childNodes = []; this.parentNode = null; }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get firstChild() { return this.childNodes[0] || null; }
  get nextSibling() {
    const s = this.parentNode ? this.parentNode.childNodes : [];
    return s[s.indexOf(this) + 1] || null;
  }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(""); }
  set textContent(v) { this.childNodes = []; if (v !== "") this.appendChild(new Text(this.ownerDocument, String(v))); }
  appendChild(n) { return this.insertBefore(n, null); }
  insertBefore(n, ref) {
    if (n.nodeType === 11) { for (const c of [...n.childNodes]) this.insertBefore(c, ref); return n; }
    n.remove();
    const at = ref ? this.childNodes.indexOf(ref) : this.childNodes.length;
    this.childNodes.splice(at, 0, n);
    n.parentNode = this;
    return n;
  }
  removeChild(n) { this.childNodes = this.childNodes.filter((c) => c !== n); n.parentNode = null; return n; }
  replaceChild(n, old) { this.insertBefore(n, old); return this.removeChild(old); }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  contains(n) { for (; n; n = n.parentNode) if (n === this) return true; return false; }
  _walk(out = []) { for (const c of this.children) { out.push(c); c._walk(out); } return out; }
  querySelectorAll(sel) { return this._walk().filter((e) => matches(e, sel, this)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  // 実際の順 (外から内へ capture → 内から外へ bubble)
  dispatchEvent(ev) {
    ev.target ||= this;
    const chain = [];
    for (let n = this; n; n = n.parentNode) chain.push(n);
    if (chain.at(-1) === this.ownerDocument && this.ownerDocument.defaultView) chain.push(this.ownerDocument.defaultView);
    for (const n of [...chain].reverse()) { if (ev._stop) break; n._run(ev, true); }
    for (const n of ev.bubbles === false ? [this] : chain) { if (ev._stop) break; n._run(ev, false); }
    return !ev.defaultPrevented;
  }
}

class Text extends Node {
  constructor(doc, v) { super(doc); this.nodeType = 3; this.nodeValue = v; }
  get textContent() { return this.nodeValue; }
}

class Element extends Node {
  constructor(doc, tag) {
    super(doc);
    this.nodeType = 1; this.localName = tag; this.tagName = tag.toUpperCase();
    this._attrs = new Map(); this.style = {}; this.scrolled = 0; this.value = "";
    const self = this;
    const list = () => (self.getAttribute("class") || "").split(/\s+/).filter(Boolean);
    const set = (a) => self.setAttribute("class", a.join(" "));
    this.classList = {
      contains: (c) => list().includes(c),
      add: (...c) => set([...new Set([...list(), ...c])]),
      remove: (...c) => set(list().filter((x) => !c.includes(x))),
      toggle(c, on = !list().includes(c)) { this[on ? "add" : "remove"](c); return on; },
    };
    this.dataset = new Proxy({}, { get: (_, k) => self.getAttribute("data-" + String(k).replace(/[A-Z]/g, (m) => "-" + m.toLowerCase())) ?? undefined });
  }
  getAttribute(n) { return this._attrs.has(n) ? this._attrs.get(n) : null; }
  setAttribute(n, v) { this._attrs.set(n, String(v)); }
  hasAttribute(n) { return this._attrs.has(n); }
  removeAttribute(n) { this._attrs.delete(n); }
  toggleAttribute(n, on) { if (on) this.setAttribute(n, ""); else this.removeAttribute(n); }
  closest(sel) { for (let e = this; e && e.nodeType === 1; e = e.parentNode) if (matches(e, sel, e)) return e; return null; }
  matches(sel) { return matches(this, sel, this); }
  insertAdjacentHTML(where, html) {
    if (where !== "beforeend") throw new Error("_dom.mjs は beforeend だけ対応: " + where);
    const tmp = new Element(this.ownerDocument, "div");
    tmp.innerHTML = html;
    for (const n of [...tmp.childNodes]) this.appendChild(n);
  }
  focus() { this.ownerDocument.activeElement = this; }
  scrollIntoView() { this.scrolled++; }
  click(init = {}) { if (!this.disabled) this.dispatchEvent(event("click", init)); }
  get innerHTML() { return this.childNodes.map(serialize).join(""); }
  set innerHTML(html) { this.childNodes = []; parseInto(this, html); }
}
for (const [prop, attr] of [["id", "id"], ["className", "class"], ["href", "href"], ["src", "src"], ["type", "type"], ["alt", "alt"]]) {
  Object.defineProperty(Element.prototype, prop, {
    get() { return this.getAttribute(attr) ?? ""; }, set(v) { this.setAttribute(attr, v); },
  });
}
for (const prop of ["hidden", "disabled"]) {
  Object.defineProperty(Element.prototype, prop, {
    get() { return this.hasAttribute(prop); }, set(v) { this.toggleAttribute(prop, !!v); },
  });
}

function serialize(n) {
  if (n.nodeType === 3) return escape(n.nodeValue);
  const attrs = [...n._attrs].map(([k, v]) => ` ${k}="${escape(v).replace(/"/g, "&quot;")}"`).join("");
  return `<${n.localName}${attrs}>` + (VOID.has(n.localName) ? "" : n.innerHTML + `</${n.localName}>`);
}

function parseInto(root, html) {
  const re = /<!--[\s\S]*?-->|<(\/?)([a-zA-Z][\w-]*)((?:\s+[^\s=>"'/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*\/?>|([^<]+)|</g;
  let cur = root, m;
  while ((m = re.exec(html))) {
    if (m[4] !== undefined || m[0] === "<") { cur.appendChild(new Text(root.ownerDocument, unescape(m[0]))); continue; }
    if (!m[2]) continue;
    const tag = m[2].toLowerCase();
    if (m[1]) {
      let up = cur;
      while (up !== root && up.localName !== tag) up = up.parentNode;
      if (up !== root) cur = up.parentNode;
      continue;
    }
    const el = new Element(root.ownerDocument, tag);
    for (const a of m[3].matchAll(/([^\s=>"'/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
      el.setAttribute(a[1], unescape(a[2] ?? a[3] ?? a[4] ?? ""));
    }
    cur.appendChild(el);
    if (!VOID.has(tag)) cur = el;
  }
}

function matchOne(e, s, scope) {
  if (s === ":scope") return e === scope;
  if (s === ":focus-visible") return e.ownerDocument.activeElement === e && !!e.ownerDocument.keyboard;   // テストが doc.keyboard を立てる
  const rest = s.replace(/\[([\w-]+)(?:([\^*]?=)["']?([^"'\]]*)["']?)?\]|:not\(([^)]*)\)|([.#]?)([\w-]+)/g, (all, attr, op, val, not, kind, name) => {
    let ok;
    if (attr) {
      const v = e.getAttribute(attr);
      ok = v !== null && (!op || (op === "=" ? v === val : op === "^=" ? v.startsWith(val) : v.includes(val)));
    } else if (not !== undefined) ok = !matchOne(e, not, scope);
    else ok = kind === "." ? e.classList.contains(name) : kind === "#" ? e.id === name : e.localName === name;
    return ok ? "" : "!";
  });
  if (rest && !/^!+$/.test(rest)) throw new Error("_dom.mjs が知らないセレクタ: " + s);
  return rest === "";
}
function matches(e, sel, scope) {
  return sel.split(",").some((one) => {
    const parts = one.trim().replace(/\s*>\s*/g, " > ").split(/\s+/);
    const from = (el, i) => {
      if (!el || el.nodeType !== 1 || !matchOne(el, parts[i], scope)) return false;
      if (i === 0) return true;
      if (parts[i - 1] === ">") return from(el.parentNode, i - 2);
      for (let p = el.parentNode; p; p = p.parentNode) if (from(p, i - 1)) return true;
      return false;
    };
    return from(e, parts.length - 1);
  });
}

export function event(type, init = {}) {
  return {
    type, defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this._stop = true; },
    ...init,
  };
}

export function storage(init = {}) {
  const data = new Map(Object.entries(init).map(([k, v]) => [k, typeof v === "string" ? v : JSON.stringify(v)]));
  return {
    getItem: (k) => (data.has(k) ? data.get(k) : null),
    setItem: (k, v) => { data.set(k, String(v)); },
    removeItem: (k) => { data.delete(k); },
  };
}

// 時計。tick(ms) で進めた分だけ setTimeout / setInterval を動かす
function clock() {
  let now = 0, seq = 0;
  const jobs = new Map();
  const add = (fn, ms = 0, every) => { jobs.set(++seq, { fn, at: now + ms, every }); return seq; };
  return {
    setTimeout: (fn, ms) => add(fn, ms), setInterval: (fn, ms) => add(fn, ms, ms),
    clearTimeout: (id) => { jobs.delete(id); }, clearInterval: (id) => { jobs.delete(id); },
    now: () => now,
    pending: () => jobs.size,
    tick(ms) {
      const end = now + ms;
      for (;;) {
        const next = [...jobs].filter(([, j]) => j.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!next) break;
        const [id, j] = next;
        now = j.at;
        if (j.every) j.at += j.every; else jobs.delete(id);
        j.fn();
      }
      now = end;
    },
  };
}

/** HTML を置いたページを作り、部品のスクリプトを順に読み込む。 */
export function page(html, { url = "https://navi.omcha.jp/", local = storage(), session = storage(), scripts = [], globals = {}, reducedMotion = false } = {}) {
  const doc = new Node(null);
  doc.nodeType = 9; doc.ownerDocument = doc; doc.readyState = "complete"; doc.title = "";
  const root = new Element(doc, "html");
  const body = new Element(doc, "body");
  doc.appendChild(root); root.appendChild(body);
  body.innerHTML = html;
  const time = clock();
  const win = new EventTarget();
  Object.assign(doc, {
    documentElement: root, body, activeElement: body, defaultView: win,
    createElement: (t) => new Element(doc, t),
    createTextNode: (v) => new Text(doc, v),
    createDocumentFragment: () => { const f = new Node(doc); f.nodeType = 11; return f; },
    getElementById: (id) => doc.querySelector("#" + id),
  });
  const u = new URL(url);
  const calls = { gtag: [], history: [] };
  class FakeDate extends Date { static now() { return Date.UTC(2026, 11, 30) + time.now(); } }
  Object.assign(win, {
    window: win, document: doc, localStorage: local, sessionStorage: session, console, URL, URLSearchParams,
    location: { pathname: u.pathname, search: u.search, hash: u.hash, origin: u.origin, href: u.href },
    history: {
      pushState: (s, _, to) => calls.history.push(["push", to]),
      replaceState: (s, _, to) => calls.history.push(["replace", to]),
      back: () => calls.history.push(["back"]),
    },
    navigator: {}, innerWidth: 390, innerHeight: 800, Date: FakeDate,
    Event: class { constructor(type) { Object.assign(this, event(type)); } },
    matchMedia: (q) => ({ matches: reducedMotion && q.includes("reduce") }),
    requestAnimationFrame: (fn) => time.setTimeout(fn, 0),
    setTimeout: time.setTimeout, setInterval: time.setInterval,
    clearTimeout: time.clearTimeout, clearInterval: time.clearInterval,
    gtag: (...a) => calls.gtag.push(a),
    dispatchEvent(ev) { this._run(ev); },
    ...globals,
  });
  vm.createContext(win);
  const load = (name) => vm.runInContext(readFileSync(path.join(JS_DIR, name), "utf8"), win);
  scripts.forEach(load);
  return {
    win, doc, body, calls, time, local, load,
    $: (s) => doc.querySelector(s), $$: (s) => doc.querySelectorAll(s),
    key: (key, init = {}) => { const e = event("keydown", { key, ...init }); (init.target || doc.activeElement).dispatchEvent(e); return e; },
    emit: (type, init = {}) => win.dispatchEvent(event(type, init)),
  };
}

// vm の中で作られた配列・オブジェクトを deepEqual で比べられる形にする
export const plain = (v) => JSON.parse(JSON.stringify(v));
// Promise の続きを流し切る
export const settle = async () => { for (let i = 0; i < 20; i++) await null; };
