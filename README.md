# agent-toolkit

Antigravity や Claude Code 向けのカスタムフック・スキルを管理する個人用モノレポです。  
種別ごとに `hooks/`・`skills/` へ分離し、各パッケージは自己完結した Antigravity ネイティブプラグイン構造（`.antigravity-plugin/plugin.json`）を採用しています。汎用スキルはルート直下の `.claude-plugin/marketplace.json` を通じて `claude`・`apm`・`gh` からも個別に導入できます。

## ディレクトリ構成

```text
agent-toolkit/
├── .claude-plugin/
│   └── marketplace.json      # claude / apm 向けカタログ（汎用パッケージ一覧）
├── hooks/
│   └── <hook-name>/          # 自己完結したフックパッケージ
├── skills/
│   └── <skill-name>/         # 自己完結したスキルパッケージ
├── tests/                    # 自動テスト
├── LICENSE
└── README.md
```

## 命名規則

パッケージ名のプレフィックスで対象エージェントを判別します。

| プレフィックス | 対象 | 例 |
| :--- | :--- | :--- |
| なし | 共通（エージェント非依存） | `github-issue-effort`, `html-slides` |
| `agy-` | Antigravity 専用 | `agy-prevent-sleep`, `agy-executor-audit` |
| `claude-` | Claude Code 専用 | `claude-notify` |

## パッケージ一覧

| パッケージ | 種別 | 対象 | 対応導入 CLI | 概要 |
| :--- | :--- | :--- | :--- | :--- |
| [`agy-prevent-sleep`](./hooks/agy-prevent-sleep/) | Hook (macOS) | Antigravity 専用 | `agy` | エージェント実行中の macOS 画面消灯・自動ロック・スリープ防止と完了後 OS タイマー追従クールダウン |
| [`agy-executor-audit`](./skills/agy-executor-audit/) | Skill | Antigravity 専用 | `agy` | 異種モデル Executor 委任時の事前設計ブリーフと `git diff` 全量監査・検収ワークフロー |
| [`github-issue-effort`](./skills/github-issue-effort/) | Skill | 共通（Antigravity / Claude Code） | `agy` / `claude` / `gh` / `apm` | GitHub Issue 専用の作業量見積もりと `effort/S`・`effort/M`・`effort/L` ラベル付与 |
| [`html-slides`](./skills/html-slides/) | Skill | 共通（Antigravity / Claude Code） | `agy` / `claude` / `gh` / `apm` | 外部 CDN ゼロの 16:9 HTML スライド反復制作と PDF 出力・機械検証 |

## 端末への導入方法

すべてのフック・スキルはクローン不要でパッケージ単位に個別導入できます。

### 1. Antigravity 専用パッケージ（`agy-*`）

`agy` CLI のサブフォルダ URL 指定で `~/.gemini/config/plugins/<name>/` に個別導入します。

```bash
# Hook
agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/hooks/<hook-name>

# Skill
agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/skills/<skill-name>
```

導入後は `agy plugin disable <name>` / `agy plugin enable <name>` / `agy plugin uninstall <name>` または Customizations 画面から管理できます。

### 2. 汎用スキル（`github-issue-effort` / `html-slides`）

利用している CLI に合わせて以下から選択します（`claude` / `gh` / `apm` は `/tree/` 指定不要です）。

- **`agy` CLI（Antigravity プラグインとして導入）**
  ```bash
  agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/skills/<skill-name>
  ```
- **`claude` CLI（Claude Code マーケットプレイス経由）**
  ```bash
  claude plugin marketplace add shota-kamezawa/agent-toolkit
  claude plugin install <skill-name>@agent-toolkit --scope user
  ```
- **`gh` CLI（GitHub CLI Skill 機能）**
  ```bash
  # Antigravity 向け
  gh skill install shota-kamezawa/agent-toolkit <skill-name> --agent antigravity --scope user

  # Claude Code 向け
  gh skill install shota-kamezawa/agent-toolkit <skill-name> --agent claude-code --scope user
  ```
- **`apm` CLI（Microsoft Agent Package Manager）**
  ```bash
  # マーケットプレイス登録経由
  apm marketplace add shota-kamezawa/agent-toolkit
  apm install -g --target antigravity,claude <skill-name>@agent-toolkit

  # 1 コマンドで直接指定する場合
  apm install -g --target antigravity,claude shota-kamezawa/agent-toolkit/skills/<skill-name>
  ```

### 開発目的のローカル導入（git clone）

パッケージの編集・動作確認や `git pull` での追従を行いたい場合は、任意の場所へクローンしてローカルパスから読み込みます。

```bash
git clone https://github.com/shota-kamezawa/agent-toolkit.git /path/to/agent-toolkit
```

#### 方法 A: ローカルパスから `agy plugin install` で個別導入

```bash
agy plugin install /path/to/agent-toolkit/hooks/agy-prevent-sleep
agy plugin install /path/to/agent-toolkit/skills/agy-executor-audit
```

#### 方法 B: `~/.gemini/config/plugins.json` で直接参照（`git pull` 追従向け）

`hooks/` と `skills/` をそれぞれ `entries` に登録し、有効にしたいパッケージ名を `include_only` に列挙します。

```json
{
  "entries": [
    {
      "path": "/path/to/agent-toolkit/hooks",
      "include_only": [
        "agy-prevent-sleep"
      ]
    },
    {
      "path": "/path/to/agent-toolkit/skills",
      "include_only": [
        "agy-executor-audit"
      ]
    }
  ]
}
```

> [!IMPORTANT]
> `entries[].path` は絶対パスで指定してください。現行の Antigravity ローダーでは `~/` 表記が展開されず、プラグインが認識されません。また、`agy plugin install` と `plugins.json` で同一パッケージを併用すると重複するため、どちらか一方を選択してください。

## 新規パッケージの追加ガイドライン

1. 種別に応じて `hooks/<name>/` または `skills/<name>/` を命名規則に沿って作成し、パッケージ外の相対パスに依存しない自己完結構成にする。
2. 原則としてパッケージ本体には外部依存（サードパーティパッケージや追加ランタイム等）を導入せず、実行環境標準のランタイムおよび標準ライブラリのみで実装する（リポジトリの開発・CI 検証ツールは `mise.toml` で分離管理する）。
3. 全パッケージに `.antigravity-plugin/plugin.json` と `README.md` を配置する（フックはルート直下に `hooks.json`、スキルは `skills/<name>/SKILL.md` を配置）。ルート直下には `plugin.json` を置かない（`apm` の Claude 向け `Parked native plugin` 回避のため）。
4. 汎用パッケージ（および Claude Code 対応パッケージ）は `.claude-plugin/marketplace.json` の `plugins` にも登録する。
5. `agy plugin validate --strict <hooks|skills>/<name>` で Antigravity プラグインとしての妥当性を検証する。
6. テストを `tests/` に追加し、実行環境標準のランタイムでパスすることを確認する。

## 開発環境セットアップ

開発・検証ツールの管理には [mise](https://mise.jdx.dev/)（2026.11.0 以降）を使用します。

```bash
# mise でロック済みツール（gitleaks / jactionlint / lefthook / shellcheck）をインストール
mise trust
mise install

# Git フック（pre-commit / pre-push）を登録
mise x -- lefthook install
```

## テスト・検証の実行

```bash
# 単体・結合テスト（システム標準 Python）
/usr/bin/python3 -m unittest discover -s tests -v

# Antigravity プラグイン構造検証
agy plugin validate --strict hooks/agy-prevent-sleep
agy plugin validate --strict skills/agy-executor-audit
agy plugin validate --strict skills/github-issue-effort
agy plugin validate --strict skills/html-slides

# GitHub Actions / Dependabot 検証
mise x -- jactionlint

# シークレットスキャン
mise x -- gitleaks git --redact --verbose
```

## セキュリティ・ワークフロー検証

- **ツールバージョン固定**: `mise.toml`（パッチバージョン固定・`minimum_release_age = "3d"`）+ `mise.lock`（ツール更新後は `mise lock` で同期、CI で `mise lock --check` を検証）
- **ツール月次自動更新**: `.github/workflows/update-mise.yml`（毎月1日 09:00 JST および手動実行で `mise upgrade --bump --no-global` を実行し、署名済み更新 PR を自動作成。`GITHUB_TOKEN` 作成のため CI は PR 画面で **Approve and run** を承認して実行）
- **GitHub Actions 依存固定**: `.github/workflows/actions.lock`（ワークフロー変更後は `gh actions-lock` を実行）+ `.github/dependabot.yml`（月次・3 日クールダウン）
- **Git フック（`lefthook.yml`）**:
  - `pre-commit`: `gitleaks` / `jactionlint` / `shellcheck` / JSON 検証 / Python 構文検証
  - `pre-push`: `/usr/bin/python3 -m unittest discover -s tests -v`

## ライセンス

[MIT License](./LICENSE)
