/* #6206 chrome 削減: partials/footer.html の 3 つのインライン <script> をまとめた。
   実測 (2026-08-31): menu 4.5MB + top-link 1.6MB + theme-toggle 1.8MB = 7.9MB が
   全 6,369 枚に複製されていた。1 ファイルにまとめてリクエストは 1 本に保つ。

   defer で読むので DOM 構築後・DOMContentLoaded 前に走る。元は </body> 直前の
   同期スクリプトだったので、DOM が揃っている点は変わらない。

   **`data-theme` の初期化はここに入れてはいけない。** あれは head の同期
   スクリプトのままにする (paint 前に走らないとテーマがちらつく)。ここにあるのは
   クリックハンドラだけ。 */
(function () {
    // Safari の「すべての Cookie をブロック」等では localStorage に触れただけで
    // SecurityError になる。素で呼ぶとこの IIFE ごと止まり、ページ内リンク・
    // トップへ戻る・テーマ切替がまとめて効かなくなるので、必ずこれを通す。
    function lsGet(k) {
        try { return localStorage.getItem(k); } catch (e) { return null; }
    }
    function lsSet(k, v) {
        try { localStorage.setItem(k, v); } catch (e) { /* 保存できないだけ */ }
    }

    let menu = document.getElementById('menu');
    if (menu) {
        // Set the scroll position
        const scrollPosition = lsGet("menu-scroll-position");
        if (scrollPosition) {
            menu.scrollLeft = parseInt(scrollPosition, 10);
        }
        
        menu.onscroll = function () {
            lsSet("menu-scroll-position", menu.scrollLeft);
        }
    }

    // role="button" の <a> (カテゴリナビの開閉 chip) は除く。cat_nav.js がその場で
    // 開閉するので、ここでスクロールして # を履歴に積むと、開くたびに画面が動く。
    document.querySelectorAll('a[href^="#"]:not([role="button"])').forEach(anchor => {
        anchor.addEventListener("click", function (e) {
            var id = this.getAttribute("href").substr(1);
            // 行き先が無いリンク (href="#"、id の無い見出し、壊れた % 表記) は既定の動作に
            // 任せる。以前は null.scrollIntoView() で例外になり、押しても何も起きなかった。
            // getElementById にしたので、id に ' が入っていてもセレクタの構文エラーにならない。
            var target = null;
            try {
                target = id ? document.getElementById(decodeURIComponent(id)) : null;
            } catch (err) {
                target = null;
            }
            if (!target) { return; }
            e.preventDefault();
            if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
                target.scrollIntoView({
                    behavior: "smooth"
                });
            } else {
                target.scrollIntoView();
            }
            if (id === "top") {
                history.replaceState(null, null, " ");
            } else {
                history.pushState(null, null, `#${id}`);
            }
        });
    });


  /* --- scroll to top ---
     元は {{ if not site.Params.disableScrollToTop }} で <script> ごと出し分けていた。
     1 ファイルに束ねた以上テンプレート側では出し分けられないので、要素の有無で
     判定する。param を true にしても #top-link が出ないだけで例外は出ない。 */
    var toplink = document.getElementById("top-link");
    if (toplink) {
        window.onscroll = function () {
            const scrollThreshold = window.innerHeight;
            if (document.body.scrollTop > scrollThreshold || document.documentElement.scrollTop > scrollThreshold) {
                toplink.classList.remove("hidden");
            } else {
                toplink.classList.add("hidden");
            }
        };
    }


  /* --- theme toggle ---
     同上。元は {{ if not site.Params.disableThemeToggle }} で括られていた。
     ガードが無いと param を true にした瞬間に全ページで TypeError になる
     (しかもこのブロックは束ねた 3 つの最後なので、気づきにくい)。 */
    var themeSwitch = document.getElementById("theme-toggle");
    if (themeSwitch) {
        const html = document.documentElement;
        const buttons = themeSwitch.querySelectorAll("[data-theme-set]");
        // 選ばれている側を読み上げに伝え、Alt + T はいつも「もう片方」に効かせる
        const mark = () => buttons.forEach((b) => {
            const on = b.dataset.themeSet === html.dataset.theme;
            b.setAttribute("aria-pressed", String(on));
            if (on) b.removeAttribute("accesskey"); else b.setAttribute("accesskey", "t");
        });
        buttons.forEach((b) => b.addEventListener("click", () => {
            html.dataset.theme = b.dataset.themeSet;
            lsSet("pref-theme", b.dataset.themeSet);
            themeSwitch.classList.remove("is-hint");
            mark();
        }));
        mark();
        // まだ選んだことが無い人には、つまみを 1 回だけ揺らして「動かせる」ことを見せる (3 ページまで)
        const seen = parseInt(lsGet("theme-hint") || "0", 10) || 0;
        if (!lsGet("pref-theme") && seen < 3) {
            lsSet("theme-hint", String(seen + 1));
            themeSwitch.classList.add("is-hint");
        }
    }

})();
