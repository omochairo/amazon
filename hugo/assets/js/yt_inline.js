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

 * - 削除・非公開になった動画は、サムネイルが灰色の 120x90 の代替画像になる (本物の
 *   mqdefault は 320x180)。その動画の欄は、押しても再生できないので隠す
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

  function hideGone(img) {
    if (!img || img.tagName !== 'IMG' || !img.naturalWidth || img.naturalWidth > 120) return;
    if ((img.getAttribute('src') || '').indexOf('https://i.ytimg.com/vi/') !== 0) return;
    var a = img.closest && img.closest(SEL_THUMB);
    if (!a) return;
    (a.closest('.yt-thumb-item') || a).style.display = 'none';
    recount(a.closest('details.videos-more'));
  }

  // 「ほかの関連動画を見る（N 本）」の本数を残りに合わせる。1 本も残らなければ欄ごと隠す
  function recount(d) {
    if (!d) return;
    var left = 0;
    var items = d.querySelectorAll('.yt-thumb-item');
    for (var i = 0; i < items.length; i++) {
      if (items[i].style.display !== 'none') left++;
    }
    left += d.querySelectorAll('li a').length;  // 動画 ID が読めず一覧のリンクで出している分
    if (!left) { d.style.display = 'none'; return; }
    var s = d.querySelector('summary');
    if (s) s.textContent = s.textContent.replace(/（\d+ 本）/, '（' + left + ' 本）');
  }

  document.addEventListener('click', onClick);
  // load は bubble しないので capture で受ける。このスクリプトより先に読み終えた画像は下で拾う
  document.addEventListener('load', function (e) { hideGone(e.target); }, true);
  var imgs = document.images || [];
  for (var i = 0; i < imgs.length; i++) {
    if (imgs[i].complete) hideGone(imgs[i]);
  }
})();
