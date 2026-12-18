# agent-toolkit

Antigravity や Claude Code 向けのカスタムフック・スキルを管理する個人用モノレポです。  
各パッケージは `packages/<name>/` 配下で自己完結しており、[APM (Microsoft Agent Package Manager)](https://github.com/microsoft/apm) および Antigravity ネイティブプラグインの双方で導入しやすい構成を採用しています。

## ディレクトリ構成

```text
agent-toolkit/
├── packages/
│   └── <package-name>/   # 自己完結した各フック／スキルパッケージ
├── tests/                # 自動テスト
├── LICENSE
└── README.md
```

## 命名規則

パッケージ名のプレフィックスで対象エージェントを判別します。

| プレフィックス | 対象 | 例 |
| :--- | :--- | :--- |
| なし | 共通（エージェント非依存） | `code-review`, `git-workflow` |
| `agy-` | Antigravity 専用 | `agy-prevent-sleep` |
| `claude-` | Claude Code 専用 | `claude-notify` |

## パッケージ一覧

| パッケージ | 対象 | 種別 | 概要 |
| :--- | :--- | :--- | :--- |
| [`agy-executor-audit`](./packages/agy-executor-audit/) | Antigravity | Skill (Plugin) | 異種モデル Executor 委任時の事前設計ブリーフと `git diff` 全量監査・検収ワークフロー |
| [`agy-prevent-sleep`](./packages/agy-prevent-sleep/) | Antigravity | Hook (macOS) | エージェント実行中の macOS 画面消灯・自動ロック・スリープ防止と完了後 OS タイマー追従クールダウン |
| [`github-issue-effort`](./packages/github-issue-effort/) | 共通（Antigravity / Claude Code） | Skill | GitHub Issue 専用の作業量見積もりと `effort/S`・`effort/M`・`effort/L` ラベル付与 |
| [`html-slides`](./packages/html-slides/) | 共通（Antigravity / Claude Code） | Skill | 外部 CDN ゼロの 16:9 HTML スライド反復制作と PDF 出力・機械検証 |

## 端末への導入方針

### 1. スキル・Claude Code 向けフック（APM）

共通スキル、Antigravity 向けスキル、Claude Code 向けフック／スキルは `apm install -g` でサブディレクトリ単位に導入できます。

```bash
# 例: 共通スキルを Antigravity と Claude Code にグローバル導入
apm install -g --target antigravity,claude shota-kamezawa/agent-toolkit/packages/<package-name>

# 例: Claude Code 専用パッケージをグローバル導入
apm install -g --target claude shota-kamezawa/agent-toolkit/packages/claude-<name>
```

### 2. Antigravity 専用パッケージ（ネイティブプラグイン）

Antigravity 専用パッケージ（`agy-*`）は、クローン不要の `agy plugin install` および Customizations 画面での有効／無効管理に対応するため **Antigravity ネイティブプラグイン形式**（ルート直下の `plugin.json`、フックを含む場合は `hooks.json` も併設）で提供しています（`apm 0.39.1` 時点の制約で `antigravity` グローバル導入時に `hooks` 等がスキップされる問題への対応および将来の APM 対応を兼ね、`apm.yml` や `.apm/hooks/` も併設します）。

#### 方法 A: `agy` CLI で直接インストール（推奨・クローン不要）

Antigravity CLI（`agy`）を導入している場合は、GitHub のサブディレクトリ URL を指定して 1 コマンドで `~/.gemini/config/plugins/<package-name>/` に導入できます。

```bash
agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/packages/<package-name>
```

#### 方法 B: ローカルへクローンして `plugins.json` で参照（開発・`git pull` 追従向け）

リポジトリを手元で編集・検証したい場合や `agy` CLI を使わない場合は、任意の場所へクローンしたうえで `~/.gemini/config/plugins.json` から `packages/` を参照します（クローン先のパスやディレクトリ名は任意です）。

```bash
git clone https://github.com/shota-kamezawa/agent-toolkit.git /path/to/agent-toolkit
```

```json
{
  "entries": [
    {
      "path": "/path/to/agent-toolkit/packages",
      "include_only": [
        "agy-prevent-sleep"
      ]
    }
  ]
}
```

> [!IMPORTANT]
> `entries[].path` は絶対パスで指定してください。現行の Antigravity ローダーでは `~/` 表記が展開されず、プラグインが認識されません。また、方法 A（`agy plugin install`）と方法 B（`plugins.json`）で同一パッケージを併用すると重複するため、どちらか一方を選択してください。

導入後は Antigravity の Customizations 画面からプラグイン単位で有効／無効を切り替えられます。方法 B ではリポジトリを `git pull` するだけで最新版へ追従できます。

## 新規パッケージの追加ガイドライン

1. `packages/<name>/` を命名規則に沿って作成し、パッケージ外の相対パスに依存しない自己完結構成にする。
2. 原則としてプラグイン本体には外部依存（サードパーティパッケージや追加ランタイム等）を導入せず、実行環境標準のランタイムおよび標準ライブラリのみで実装する（リポジトリの開発・CI 検証ツールは `mise.toml` で分離管理する）。
3. `apm.yml` とパッケージ固有の `README.md` を配置する。
4. Antigravity 専用パッケージ（ネイティブプラグイン）はルート直下に `plugin.json` を配置し（フックを含む場合は `hooks.json` と `.apm/hooks/*.json` も併設）、`agy plugin validate --strict packages/<name>` で検証する。
5. テストを `tests/` に追加し、実行環境標準のランタイムでパスすることを確認する。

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
