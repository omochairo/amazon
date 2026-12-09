/*
 * 動画のサムネイルを押したら、その場 (ページの中) で再生する。
 *
 * 対象: 商品記事の「🎬 関連動画」の 2 本目以降 (a.yt-thumb-link) と、
 *       比較ページの型ごとの動画 (a.cmp-video)。
 * どちらも軽さのために iframe ではなくサムネイル画像の YouTube へのリンクで出している
 * (#12344)。ただリンクのままだと、スマホでは YouTube アプリへ移ってしまい、読者が
 * ページ (= 価格カード・購入ボタン) に戻ってこない。そこで押したときだけ、
 * リンクを youtube-nocookie の埋め込みプレイヤーに差し替えて自動で再生する。
 *
 * - 新しいタブで開く操作 (Ctrl/⌘/Shift/中ボタン) は止めない
 * - JS が動かない環境では従来どおり YouTube へのリンクとして働く
 * - gtag があれば video_play (video_id / slot) を送る。無ければ黙って何もしない
 */
(function () {
  'use strict';

  var SEL = 'a.yt-thumb-link, a.cmp-video';
  var ID_RE = /^[A-Za-z0-9_-]{11}$/;

  function videoId(href) {
    if (!href) return '';
    var m = /[?&]v=([^&#]+)/.exec(href) ||
            /youtu\.be\/([^?&#\/]+)/.exec(href) ||
            /\/embed\/([^?&#\/]+)/.exec(href);
    var id = m ? m[1] : '';
    return ID_RE.test(id) ? id : '';
  }

  function titleOf(a) {
    var el = a.querySelector('.cmp-video-title') || a.querySelector(':scope > span');
    var t = (el ? el.textContent : '') || '';
    t = t.replace(/^🎬\s*/, '').replace(/^動画(?:で見る|を再生)[：:]\s*/, '').trim();
    return t === '動画を再生する' ? '' : t;  // 題の無い動画の代わりの文言は題として出さない
  }

  function onClick(e) {
    if (e.defaultPrevented || (e.button && e.button !== 0) ||
        e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var t = e.target;
    var a = t && t.closest ? t.closest(SEL) : null;
    if (!a || !a.parentNode) return;
    var id = videoId(a.getAttribute('href'));
    if (!id) return;
    e.preventDefault();

    var title = titleOf(a);
    var box = document.createElement('div');
    box.className = 'yt-embed yt-inline';
    var f = document.createElement('iframe');
    f.src = 'https://www.youtube-nocookie.com/embed/' + id + '?autoplay=1&playsinline=1&rel=0';
    f.title = title || 'YouTube の動画';
    f.setAttribute('frameborder', '0');
    f.setAttribute('allow', 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture');
    f.setAttribute('allowfullscreen', '');
    box.appendChild(f);
    a.parentNode.replaceChild(box, a);
    if (e.detail === 0 && f.focus) f.focus();  // キーボードで押したときはフォーカスをプレイヤーへ
    if (title) {
      var cap = document.createElement('p');
      cap.className = 'yt-caption';
      cap.textContent = title;
      box.parentNode.insertBefore(cap, box.nextSibling);
    }

    if (typeof window.gtag === 'function') {
      try {
        window.gtag('event', 'video_play', {
          video_id: id,
          slot: a.classList && a.classList.contains('cmp-video') ? 'compare' : 'article',
        });
      } catch (_) { /* 計測の失敗で再生を止めない */ }
    }
  }

  document.addEventListener('click', onClick);
})();
