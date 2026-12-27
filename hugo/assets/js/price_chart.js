// 商品ページの「値段の動き」(scripts/templates/price_box.j2)。
//   1. 画面に入ったら線を左から描く
//   2. 指やマウスでなぞると、その日の値段を出す (値は折りたたみの記録の表から読む)
//   3. Keepa に記録が無い品では、Keepa の側を隠す
// スイッチでの裏返しと、期間のタブは CSS だけで動く (JS が無くても切り替わる)。
(function () {
  var block = document.querySelector('.price-history-block');
  if (!block) return;

  // Keepa は記録の無い品にも 200 で「Sorry, no price history」の画像を返す。頼んだ幅 (360 / 720) と
  // 違う 500px の画像なので、幅で見分ける。読み込めなかったときも同じ扱いにする (このスクリプトより先に
  // 失敗した画像は、img_fallback.js が「画像なし」に差し替えているので、行き先でも見分ける)。
  function dropKeepa() {
    if (block.classList.contains('pc--flip')) {
      var own = block.querySelector('#pc-own');
      if (own) own.checked = true;
      block.querySelector('.pc-switch').hidden = true;
      block.querySelector('.pc-face--keepa').hidden = true;
    } else if (block.classList.contains('pc--flat')) {
      block.querySelector('.pc-more').hidden = true;
    } else {
      block.hidden = true;
    }
  }
  var img = block.querySelector('.pc-keepa img');
  if (img) {
    var check = function () {
      if (img.naturalWidth === 500 || img.src.indexOf('pricehistory.png') < 0) dropKeepa();
    };
    img.addEventListener('load', check);
    img.addEventListener('error', dropKeepa);
    if (img.complete && img.naturalWidth) check();
    // 折りたたみの中の画像は、開くまで読み込まれない。近づいたら先に読み、記録が無いなら開く前に隠す
    if ('IntersectionObserver' in window) {
      var near = new IntersectionObserver(function (entries) {
        if (!entries.some(function (e) { return e.isIntersecting; })) return;
        near.disconnect();
        img.loading = 'eager';
      }, { rootMargin: '300px' });
      near.observe(block);
    }
  }

  var plots = [].slice.call(block.querySelectorAll('.pc-plot'));     // 期間ごとに 1 枚
  if (!plots.length) return;

  var still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (!still && 'IntersectionObserver' in window) {
    plots.forEach(function (p) { p.classList.add('pc-wait'); });
    var io = new IntersectionObserver(function (entries) {
      if (!entries.some(function (e) { return e.isIntersecting; })) return;
      io.disconnect();
      plots.forEach(function (p) { p.classList.remove('pc-wait'); p.classList.add('pc-play'); });
    }, { threshold: 0.35 });
    io.observe(plots[0].querySelector('.pc-area'));     // 重ねて置いてあるので、どれを見ても同じ
    // 期間を替えたら、その期間の線を描き直す
    block.addEventListener('change', function (e) {
      if (e.target.name !== 'pc-range') return;
      var p = block.querySelector('.pc-pane--' + e.target.id.slice(4) + ' .pc-plot');
      p.classList.remove('pc-wait', 'pc-play');
      void p.offsetWidth;
      p.classList.add('pc-play');
    });
  }

  // 日付はどれも日本時間。見る人の時刻帯に左右されないよう、差だけを使う (Z を付けて読む)
  function time(s) { return Date.parse((s.length > 10 ? s : s + 'T00:00') + 'Z'); }
  var DAY = 86400000;
  var rows = [].map.call(block.querySelectorAll('.price-history-table tbody tr'), function (tr) {
    return { t: time(tr.dataset.at || tr.cells[0].textContent.trim()), price: +tr.cells[1].textContent.replace(/[^0-9]/g, '') };
  }).filter(function (r) { return r.t && r.price; }).sort(function (a, b) { return a.t - b.t; });
  if (rows.length) plots.forEach(trace);

  function trace(plot) {
    var area = plot.querySelector('.pc-area');
    var from = time(plot.dataset.from), to = time(plot.dataset.to);
    var low = +plot.dataset.low, high = +plot.dataset.high;
    if (!(to > from)) return;
    var bands = [].map.call(plot.querySelectorAll('.pc-oos'), function (b) {
      var left = parseFloat(b.style.left);
      return [left, left + parseFloat(b.style.width)];
    });

    var hair = document.createElement('div'), dot = document.createElement('b');
    var tip = document.createElement('div'), value = document.createElement('b'), when = document.createTextNode('');
    hair.className = 'pc-hair'; tip.className = 'pc-tip'; hair.hidden = tip.hidden = true;
    hair.appendChild(dot); tip.appendChild(value); tip.appendChild(when);
    area.appendChild(hair); area.appendChild(tip);

    var at = 100;
    function show(pct) {
      if (!area.clientWidth) return;
      at = Math.max(0, Math.min(100, pct));
      var t = from + (to - from) * at / 100, row = rows[0];
      rows.forEach(function (r) { if (r.t <= t) row = r; });
      var out = bands.some(function (b) { return at >= b[0] && at <= b[1]; });
      var d = new Date(Math.floor(t / DAY) * DAY);
      value.textContent = out ? '在庫切れ' : row.price.toLocaleString('ja-JP') + ' 円';
      when.nodeValue = '　' + (d.getUTCMonth() + 1) + '/' + d.getUTCDate();
      area.setAttribute('aria-valuenow', Math.round(at));
      area.setAttribute('aria-valuetext', (d.getUTCMonth() + 1) + '月' + d.getUTCDate() + '日 ' + value.textContent);
      hair.hidden = tip.hidden = false;
      dot.hidden = out;
      dot.style.top = (high - row.price) / (high - low) * 100 + '%';
      hair.style.left = at + '%';
      var half = tip.offsetWidth / 2 / area.clientWidth * 100;    // 端でも図からはみ出さない
      tip.style.left = Math.max(half, Math.min(100 - half, at)) + '%';
    }
    function hide() { hair.hidden = tip.hidden = true; }
    function point(e) {
      var r = area.getBoundingClientRect();
      show((e.clientX - r.left) / r.width * 100);
    }
    area.tabIndex = 0;
    area.setAttribute('role', 'slider');       // 矢印キーで動かすたびに、日付と値段が読み上げられる
    area.setAttribute('aria-label', '日ごとの値段');
    area.setAttribute('aria-valuemin', 0);
    area.setAttribute('aria-valuemax', 100);
    area.setAttribute('aria-valuenow', 100);
    area.addEventListener('pointermove', point);
    area.addEventListener('pointerdown', point);
    area.addEventListener('pointerleave', function (e) { if (e.pointerType === 'mouse') hide(); });
    document.addEventListener('pointerdown', function (e) { if (!area.contains(e.target)) hide(); });
    area.addEventListener('keydown', function (e) {
      var step = e.key === 'ArrowLeft' ? -1 : e.key === 'ArrowRight' ? 1 : 0;
      if (!step) return;
      e.preventDefault();
      show(at + step * 100 * DAY / (to - from));
    });
    area.addEventListener('focus', function () { show(at); });
    area.addEventListener('blur', hide);
  }
})();
