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
| [`agy-prevent-sleep`](./packages/agy-prevent-sleep/) | Antigravity | Hook (macOS) | エージェント実行中の macOS アイドルスリープおよび AC DarkWake 再スリープを防止 |

## 端末への導入方針

### 1. スキル・Claude Code 向けフック（APM）

共通スキル、Antigravity 向けスキル、Claude Code 向けフック／スキルは `apm install -g` でサブディレクトリ単位に導入できます。

```bash
# 例: 共通スキルを Antigravity と Claude Code にグローバル導入
apm install -g --target antigravity,claude shota-kamezawa/agent-toolkit/packages/<package-name>

# 例: Claude Code 専用パッケージをグローバル導入
apm install -g --target claude shota-kamezawa/agent-toolkit/packages/claude-<name>
```

### 2. Antigravity グローバルフック（ネイティブプラグイン）

`apm 0.39.1` 時点では `antigravity` ターゲットのユーザーグローバル（`-g`）導入は `skills` のみ対応しており、`hooks` / `instructions` はスキップされます。  
そのため、Antigravity 向けフックを含むパッケージは **Antigravity ネイティブプラグイン形式**（`plugin.json` + ルート直下の `hooks.json`）で提供しています（将来の APM 対応に備え、`apm.yml` + `.apm/hooks/` も併設します）。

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
2. 原則として外部依存（サードパーティパッケージや追加ランタイム等）は導入せず、実行環境標準のランタイムおよび標準ライブラリのみで実装する。
3. `apm.yml` とパッケージ固有の `README.md` を配置する。
4. Antigravity 向けフックを含む場合は、ルート直下に `plugin.json` と `hooks.json`、あわせて `.apm/hooks/*.json` を配置し、`agy plugin validate --strict packages/<name>` で検証する。
5. テストを `tests/` に追加し、実行環境標準のランタイムでパスすることを確認する。

## テストの実行

```bash
/usr/bin/python3 -m unittest discover -s tests -v
```

## ライセンス

[MIT License](./LICENSE)
