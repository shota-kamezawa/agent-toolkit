# agy-executor-audit

Antigravity の Orchestrator（Gemini 等）が、**異種モデル系統の Executor**（Claude 等）へ実装を委任する際の事前設計ブリーフ作成と、完了後の `git diff` 全量監査を全リポジトリ共通で行うための Antigravity 専用プラグインパッケージです。  
同系列モデル（例: Gemini Neon Orchestrator + Gemini Hydrogen Executor 等）での過剰ハーネスを避けるため、異種モデル Executor を主対象としています。

## パッケージ構成

```text
packages/agy-executor-audit/
├── plugin.json                 # Antigravity ネイティブプラグインマニフェスト
├── apm.yml
├── README.md
└── skills/
    └── agy-executor-audit/
        └── SKILL.md            # 適用対象・Step 0 事前設計ブリーフ・5 観点監査・修正切り分け方針（単体完結）
```

## 主な内容

- **適用対象の切り分け**: 異種モデル Executor（Claude 等）をデフォルト適用対象とし、同系列モデル（Hydrogen 等）では通常の差分確認＋検証実行に留めます（大規模・高リスク変更時のみ任意適用）。
- **Step 0（事前設計・制約ブリーフ）**: 設計判断を伴うタスクでは Orchestrator が事前に変更範囲・設計方針・不変条件・標準検証コマンドを確定した最小設計ブリーフと事前制約を渡します（局所的・自明な変更では設計ブリーフを省略）。
- **(a) 差分スコープ逸脱・ついでリファクタリング**: 依頼外ファイルの変更や無関係な整形・リネームを排除します。
- **(b) 日本語・コメント・ドキュメントの AI slop**: What コメント、装飾バナー、絵文字、翻訳調・宣伝文句調、既存ドキュメントへの冗長追記を排除します。
- **(c) 過剰設計・言語別の安易な安全回避**: 1 回限りの抽象化、不要な防御分岐、エラー握りつぶしに加え、Swift（`@unchecked Sendable` / `nonisolated(unsafe)`）・TypeScript（`as any` / `@ts-ignore`）・Python（`# type: ignore` / `# noqa`）・Rust（`unsafe` / `#[allow(...)]`）等の根拠なき安全回避を監査します。
- **(d) テストの形骸化・既存テストの無断緩和**: アサーション削除・条件緩和・`skip` 化・モック返り値だけを検証する形骸テストを検知します。
- **(e) リポジトリ固有の不変条件と標準検証コマンド**: 対象リポジトリの `AGENTS.md` / `docs/architecture.md` や `mise.toml` / `package.json` / `Makefile` 等を動的に参照し、標準検証コマンドを実行します。
- **修正切り分け**: ロジック欠陥・設計不備のみ具体指摘で Executor へ差し戻し、日本語・コメント・軽微な過剰コードは曖昧なリライト指示を戻さず Orchestrator が正確な削除箇所・置換文言を確定して適用します。

## 導入方法（Antigravity グローバル）

### 方法 A: `agy` CLI で直接インストール（推奨・クローン不要）

Antigravity CLI（`agy`）を導入している場合は、以下のコマンドだけで `~/.gemini/config/plugins/agy-executor-audit/` に導入できます。

```bash
agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/packages/agy-executor-audit
```

有効／無効の切り替えやアンインストールも `agy` から行えます。

```bash
agy plugin disable agy-executor-audit
agy plugin enable agy-executor-audit
agy plugin uninstall agy-executor-audit
```

### 方法 B: ローカルへクローンして `plugins.json` で参照（開発・`git pull` 追従向け）

リポジトリを手元で更新・検証したい場合や `agy` CLI を使わない場合は、任意の場所へクローンしたうえで `~/.gemini/config/plugins.json` に登録します（既存ファイルがある場合は `entries` に追記してください）。

```bash
git clone https://github.com/shota-kamezawa/agent-toolkit.git /path/to/agent-toolkit
```

```json
{
  "entries": [
    {
      "path": "/path/to/agent-toolkit/packages",
      "include_only": [
        "agy-executor-audit"
      ]
    }
  ]
}
```

> [!IMPORTANT]
> `entries[].path` は絶対パスで指定してください。現行の Antigravity ローダーでは `~/` 表記が展開されず、プラグインが認識されません。また、方法 A と方法 B（および `skills.json` による個別登録）を併用すると重複するため、いずれか一つを選択してください。

導入後、Antigravity の Customizations 画面に `Executor Audit`（`agy-executor-audit`）が表示され、有効／無効を切り替えられます。

## `~/.gemini/GEMINI.md` との併用（推奨）

常時コンテキストを圧迫しないよう、`~/.gemini/GEMINI.md` には異種モデル Executor への適用条件・事前設計と制約・`git diff` 全量検収ゲート・本スキル参照のみを数行で記載し、詳細手順は本スキルのオンデマンド読み込み（Progressive Disclosure）に委ねます。

```markdown
## 異種モデル Executor の委任・検収ルール
- **適用対象**: 本ルールおよびスキル `agy-executor-audit` は、Orchestrator と異なるモデル系統（例: Claude 等）を Executor に使う場合に適用する。同系列モデル（例: Gemini Hydrogen 等）では過剰ハーネスを避け、通常の差分確認と検証実行に留める（大規模変更・品質懸念時のみ任意適用）。
- **委任前の設計と事前制約**: 設計判断を伴う変更（複数ファイル・新規構造・不変条件あり）では、Orchestrator が事前に変更範囲・設計方針・不変条件・標準検証コマンドを確定した最小設計ブリーフを渡す（局所修正では省略）。あわせて、スコープ限定・AI slop 禁止・過剰設計や根拠なき安全回避（`as any`, `# type: ignore`, `@unchecked Sendable`, `unsafe` 等）の禁止・既存テストの無断緩和禁止を明示する。
- **全量検収ゲート**: 異種モデル Executor 完了後、報告・コミット前に Orchestrator が `git status` と `git diff`（新規ファイル含む）を全量確認し、スキル `agy-executor-audit` に沿って監査および対象リポジトリ標準の検証コマンドを実行する。
- **修正の切り分け**: ロジック欠陥・設計不備のみ具体的な指摘で Executor へ差し戻す。日本語表現・コメント・軽微な過剰コードは曖昧なリライト指示で差し戻さず、Orchestrator が正確な削除箇所・置換文言を確定して適用する。
```
