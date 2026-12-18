# html-slides

HTML ベースで発表資料（プレゼンテーションスライド）を反復制作し、外部 CDN ゼロの単体 HTML から厳密な 16:9 PDF を出力・機械検証するための共通スキルパッケージです。  
Antigravity と Claude Code の双方に `agy` / `claude` / `gh` / `apm` の各 CLI で個別導入できます。

## パッケージ構成

```text
skills/html-slides/
├── .antigravity-plugin/
│   └── plugin.json                # Antigravity ネイティブプラグインマニフェスト
├── README.md
└── skills/
    └── html-slides/
        ├── SKILL.md               # 反復制作ワークフロー・スタイル規約・検証ループ
        ├── assets/
        │   └── template.html      # 外部 CDN ゼロ・16:9 自己完結 HTML スライド雛形
        └── scripts/
            └── export_pdf.py      # Headless Chrome PDF 出力＋HTML 静的チェック＋PDF 機械検証
```

## 主な特徴

- **薄いハーネス設計（Progressive Disclosure）**: `SKILL.md` はフェーズ遷移・ノイズ排除規約・検証ループに絞り、HTML/CSS 雛形は `assets/`、PDF 書き出し・検証処理は `scripts/` へ分離しています。
- **実行時ゼロ依存**:
  - スライド HTML は外部 CDN・Web フォントに依存しない完全自己完結構成です（オフライン閲覧・印刷・サイドペイン表示で同一描画）。
  - `export_pdf.py` は macOS 標準 `/usr/bin/python3`（Python 3.9+）と標準ライブラリのみで動作します。
  - PDF 生成時のみローカルの Chromium 系ブラウザ（Google Chrome / Chromium / Brave / Microsoft Edge）を使用します。
- **16:9 PDF 出力と自動検証**:
  - Headless Chrome で 16:9（`1280×720` / `13.3333in × 7.5in`）PDF を生成し、HTML の `.slide` 枚数と PDF ページ数の一致・全ページの `MediaBox` 16:9 比率・空白ページや外部アセット参照の有無を機械検証します。

## 導入方法

利用する CLI に合わせて選択してください（いずれもクローン不要・個別導入対応）。

### `agy` CLI（Antigravity）

```bash
agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/skills/html-slides
```

### `claude` CLI（Claude Code）

```bash
claude plugin marketplace add shota-kamezawa/agent-toolkit
claude plugin install html-slides@agent-toolkit --scope user
```

### `gh` CLI（GitHub CLI）

```bash
# Antigravity 向け
gh skill install shota-kamezawa/agent-toolkit html-slides --agent antigravity --scope user

# Claude Code 向け
gh skill install shota-kamezawa/agent-toolkit html-slides --agent claude-code --scope user
```

### `apm` CLI（ユーザーグローバル／プロジェクトローカル）

```bash
# ユーザーグローバル導入（マーケットプレイス経由）
apm marketplace add shota-kamezawa/agent-toolkit
apm install -g --target antigravity,claude html-slides@agent-toolkit

# ユーザーグローバル導入（1 コマンド直接指定）
apm install -g --target antigravity,claude shota-kamezawa/agent-toolkit/skills/html-slides

# プロジェクトローカル導入
apm install --target antigravity,claude shota-kamezawa/agent-toolkit/skills/html-slides
```

ローカルへクローンして開発・検証する場合は [ルート README](../../README.md#開発目的のローカル導入git-clone) を参照してください。

## テンプレート HTML の操作

`skills/html-slides/assets/template.html` をコピーして編集します。ブラウザで開くと以下のショートカットが利用できます。

| キー / ボタン | 機能 |
| :--- | :--- |
| `←` / `→` / `Space` / `PageUp` / `PageDown` | 前後のスライドへ移動 |
| `Home` / `End` | 先頭／末尾のスライドへ移動 |
| `G` / `Esc` | 全スライド一覧（サムネイル）を開閉 |
| `N` | スピーカーノート（`data-note` / `data-time`）を開閉 |
| `T` | スライド背景のライト／ダーク表示を切替 |
| `PDF出力` ボタン | ブラウザ印刷ダイアログ（`window.print()`）を起動 |

## `export_pdf.py` の使い方

```bash
# 1. HTML の静的チェック（外部 CDN 参照なし・.slide 枚数・印刷 CSS 確認）
/usr/bin/python3 ./skills/html-slides/scripts/export_pdf.py --check-html path/to/index.html

# 2. 16:9 PDF 書き出し + ページ数・MediaBox 16:9 機械検証
/usr/bin/python3 ./skills/html-slides/scripts/export_pdf.py path/to/index.html path/to/slides.pdf

# 3. 使用する Chromium 系ブラウザを明示指定する場合
CHROME_BIN="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  /usr/bin/python3 ./skills/html-slides/scripts/export_pdf.py path/to/index.html path/to/slides.pdf

# 4. 既存 PDF のみ検証する場合
/usr/bin/python3 ./skills/html-slides/scripts/export_pdf.py --verify-only path/to/slides.pdf --expected-pages 6
```

### 動作要件

- Python 3.9 以上（標準ライブラリのみ、外部パッケージ不要）
- PDF 生成時のみローカルの Chromium 系ブラウザ（Google Chrome / Chromium / Brave / Microsoft Edge 等、`CHROME_BIN` または `--browser` で明示指定可能）
