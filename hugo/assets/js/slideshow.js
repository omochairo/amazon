/* #6206 chrome 削減: partials/extend_head.html のインライン <script> (商品スライド
   ショー) をここへ。実測 6.9 MB / 全 6,369 枚。
   readyState 判定を内包しているので defer でそのまま動く。 */
(function(){
  function init(root){
    var slides = root.querySelectorAll('.slide');
    var dots = root.querySelectorAll('.slide-thumb');
    var counter = root.querySelector('.slide-current');
    var prev = root.querySelector('.slide-prev');
    var next = root.querySelector('.slide-next');
    if(!slides.length) return;
    var idx = 0;
    var autoplay = parseInt(root.getAttribute('data-autoplay') || '0', 10);
    var timer = null;
    var hover = false;
    var keyboard = false;                  // キーボードのフォーカスが中にある
    if(slides.length < 2){                 // 1 枚だけなら送るものが無い
      autoplay = 0;
      if(prev) prev.hidden = true;
      if(next) next.hidden = true;
    }
    if(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) autoplay = 0;
    function show(i){
      if(i < 0) i = slides.length - 1;
      if(i >= slides.length) i = 0;
      slides[idx].classList.remove('active');
      if(dots[idx]) dots[idx].classList.remove('active');
      idx = i;
      slides[idx].classList.add('active');
      if(dots[idx]) dots[idx].classList.add('active');
      if(counter) counter.textContent = idx + 1;
    }
    function restart(){
      if(timer) clearInterval(timer);
      if(!autoplay || hover || keyboard) return;  // 見ている間は、矢印を押したあとも勝手に送らない
      timer = setInterval(function(){
        // 拡大 (lightbox.js) を開いている間は送らない。閉じたときに戻る先の画像が消えてしまう
        if(!document.body.classList.contains('lightbox-lock')) show(idx + 1);
      }, autoplay);
    }
    if(prev) prev.addEventListener('click', function(){ show(idx - 1); restart(); });
    if(next) next.addEventListener('click', function(){ show(idx + 1); restart(); });
    dots.forEach(function(d){
      d.addEventListener('click', function(){
        show(parseInt(d.getAttribute('data-idx'), 10));
        restart();
      });
    });
    root.addEventListener('mouseenter', function(){ hover = true; if(timer) clearInterval(timer); });
    root.addEventListener('mouseleave', function(){ hover = false; restart(); });
    // 指やマウスで押したときもフォーカスは入るので、キーボードのとき (:focus-visible) だけ止める
    root.addEventListener('focusin', function(e){
      keyboard = e.target.matches(':focus-visible');
      restart();
    });
    root.addEventListener('focusout', function(){ keyboard = false; restart(); });
    restart();
  }
  function boot(){
    document.querySelectorAll('.product-slideshow').forEach(init);
  }
  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
