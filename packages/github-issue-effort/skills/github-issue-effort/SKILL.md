---
name: github-issue-effort
description: >-
  Estimate work effort for GitHub Issues (open or closed, excluding PRs) and
  apply effort/S, effort/M, or effort/L labels with dry-run confirmation. Use
  when triaging, sizing, or retroactively estimating GitHub Issues by scope and
  complexity without evaluating Pull Request actuals.
---

# GitHub Issue Effort Labeling Workflow

任意の GitHub リポジトリの **Issue 専用** で作業規模・難易度を見積もり、`effort/S`・`effort/M`・`effort/L` ラベルを付与するための手順書。

## スコープと厳守事項

- **Issue 専用（PR は非スコープ）**: Pull Request へのラベル付与は行わない。PR 番号が指定された場合は非スコープとして除外・報告する。
- **一貫して「見積もり」として判定する**:
  - **オープン Issue**: タイトル・本文・コメントに加え、必要に応じて対象リポジトリの関連コードベースも参照して規模・難易度を見積もる（ローカルクローンが無い外部リポジトリではその旨を前提として明記する）。
  - **クローズ済み Issue**: **リンク済み PR・コミット差分・変更行数・レビュー履歴などの実績は一切参照せず**、着手前を想定して Issue のタイトル・本文・コメント（要件・議論内容）のみから見積もる。
- **ドライラン必須**: ラベル作成・付与・付け替えを行う前に、必ず対象一覧・判定結果・判定根拠をユーザーに提示し、承認を得てから適用する（特に別オーナー配下の外部リポジトリでは事前確認なしに書き込まない）。

## ラベル仕様

| ラベル名 | 色 | Description |
| :--- | :--- | :--- |
| `effort/S` | `#0E8A16` | 小規模・低難易度（局所的な修正・軽量モデルや短時間で完結） |
| `effort/M` | `#FBCA04` | 中規模（単一モデルで設計〜実装・テストまで完結可能） |
| `effort/L` | `#D93F0B` | 大規模・高難易度（swarm での並列・分割開発を推奨） |

## 同梱リソース

- **判定ルーブリック・エッジケース集**: [references/rubric.md](./references/rubric.md) — S/M/L の詳細判定軸、境界判断、エッジケース処理基準。
- **GitHub 操作ヘルパー**: [scripts/issue_effort.py](./scripts/issue_effort.py) — `gh` CLI を用いたラベル確認／作成、GraphQL ページネーションによる Issue 一括取得（PR 完全除外・N+1 回避）、ドライラン表生成・一括適用を行う（Python 3.9+ 標準ライブラリのみ）。

## ワークフロー

※コマンド内の `./scripts/issue_effort.py` は本スキルディレクトリ基準の相対パス表記。実行時は展開済みの絶対パスを指定する。

### Step 1: 対象リポジトリとスコープの確認

ユーザー依頼から以下を確定する（不明な項目がある場合のみ簡潔に確認する）:

- **対象リポジトリ**: `owner/repo`（省略時はカレントディレクトリの GitHub リポジトリを自動検出）
- **対象範囲**:
  - 単一または複数 Issue 番号（例: `--issues 12,15`）
  - オープン全件（`--state open`）
  - クローズ済み全件（`--state closed`）
  - オープン＋クローズ済み全件（`--state all`）
  - 未付与 Issue のみ（`--unlabeled-only`）
- **既存 `effort/*` の扱い**: デフォルトはスキップ。再評価を求められた場合のみ `--re-evaluate` を付与し、判定が変わる Issue のみ既存 `effort/*` を外して付け替える。
- **`not planned` / `duplicate` / `invalid` / `wontfix` クローズ Issue の扱い**: デフォルトはスキップ。明示指定時のみ `--include-non-planned` で含める。

### Step 2: 既存ラベルの確認

```bash
/usr/bin/python3 ./scripts/issue_effort.py check-labels --repo <owner/repo> --format json
```

- `missing`（未作成の `effort/*` ラベル）がある場合、Step 4 の確認時に作成予定のラベル名・色・Description をあわせてユーザーへ提示する。
- `mismatched`（同名ラベルの色・Description が異なる場合）は原則として既存定義を尊重し、更新要否をユーザーに確認する。

### Step 3: 対象 Issue の一括取得

```bash
# 例: オープン＋クローズ済みの未付与 Issue を全件取得（ページネーション対応・PR 自動除外）
/usr/bin/python3 ./scripts/issue_effort.py fetch \
  --repo <owner/repo> \
  --state all \
  --unlabeled-only \
  --format json
```

- 単一／複数指定時は `--issues 12,15`、再評価時は `--re-evaluate`、対象外クローズ Issue も含める場合は `--include-non-planned` を指定する。
- 取得件数が多い場合（目安: 50 件超）は、ユーザーへ件数を共有し、`--limit` でのバッチ分割や対象絞り込みを提案する。
- `warnings`（重複 `effort/*` ラベル、PR 番号の誤指定、存在しない番号、コメント切り詰め）があれば確認一覧に反映する。

### Step 4: 見積もり判定と確認一覧の提示（ドライラン）

1. [references/rubric.md](./references/rubric.md) を読み込み、`to_evaluate` の各 Issue を見積もる。
   - **オープン Issue**: 必要に応じてローカルの関連コード（該当ファイル・テスト・設定等）を確認して精度を高める。
   - **クローズ済み Issue**: PR や実装後の差分を見ず、取得した Issue タイトル・本文・コメントのみから着手前想定で判定する。
   - **情報不足・曖昧な Issue**: 無理に断定せず `decision: "needs_review"`（判定保留）または `confidence: "low"`（暫定判定）とし、不足情報を理由に明記する。
2. `to_evaluate` と `skipped` をまとめた計画 JSON（`repo` と `items` 配列）を一時ファイルへ書き出し、ドライランで差分プレビュー表を生成する:

```bash
/usr/bin/python3 ./scripts/issue_effort.py apply \
  --repo <owner/repo> \
  --plan <plan.json> \
  --format markdown
```

3. 生成した一覧表（Issue 番号・タイトル・状態・現在ラベル → 判定結果・判定根拠）と、未作成ラベルの作成予定・スキップ件数・警告事項をユーザーに提示し、適用承認（または個別修正・除外指示）を待つ。

### Step 5: 承認後の適用

ユーザーの承認を得てから、以下を実行する（個別修正があれば計画 JSON を更新してから適用する）:

```bash
# 1. 不足ラベルがある場合（承認済みの場合のみ）
/usr/bin/python3 ./scripts/issue_effort.py ensure-labels --repo <owner/repo> --apply

# 2. ラベル付与・付け替え・重複正規化を一括適用
/usr/bin/python3 ./scripts/issue_effort.py apply \
  --repo <owner/repo> \
  --plan <plan.json> \
  --apply \
  --format markdown
```

適用後、更新件数・スキップ件数・保留件数・エラー有無（あれば原因と対処）を簡潔に報告して完了する。
