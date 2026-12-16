# agy-prevent-sleep

Antigravity のエージェントターン実行中（バックグラウンドタスク待ちを含む）に、macOS のディスプレイ消灯・自動ロック・アイドルスリープおよび AC 給電時の DarkWake 再スリープを防止し、処理完了後は OS のスリープタイマーに追従したクールダウンで即座のスリープを抑止するライフサイクルフックです。

## 主な特徴

- **ディスプレイ消灯・自動ロック防止（`-d` デフォルト有効）**
  - デフォルトで `caffeinate -d -i -s -t <TIMEOUT_SECONDS>` を使用します。
  - 無操作放置によるディスプレイ消灯・スクリーンセーバー起動・それに連動する自動画面ロックを抑止するため、長時間タスク中の Secure Enclave / SSH 署名（Secretive 等）の中断を防げます。
  - AC 給電時は `PreventSystemSleep` も有効になり、バッテリー駆動時は `-s` が macOS 側で自動的に無効化されます。
  - ディスプレイ消灯を許容したい場合は `AGY_PREVENT_SLEEP_PREVENT_DISPLAY_SLEEP=0` で従来の `-i -s` に切り替えられます。
- **処理完了後の OS タイマー追従クールダウン＋自動解除ウォッチャー**
  - `Stop`（`fullyIdle=true` かつ `USER_CANCELED` 以外）時に即座にアサーションをゼロにせず、`pmset -g` の現在設定（`displaysleep` 分、`0` の場合は `sleep` 分）に追従した短時間 `caffeinate` へ spawn-before-kill で切り替えることで、長時間処理の完了直後に即座にスリープするのを防ぎます。
  - 同時に軽量ウォッチャープロセス（同一スクリプトの `--watch-cooldown` モード）をデタッチ起動し、以下のいずれかを検知した時点でクールダウンを自動解除して終了します：
    - **手動画面ロック／ディスプレイ消灯**（CoreGraphics `CGSessionCopyCurrentDictionary` / `CGDisplayIsAsleep`）
    - **ユーザーの実操作（キーボード・マウス入力）**（`CGEventSourceSecondsSinceLastEventType` で OS 本来のタイマーリセットを検知）
    - **次ターンの開始（`PreInvocation`）または `USER_CANCELED`**（通常タイムアウトへ昇格、または即解除）
    - **クールダウン時間満了**
  - `Stop` 時点または 0.3 秒の切り替え隙間ですでに画面ロック／消灯状態だった場合はクールダウンを省略して即解除します。
  - `caffeinate` とウォッチャーは双方とも `Stop` フックから並列に `start_new_session=True` でデタッチ起動するため、`Stop` フック終了後に親が `launchd`（PID 1）となりゾンビプロセスは残りません。
- **Transition Gap の解消（維持 + spawn-before-kill）**
  - 実行中（`active`）の `caffeinate` が生存しており経過時間が `REFRESH_INTERVAL_SECONDS` 未満なら、再起動せずそのまま維持します。
  - 更新・切り替え（`active → active` / `active → cooldown` / `cooldown → active`）時は、新しい `caffeinate` を起動 → オーバーラップ待機（デフォルト `0.3` 秒） → 生存確認（`poll() is None`） → PID ファイルのアトミック更新 → 旧プロセスを `SIGTERM` で終了する順序で切り替え、`[System: No Assertions]` の空白を防ぎます。
  - 会話単位の排他ロック（`fcntl.flock`）により同時発火やウォッチャー終了処理との競合を防ぎます。
- **複数会話の並行実行対応**
  - `conversationId` ごとに PID ファイルとロックを分離して管理します。
- **安全な終了判定とクラッシュ時フェイルセーフ**
  - `Stop` イベントで `terminationReason="USER_CANCELED"` のときはクールダウンなしで即解除します。`fullyIdle=false`（バックグラウンドタスク継続中）は `active` のまま維持・更新します。
  - プロセス強制終了などで `Stop` が呼ばれなかった場合も、`-t <TIMEOUT_SECONDS>` で自動的に解除されます。
- **依存なし・macOS 標準 Python 対応**
  - `/usr/bin/python3`（Python 3.9.6+）および標準ライブラリ（`ctypes` 経由の CoreGraphics / CoreFoundation を含む）のみで動作し、追加のプライバシー権限も不要です。

## 制約・注意点

- アクティブ実行中（`PreInvocation` 〜 `Stop` の間）にユーザーが手動ロックした場合は、処理完了（`Stop`）までバックグラウンド処理が継続しつつ `-d` によりロック画面が点灯したままになります（`Stop` 時点でロック状態を検知してクールダウンなしで即解除されます）。
- MacBook の蓋閉じ（クラムシェル非接続時）や MDM ポリシーによる強制ロック、すでにロック済みの状態からの解除は防げません。

## 環境変数によるパラメータ調整

| 環境変数 | デフォルト | 説明 |
| :--- | :--- | :--- |
| `AGY_PREVENT_SLEEP_PREVENT_DISPLAY_SLEEP` | `1`（有効） | `caffeinate -d`（ディスプレイ消灯・自動ロック抑止）の有効／無効（`0` / `false` / `no` / `off` で無効化） |
| `AGY_PREVENT_SLEEP_COOLDOWN_SECONDS` | `auto` | `Stop`（`fullyIdle=true`）時のクールダウン秒数。`auto` は `pmset -g` の `displaysleep`（`0` なら `sleep`）に追従、`0` で即解除、正の整数で固定秒数 |
| `AGY_PREVENT_SLEEP_COOLDOWN_POLL_SECONDS` | `2.0` | クールダウンウォッチャーの監視間隔（秒、`0.1`〜`30.0`） |
| `AGY_PREVENT_SLEEP_TIMEOUT_SECONDS` | `3600` | `caffeinate -t` の自動解除上限（秒） |
| `AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS` | `1200` | 既存 `active` プロセスを維持する経過時間しきい値（秒）。`TIMEOUT - REFRESH_INTERVAL` が最低保証残り時間（デフォルト 2400 秒） |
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
# PreInvocation 相当（caffeinate -d -i -s 起動）
printf '{"hookEventName":"PreInvocation","conversationId":"manual-check"}\n' \
  | /usr/bin/python3 ./scripts/prevent-sleep.py

# Assertion の確認
pmset -g assertions | grep -E "PreventUserIdleDisplaySleep|PreventUserIdleSystemSleep|PreventSystemSleep|caffeinate"

# Stop 相当（pmset -g の displaysleep に追従したクールダウンへ移行）
printf '{"hookEventName":"Stop","conversationId":"manual-check","fullyIdle":true,"terminationReason":"NO_TOOL_CALL"}\n' \
  | /usr/bin/python3 ./scripts/prevent-sleep.py

# USER_CANCELED 相当（クールダウンなしで即解除）
printf '{"hookEventName":"Stop","conversationId":"manual-check","fullyIdle":true,"terminationReason":"USER_CANCELED"}\n' \
  | /usr/bin/python3 ./scripts/prevent-sleep.py
```
