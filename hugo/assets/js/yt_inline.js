/*
 * 動画のリンクを押したら、その場 (ページの中) で再生する。
 *
 * 対象 1: 商品記事の「🎬 関連動画」の 2 本目以降 (a.yt-thumb-link) と、
 *         比較ページの型ごとの動画 (a.cmp-video)。
 *   どちらも軽さのために iframe ではなくサムネイル画像の YouTube へのリンクで出している
 *   (#12344)。ただリンクのままだと、スマホでは YouTube アプリへ移ってしまい、読者が
 *   ページ (= 価格カード・購入ボタン) に戻ってこない。そこで押したときだけ、
 *   リンクを youtube-nocookie の埋め込みプレイヤーに差し替えて自動で再生する。
 *
 * 対象 2: 出典の欄 (「📚 この記事の根拠」.sources-list と「🔎 外部ソースからわかること」
 *         .source-highlights__cite) の YouTube へのリンク。
 *   出典の文字は残したまま、その出典の下に開閉できる枠 (details.yt-source-player) で
 *   プレイヤーを出す。閉じると再生を止める (iframe を外す)。同じリンクをもう一度押すと開閉する。
 *
 * - 新しいタブで開く操作 (Ctrl/⌘/Shift/中ボタン) は止めない
 * - JS が動かない環境では従来どおり YouTube へのリンクとして働く
 * - gtag があれば video_play (video_id / slot) を送る。無ければ黙って何もしない
 */
(function () {
  'use strict';

  var SEL_THUMB = 'a.yt-thumb-link, a.cmp-video';
  var SEL_SOURCE = '.sources-list a, .source-highlights__cite a';
  var ID_RE = /^[A-Za-z0-9_-]{11}$/;

  function videoId(href) {
    if (!href) return '';
    if (!/^https?:\/\/(?:www\.|m\.)?(?:youtube\.com|youtube-nocookie\.com|youtu\.be)\//.test(href)) return '';
    var m = /[?&]v=([^&#]+)/.exec(href) ||
            /youtu\.be\/([^?&#\/]+)/.exec(href) ||
            /\/(?:embed|shorts)\/([^?&#\/]+)/.exec(href);
    var id = m ? m[1] : '';
    return ID_RE.test(id) ? id : '';
  }

  function titleOf(a) {
    var el = a.querySelector('.cmp-video-title') || a.querySelector(':scope > span');
    var t = (el ? el.textContent : '') || '';
    t = t.replace(/^🎬\s*/, '').replace(/^動画(?:で見る|を再生)[：:]\s*/, '').trim();
    return t === '動画を再生する' ? '' : t;  // 題の無い動画の代わりの文言は題として出さない
  }

  function embedSrc(id) {
    return 'https://www.youtube-nocookie.com/embed/' + id + '?autoplay=1&playsinline=1&rel=0';
  }

  function makePlayer(id, title) {
    var box = document.createElement('div');
    box.className = 'yt-embed yt-inline';
    var f = document.createElement('iframe');
    f.src = embedSrc(id);
    f.title = title || 'YouTube の動画';
    f.setAttribute('frameborder', '0');
    f.setAttribute('allow', 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture');
    f.setAttribute('allowfullscreen', '');
    box.appendChild(f);
    return box;
  }

  function track(id, slot) {
    if (typeof window.gtag !== 'function') return;
    try {
      window.gtag('event', 'video_play', { video_id: id, slot: slot });
    } catch (_) { /* 計測の失敗で再生を止めない */ }
  }

  function playThumb(e, a, id) {
    var title = titleOf(a);
    var box = makePlayer(id, title);
    a.parentNode.replaceChild(box, a);
    var f = box.firstChild;
    if (e.detail === 0 && f && f.focus) f.focus();  // キーボードで押したときはフォーカスをプレイヤーへ
    if (title) {
      var cap = document.createElement('p');
      cap.className = 'yt-caption';
      cap.textContent = title;
      box.parentNode.insertBefore(cap, box.nextSibling);
    }
    track(id, a.classList && a.classList.contains('cmp-video') ? 'compare' : 'article');
  }

  // 閉じたら iframe を外して再生を止め、開いたら作り直す
  function onToggle(ev) {
    var d = ev.currentTarget || this;
    var id = d.getAttribute('data-video-id');
    var box = d.querySelector('.yt-inline');
    if (d.open) {
      if (box && !box.firstChild) box.appendChild(makePlayer(id, d.getAttribute('data-title')).firstChild);
    } else if (box) {
      while (box.firstChild) box.removeChild(box.firstChild);
    }
  }

  function playSource(e, a, id) {
    var host = (a.closest && a.closest('li')) || a.parentNode;
    var d = host.querySelector ? host.querySelector('details.yt-source-player') : null;
    if (d) {  // 2 回目以降は開閉だけ
      d.open = !d.open;
      return;
    }
    var title = (a.textContent || '').trim();
    d = document.createElement('details');
    d.className = 'yt-source-player';
    d.setAttribute('data-video-id', id);
    d.setAttribute('data-title', title);
    var s = document.createElement('summary');
    s.textContent = '🎬 動画（タップで開く・閉じる）';
    d.appendChild(s);
    d.appendChild(makePlayer(id, title));
    d.open = true;
    d.addEventListener('toggle', onToggle);
    host.appendChild(d);
    track(id, 'source');
  }

  function onClick(e) {
    if (e.defaultPrevented || (e.button && e.button !== 0) ||
        e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var t = e.target;
    if (!t || !t.closest) return;
    var a = t.closest(SEL_THUMB);
    var kind = 'thumb';
    if (!a) { a = t.closest(SEL_SOURCE); kind = 'source'; }
    if (!a || !a.parentNode) return;
    var id = videoId(a.getAttribute('href'));
    if (!id) return;
    e.preventDefault();
    if (kind === 'thumb') playThumb(e, a, id);
    else playSource(e, a, id);
  }

  document.addEventListener('click', onClick);
})();
