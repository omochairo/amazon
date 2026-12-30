// tests/js/diagnosis_core.test.mjs — hugo/assets/js/diagnosis_core.js (診断の設問・推薦ロジック)。
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import path from "node:path";

const SRC = readFileSync(
  path.resolve(path.dirname(fileURLToPath(import.meta.url)),
               "../../hugo/assets/js/diagnosis_core.js"), "utf8");

function load() {
  const sb = {};
  sb.window = sb;
  vm.createContext(sb);
  vm.runInContext(SRC, sb);
  return sb.OmochaDiagnosis;
}
const D = load();

function item(o) {
  return {
    title: o.name, product_name: o.name, permalink: "/products/" + o.name + "/",
    brand: o.brand || o.name, tags: o.tags || [], age_min_months: "age" in o ? o.age : 36,
    price_amazon: o.price ?? 2000, price_rakuten: 0, price_yahoo: 0,
    ivs_score_100: o.score ?? 70, ivs_axes: o.axes || {},
  };
}

function answers(o) {
  return { ...D.emptyAnswers(), who: "child", age: "3y", interest: "any", budget: "any", priority: "balance", ...o };
}

// vm の別 realm で作られた配列は node:assert の deepEqual で型が一致しないため、JSON で比べる
const plain = (v) => JSON.parse(JSON.stringify(v));

test("分岐: プレゼントは「持っているもの」を聞かず、出産祝いは年齢も聞かない", () => {
  assert.deepEqual(plain(D.stepsFor({ who: "child" })), ["who", "age", "interest", "budget", "priority", "owned"]);
  assert.deepEqual(plain(D.stepsFor({ who: "gift" })), ["who", "age", "interest", "budget", "priority"]);
  assert.deepEqual(plain(D.stepsFor({ who: "birth" })), ["who", "interest", "budget", "priority"]);
});

test("「いま夢中な遊び」の選択肢は年齢で絞られる (1歳にプログラミング、4歳に歯固めを出さない)", () => {
  const v = (age) => D.question("interest", { who: "child", age }).options.map((o) => o.value);
  assert.ok(!v("1y").includes("science"));
  assert.ok(v("1y").includes("sense"));
  assert.ok(v("4y").includes("science"));
  assert.ok(!v("4y").includes("sense"));
  assert.ok(v("1y").includes("any") && v("8y").includes("any"), "おまかせは常にある");
});

test("安全: 対象年齢がお子さんの年齢を超える商品は、どの緩和段階でも出さない", () => {
  // 条件に合う商品が 1 つも無く、緩和が最後の段階まで進む状況を作る
  const items = [
    item({ name: "small-parts", age: 36, tags: ["ブロック"], score: 99 }),
    item({ name: "ok-baby", age: 6, tags: ["ラトル"], score: 40 }),
  ];
  const r = D.recommend(items, answers({ age: "1y", interest: "build", budget: "3000" }));
  const names = r.picks.map((p) => p.item.product_name);
  assert.ok(!names.includes("small-parts"), "3歳〜の商品を1歳に出さない");
  assert.ok(names.includes("ok-baby"));
});

test("予算: 上限を超える商品は通常は出さず、足りないときだけ 3 割増しまで加えて注記する", () => {
  const items = [
    item({ name: "in", price: 2900 }),
    item({ name: "slightly-over", price: 3500 }),
    item({ name: "way-over", price: 9000 }),
  ];
  const r = D.recommend(items, answers({ budget: "3000" }));
  const names = r.picks.map((p) => p.item.product_name);
  assert.equal(names[0], "in");
  assert.ok(names.includes("slightly-over"));
  assert.ok(!names.includes("way-over"));
  assert.equal(r.relaxed, "price");
  assert.ok(D.RELAX_NOTES.price);
  const over = r.picks.find((p) => p.item.product_name === "slightly-over");
  assert.ok(over.reasons.some((x) => /予算を少しこえます/.test(x.text)));
});

test("好きな遊び: タグは部分一致で照合する (「ジグソーパズル」も「考える・ゲーム」に当たる)", () => {
  const items = [
    item({ name: "jigsaw", tags: ["ジグソーパズル"], score: 50 }),
    item({ name: "other", tags: ["ぬいぐるみ"], score: 95 }),
  ];
  const r = D.recommend(items, answers({ interest: "think" }));
  assert.equal(r.picks[0].item.product_name, "jigsaw");
  assert.ok(r.picks[0].reasons.some((x) => x.kind === "interest"));
});

test("持っているもの: 選んだ種類は下げる。ただし好きな遊びと同じ種類は「買い足し」なので下げない", () => {
  const items = [
    item({ name: "blocks", tags: ["ブロック"], score: 90 }),
    item({ name: "kitchen", tags: ["ままごと"], score: 60 }),
  ];
  const owned = D.recommend(items, answers({ interest: "any", owned: ["build"] }));
  assert.equal(owned.picks[0].item.product_name, "kitchen");
  const same = D.recommend(items, answers({ interest: "build", owned: ["build"] }));
  assert.equal(same.picks[0].item.product_name, "blocks");
});

test("大事にしたいこと: 作り手を重く見るならその軸が高い商品が上に来て、理由にも出る", () => {
  const items = [
    item({ name: "safe", score: 70, axes: { maker: 5, learn: 3 } }),
    item({ name: "edu", score: 70, axes: { maker: 3, learn: 5 } }),
  ];
  const s = D.recommend(items, answers({ priority: "safety" }));
  assert.equal(s.picks[0].item.product_name, "safe");
  assert.ok(s.picks[0].reasons.some((x) => /作り手の確かさ 5/.test(x.text)));
  const e = D.recommend(items, answers({ priority: "education" }));
  assert.equal(e.picks[0].item.product_name, "edu");
});

test("お手ごろを選ぶと、同じ条件なら安い方が上に来る (値段は点に入っていない)", () => {
  const items = [item({ name: "dear", score: 80, price: 9000 }), item({ name: "cheap", score: 80, price: 1500 })];
  const names = D.recommend(items, answers({ priority: "cost" })).picks.map((p) => p.item.product_name);
  assert.equal(names[0], "cheap");
});

test("同じ商品の別出品はまとめ、同じブランドは 2 件までに散らす", () => {
  const items = [
    item({ name: "トイローヤル たたいてベビードラム", brand: "トイローヤル", score: 90 }),
    item({ name: "たたいて ベビードラム", brand: "トイローヤル", score: 89 }),
    item({ name: "A1", brand: "A", score: 88 }),
    item({ name: "A2", brand: "A", score: 87 }),
    item({ name: "A3", brand: "A", score: 86 }),
    item({ name: "B1", brand: "B", score: 10 }),
  ];
  const names = D.recommend(items, answers({}), 4).picks.map((p) => p.item.product_name);
  assert.equal(names.filter((n) => /ベビードラム/.test(n)).length, 1);
  assert.deepEqual(plain(names), ["トイローヤル たたいてベビードラム", "A1", "A2", "B1"]);
});

test("理由は最大 4 つ、好きな遊び → 年齢 → 予算 → 大事にしたいことの順", () => {
  const items = [item({ name: "x", tags: ["ブロック"], age: 36, price: 2500, score: 90, axes: { maker: 5 } })];
  const r = D.recommend(items, answers({ interest: "build", budget: "3000", priority: "safety" }));
  const kinds = r.picks[0].reasons.map((x) => x.kind);
  assert.deepEqual(plain(kinds), ["interest", "age", "price", "priority"]);
});

test("出産祝い: 0〜5か月向けとして扱い、出産祝いタグを優先する", () => {
  const items = [
    item({ name: "gift", age: 0, tags: ["出産祝い"], score: 50 }),
    item({ name: "plain", age: 0, tags: [], score: 80 }),
    item({ name: "toddler", age: 12, tags: ["出産祝い"], score: 99 }),
  ];
  const a = { ...D.emptyAnswers(), who: "birth", interest: "any", budget: "any", priority: "balance" };
  assert.ok(D.isComplete(a), "出産祝いは年齢なしで完了");
  const names = D.recommend(items, a).picks.map((p) => p.item.product_name);
  assert.equal(names[0], "gift");
  assert.ok(!names.includes("toddler"));
  assert.equal(D.persona(a).title, "はじめてのおもちゃ");
});

test("共有リンク: toQuery → fromParams で往復でき、不正な値や欠けた回答は null", () => {
  const a = answers({ interest: "build", budget: "5000", priority: "safety", owned: ["pretend", "vehicle"] });
  const q = D.toQuery(a);
  const back = D.fromParams(new URLSearchParams(q));
  assert.deepEqual(plain(back), plain(a));
  assert.equal(D.fromParams(new URLSearchParams("w=child&a=3y&i=build&b=999&p=safety")), null);
  assert.equal(D.fromParams(new URLSearchParams("w=child&a=1y&i=science&b=any&p=safety")), null, "1歳に科学は選べない");
  assert.equal(D.fromParams(new URLSearchParams("")), null);
  const birth = D.fromParams(new URLSearchParams("w=birth&a=8y&i=any&b=any&p=balance"));
  assert.equal(birth.age, null, "出産祝いでは年齢を持たない");
});

test("保存: v2 を読み戻せ、旧 5 問 (q1..q5) の保存も読み替える", () => {
  const a = answers({ interest: "art", budget: "10000" });
  const saved = JSON.parse(JSON.stringify(D.toSaved(a, [{ item: item({ name: "x" }) }])));
  assert.equal(saved.v, 2);
  assert.equal(saved.top.title, "x");
  assert.deepEqual(plain(D.fromSaved(saved)), plain(a));

  const v1 = D.fromSaved({ answers: { q1: "3-4", q2: "social", q3: "indoor", q4: "8000", q5: "block" } });
  assert.equal(v1.who, "child");
  assert.equal(v1.age, "3y");
  assert.equal(v1.interest, "pretend");
  assert.equal(v1.budget, "10000");
  assert.deepEqual(plain(v1.owned), ["build"]);
  const baby = D.fromSaved({ answers: { q1: "0-1", q2: "dexterity", q4: "3000", q5: "few" } });
  assert.equal(baby.interest, "sense", "赤ちゃんの「手先」は「さわる・にぎる」");
  assert.equal(D.fromSaved({ answers: {} }), null);
});

test("年齢別ベスト10 (?age=): 帯の上限を超える対象年齢は出さない", () => {
  const items = [
    item({ name: "baby", age: 6, score: 60 }),
    item({ name: "three", age: 36, score: 99 }),
  ];
  const names = D.ageBest(items, "0-1", 10).map((p) => p.item.product_name);
  assert.deepEqual(plain(names), ["baby"]);
  assert.deepEqual(plain(D.ageBest(items, "nope", 10)), []);
  assert.deepEqual(plain(D.ageBest(items, "constructor", 10)), [], "Object の組み込み名を帯と取り違えない");
});

test("年齢別ベスト10 (?age=): 診断の 9 段階で引け、小学生の帯もある", () => {
  const items = [
    item({ name: "baby", tags: ["ベビー"], age: 0, score: 60 }),
    item({ name: "three", age: 36, score: 80 }),
    item({ name: "six", age: 72, score: 90 }),
    item({ name: "ten", age: 120, score: 99 }),
  ];
  const names = (band) => plain(D.ageBest(items, band, 10, () => 0.5).map((p) => p.item.product_name));
  assert.deepEqual(names("0-5m"), ["baby"]);
  assert.deepEqual(names("3y"), ["three"], "1 歳未満向けは 3 歳には幼すぎる");
  assert.deepEqual(names("6-7y"), ["six", "three"], "下限は診断と同じ lowerWindow (72-36=36 か月) まで");
  assert.deepEqual(names("8y"), ["ten", "six"]);
  for (const a of D.AGES) assert.ok(D.ageBand(a.value), a.value + " が引ける");
  assert.equal(D.ageBand("6-7y").label, "6〜7歳");
  assert.equal(D.ageBand("1-2").label, "1〜2歳", "旧 4 区分のリンクも生きている");
});

// 年齢別ベスト10 の偏り対策用: のりもの 6 件 (高得点) と、他ジャンル 1 件ずつ
function varietyItems() {
  const v = ["プラレール", "トミカ", "新幹線", "ミニカー", "電車", "はたらくくるま"].map((n, i) =>
    item({ name: n + "セット", brand: "乗り物" + i, tags: [n], age: 36, score: 99 - i }));
  const others = [["ブロック", "build"], ["ままごと", "pretend"], ["パズル", "think"], ["お絵かき", "art"],
                  ["ひらがな", "words"], ["木琴", "music"], ["ボール", "active"], ["ラトル", "sense"]]
    .map(([t], i) => item({ name: t + "のおもちゃ", brand: "他" + i, tags: [t], age: 36, score: 90 - i }));
  return v.concat(others);
}

test("年齢別ベスト10: 1 組 10 件の中で同じジャンルは 2 件まで (のりものばかりにならない)", () => {
  const picks = D.ageBest(varietyItems(), "3y", 10, () => 0.5);
  assert.equal(picks.length, 10);
  const vehicles = picks.filter((p) => /セット$/.test(p.item.product_name)).length;
  assert.equal(vehicles, 2, "のりもの 6 件のうち 2 件だけ");
  // 「ほかも見る」で後ろに続く分には、残りののりものも出てくる (件数は減らさない)
  const all = D.ageBest(varietyItems(), "3y", 60, () => 0.5);
  assert.equal(all.length, 14);
  assert.equal(new Set(all.map((p) => p.item.product_name)).size, 14, "同じ商品は 2 度出さない");
});

test("年齢別ベスト10: 対象年齢が不明 (null) な物はどの帯にも出さず、0 か月はそのまま 0 か月として出す (#9186)", () => {
  const items = [
    item({ name: "rattle", tags: ["ラトル"], age: 0, score: 80 }),
    item({ name: "figure", tags: ["フィギュア"], age: null, score: 95 }),
    item({ name: "craft", tags: ["工作キット", "小学生"], score: 95, age: undefined }),
  ];
  for (const band of ["0-5m", "3y", "8y"]) {
    const names = plain(D.ageBest(items, band, 10, () => 0.5).map((p) => p.item.product_name));
    assert.ok(!names.includes("figure") && !names.includes("craft"), band + " に不明な物が出ない");
  }
  assert.deepEqual(plain(D.ageBest(items, "0-5m", 10, () => 0.5).map((p) => p.item.product_name)), ["rattle"]);
});

test("診断: 対象年齢が不明 (null) な物は、条件を緩めても推薦に出さない (#9186)", () => {
  const items = [
    item({ name: "rattle", tags: ["ラトル", "出産祝い"], age: 0, score: 60 }),
    item({ name: "unknown", tags: ["出産祝い"], age: null, score: 99 }),
  ];
  const a = { ...D.emptyAnswers(), who: "birth", interest: "any", budget: "any", priority: "balance" };
  const names = D.recommend(items, a).picks.map((p) => p.item.product_name);
  assert.ok(names.includes("rattle"));
  assert.ok(!names.includes("unknown"));
  for (const relax of [{}, { interest: true, price: true, age: true }]) {
    assert.equal(D.scoreItem(items[1], a, relax), null);
  }
});

test("年齢別ベスト10: 人気ジャンルが上位を占めていても、候補はジャンルごとに取る", () => {
  // ブロック (レゴ以外のブランドも) が 30 件で上位を独占、ゲームとごっこは少し低い
  const items = [];
  for (let i = 0; i < 30; i++) items.push(item({ name: "ブロック" + i + "号セット", brand: "B" + i, tags: ["ブロック"], age: 72, score: 99 - i * 0.1 }));
  items.push(item({ name: "すごろく盤", brand: "G", tags: ["すごろく"], age: 72, score: 88 }));
  items.push(item({ name: "おままごとセット", brand: "P", tags: ["ままごと"], age: 72, score: 86 }));
  const picks = plain(D.ageBest(items, "6-7y", 10, () => 0.5).map((p) => p.item.product_name));
  assert.ok(picks.includes("すごろく盤") && picks.includes("おままごとセット"));
  assert.equal(picks.length, 10, "足りない分はブロックで埋める");
});

test("年齢別ベスト10: ジャンルが 1 つしか無い帯でも 10 件出す (ジャンルごとの候補数で削りすぎない)", () => {
  const items = [];
  for (let i = 0; i < 12; i++) items.push(item({ name: "ブロック" + String.fromCharCode(65 + i) + "セット", brand: "B" + i, tags: ["ブロック"], age: 48, score: 95 - i }));
  assert.equal(D.ageBest(items, "4y", 10, () => 0.5).length, 10);
  assert.equal(D.ageBest(items, "4y", 60, () => 0.5).length, 12);
});

test("年齢別ベスト10: 帯より 1 年以上幼い向けは下がり、その年齢向けが上に来る", () => {
  const items = [
    item({ name: "toddler-classic", tags: ["プラレール"], age: 36, score: 99 }),  // 6〜7 歳から見て 2 年幼い → -10
    item({ name: "school-kit", tags: ["プログラミング"], age: 72, score: 92 }),
  ];
  const names = plain(D.ageBest(items, "6-7y", 10, () => 0.5).map((p) => p.item.product_name));
  assert.deepEqual(names, ["school-kit", "toddler-classic"]);
});

test("年齢別ベスト10: 開くたびに顔ぶれが変わるが、帯の上限を超える対象年齢は決して出さない", () => {
  const items = [];
  for (let i = 0; i < 40; i++) items.push(item({ name: "toy" + i, brand: "b" + i, tags: ["タグ" + i], age: 48, score: 90 - (i % 5) }));
  items.push(item({ name: "too-old", brand: "x", age: 72, score: 100 }));
  let seed = 1;
  const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  const a = plain(D.ageBest(items, "4y", 10, rnd).map((p) => p.item.product_name));
  const b = plain(D.ageBest(items, "4y", 10, rnd).map((p) => p.item.product_name));
  assert.notDeepEqual(a, b);
  assert.ok(!a.includes("too-old") && !b.includes("too-old"));
});

test("ホームの年齢タイムラインは診断の AGES と同じ帯・表記で並ぶ", () => {
  const tpl = readFileSync(
    path.resolve(path.dirname(fileURLToPath(import.meta.url)),
                 "../../hugo/layouts/partials/age_timeline.html"), "utf8");
  const bands = [...tpl.matchAll(/\(dict "v" "([^"]+)" "emoji" "([^"]+)" "label" "([^"]+)" "sub" "([^"]+)"\)/g)]
    .map((m) => ({ value: m[1], emoji: m[2], label: m[3], sub: m[4] }));
  assert.deepEqual(bands, plain(D.AGES.map((a) => ({ value: a.value, emoji: a.emoji, label: a.label, sub: a.sub }))));
});

test("結果のチップは回答した設問ぶん出て、出産祝いでは年齢チップを出さない", () => {
  const chips = D.summaryChips(answers({ owned: ["build"] }));
  assert.deepEqual(plain(chips.map((c) => c.step)), ["who", "age", "interest", "budget", "priority", "owned"]);
  const b = D.summaryChips({ ...D.emptyAnswers(), who: "birth", interest: "any", budget: "any", priority: "balance" });
  assert.ok(!b.some((c) => c.step === "age"));
});

test("弱い興味語は別カテゴリのコア語があれば一致扱いにせず、単独なら弱一致する", () => {
  const base = { age: 24, price: 2000, score: 80 };
  const arithmetic = item({ ...base, name: "アーテック 算数教育5点セット", tags: ["算数教育5点セット", "モンテッソーリ", "知育玩具", "数字"] });
  const rattle = item({ ...base, name: "木製ラトル", tags: ["ラトル", "モンテッソーリ"] });
  const weakOnly = item({ ...base, name: "感触あそびセット", tags: ["感触", "知育玩具"] });
  const answersForSense = answers({ age: "2y", interest: "sense", budget: "any" });
  assert.equal(D.scoreItem(arithmetic, answersForSense, {}), null, "算数・数字のコア語がある商品は sense の弱語で通らない");
  assert.ok(D.scoreItem(rattle, answersForSense, {}).score !== null, "ラトルは sense のコア語で一致する");
  const weakScore = D.scoreItem(weakOnly, answersForSense, {});
  assert.ok(weakScore.score !== null);
  assert.match(weakScore.reasons[0].text, /さわる・にぎる/);
  const coreScore = D.scoreItem(rattle, answersForSense, {});
  assert.ok(weakScore.score < coreScore.score, "弱一致はコア一致より低得点");
});

test("F17 persona metadata, pairing, and saved persona", () => {
  for (const [key, p] of Object.entries(D.PERSONAS)) {
    assert.equal(p.key, key);
    assert.ok(p.catch.length <= 26);
    assert.equal(p.strengths.length, 3);
    assert.ok(p.strengths.every((s) => s.length <= 10));
    assert.ok(p.share.includes(p.title));
    assert.ok(p.share.length <= 70);
    if (key === "birth") assert.equal(p.pair, null);
    else { assert.ok(p.pair); assert.ok(D.PERSONAS[p.pair.key]); assert.ok(!["birth", "any", key].includes(p.pair.key)); }
  }
  // 相性の相手が 1 タイプに集中しないように (どのタイプも「相手」に選ばれるのは 2 回まで)
  const chosen = {};
  for (const p of Object.values(D.PERSONAS)) if (p.pair) chosen[p.pair.key] = (chosen[p.pair.key] || 0) + 1;
  assert.ok(Object.values(chosen).every((n) => n <= 2), JSON.stringify(chosen));
  assert.equal(D.pairNote("build", "build").kind, "same");
  assert.equal(D.pairNote("build", "vehicle").kind, "pair");
  assert.equal(D.pairNote("vehicle", "build").kind, "pair");
  assert.equal(D.pairNote("build", "art"), null);
  assert.equal(D.pairNote("birth", "build"), null);
  const a = answers({ interest: "build" });
  assert.deepEqual(plain(D.toSaved(a, []).persona), { key: "build", emoji: "🧱", title: D.PERSONAS.build.title });
});

test("おもちゃではない品 (no_score) は診断にも年齢別にも出さない", () => {
  const items = [item({ name: "toy", age: 36, score: 60 }), { ...item({ name: "box", age: 36, score: 0 }), no_score: true }];
  const names = D.recommend(items, answers({ interest: "any" })).picks.map((p) => p.item.product_name);
  assert.deepEqual(plain(names), ["toy"]);
  assert.deepEqual(plain(D.ageBest(items, "3y", 10, () => 0).map((p) => p.item.product_name)), ["toy"]);
});
