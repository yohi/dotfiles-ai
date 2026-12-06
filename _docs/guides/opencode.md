# OpenCode (v3) 使用ガイド

`make setup` / `make install-opencode` により、OpenCode V2 (固定版
`@opencode/cli@2.4.2`) がホームディレクトリへ導入されます。

## 📂 設定ファイル (v3)

- **利用者設定**: `opencode/opencode.jsonc` (tracked 資産・所有者編集)
  → `~/.config/opencode-v2/opencode/opencode.jsonc`
- **APM 生成設定**: `~/.config/opencode-v2/opencode/opencode.json`
  (`host/opencode2/sync_apm.py` 単一 writer が管理。同期停止の対象は
  `mcp.servers`・`plugins` のレシート管理キーと、model/provider/policy の整合性です。
  それ以外のキー (auth/theme など) は保持されます)
- **プライベートデータ**: `~/.local/share/opencode-v2/opencode`
- **AGENTS / skills / commands**: APM snapshot アダプタ
  (`~/.config/opencode-v2/opencode/` 配下に symlink)

## 🔄 SSOT と同期

- OpenCode V2 の SSOT は `apm.yml` (`x-opencode` ブロック) と
  `apm.lock.yaml` (frozen lockfile) です。
- `make sync` / `make setup` が APM stage → snapshot → V2 設定へ配備します。
  `make sync-mcp` は Codex など他クライアントの MCP 設定も同期します。
- `opencode/opencode.jsonc` と `apm.yml` は生成物ではなく直接編集します。
  生成物 (`opencode.json`) は編集しないでください。

## 🩺 トラブルシューティング

- 状態確認: `make check-opencode` / `make doctor`
- V2 固定版の導入: `make install-opencode` (暗黙更新なし)
- 詳細: `host/opencode2/README.md`・`mcp/README.md`
