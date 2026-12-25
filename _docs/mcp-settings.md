# MCP Client 設定ガイド (APM 直接管理)

有効にするMCPサーバーの正本は、`apm.yml` の `dependencies.mcp` です。
`mcp/optional-servers.yaml` は無効候補の参照カタログで、自動同期されません。
各ツールは stdio、リモート SSE、または Streamable HTTP で接続します。

## 同期方法

`make sync-mcp` は `apm.yml` の `targets:` に宣言された OpenCode、Codex
を一括で同期します。Antigravity は APM の explicit-only target ですが、
APM 1.0.1 は `.agents/mcp_config.json` を生成しないため、MCP出力も
プロファイル同期の候補生成も行いません。既存の Antigravity MCP 設定は
プロファイル同期で変更されません。

```bash
make sync-mcp
```

Claude CodeはAPMユーザースコープを使うため、グローバル同期は `make setup-claude`
または `make sync-claude-apm-mcp` で行います。APM manifestがない場合、
`~/.apm/apm.yml` をこのリポジトリの `apm.yml` へリンクし、ClaudeのMCP設定を
ユーザー設定へマージします。別のユーザーAPM manifestがすでにある場合は上書きせず停止します。

## クライアント設定の出力先

| クライアント | APM出力 / 設定先 | グローバル同期 |
| :--- | :--- | :--- |
| Claude Code | `~/.claude.json` または `$CLAUDE_CONFIG_DIR/.claude.json` | APMがユーザースコープで更新。既存の他設定を保持 |
| OpenCode V2 MCP | `~/.config/opencode-v2/opencode/opencode.json` (APM stage → snapshot 経由) | `sync_apm.py` が単一 writer で配備 (新規 import は `disabled: true`) |
| OpenCode profile | `opencode/opencode.jsonc` (tracked 資産) | 所有者が直接編集 (生成 target は廃止) |
| Codex CLI | プロジェクト `.codex/config.toml` | `setup-codex` が `~/.codex/config.toml` からリンク |
| Antigravity CLI | APM 1.0.1 の出力なし | プロファイル同期の対象外。既存 MCP 設定は変更しない |
| Gemini CLI | `~/.gemini/settings.json` | 専用同期 |
| Cursor | `ide/cursor/mcp.json` | 専用同期 |
| VSCode | `ide/vscode/settings.json` | 専用同期 |

CodexのAPM出力が初回生成の場合は、既存のグローバル設定を種として使い、
APMがMCP部分を更新して他のCodex設定を保持します。OpenCode設定の
`${env:NAME}` は APM 1.0.1 が OpenCode 記法の `{env:NAME}` へ変換します。
既定値付きの `${env:VAR:-default}` はAPMでは未変換です。Host V2はsnapshotの
生成後にSkillPortの既定値をprivate skills adapterへ正規化しますが、
他のAPM出力先ではこの形式を使わないでください。

Host V2では、新規に取り込むMCPサーバーは `disabled: true` で配備し、
receiptが一致する既存サーバーの `disabled` 選択は強制無効化対象を除いて保持します。
このマージは `host/opencode2/sync_apm.py` ではなく
`_scripts/generate-config.py` の `merge_host_config` が行います。

## サーバー一覧

`make sync-mcp` 実行時、`apm.yml` に記載したサーバーがクライアント形式に合わせて登録されます。APMはサーバー単位の `enabled` フラグを扱わないため、無効サーバーは `dependencies.mcp` に入れず、任意カタログに置きます。

- `cf-mcp-portal` (共通・移行完了まで保留), `cf-mcp-portal-personal` (個人), `cf-mcp-portal-work` (業務) — Streamable HTTP
- `cf-mcp-portal` (Default) は V2 SSOT (`x-opencode.common.forced_disabled_mcp`) で強制無効。有効化は Cloudflare側の curate 完了後、V2 ユーザー設定でのみ実施。Cloudflare側のPortal/権限設定は別途必要です。
- `com.atlassian/atlassian-mcp-server` — MCP Registry
- `codegraph` — ローカルコード解析
- `filesystem` — `npx @modelcontextprotocol/server-filesystem`
- `sonarqube`, `semgrep` — 品質・セキュリティ分析
- `nexus`, `chronos-graph`, `skillport` — ローカルコンテキスト

無効の任意サーバーは [`mcp/optional-servers.yaml`](../mcp/optional-servers.yaml) を参照してください。
