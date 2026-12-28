(function() {
  // IntersectionObserver がサポートされていない環境では機能させない
  if (!('IntersectionObserver' in window)) return;

  // 見出しなどのフェードインは商品ページだけ (extend_footer.html が data-reveal を付ける)。
  // 一覧や特集は見出しやカードが何百もあるので、読み飛ばす人を待たせない
  var script = document.currentScript;
  var reveal = !!script && script.hasAttribute('data-reveal');

  function initReveal() {
    if (!reveal) return;
    // フェードインさせたい主要なブロック要素
    var targets = document.querySelectorAll(
      '.post-content h2, ' +
      '.post-content h3, ' +
      '.hero-score, ' +
      '.hero-pros-cons, ' +
      '.score-recap, ' +
      '.price-cta-grid, ' +
      '.competitor-grid, ' +
      '.yt-embed, ' +
      '.omcha-card-grid, ' +
      '.related-carousel-section'
    );

    if (!targets.length) return;

    var observerOptions = {
      root: null, // ビューポートを基準
      rootMargin: '0px 0px -80px 0px', // 画面下部から少し入ったところでトリガーしてチラつき防止
      threshold: 0.05
    };

    var observer = new IntersectionObserver(function(entries, observer) {
      entries.forEach(function(entry) {
        if (entry.isIntersecting) {
          var target = entry.target;
          target.classList.add('is-revealed');
          observer.unobserve(target); // 一度フェードインしたら監視解除して負荷軽減
          // #6977: will-change は遷移中だけレイヤーを確保するためのヒント。付けっぱなしに
          // すると合成レイヤーが常駐し続け、内部で独立スクロールする要素(カルーセル等)と
          // ネストしたときに描画がティアリングする一因になりうる。遷移完了で外す。
          target.addEventListener('transitionend', function onRevealEnd() {
            target.style.willChange = 'auto';
          }, { once: true });
        }
      });
    }, observerOptions);

    targets.forEach(function(target) {
      // navi-brain#165 T4: 冒頭の決める箱と良い点/気になる点は最初の画面に出す情報なので、
      // フェードインさせない (読み込み直後に透明のまま待たせない)。
      if (target.closest && target.closest('.decide-box, .decide-pros-cons')) return;
      // 折りたたみ (<details>) の中はフェードインさせない。閉じている間は監視しても交差せず、
      // 開いたときに画面の下端近くだと透明のまま残ることがある (2026-11-28)
      if (target.closest && target.closest('details')) return;
      target.classList.add('scroll-reveal');
      observer.observe(target);
    });
  }

  // navi-brain#293: 冒頭の箱の図 (分析結果・わが家に合う？・絵本の帯・買い時の目盛り) と点の内訳の帯を、画面に入ったときに
  // 1 回動かす。動きの中身は custom.css の .dp-play。
  function playPanel(el) {
    el.classList.remove('dp-wait', 'dp-play');
    void el.getBoundingClientRect(); // 付け直しで最初から動かす
    el.classList.add('dp-play');
  }

  function initPanels() {
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    var panels = document.querySelectorAll('.dp-axes, .dp-fit, .dp-book, .dp-gauge, .dp-sum');
    if (!panels.length) return;
    var observer = new IntersectionObserver(function(entries) {
      entries.forEach(function(entry) {
        if (!entry.isIntersecting) return;
        observer.unobserve(entry.target);
        playPanel(entry.target);
      });
    }, { threshold: 0.35 }); // 背の低い画面でも必ず届く値 (届かないと図が隠れたまま残る)
    panels.forEach(function(panel) {
      panel.classList.add('dp-wait');
      observer.observe(panel);
      var radar = panel.querySelector('.dp-radar');
      if (radar) radar.addEventListener('click', function() { playPanel(panel); });
    });
  }

  // 一覧のカードのバーと値段の線: 画面に入ったときに 1 回だけ、左から描く (custom.css の .cm-play)
  function initCardMetrics() {
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    var cards = document.querySelectorAll('.card-metrics, .xmas-card-more .price-spark');
    if (!cards.length) return;
    var observer = new IntersectionObserver(function(entries) {
      entries.forEach(function(entry) {
        if (!entry.isIntersecting) return;
        observer.unobserve(entry.target);
        entry.target.classList.remove('cm-wait');
        entry.target.classList.add('cm-play');
      });
    }, { threshold: 0.2 });
    cards.forEach(function(card) {
      card.classList.add('cm-wait');
      observer.observe(card);
    });
  }

  // 購入ボタン: 画面に入るたびに光の筋を 2 回だけ通す (出たら外し、次に入ったときにまた光る)
  function initShine() {
    var buttons = document.querySelectorAll('.buy-box-primary:not(.buy-box-primary--muted)');
    if (!buttons.length) return;
    var observer = new IntersectionObserver(function(entries) {
      entries.forEach(function(entry) {
        entry.target.classList.toggle('is-shine', entry.isIntersecting);
      });
    }, { threshold: 0.9 });
    buttons.forEach(function(button) { observer.observe(button); });
  }

  function init() {
    initReveal();
    initPanels();
    initCardMetrics();
    initShine();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
