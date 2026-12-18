# github-issue-effort

任意の GitHub リポジトリの **Issue 専用** で作業規模（変更の広がり・作業のまとまり）を見積もり、`effort/S`・`effort/M`・`effort/L` ラベルを付与するための共通スキルパッケージです。  
Antigravity と Claude Code の双方に `agy` / `claude` / `gh` / `apm` の各 CLI で個別導入できます。

## パッケージ構成

```text
skills/github-issue-effort/
├── .antigravity-plugin/
│   └── plugin.json                   # Antigravity ネイティブプラグインマニフェスト
├── README.md
└── skills/
    └── github-issue-effort/
        ├── SKILL.md                  # 見積もり・確認・適用ワークフロー（薄いハーネス）
        ├── references/
        │   └── rubric.md             # S/M/L 詳細判定基準・境界判断・エッジケース集
        └── scripts/
            └── issue_effort.py       # gh CLI ラッパー（ページネーション取得・PR 除外・ラベル管理・一括適用）
```

## 主な特徴

- **Issue 専用・一貫した見積もり評価**:
  - PR へのラベル付与および PR 実績（差分・変更行数・レビュー履歴等）ベースの評価は非スコープとし、オープン／クローズ済み問わず着手前の見積もりとして一貫評価します。
  - GraphQL の `repository.issues` / `issueOrPullRequest` を使うことで、取得時点で PR を確実に除外します。
- **ドライラン確認フロー必須**:
  - `ensure-labels`・`apply` はともに `--apply` を指定しない限り GitHub へ書き込まず、変更予定（Issue 番号・タイトル・状態・現在ラベル → 判定結果・判定根拠）を Markdown 表または JSON でプレビュー出力します。
- **大量 Issue・エッジケース対応**:
  - GraphQL カーソルページネーションで `gh` のデフォルト上限（30 件等）を超えた全件取得に対応し、本文・ラベル・`stateReason`・コメントを一括取得して N+1 API 呼び出しを抑えます。
  - 既存 `effort/*` ラベルのデフォルトスキップ／再評価付け替え、重複 `effort/*` の検知と正規化、`NOT_PLANNED` / `duplicate` / `invalid` / `wontfix` クローズ Issue のデフォルト除外に対応します。
- **実行時ゼロ依存**:
  - `issue_effort.py` は macOS 標準 `/usr/bin/python3`（Python 3.9+）と標準ライブラリ、およびローカル導入済みの `gh` CLI のみで動作します。

## ラベル仕様

| ラベル名 | 色 | Description |
| :--- | :--- | :--- |
| `effort/S` | `#0E8A16` | 小規模（既存構造内で完結する局所的な変更） |
| `effort/M` | `#FBCA04` | 中規模・標準（分割せず着手できる1つの機能・責務単位） |
| `effort/L` | `#D93F0B` | 大規模（直接着手せず Sub-issue 等の S/M へ分解が必要） |

- 評価軸は **作業規模（変更の広がり・作業のまとまり）** に一本化し、モデル実行数（単一モデル／Orchestrator 等）や `1 Issue = 1 PR` の運用形態には依存させません。
- `effort/M` を基準アンカーとし、`effort/L` が付与された Issue は直接実行せず Sub-issue または同階層 Issue（`effort/S`・`effort/M`）へ分解する運用を想定しています。

## 導入方法

利用する CLI に合わせて選択してください（いずれもクローン不要・個別導入対応）。

### `agy` CLI（Antigravity）

```bash
agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/skills/github-issue-effort
```

### `claude` CLI（Claude Code）

```bash
claude plugin marketplace add shota-kamezawa/agent-toolkit
claude plugin install github-issue-effort@agent-toolkit --scope user
```

### `gh` CLI（GitHub CLI）

```bash
# Antigravity 向け
gh skill install shota-kamezawa/agent-toolkit github-issue-effort --agent antigravity --scope user

# Claude Code 向け
gh skill install shota-kamezawa/agent-toolkit github-issue-effort --agent claude-code --scope user
```

### `apm` CLI（ユーザーグローバル／プロジェクトローカル）

```bash
# ユーザーグローバル導入（マーケットプレイス経由）
apm marketplace add shota-kamezawa/agent-toolkit
apm install -g --target antigravity,claude github-issue-effort@agent-toolkit

# ユーザーグローバル導入（1 コマンド直接指定）
apm install -g --target antigravity,claude shota-kamezawa/agent-toolkit/skills/github-issue-effort

# プロジェクトローカル導入
apm install --target antigravity,claude shota-kamezawa/agent-toolkit/skills/github-issue-effort
```

ローカルへクローンして開発・検証する場合は [ルート README](../../README.md#開発目的のローカル導入git-clone) を参照してください。

## `issue_effort.py` の使い方

```bash
# 1. 対象リポジトリの effort/* ラベル存在・色/Description 差異を確認
/usr/bin/python3 ./skills/github-issue-effort/scripts/issue_effort.py check-labels --repo owner/repo

# 2. 不足ラベル作成のドライラン確認（--apply で実際に作成、--update-existing で既存ラベル定義も同期）
/usr/bin/python3 ./skills/github-issue-effort/scripts/issue_effort.py ensure-labels --repo owner/repo
/usr/bin/python3 ./skills/github-issue-effort/scripts/issue_effort.py ensure-labels --repo owner/repo --apply
/usr/bin/python3 ./skills/github-issue-effort/scripts/issue_effort.py ensure-labels --repo owner/repo --update-existing --apply

# 3. 対象 Issue を一括取得（ページネーション対応・PR 完全除外）
/usr/bin/python3 ./skills/github-issue-effort/scripts/issue_effort.py fetch --repo owner/repo --state open
/usr/bin/python3 ./skills/github-issue-effort/scripts/issue_effort.py fetch --repo owner/repo --state all --unlabeled-only
/usr/bin/python3 ./skills/github-issue-effort/scripts/issue_effort.py fetch --repo owner/repo --issues 12,15 --re-evaluate

# 4. 判定計画 JSON のドライラン確認（Markdown 表出力）と承認後の一括適用
/usr/bin/python3 ./skills/github-issue-effort/scripts/issue_effort.py apply --repo owner/repo --plan plan.json
/usr/bin/python3 ./skills/github-issue-effort/scripts/issue_effort.py apply --repo owner/repo --plan plan.json --apply
```

### 動作要件

- Python 3.9 以上（標準ライブラリのみ、外部パッケージ不要）
- [GitHub CLI (`gh`)](https://cli.github.com/)（認証済みであること: `gh auth status`）
