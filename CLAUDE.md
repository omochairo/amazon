# CLAUDE.md

Claude Code / 人間の開発者がこのリポジトリで作業するときの入口。

**記事の中身（文体・スキーマ・SEO 方針）を触るなら [AGENTS.md](./AGENTS.md) と [instructions.md](./instructions.md) を読むこと。** そちらが記事を書く AI の業務規定であり（文中の「Jules」は書き手を指す。今の書き手は下の「記事の書き手」）、文体や JSON スキーマの SSOT。本ファイルはリポジトリ側（scripts / workflows / テーマ）を触るときの手引き。

## このリポジトリの位置づけ

`navi.omcha.jp`（知育玩具比較サイト）のソース。市場データ収集 → 記事の書き手（下の「記事の書き手」）が記事生成 → Hugo でビルド → 配信、までを自動化している。**public** なのは Actions の無料枠を使うため。

**本番の配信は NAS（セルフホスト）。GitLab Pages は待機系。GitHub Pages は使っていない**（リポジトリ設定でも無効化済み）。`main` への push を `40-mirror-to-gitlab.yml` が GitLab へ転送し、GitLab 側の CI（`.gitlab-ci.yml`）が `build-site` ジョブでビルドする。それを `deploy-nas` ジョブが本番へ置き、`pages` ジョブが待機系も更新する（待機系は noindex の一覧ページを除いて配る）。構成と、障害時の切り替え・復帰手順は [docs/failover-to-gitlab.md](./docs/failover-to-gitlab.md)。

```
GitHub Actions（開発・自動化・データ収集・記事生成）
        │ main へ push
        ▼
40-mirror-to-gitlab.yml ──► GitLab main ──► build-site（ビルド）
                                              ├─► deploy-nas ──► NAS（本番） = navi.omcha.jp
                                              └─► pages      ──► GitLab Pages（待機系）
```

この分離のせいで **GitHub 側の run が全部緑でもサイトが凍りうる**（GitHub の責務は `git push` の成功まで）。外形監視は #5042。

関連リポジトリ:

| リポジトリ | 可視性 | 役割 |
|---|---|---|
| `omochairo/amazon`（本リポジトリ） | public | navi のソース + 自動化 + 共通スクリプト |
| `omochairo/amazon-navi-brain` | private | 記事生成のプロンプト（`jules/` に overlay checkout される。ディレクトリ名は Jules 時代のまま） |
| `omochairo/omcha-ops` | private | omcha.jp（WordPress 本家）の分析・改善 + ファイル受け渡し用 `exchange/` |

## 記事の書き手

**書き手が誰かはここにだけ書く。** ほかの手引き（`AGENTS.md`・`instructions.md`・navi-brain の README）の「Jules」は、ここを指す。

- **新記事と書き直し: K8 の記事レーン**（2026-11-15 から）。K8 の定時タスクが 30 分おきに起き、`scripts/writer_lane.py due` が決めた回だけを回す（全部の回は 02:30 と 10:30。その間は、材料を待っていた商品に Muse の声か体験談が届いたときに、その商品だけを書く。在庫の商品は、書く順番が来る前に `--stock-ahead` 件まで先に材料を頼んでおく。navi-brain#287）。書き手は `scripts/article_writer.py` の口（agy。予備に ollama）。商品の選定 → 出典の事前チェック → `jules-lock/<ASIN>` → 執筆 → K8 の中で検査 → 1 回だけ書き直し → 合格分だけ PR（題 `[k8-writer] 記事生成: <ASIN>`）。下流（04 の検証・05 の自動マージ・06 のロック掃除）は Jules のときと同じ
- 書き直しは `--max-rewrites` で `12-rewrite-idle-fill` の待ち行列から選ぶ。古い記事ファイルの削除と `rewrite_ledger` の記録は 12 の `--cleanup`
- 出典が足りない商品は、`scripts/extra_source_search.py` が別の検索（Exa → Keenable）で 1 回探し直す（`--max-extra-searches`。既定は 0 = 探さない）。見つけた URL は K8 の `state_dir` に置き、**検索結果をこのリポジトリに入れない**
- 毎回の数字は navi-brain の記録用 issue に自動で投稿される。止まったら `63-k8-writer-watch.yml` が赤くなる（記事 PR が 48 時間出ていない）
- **Jules（Google の外部エージェント）は 2026-11-11 で終了。** 03 は定時起動を外した（ファイルは残してある）。14・29・33・35 は削除した。代わりは K8 のレーン: SNS コピー `scripts/sns_copy_lane.py`、エンゲージ投稿 `scripts/engagement_lane.py`、ブランド紹介 `scripts/brand_narrative_lane.py`（定時タスクの本体は `omochairo/amazon-home-ops`）
- 経緯と残りは navi-brain#170

## 共同開発の会話は private 側でやる

このリポジトリは複数人がそれぞれの Claude Code から触る。**相談・判断・数値のやりとりは `omochairo/amazon-navi-brain` の Issues で行う。**

```bash
gh issue view 2 -R omochairo/amazon-navi-brain --comments   # レーンと作法の定義
```

本リポジトリは public で、Issue / PR コメント / コミットメッセージは全世界に公開され、第三者ミラーに永久保存される（後から消しても消えない）。ここに書かないもの:

- GSC / GA4 の実数値、収益、順位、狙っているキーワード、これから打つ施策
- 個人情報・生活情報
- 生ログ、API レスポンス、環境変数、スクリーンショット

**特に事故りやすいのは「貼り付け」。** 診断のためにログを貼るのは自然な動作なので、そもそも会話レーンを private 側に置くこと自体が防御になる。secret scanning は自分のキーは守るが、数値や第三者の個人情報は検知しない。

複数人が同時に触るときは、ブランチを `<担当者>/*` で prefix 分離する（`add-article-*` 等の自動ブランチと混ざらないように）。

## GSC / GA4 の出力は private の置き場にある

GSC / GA4 の値と検索語を含む出力（`data/analytics/gsc_history/`・`history/gsc_*`・`history/ga4_*`・`query_intent.json`・`demand_gaps.json`・`data/demand_keywords.json` など）は、**この public リポジトリに置かず**、private の `omochairo/amazon-navi-brain` の `analytics-data` ブランチに置く（2026-12-06）。パスは同じ。一覧の正本は `scripts/private_analytics.py` の `PRIVATE_PATHS`（`.gitignore` にも同じものを書く。テストが一致を確かめる）。

- 使う workflow は checkout の直後に `python3 scripts/private_analytics.py pull`、書いたら `push`（トークンは `secrets.NAVI_BRAIN_DATA_PAT`）。スクリプトは今まで通り同じパスを読み書きすればよい
- 手元（K8）では `gh` の認証で `pull` できる。K8 の記事レーンは走るたびに自分で `pull` する
- 配信ビルド（GitLab）が読む `query_intent.json`・`demand_gaps.json` は、`40-mirror-to-gitlab.yml` が GitLab の `analytics-data` ブランチへ写し、`build-site` ジョブが取り込む
- **public の Actions のログ・job summary・artifact も全世界に見える。** 検索語や GSC の数値をそこに出さない（スクリプトの既定のログは件数と進み具合だけ。語の一覧は `--verbose` のときだけ出す）
- 過去の分は public の履歴と第三者のミラーに残っている（消せない）

## TODO は Issues に置く

**TODO をソースコード内やローカルファイルに持たない。** 課題は全て GitHub Issues で一元管理する。

```bash
gh issue list -R omochairo/amazon --state open
```

## テスト

CI (`.github/workflows/44-unit-tests.yml`) は全 PR で無条件に走る。手元で同じものを回すには:

```bash
pip install -r requirements.txt && pip install pytest
python -m pytest scripts/tests -q          # 約 8,500 件（2026-12-23 時点）
node --test "tests/js/*.test.mjs"          # 287 件（2026-12-23 時点）
```

`requirements.txt` は本番実行依存だけを管理していて pytest を含まない。テスト依存は個別に入れる（本番環境に不要な依存を持ち込まないため）。

**依存は 2 ファイルで役割が分かれている（#5043 項目3）。** 直接依存を書くのは `requirements.in` で、`requirements.txt` は `pip-compile` が生成した推移的依存まで全部ピン留め済みのファイル。**`requirements.txt` を手で編集しない。** 依存を足す・上げるときは `requirements.in` を編集して再生成する:

```bash
docker run --rm -v "$(pwd):/w" -w /w python:3.11-slim sh -c "pip install pip-tools && pip-compile --output-file=requirements.txt requirements.in"
```

**Linux の Python 3.11 で生成すること。** Windows で生成すると win32 限定の依存や環境マーカーが混ざり、`ubuntu-latest` の CI と食い違う。インストール側（CI・手元）の手順は変わらず `pip install -r requirements.txt` のまま。

CI の Python は 3.11。3.14 でも全件パスすることは確認済みだが、落ちたときはまずバージョン差を疑う。

**テストに固定の日付を書かない（本体が今日と比べるなら）。** 期限を過ぎた日に main ごと unit-tests が赤くなり、全 PR が止まる（2026-12-06 に自動 PR 約 30 本が詰まった。#12707）。今日からの相対で書くか、本体に渡す now を固定する。実データと今日の日付を比べる試験は required check に置かず、監視の workflow（47 など）で知らせる。備えは 3 つ: `67-time-bomb-scan.yml` が毎週、時計を +8/+30/+90 日進めて回して issue で知らせる。main の赤は 44 の `main-red-alert` が issue で知らせる。main が緑に戻ると、`56-pr-check-recovery.yml` が赤の間に落ちた自動マージ待ちの PR を update-branch で走り直させる。

`scripts/tests/test_build_jules_prompt.py` は private repo 側の `jules/PROMPT_TEMPLATE.md` を要求する。手元に `jules/` が無い状態でも他のテストは通る。

## 記事の品質ゲート

```bash
python scripts/quality_gate.py --src data/articles/ --schema data/schema/article.schema.json --no-cert-fetch
```

**手元で回すときは `--no-cert-fetch` を付ける。** 付けないと cert HTML content check が外部へ HTTP fetch しに行く。CI と同じ厳密さで見たいときは `--strict`（1件でも落ちれば非ゼロ終了）。

`--src` はディレクトリを丸ごと走査する。特定の記事だけ見たいときは一時ディレクトリにコピーしてから当てる（`04-validate-article-pr.yml` が `mktemp -d` でやっているのと同じ方法）。

PR 時は変更されたファイルにしか当たらない。`competitors.json` が日次更新されるため、**マージ時に合格した記事が後から不合格になりうる**（main を再評価する経路が無い。Issue #4826 項目3）。

## ローカルプレビュー

```bash
pip install -r requirements.txt
python scripts/build_post.py
cd hugo && hugo server -D
```

Hugo は **Extended v0.146.0**（本番ビルドの SSOT は `.gitlab-ci.yml` の `HUGO_VERSION`。上げるときはそちらに合わせる）。`http://localhost:1313/`。

## セール期間の告知を出す

Amazon の大型セールなどの期間は `hugo/data/sale_events.yaml` に 1 件書く（#9449）。期間中だけ全ページのヘッダー下に告知帯が出て、終わると再ビルド無しで消える（判定は閲覧時に `hugo/assets/js/sale_notice.js` が行う）。テンプレートは触らない。

- `shop`（`amazon` / `rakuten` / `yahoo`）が必須。このファイルは navi と omcha.jp・home.omcha.jp のセール日程の正本で、omcha-ops は public の main を読む。`/price/` へのリンクと商品ページの 1 行は Amazon のセールにだけ出る
- 公式の告知で日程を確認してから書く（`source` / `verified_on` が必須）
- 書いてよいのは「セール期間中である」ことまで。個別の商品が値引きされているとは書かない（#6285）
- 検証は `python -m pytest scripts/tests/test_sale_events.py`

毎年来るセール（初売り・プライムデー・ブラックフライデー、楽天・Yahoo のブラックフライデー・スーパーSALE など）は、例年の目安の時期を `data/sale_calendar.yaml` に持っている。毎日の `59-sale-calendar-reminder.yml` が、未登録のセールについて「日程を確認して登録する」issue を 1 件立てる（同じセールでは 1 回だけ）。立つのは、公式のフィード（About Amazon Japan / PR TIMES のアマゾン・楽天・LINEヤフー）か報道のフィード（PHILE WEB）に開催の発表が出たときと、発表を拾えないまま目安の時期が近づいたとき。楽天・Yahoo の発表はセールの名前を決め打ちせずに拾い、日付が無くても知らせる（navi-brain#206）。本番だけが自動登録されたセールには、先行セールの有無を確かめる issue が立つ。前者には題名から読んだ日程の候補が付く。**自動で登録されるのは、公式のフィードの発表で開始と終了の日時が題名に全部あるものだけ**（`62-shop-sale-watch.yml`。楽天・Yahoo の公式キャンペーンページから読んだ日程もここで登録される）。それ以外の候補は未確認なので、出典を開いて確かめてから書く（先行セールの期間は題名に出ないので候補に入らない。報道の記事は終了日が無いことが多いので、Amazon.co.jp の告知で確かめる）。登録済みかどうかはイベントの `id` で見るので、**`sale_events.yaml` の `id` は `<sale_calendar.yaml の id>-<開始年>`**（例: `prime-kanshasai-2026`）にする。毎月来るスマイルSALE（`cycle: monthly`）は `<id>-<開始年>-<開始月 2 桁>`（例: `smile-sale-2026-11`）。カレンダーに無いセールも、題名がセールの発表らしければ issue が立つ。id は Amazon が `adhoc-<開始日>`、楽天・Yahoo が `adhoc-<shop>-<発表年>-<発表月>-<名前のハッシュ>` で、登録済みかは id ではなく同じモールの段階の開始日（前後 1 日）か名前と時期で判定するので、登録するときの `id` は自由でよい。

## 触ってよい / いけない

`AGENTS.md` の「リポジトリ保護ルール」は記事の書き手向けの制約だが、そこに挙がっている `hugo/config.toml` / `hugo/themes/` / `data/schema/` / `data/raw/` は自動化パイプラインの前提になっているので、人間が変更する場合も影響範囲を確認してから触ること。

**`scripts/fetch_*.py` を手元で実行しない。** API キーが要るうえ、外部 API のレート制限に当たる。

## workflow を触るときの注意

- `continue-on-error: true` を commit-back ステップ全体に付けない。落ちてよいのは auto-merge の有効化だけ（Issue #4793）
- `paths` allowlist を新設しない。過去に「未登録 → required check 不発 → auto-merge 永久 pending」の inverse-trap を繰り返し踏んでおり、`#4384` で撤廃した経緯がある
- secret ガードで `::notice::skipping` して緑終了させると、secret 失効時にレーンが黙って死ぬ（Issue #4793）

## 長い作業は隔離した worktree でやる

**共有の作業ツリーは、他人が勝手にブランチを切り替える。** 複数人・複数エージェントが
同じチェックアウトを触るうえ、cron が作ったブランチ（`gsc-snapshot/<run-id>` など）の
確認もそこで行われる。

2026-09-06 の実測（`git reflog` の checkout 間隔）: **7.5 時間で 13 回 = 平均 35 分**。

```
19:38  omochairo/re-search-backlog-cap -> main
18:55  main -> omochairo/re-search-backlog-cap
18:54  sns-publish/verify-6610 -> main
...
14:02  feat/k8-ollama-tunnel-snippet-yield -> gsc-snapshot/34006291263   ← 事故
```

最後の 1 行が実際の事故（#6602）。ベンチ測定中に別レーンがツリーを奪い、作業中の
スクリプトがツリーから消えて測定が落ちた。

**目安として 35 分を超える作業を共有ツリーでやらない。** 行儀の問題ではなく確率の
問題で、長時間の作業は必ず踏む。

消えるのはファイルだけではない。`data/` の中身もブランチごと入れ替わるので、
**同じコマンドが違う入力で走る**。落ちてくれる方がまだ良く、静かに違う数字が出るのが
最悪（上の事故では、ベンチの商品集合がバッチ間で変わりかけた）。

```bash
eval "$(scripts/agent_worktree.sh create my-task)"   # origin/main から切って cd
# ... 作業 ...
scripts/agent_worktree.sh remove my-task
```

`create` は必ず `origin/main` から切る（共有ツリーの HEAD は他人のブランチを指している
ことがあり、そこから切ると無関係な変更を抱き込む）。worktree はリポジトリの外に作る
（配下だと掃除系 workflow や `data/articles/*.json` の glob が拾う）。

## PR の作法

- ブランチを切って PR を出す。`main` に直接コミットしない
- `add-article-*` / `add-*-brand-narrative-*` のような大量のブランチは cron と記事の書き手が作る正常な状態。掃除しようとしない（`46-prune-stale-branches.yml` が担当）
- ライセンスは All Rights Reserved。OSS ではない
