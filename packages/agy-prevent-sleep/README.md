# agy-prevent-sleep

Antigravity のエージェントターン実行中（バックグラウンドタスク待ちを含む）に、macOS がアイドルスリープおよび AC 給電時の DarkWake から再スリープするのを防止するライフサイクルフックです。

## 主な特徴

- **Transition Gap の解消（維持 + spawn-before-kill）**
  - 既存の `caffeinate` が生存しており経過時間が `REFRESH_INTERVAL_SECONDS` 未満なら、再起動せずそのまま維持します。
  - 更新が必要な場合のみ、新しい `caffeinate` を起動 → オーバーラップ待機（デフォルト `0.3` 秒） → 生存確認（`poll() is None`） → PID ファイルのアトミック更新 → 旧プロセスを `SIGTERM` で終了する順序で切り替え、`[System: No Assertions]` の空白を防ぎます。
  - 会話単位の排他ロック（`fcntl.flock`）により同時発火時の競合を防ぎます。
- **AC 給電時の DarkWake 再スリープ対策**
  - `caffeinate -i -s -t <TIMEOUT_SECONDS>` を使用します。
  - AC 給電時は `PreventSystemSleep` も有効になり、バッテリー駆動時は `-s` が macOS 側で自動的に無効化されます。ディスプレイ消灯設定（`-d` なし）は維持します。
- **複数会話の並行実行対応**
  - `conversationId` ごとに PID ファイルとロックを分離して管理します。
- **安全な終了判定とクラッシュ時フェイルセーフ**
  - `Stop` イベントで `fullyIdle=true` または `terminationReason="USER_CANCELED"` のときに解除します。`fullyIdle=false`（バックグラウンドタスク継続中）は維持・更新します。
  - プロセス強制終了などで `Stop` が呼ばれなかった場合も、`-t <TIMEOUT_SECONDS>` で自動的に解除されます。
- **依存なし・macOS 標準 Python 対応**
  - `/usr/bin/python3`（Python 3.9.6）および標準ライブラリのみで動作します。

## 環境変数によるパラメータ調整

| 環境変数 | デフォルト | 説明 |
| :--- | :--- | :--- |
| `AGY_PREVENT_SLEEP_TIMEOUT_SECONDS` | `3600` | `caffeinate -t` の自動解除上限（秒） |
| `AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS` | `1200` | 既存プロセスを維持する経過時間しきい値（秒）。`TIMEOUT - REFRESH_INTERVAL` が最低保証残り時間（デフォルト 2400 秒） |
| `AGY_PREVENT_SLEEP_OVERLAP_SECONDS` | `0.3` | spawn-before-kill 時のオーバーラップ待機時間（秒、`0.0`〜`2.0`） |
| `AGY_PREVENT_SLEEP_PID_DIR` | `/tmp/agy-prevent-sleep` | PID・ロックファイルの保存先ディレクトリ |

※ `REFRESH_INTERVAL_SECONDS >= TIMEOUT_SECONDS` が指定された場合は、安全のため `TIMEOUT_SECONDS // 3` に自動調整されます。

## 導入方法（Antigravity グローバル）

### 方法 A: `agy` CLI で直接インストール（推奨・クローン不要）

Antigravity CLI（`agy`）を導入している場合は、以下のコマンドだけで `~/.gemini/config/plugins/agy-prevent-sleep/` に導入できます。

```bash
agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/packages/agy-prevent-sleep
```

有効／無効の切り替えやアンインストールも `agy` から行えます。

```bash
agy plugin disable agy-prevent-sleep
agy plugin enable agy-prevent-sleep
agy plugin uninstall agy-prevent-sleep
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
        "agy-prevent-sleep"
      ]
    }
  ]
}
```

> [!IMPORTANT]
> `entries[].path` は絶対パスで指定してください。現行の Antigravity ローダーでは `~/` 表記が展開されず、プラグインが認識されません。また、方法 A と方法 B を併用すると同名プラグインが重複するため、どちらか一方を使用してください。

導入後、Antigravity の Customizations 画面に `Prevent Sleep (macOS)`（`agy-prevent-sleep`）が表示され、有効／無効を切り替えられます。

## 動作確認

```bash
# PreInvocation 相当（caffeinate 起動）
printf '{"hookEventName":"PreInvocation","conversationId":"manual-check"}\n' \
  | /usr/bin/python3 ./scripts/prevent-sleep.py

# Assertion の確認
pmset -g assertions | grep -E "PreventUserIdleSystemSleep|PreventSystemSleep|caffeinate"

# Stop 相当（caffeinate 解除）
printf '{"hookEventName":"Stop","conversationId":"manual-check","fullyIdle":true,"terminationReason":"NO_TOOL_CALL"}\n' \
  | /usr/bin/python3 ./scripts/prevent-sleep.py
```
