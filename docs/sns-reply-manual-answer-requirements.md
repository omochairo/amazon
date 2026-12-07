# 要件案: ブラウザで返した SNS 返信を answered と記録し、会話の効果を測る

## 問題（実測）
- 運用者は PC のブラウザで Threads を開いて手で返信し、amazon-home-ops の `sns-reply` issue を close している。
- `sync_sns_inbox_issues.py` は「人の close = 返さない」とみなし inbox を `ignored`（`ignore_reason: issue を人が close した`）にする。inbox 22 件中 19 件がこれ。
- `fetch_engagement_metrics.py` は配信 3 日後に 1 回だけ insights を測り、会話（相手の返信・自分の返信）の印が無い。会話のある投稿の方が伸びるかを比べられない。

## 要件 A: 実際に返したものを answered にする
A1. `fetch_sns_replies.py` の Threads 巡回（自投稿ごとの `GET /{media}/conversation`）で、今は捨てている「自分の発言」を集め、`replied_to.id -> (自分の返信 id, timestamp)` の対応を作る。
    - 判定は `replied_to.id == inbox の native_id` の厳密一致だけ。同じスレッドに自分の返信があるだけでは answered にしない（相手1→自分→相手2 の相手2 を誤って answered にしない）。
    - 1 件に複数回返していたら最も古いものを採る。
    - `/conversation` は `paging.next` を辿る（上限ページ数つき）。今は 50 件の 1 ページだけ。
A2. 新着の記録のあと、inbox の Threads レコードのうち `answered` 以外（new / drafted / ignored のすべて）で対応があるものを `answered` にする。`answered_at` = 自分の返信の timestamp、`reply_native_id` = その id、`answered_via = "platform"`（workflow で送ったものと区別）。
    - LLM が「返さなくてよい」と ignored にしたものでも、実際に返していれば answered（事実を優先）。
    - 送信レーン (`post_sns_reply.py`) で answered になったものは触らない。
A3. store の状態順位を `ignored: 2 < answered: 3` にし、`answered -> ignored` を store 層で拒む（今は同順位で通る）。`ignored -> answered` は従来どおり通る。
A4. sync の close 処理は、Threads API をここで叩かない。close したら今まで通り一旦 `ignored` にし、次の検出（同じ workflow の detect は sync より前に走る・1 日 3 回）で返信が見つかれば A2 が `answered` に直す。
    - 理由: sync に API 呼び出しを足すと新しい失敗の型が増える。直す経路は検出側に 1 本だけ置く。
    - `ignore_reason` は `issue を人が close した（返信が見つかれば answered に直る）` に変える。
    - 返信してから close しなくても、検出で answered になれば sync が「Threads 上の返信を検出」とコメントして completed で閉じる。
A5. 自投稿の一覧は 300 件（約 33 日分）で打ち切られるので、巡回だけでは古い返信を直せない（誤 ignored の最古は 2026-09-09）。そこで、inbox の Threads レコードのうち answered 以外で `created_at` が「照合の窓」以内のものは、巡回で読まなかった元投稿 (`parent_id`) の `/conversation` を個別に読む（1 run で元投稿 50 本まで）。照合の窓は `max(30 日, lookback_days)`。過去分は既存の `29-sns-reply-inbox.yml` を `lookback_days=100` で 1 回 dispatch すれば直る（home-ops 側の変更は不要）。
A6. 対象は Threads だけ。X は取得自体が未設定（X_BEARER_TOKEN 無し）、Bluesky は今は届いていない。
A7. ログには件数だけ出す（「返信済みを検出 n 件」）。本文・ハンドル・token は出さない。

## 要件 B: 会話の有無で反応を比べられるようにする
B1. `fetch_engagement_metrics.py` の Threads の各投稿で `GET /{media}/conversation`（ページング）を読み、数える:
    - `other_replies`: 自分以外の発言の数
    - `own_replies`: 自分の発言のうち、返信先が自分以外のもの（相手への返信）
    - `own_self_replies`: 自分の発言のうち、返信先が自分のもの（連投・補足）
    - `has_conversation`: `other_replies > 0 and own_replies > 0`
    - 自分のユーザー名は `GET /me` を 1 run 1 回。
B2. 表に「相手の返信」「自分の返信」の 2 列を足す（X は `-`）。JSON の各 record に `conversation`（上の 4 項目 or null）を足し、トップに `days_ago` を足す。既存のキーは変えない。
B3. 会話の取得だけ失敗したときは insights の値を残し、`conversation: null` と `::warning::` を出す（exit は insights の成否で決める）。
B4. 7 日後の再測定を足す。`61-engagement-metrics.yml` の定時 run で `--days-ago 3` に加え `--days-ago 7` も測り、それぞれ #140 にコメントする（見出しに「7 日後」）。会話は配信の数日後に起きることが多く、3 日後だけでは会話のあとの伸びが乗らない。
B5. 比べる道具: #140 のコメントの JSON を読み、Threads の engagement 投稿を「会話成立 / 相手の返信だけ / 返信なし」に分けて表示・いいねの中央値と件数を出す小さなスクリプト（手元か private の出力先で使う。public の Actions では回さない）。
B6. public の Actions のログには件数と失敗の種類だけを出す（値は --out のファイルだけ）。

## やらないこと
- sync で API を叩いて close 時に即判定すること（A4 の理由）
- X / Bluesky の返信確認
- 下書きの文面・ペルソナの変更
