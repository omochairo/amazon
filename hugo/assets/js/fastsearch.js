import * as params from '@params';

let fuse;
const resList = document.getElementById('searchResults');
const summary = document.getElementById('searchSummary');
const sInput = document.getElementById('searchInput');

// カード描画は共通実装 window.OmochaUtils.renderProductCard (utils/product-card.js) に
// 集約済み。SSR (product_card.html) / 診断 / 一覧と完全に同一構造のカード
// (スコア tier・最安値・年齢バッジ) を返す。以前ここに独自の renderCard があり、
// バッジ用ラッパー (.product-card-badges) と価格・年齢を欠いていたため、検索結果だけ
// スコアバッジの位置が崩れ・最安値/年齢が出ていなかった (#3055 follow-up)。
function makeCard(item) {
  const fn = window.OmochaUtils && window.OmochaUtils.renderProductCard;
  return fn ? fn(item) : null;
}

window.onload = function () {
  const xhr = new XMLHttpRequest();
  xhr.onreadystatechange = function () {
    if (xhr.readyState !== 4) return;
    if (xhr.status !== 200) {
      console.log(xhr.responseText);
      if (summary) summary.textContent = '検索データを読み込めませんでした。ページを再読み込みしてください';
      return;
    }
    // オフライン時に SW が /offline/ の HTML を 200 で返すことがある。壊れた応答で
    // 例外のまま止まらず、読み込めなかったことを表示する
    let data = null;
    try {
      data = JSON.parse(xhr.responseText);
    } catch (e) {
      data = null;
    }
    if (!Array.isArray(data)) {
      if (summary) summary.textContent = '検索データを読み込めませんでした。ページを再読み込みしてください';
      return;
    }
    let options = {
      distance: 1000,
      threshold: 0.3,
      minMatchCharLength: 2,
      ignoreLocation: true,
      keys: ['title', 'brand', 'product_name', 'tags', 'content', 'permalink']
    };
    if (params.fuseOpts) {
      options = {
        isCaseSensitive: params.fuseOpts.iscasesensitive ?? false,
        includeScore: params.fuseOpts.includescore ?? false,
        includeMatches: params.fuseOpts.includematches ?? false,
        minMatchCharLength: params.fuseOpts.minmatchcharlength ?? 2,
        shouldSort: params.fuseOpts.shouldsort ?? true,
        findAllMatches: params.fuseOpts.findallmatches ?? false,
        keys: params.fuseOpts.keys ?? ['title', 'brand', 'product_name', 'tags', 'content', 'permalink'],
        location: params.fuseOpts.location ?? 0,
        threshold: params.fuseOpts.threshold ?? 0.3,
        distance: params.fuseOpts.distance ?? 1000,
        ignoreLocation: params.fuseOpts.ignorelocation ?? true
      };
    }
    fuse = new Fuse(data, options);
    if (summary) summary.textContent = `${data.length} 件の記事から検索できます`;
    // トップの検索欄から ?q= で来たとき、または search.json の読み込み前に
    // 打ち始めていたときは、準備ができた時点でその語で検索する (navi-brain#213 PR D)
    if (sInput.value.trim()) runSearch(sInput.value);
  };
  xhr.open('GET', '/search.json');
  xhr.send();
};

function reset() {
  resList.innerHTML = '';
  sInput.value = '';
  if (summary) summary.textContent = '';
  sInput.focus();
}

// ?q= の語を先に欄へ入れておく (結果は Fuse の準備ができてから出す)
(function prefillFromQuery() {
  let q = '';
  try {
    q = new URLSearchParams(window.location.search).get('q') || '';
  } catch (e) {
    return;
  }
  q = q.trim().slice(0, 64);
  if (q) sInput.value = q;
})();

// keyup だと、貼り付け・音声入力・変換候補のタップのようにキーを離さない入力で
// 検索が動かない。値が変わるたびに必ず来る input で受ける
sInput.addEventListener('input', function () {
  runSearch(this.value);
});

// 半角カナ・全角英数・全角スペースをそろえる (「ﾚｺﾞ」→「レゴ」)
function normalizeQuery(raw) {
  return raw.normalize('NFKC').replace(/\s+/g, ' ').trim();
}

// 「4歳 パズル」のような複数の語は、語ごとに探して全部に当たる記事だけを残す。
// Fuse は空白を含む 1 つの文字列として探すので、そのまま渡すとほぼ 0 件になる。
// 重なりが無いときだけ、従来どおり全体を 1 つの文字列として探す
function searchAll(q) {
  const terms = [...new Set(q.split(' '))];
  if (terms.length > 1) {
    // 1 文字の語 (「駅」など) は minMatchCharLength に届かず必ず 0 件になる。
    // Fuse には渡さず、題名か本文に含む記事があるときだけ絞り込みに使う
    const usable = terms.filter(t => t.length > 1);
    if (usable.length) {
      const lists = usable.map(t => fuse.search(t));
      const rest = lists.slice(1).map(l => new Map(l.map((r, i) => [r.refIndex, i])));
      const hits = lists[0]
        .map((r, i) => ({ r, pos: rest.map(m => m.get(r.refIndex)).concat(i) }))
        .filter(h => h.pos.every(p => p !== undefined))
        // どの語でも上位に来る記事を先に出す
        .sort((x, y) => Math.max(...x.pos) - Math.max(...y.pos))
        .map(h => h.r);
      const singles = terms.filter(t => t.length === 1);
      const narrowed = hits.filter(h => singles.every(t => `${h.item.title}${h.item.content}`.includes(t)));
      if (narrowed.length) return narrowed;
      if (hits.length) return hits;
    }
  }
  return fuse.search(q);
}

function runSearch(raw) {
  if (!fuse) return;
  const q = normalizeQuery(raw);
  if (!q) {
    resList.innerHTML = '';
    if (summary) summary.textContent = '';
    return;
  }
  const limit = (params.fuseOpts && params.fuseOpts.limit) || 24;
  const all = searchAll(q);
  const results = all.slice(0, limit);
  if (!results.length) {
    resList.innerHTML = '';
    if (summary) summary.textContent = `「${q}」に一致する記事は見つかりませんでした`;
    return;
  }
  if (summary) {
    summary.textContent = all.length > results.length
      ? `「${q}」の検索結果: ${all.length} 件 (近い順に ${results.length} 件を表示)`
      : `「${q}」の検索結果: ${all.length} 件`;
  }
  resList.innerHTML = '';
  const frag = document.createDocumentFragment();
  results.forEach(r => {
    const card = makeCard(r.item);
    if (card) frag.appendChild(card);
  });
  resList.appendChild(frag);
  // 描き直したカードには比較・お気に入りのボタンが無いので付け直す (term_list.js と同じ)
  if (window.OmochaCompare && window.OmochaCompare.mountToggles) window.OmochaCompare.mountToggles(resList);
  if (window.OmochaFavorites && window.OmochaFavorites.mountToggles) window.OmochaFavorites.mountToggles(resList);
}

sInput.addEventListener('search', function () {
  if (!this.value) reset();
});

// Esc で消すのは、検索欄か結果にいるときだけ。変換候補を閉じる Esc と、ヘッダーのカテゴリの
// パネルを閉じる Esc (cat_nav.js) でも、打った語と結果が全部消えていた
document.addEventListener('keydown', function (e) {
  if (e.key !== 'Escape' || e.isComposing || e.keyCode === 229) return;
  if (e.target === sInput || resList.contains(e.target)) reset();
});
