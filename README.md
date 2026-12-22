# omochairo / amazon (おもちゃいろ 比較ナビ)

[おもちゃいろ 比較ナビ](https://navi.omcha.jp) は、omochairo Lab が運営する知育玩具比較サイトのリポジトリです。
市場データ（Amazon・楽天・Yahoo!ショッピング等）を自動収集し、記事の書き手（AI。[CLAUDE.md](./CLAUDE.md) の「記事の書き手」）が評価・レビューを生成、Hugo を用いて静的サイトとしてビルド・公開する自動化パイプラインを備えています。

---

## 🏗️ アーキテクチャ

外部 API からのデータ収集、AI による記事生成、Hugo による静的サイトビルド、自動デプロイまでを自動化パイプラインで運営しています。

データ収集は **GitHub Actions**、記事生成は自宅 PC (K8) の定時タスク、サイトのビルドと配信は **GitLab** (`.gitlab-ci.yml`) が担当します。`main` への push が `40-mirror-to-gitlab.yml` で GitLab へ転送され、そこでビルド・配信されます（配信の構成は [docs/failover-to-gitlab.md](./docs/failover-to-gitlab.md)）。GitHub Pages は使用していません。

---

## 🚀 セットアップ手順

ローカル環境でプロジェクトを動かすための手順です。

### 前提条件
- Python 3.11（CI と同じ）
- Hugo Extended v0.146.0（本番ビルドの正は `.gitlab-ci.yml` の `HUGO_VERSION`）
- Git

### インストール & 起動

```bash
# 1. リポジトリのクローン
git clone --recurse-submodules https://github.com/omochairo/amazon.git
cd amazon

# 2. Python 依存関係のインストール
pip install -r requirements.txt

# 3. 記事のビルド（必要に応じて）
python scripts/build_post.py

# 4. Hugo ローカルサーバーの起動
cd hugo
hugo server -D
```

ブラウザで `http://localhost:1313/` にアクセスしてプレビューを確認します。

---

## ⚙️ 主要 Workflow (GitHub Actions)

本リポジトリは自動化を前提としており、以下の主要なワークフローが稼働しています。

- **`01-fetch-products.yml`**
  - 市場データの定期取得。`scripts/fetch_*.py` 群を実行し、Amazon/楽天/Yahoo等の最新データ・レビュー・トレンドを `data/raw/` に JSON 形式で保存します。
- **`40-mirror-to-gitlab.yml`**
  - サイトの公開。`main` への push を GitLab へ転送し、GitLab 側の `pages` ジョブ (`.gitlab-ci.yml`) が `build_post.py` で JSON から Markdown を生成 → Hugo でビルド → GitLab Pages へデプロイします。
- **記事の生成**（GitHub Actions ではなく K8 の定時タスク）
  - `scripts/writer_lane.py` が商品を選び、記事 JSON を書いて PR を出します。
- **`04-validate-article-pr.yml`**
  - 記事 PR の品質ゲート検証。`scripts/quality_gate.py` などで JSON の構成・品質（SEO要件など）を自動チェックします。
- **`05-jules-auto-merge.yml`**
  - 品質ゲートを通過した記事 PR を自動マージします（名前の「jules」は以前の書き手の名残です）。

---

## 🔑 環境変数 / Secrets

GitHub Actions およびローカルでのデータ取得に以下の環境変数（APIキー等）を使用します。
*(※ 具体的な値は GitHub Secrets で管理しています。)*

| 変数名 | 用途 |
|---|---|
| `AMAZON_PAAPI_*` | Amazon Product Advertising API 認証情報 |
| `RAKUTEN_APP_ID` | 楽天 API アプリケーションID |
| `YAHOO_CLIENT_ID` | Yahoo!ショッピング API クライアントID |
| `YOUTUBE_API_KEY` | YouTube Data API キー |

---

## 🤝 コントリビューションガイド

### 人間の運用
- 基本的に `scripts/` 配下の Python スクリプトの保守や、Hugo テーマ / アーキテクチャの変更を担当します。
- 環境構築後、専用のフィーチャーブランチを作成して PR を出してください。

### AI の運用
- 記事の生成は K8 の記事レーン、コードの変更は Claude Code などが担当します（[CLAUDE.md](./CLAUDE.md)）。
- 記事の書き手の挙動ルール、出力スキーマ、文章のトンマナ（女性誌調）、SEO戦略等の詳細は [AGENTS.md](./AGENTS.md)（および `instructions.md`）を参照してください。

### TODO 管理のポリシー
- **TODO リストはソースコード内やローカルファイル（メモリ内）に持たない** ことを原則とします。
- 課題やタスクは全て **GitHub Issues** で一元管理します。

---

## 📄 ライセンス / 利用条件

本リポジトリのソースコード・記事・データを含むすべての成果物は **All Rights Reserved (無断複製・転載・再配布禁止)** です。
OSS ライセンスは付与していません。fork / コピー / 派生サイトの作成、商用利用、データの再利用等を希望される場合は、事前に下記までご相談ください。

- お問い合わせ: [https://omcha.jp/contact/](https://omcha.jp/contact/)
- もしくは本リポジトリの [GitHub Issues](https://github.com/omochairo/amazon/issues) にて

---
<small>© omochairo Lab. All rights reserved.</small>
