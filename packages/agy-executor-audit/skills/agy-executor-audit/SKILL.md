---
name: agy-executor-audit
description: >-
  Guide pre-delegation design handoff and full git-diff auditing when an
  Antigravity Orchestrator delegates to a cross-model Executor (e.g., Gemini
  Orchestrator with Claude Executor) across any repository. Use for cross-model
  Executor workflows (skip by default for same-family subagents such as Gemini
  Hydrogen to avoid over-harnessing) to prevent scope drift,
  Japanese/comment/doc AI slop, over-engineering, unjustified language-specific
  safety escapes, weakened tests, and missing repo-specific verification.
---

# Cross-Model Executor Design Handoff & Audit Workflow

Antigravity の Orchestrator が、**異種モデル系統の Executor**（例: Gemini Orchestrator + Claude Executor）へ実装を委任する際の事前設計ブリーフ作成と、作業完了後の `git diff` 全量検収をリポジトリ非依存で行うためのワークフロー。

## 適用対象と過剰ハーネスの回避

- **主対象（デフォルト適用）**: Orchestrator とモデル系統が異なる Executor（例: Gemini Orchestrator + Claude Executor）。モデル間の出力傾向差（過剰な抽象化・防御分岐・装飾コメント・翻訳調/宣伝文句調ドキュメント等）による手戻りを抑える。
- **同系列モデル（デフォルト非適用）**: 同系列モデルのサブエージェント（例: Gemini Neon Orchestrator + Gemini Hydrogen Executor 等）では、毎回本スキルを通さず通常の差分確認と標準検証コマンド実行に留める。大規模変更・高リスク変更・品質上の懸念が生じた場合のみ任意で適用する。

## Step 0: 委任前の設計・制約ブリーフ（事前予防）

事後監査だけでは設計のズレによる差し戻しコストが高くなるため、タスク規模に応じて委任前に Orchestrator 側で方針と境界を固める。

### 設計判断を伴うタスク（複数ファイル・新規構造・不変条件あり）

実装を委任する前に、対象リポジトリのドキュメント・設定（Step 2(e) 参照）を確認し、以下の 4 項目を短く確定した **最小設計ブリーフ** を Executor へ渡す:

1. **変更対象と非対象**: 編集するファイル・モジュールと、触れてはいけない範囲。
2. **確定済みの設計・不変条件**: 採用する設計方針、公開インターフェース・データ構造、対象リポジトリの不変条件（曖昧な設計判断を Executor に委ねない）。
3. **完了条件と標準検証コマンド**: 対象リポジトリの標準テスト・Lint・型チェックコマンドと合格条件。
4. **事前制約**:
   - 変更対象は指定スコープに限定し、ついでリファクタリングや無関係な整形を行わない。
   - What コメント・装飾バナー・絵文字・誇張表現・既存ドキュメントへの冗長追記を入れない。
   - 1 回限りの抽象化・不要な防御分岐・エラー握りつぶし・根拠なき安全回避を入れない。
   - 既存テストの条件緩和や削除を行わず、テストが落ちた場合は原因を報告する。

### 局所的・自明な変更（単一ファイル修正・小規模調整等）

過剰ハーネスを避けるため設計ブリーフは省略し、変更対象・完了条件・上記 4 の事前制約のみを数行で伝える。

## Step 1: 全量差分の取得

Executor の完了報告や要約だけで検収せず、Orchestrator 自身が全差分を取得して目視する。

```bash
git status --short
git diff
git diff --cached
git ls-files --others --exclude-standard
```

未追跡の新規ファイルがある場合は、その中身もすべて読み切る。

## Step 2: 5 観点による監査

### (a) 差分スコープ逸脱・ついでリファクタリングの排除

- Step 0 で指定した変更対象・非対象と突き合わせ、依頼と無関係なファイル・関数・設定・依存関係への変更がないか確認する。
- 周辺コードのフォーマット変更、無関係なリネーム、import 並び替え、別課題の先回り修正が混入していればスコープ外として除去する。

### (b) 日本語・コメント・ドキュメントの AI slop 排除

- **What コメント**: コードを読めば自明な動作説明（例: `// リストを反復処理する`、`# 結果を返す`）を削除する。コメントは Why（設計意図・制約・非自明な仕様理由）のみ残す。
- **装飾バナー・絵文字**: `// ========`、`# --- Helpers ---`、不要な絵文字（`✨`, `🚀`, `✅` 等）を除去する（対象リポジトリの既存規約で明示されている場合を除く）。
- **翻訳調・宣伝文句調**: 「シームレスに」「堅牢かつスケーラブルな」「〜を活用して効率的に」などの誇張・抽象表現を、事実ベースの簡潔な日本語に直す。
- **追記による肥大化**: 既存 README やドキュメントへの冗長なセクション追記・重複説明を削り、既存構成へ最小差分で統合する。

### (c) 過剰設計・言語別の安易な安全回避の根拠監査

- **過剰設計**:
  - 実装が 1 つしかない抽象化（不要な Interface / Protocol / Factory / Wrapper）を排除する。
  - 仕様上発生しない状態への過剰な防御分岐・フォールバックを削除する。
  - 原因を隠すエラー握りつぶし（空の `catch` / `except Exception: pass` / 無言のデフォルト値返却）を排除する。
- **主要言語別の安易な安全回避（新規追加・拡大は原則排除、やむを得ない場合は Why コメント必須）**:

| 言語 | 監査対象パターン |
| :--- | :--- |
| Swift | `@unchecked Sendable`, `nonisolated(unsafe)`, 強制アンラップ (`!`) / `try!` / `as!`, `MainActor.assumeIsolated` |
| TypeScript / JS | `as any`, `as unknown as ...`, `@ts-ignore`, 理由のない `@ts-expect-error`, `eslint-disable`, 非 null アサーション (`!`) |
| Python | エラーコードや理由のない `# type: ignore`, `# noqa`, `cast(Any, ...)`, 裸の `except:` / `except Exception: pass` |
| Rust | `unsafe`, `#[allow(...)]`, 本番コードでの安易な `.unwrap()` / `.expect(...)` |
| Go / その他 | `//nolint`, エラー戻り値の `_` 無視, `@SuppressWarnings` / `#pragma warning disable` |

### (d) テストの形骸化・既存テストの無断緩和の検知

- 既存テストのアサーション削除、期待値の緩い一致への変更、`skip` / `xfail` / `.only` 化、モック差し替えによる偽パスがないか確認する。
- 新規テストが実装の写経（モックの返り値をそのまま検証するだけ、アサーション欠如、異常系・境界値の未検証）になっていないか確認する。

### (e) 対象リポジトリの不変条件と標準検証コマンドの動的参照・実行

1. **不変条件・規約の確認**: 対象リポジトリに存在するドキュメント（`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `README.md`, `docs/architecture.md`, `CONTRIBUTING.md` 等）を確認し、設計制約・命名規則・禁止事項（および Step 0 の確定設計）に違反していないか照合する。
2. **標準検証コマンドの特定と実行**: 対象リポジトリの設定ファイル（`mise.toml`, `package.json`, `Makefile`, `justfile`, `pyproject.toml`, `Cargo.toml`, `Package.swift`, `lefthook.yml`, `.github/workflows/*.yml` 等）からプロジェクト標準のテスト・型チェック・Lint・ビルドコマンドを特定し、実際に実行して全通過を確認する。

## Step 3: 修正方針（Orchestrator と Executor の切り分け）

| 検出内容 | 担当 | 進め方 |
| :--- | :--- | :--- |
| 日本語・コメント・ドキュメントの AI slop | **Orchestrator** | 曖昧なリライト指示を Executor に戻さず、正確な削除箇所・置換文言を確定して直接適用する |
| スコープ外差分・軽微な過剰コード・自明な安全回避の除去 | **Orchestrator** | 該当箇所の巻き戻しや簡素化を確定して直接適用する |
| ロジック欠陥・仕様未達・不変条件違反・設計不備・テストの抜本不足 | **Executor へ差し戻し** | 対象ファイル・箇所・違反事実・期待仕様・変更禁止範囲を具体的に指示し、修正後に Step 1 から再検収する |

## Step 4: 最終確認

Orchestrator が直接修正を適用した場合は、最終状態の差分で以下を再確認して検収完了とする。

1. `git status --short` および `git diff` に意図しない変更や一時ファイルが残っていないこと。
2. Step 2(e) で特定した対象リポジトリ標準の検証コマンドがすべて通過すること。
