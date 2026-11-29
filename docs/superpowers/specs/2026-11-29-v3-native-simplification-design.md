# dotfiles-ai v3.0 設計書 R1 — 限定是正版（R1.1）

- 日付: 2026-11-29 (JST)
- 状態: D01〜D10 は Human Owner 採択済み。R1.1 は PR #196 の F-001〜F-004 に対する文書限定是正。実装 HOLD は継続。
- 是正基準: PR #196 / reviewed HEAD `9ef62ed32a2aef98464535c0a7242a7d54e737fd`。以下の新規詳細契約は Owner の実装承認待ち。
- 調査基準: master `bfd3d741b9013725c7a1a813d459b2fddd68a412`
- 対象: OpenCode V2 2.4.2 / Microsoft APM 0.39.1
- 本文は設計の正本候補。実装完了・実機適用・リリースの承認を意味しない。

## 1. 目的と非目的

OpenCode V1 のサポートを廃止し、OpenCode V2 と APM の公式機能を最大限活用した薄い構成管理基盤へ刷新する。機能追加より複雑性、技術的負債、運用負担の削減を優先する。

対象は SSOT、Makefile 全体（インストール・更新を含む）、独自スクリプト、CI、テスト、日本語ドキュメント。既存の他エージェントの機能と OC2 Sandbox の独立性を維持する。

対象外: 新規エージェント・MCP・Plugin追加、モデル選択やルーティング戦略の変更、Sandbox の全面再設計、V1セッションの統合、独自パッケージマネージャー、不要なレビュー工程の追加。

## 2. Human Owner の採択事項

| ID | 採択事項 |
| --- | --- |
| D01 | ホストも含め OpenCode V1 の管理・サポートを廃止 |
| D02 | OpenCode V2 2.4.2・APM 0.39.1 対応 |
| D03 | Makefile・インストール処理の刷新 |
| D04 | 不要な独自 Python/Shell スクリプトの削除 |
| D05 | apm.yml を構成管理の SSOT として維持 |
| D06 | Host と Sandbox の共通定義＋環境別差分 |
| D07 | APM 標準機能＋必要最小限の設定変換器 |
| D08 | 明示更新＋バージョン固定、apm.yml に集約 |
| D09 | 責務別 Makefile と利用者向け操作体系の簡素化 |
| D10 | 既存 V2 環境を引き継ぎ、V1 は管理対象外・データ保全 |

## 3. 比較した方式と採択理由

- SSOT: ネイティブ設定ごとの分割は変換を減らせるが、構成の一元管理を重視するため apm.yml 集約を採択。
- Host/Sandbox: 完全共通は制約が弱まり、完全独立は重複が増える。共通＋環境別差分を採択し、Sandbox の許可範囲は明示的に制約する。
- 独自実装: 現状維持では負債が残り、Makefile のみでは複雑な処理の移植になる。APM 標準機能＋最小限の変換器を採択。
- バージョン: 常時最新版は再現性を失い、永久固定は追従性が低い。明示更新＋固定を採択。
- Make: 現状維持・単一巨大 Makefile ではなく、責務別再編を採択。
- 移行: クリーンインストールは既存 V2 データを失い得る。V1/V2 データ統合は複雑性が高い。V2 引き継ぎ・V1 データ保全を採択。

## 4. アーキテクチャと構成契約

apm.yml を唯一の構成正本とし、生成物・lockfile・実行時状態を区別する。認証情報は SSOT に格納しない。

| レイヤー | 責務 |
| --- | --- |
| APM | Skills、MCP、Commands、Instructions、依存関係、Lockfile、承認、監査 |
| OpenCode V2 | 実行、Provider/Models、ネイティブ Plugins/Policies |
| 最小限の変換器 | APM 非対応の V2 設定生成と環境別選択・検証 |
| Make | インストール、更新、同期、確認の順序制御 |
| OC2 Sandbox | 独立した実行・権限制約 |

論理構造例（正式スキーマではなく、APM 0.39.1 と V2 2.4.2 で検証する）:

```yaml
name: dotfiles-ai
version: 3.0.0
targets:
  - opencode
  - codex
dependencies:
  apm: []
  mcp: []
x-versions:
  apm: "0.39.1"
  opencode: "2.4.2"
x-opencode:
  common:
    providers: {}
    plugins: []
    policies: []
    agents: {}
  host: {}
  sandbox: {}
```

例の空配列・空マッピングは既存設定の削除指示ではない。現行の依存関係・モデル・権限・デフォルトモデルを維持する。V1 から V2 への恒久的な変換は廃止し、V2 ネイティブ形式を基準にする。共通定義に追加された Provider/Plugin/MCP が Sandbox へ暗黙に許可されないこと。Host/Sandbox の認証・実行時状態は独立する。

APM 標準項目と独自拡張を区別する。以下の §4.1〜4.4 を規範とする。APM 生成物の手作業編集はしない。

### 4.1 所有権・優先順位（F-002）

| 対象 | 唯一の定義元／配備責任 | 既存状態・競合時 |
| --- | --- | --- |
| model / providers / policies | apm.yml の x-opencode.common と環境選択、変換器 | model-host-sync-state.json の managed_sha256 で従来の所有権検証。未知・変更済みは停止 |
| plugins | 同 SSOT の宣言と環境別 allowlist、変換器 | APM パッケージの primitive 配備とは別。Host の承認済み superpowers / @yohi/justice の宣言・版・選択を保持し、Sandbox の allowlist は独立。未管理・外部変更は停止 |
| MCP 定義 | dependencies.mcp（APM が transport/command/args/env/headers を生成） | APM は隔離 stage の opencode.json のみ書く。変換器は定義を再構築せず検証・選択して最終ファイルへ反映 |
| MCP disabled | 既存 Host の実行時選択、SSOT の強制制約 | 既存の明示 boolean を保持、新規は true、cf-mcp-portal は常に true。承認は有効化と別。外部変更検出時は下記の停止契約 |
| Skills / Commands / Instructions | APM と .apm/instructions、既存 local primitive | stage の .agents/skills、.opencode/commands、AGENTS.md を既存 snapshot/link 契約で配備。未管理・変更済みリンク、出力欠落は停止 |
| 認証 | V2 の既存認証領域・実行時環境変数、他 Agent の認証領域 | 管理・コピー・展開・出力禁止。SSOT と生成物には参照式のみ。V1 認証を読まない |
| ユーザー独自設定 | 既存 native config の非管理キー | そのまま保存、同名管理キー・不明な所有権は停止。cli.json は配備対象外 |
| 生成物 / 同期状態 | 既存の model-host-sync-state.json / apm-host-sync-state.json と snapshot | 生成物は正本ではない。既存 receipt の source、hash、snapshot・adapter identity を検証し再利用、新規永続基盤なし |
| Lockfile | APM CLI の apm.lock.yaml | 依存解決・配備証拠であり承認ではない。手編集、通常同期で再解決は禁止 |

既存 sync_apm.py の preflight/validate_receipt は MCP 全体の hash を比較するため、利用者による disabled 変更も現行では停止対象になる。これを「任意の編集を自動採用できる」と解釈しない。R1.1 の保守的な契約は、既存 receipt と一致する選択のみ自動保全し、hash 不一致なら書き込み前に停止、差分は秘密を含まないキー名と種別のみ提示すること。利用者が正当に変更した disabled を再採択する場合も Owner の明示判断・既存 receipt の整合確認後とし、新しい状態 DB や自動 receipt 書換え CLI は追加しない。強制無効制約は保全より優先する（cf-mcp-portal の既存状態が true でなければ stage の出力では true、無管理・外部変更の疑いがあれば live への書き込み自体を停止）。承認済み plugin の pin/選択を勝手に拡大しない。

優先順位は (1) 環境の強制 deny/allowlist、(2) 承認済み SSOT の環境選択、(3) 共通定義、(4) receipt に裏付けられた MCP disabled のみ既存状態、(5) その他のユーザー非管理キー保持。Host は現行の9 Provider（openai, cloudflare-ai-gateway, cloudflare-ai-gateway-custom, cloudflare-ai-gateway-octg, opencode, ollama-cloud, opencode-go, amazon-bedrock, google）と native claude-agent の許可、default openai/gpt-6-luna を維持。Sandbox は現行の明示 Provider/Models/Plugin/MCP 制限（openai と cloudflare-ai-gateway-custom、deny_provider_fallback/deny_guest_auth、現行 x-oc2-* の選択）を維持し、Host 選択や共通定義への追加から許可を継承しない。native policy の provider.use は Provider 制約でありモデル allowlist と同一視しない。モデル・Plugin・MCP ID のリストは置換＋明示選択、mapping は ID 単位に参照解決し、任意の再帰マージは禁止。未定義 ID、重複、型違い、未承認追加、default の選択外を拒否する。

### 4.2 APM 0.39.1 固定版の根拠と投影方式

- [固定版 Manifest schema §3.12](https://github.com/microsoft/apm/blob/v0.39.1/docs/src/content/docs/reference/manifest-schema.md): x-[a-z][a-z0-9-]* は保持され、値は解釈・検証されない。重複 top-level key と YAML anchor/alias は拒否する。従って apm.yml は alias-free に正規化し、共通参照は x-opencode の ID 選択で表す。PyYAML の safe_load だけでは重複・alias の拒否にならないため strict loader とする。
- [固定版 OpenCode adapter](https://github.com/microsoft/apm/blob/v0.39.1/src/apm_cli/adapters/client/opencode.py): project の .opencode/ を必要とし、opencode.json に mcp.servers が既存の場合のみ V2 形式を生成。enabled:false は disabled:true、true は disabled 省略。環境参照を native {env:NAME} へ変換する。user scope の MCP は Path.home()/.config/opencode/opencode.json であり、XDG private root を保証しない。
- [固定版 install reference](https://github.com/microsoft/apm/blob/v0.39.1/docs/src/content/docs/reference/cli/install.md): --root は書込先であり入力は cwd、--frozen は対象 root の lockfile を検査して書き換えない。--force は critical scan を迂回するため禁止。通常の MCP 衝突保護だけでは独自 disabled の保全・強制無効・private root 選択を保証しない。
- [固定版 lockfile](https://github.com/microsoft/apm/blob/v0.39.1/docs/src/content/docs/reference/lockfile-spec.md) と [リリース](https://github.com/microsoft/apm/releases/tag/v0.39.1): v4 を公式 CLI で生成し、承認を lockfile の手編集で代替しない。

通常経路は alias-free の canonical apm.yml を使用。Host は既存 snapshot root 配下の private stage に、承認済み manifest と local primitive（相対依存があれば検証済み checkout の必要ファイルのみ、秘密・symlink は除外）、canonical lockfile のコピー、.opencode/ と {"mcp":{"servers":{}}} seed を置く。APM install/compile の cwd と --root は同じ stage。直接 live global install は行わない。原則 canonical targets を保持して同一 lockfile の replay を行い、Host へは OpenCode 出力のみを取り込む。他 target の出力は既存配備契約を検証して使用し、Host stage から無条件に他環境に書かない。対象別の APM lock/target 記録が一致しない場合、通常 sync で non-frozen に降格せず停止する。明示 lock 更新時に canonical scope と既存各 target scope の pins/target/deployment を同一依存解決に照合する。既存 scope の lockfile は派生証拠であり別 SSOT にしない。

固定版実行で x-* が直接扱えない場合の唯一の fallback は、同じ strict loader で APM が認識する標準 top-level keys を値・順序・依存参照を変えず stage の apm.yml に投影し、x-versions/x-opencode 等を除外すること。name/version/targets/dependencies に加え、存在する承認・registry 等の全標準キーを保持する。未知キーの暗黙破棄は禁止。投影で frozen の同一性、承認・他 target の契約が保てない場合は該当配備を停止し Owner 判断とする。fallback を恒久的な別 manifest の手管理にしない。APM の V2 adapter への移管は静的根拠あり、実配備・全依存解決・lock 再現性は NOT_VERIFIED。

### 4.3 変換器インターフェースと配備

単一公開入口 _scripts/generate-config.py（新規）から既存安全 helper を再利用する。型・名前は計画 Task 2/3 と共通。Python の dict は JSON/YAML mapping、target は Literal["host","sandbox"]。load_manifest(path: Path) -> dict は 2 MiB 以下の regular file、strict YAML、重複・alias・未知の独自キー・不正型を拒否。read_versions(manifest: dict) -> dict[str,str] は固定版文字列を検証。render_opencode_config(manifest: dict, target: Literal["host","sandbox"]) -> dict は純粋関数で model/providers/policies/plugins（および現行環境選択に必要な native agents）だけを生成し、MCP 定義を生成しない。merge_host_config(current: dict, rendered: dict, staged_servers: dict, prior_model: dict | None, prior_apm: dict | None) -> dict は §4.1 の所有権・disabled 規則を適用する純粋関数。validate_config(config: dict) -> None は構造・環境制約を検証。既存 snapshot/adapter/path 検証は I/O preflight で行う。戻り値に秘密の実値を展開しない。

CLI は --versions（JSON を stdout、write なし）、--target host|sandbox --check（read only）、--target host --apply --stage PATH（事前検証済み stage のみ）、--target sandbox --render --output PATH（隔離生成先のみ、live Sandbox 不可）とする。--check/--versions は APM install/compile、依存取得、mkdir を行わず、エラーは非0。引数不正 2、契約不整合・衝突・I/O 失敗 1、成功 0。診断には値・トークン・生 config を出さない。現行 sync_apm/sync_models の安全ロジックを再利用し、入口統合だけのために同等機能を二重実装しない。

### 4.4 更新の原子性と実行状態

最終 Host config は private Config root 下 opencode.json の単一 writer（変換器）で、APM は stage のみ。既存 receipt と snapshot、既存非管理キー、safe symlink を preflight し、生成・frozen 成功後に再読取して競合を検出する。変更前の snapshot と config/receipt の安全な退避を保持し、各ファイルを同じ directory の一時 regular file（0600）から atomic replace。複数ファイル一括 atomic ではないため Host の利用と sync を排他し、失敗時は元の一致する config/receipt/adapter を復元できる場合のみ復元、できなければ不一致を検出して次回 sync/起動を停止し Owner 判断とする。既存 snapshot を自動削除しない。並行操作がある場合は起動や適用を中止する。既存実装が race-free と実証されたとは扱わない。

## 5. 独自実装の整理

| 対象 | 方針 |
| --- | --- |
| _scripts/generate-opencode-jsonc.py | V1 生成を廃止 |
| _scripts/normalize_opencode_mcp_env.py | 標準機能で代替可能なら削除 |
| host/opencode2/install.sh | 公式配布と Make へ移管 |
| host/opencode2/opencode2 | 共存専用名称のみ廃止候補。安全契約を持つ薄い launcher は維持（§5.1） |
| host/opencode2/path_safety.py | 既存 helper を維持し、版・名前・許可パスを更新。衝突検査は削除しない |
| host/opencode2/sync_apm.py | APM native に移管可能な定義変換のみ削除。stage/receipt/disabled/adapter 保護は統合して維持 |
| host/opencode2/sync_models.py | 最小限の変換器へ統合 |
| _scripts/sync_apm_all.py | 重複するオーケストレーションを簡素化 |
| その他 | 呼び出し元と代替機能を確認し全件分類 |

公式機能で代替できるもの、V1 専用のもの、責務重複するものを削除・統合する。必要な独自機能、安全性・データ保全は維持。削除した複雑性を Makefile や巨大なスクリプトへ移すことは禁止する。

### 5.1 ランチャーの安全契約（F-001）

根拠: [現行 launcher](https://github.com/yohi/dotfiles-ai/blob/bfd3d741b9013725c7a1a813d459b2fddd68a412/host/opencode2/opencode2)、[path_safety.py](https://github.com/yohi/dotfiles-ai/blob/bfd3d741b9013725c7a1a813d459b2fddd68a412/host/opencode2/path_safety.py)、[install.sh](https://github.com/yohi/dotfiles-ai/blob/bfd3d741b9013725c7a1a813d459b2fddd68a412/host/opencode2/install.sh)。分類は責務に対するもので、ファイル削除の許可ではない。

| 責務 | 分類 | 移行後の契約・固定版根拠 |
| --- | --- | --- |
| V1/V2 コマンド分離 | REMOVE_V1_ONLY | V1 を管理対象から外し、最終利用者コマンドを opencode とする。旧コマンドの物理削除は移行成功後のみ |
| XDG config/data/cache/state の指定 | REPLACE_WITH_NATIVE（設定方式）/ KEEP_REQUIRED_SAFETY（強制・検証） | V2 の [global-roots.ts](https://github.com/anomalyco/opencode/blob/v2.4.2/packages/util/src/global-roots.ts) と [Rust paths.rs](https://github.com/anomalyco/opencode/blob/v2.4.2/packages/cli-rs/crates/local/src/paths.rs) が XDG を参照。既存 private XDG roots を launcher で固定し、標準データパス移動はしない |
| 自動更新抑止 | KEEP_REQUIRED_SAFETY | 現行 OPENCODE_DISABLE_AUTOUPDATE=1、upgrade/uninstall 拒否を維持。V2.4.2 の全起動経路での実効性は NOT_VERIFIED。別の native 設定での同等性を証明するまで削除不可 |
| Project config / Plugin 既定制約 | KEEP_REQUIRED_SAFETY | OPENCODE_DISABLE_PROJECT_CONFIG=1 を既定とし、既存の明示 opt-in のみ許容。固定版 [Config Options](https://github.com/anomalyco/opencode/blob/v2.4.2/packages/core/src/config.ts) と [discovery](https://github.com/anomalyco/opencode/blob/v2.4.2/packages/core/src/config/discovery.ts) に project 選択あり。env から全 source への伝播は NOT_VERIFIED。managed/global/integration/explicit source を含む実効制約を検証するまで起動を許可しない |
| Claude Code 互換 | KEEP_REQUIRED_SAFETY | OPENCODE_DISABLE_CLAUDE_CODE=1 を維持。固定版 core Config Options.claude=false は .claude discovery 抑止、env 経由の実効性は NOT_VERIFIED。native claude-agent Provider の明示許可とは区別 |
| DB/Config override | KEEP_REQUIRED_SAFETY | OPENCODE_DB, OPENCODE_CONFIG, OPENCODE_CONFIG_DIR, OPENCODE_CONFIG_CONTENT を unset、追加で固定版 Rust cli_config.rs が読む OPENCODE_CLI_CONFIG_CONTENT と global-roots/paths が読む OPENCODE_TEST_HOME も unset。Provider 環境変数は保持。全 override の列挙・実効性は固定版検証対象 |
| shared server / external connection | REPLACE_WITH_NATIVE（private server）/ KEEP_REQUIRED_SAFETY（引数・環境制御） | [固定版 Rust args.rs](https://github.com/anomalyco/opencode/blob/v2.4.2/packages/cli-rs/crates/cli/src/args.rs) の --standalone は private server、--server は外部 URL。launcher で --standalone を強制、利用者指定 --server/--standalone、service/upgrade/uninstall を拒否し、OPENCODE_SERVER_HOSTNAME/PORT/PASSWORD と固定版 cli/env.ts が読む OPENCODE_PASSWORD を unset。固定版 serve/machine/pair 等、別の server 起動・外部公開経路は実効確認まで managed launch で拒否。これは OS/network sandbox ではなく、許可 MCP/Provider の外部通信まで禁止するものではない |
| path 安全性 | KEEP_REQUIRED_SAFETY | HOME absolute existing non-symlink、全 managed ancestors の symlink/非 directory 拒否、旧 V1 root と overlap 不可、managed config/state は regular、npm executable link は pinned private prefix 内のみ、launcher/helper destination の未知・symlink 拒否 |

上記 native 機能の存在は固定タグの静的根拠であって、ランチャー不要の証明ではない。標準名 opencode で同じ薄い launcher を使用する案を採用し、従来の private roots と既存安全 helper を保持する。native 直起動への変更、旧安全制約の解除、標準データ root への移動は今回の設計では採択しない。固定版の代替実効性が未確認なら、該当実行操作を閉じたまま既存環境を保全する。未承認の安全契約変更は Owner 判断とし、自動的に緩和しない。

## 6. Make・インストール・更新

| ターゲット | 契約 |
| --- | --- |
| setup | 初回構築、固定版インストール、設定配備 |
| sync | SSOT から同期、ツールの暗黙更新禁止 |
| update | SSOT 指定版への明示更新、必要な同期 |
| install-apm / install-opencode | 固定版のインストール |
| update-apm / update-opencode | 固定版への明示更新 |
| check / doctor | 読み取り専用の整合性確認・診断 |
| check-updates | 最新版確認のみ |
| test | テスト、一時領域のみ書き込み |
| help | 操作案内 |

最終 Make 構成の規範は以下。既存 component module の実機能を無断削除せず、薄い alias 以外の重複 orchestration は除去する。

| ファイル | 責務 |
| --- | --- |
| Makefile | include と default goal のみ。既存 _mk/core.mk / _mk/help.mk 注入契約を保持 |
| _mk/variables.mk | path/command 定義。版の唯一の値は apm.yml |
| _mk/main.mk | all/install/setup/sync/update/check/doctor/status/init/link/clean の公開入口・順序。clean は既存データ削除不可 |
| _mk/setup.mk | bootstrap（既存 uv 導入・uv sync --locked と env 雛形、認証値出力なし） |
| _mk/apm.mk | APM 固定版導入・stage replay・明示 lock update |
| _mk/opencode.mk | V2 固定版導入、private launch/config preflight、配備 |
| _mk/sync-agents.mk | 全 configured Host profile の単一 sync orchestration、既存 ownership 検査 |
| _mk/mcp.mk / _mk/skills-adapters.mk | 既存 target-specific 配備・adapter（重複 install を呼ばない） |
| _mk/claude.mk / codex.mk / antigravity.mk / gemini.mk / skillport.mk / ide-cursor.mk / ide-vscode.mk / idempotency.mk / test.mk | 各既存 component、idempotency、test の責務。対象外 component の既定有効状態を維持 |

dotfiles-core master の Makefile は dispatch(all/setup/status/test 等) で component に委譲する。少なくとも all、setup、status、test、clean と既存公開 install/init/link は保持し、sync-mcp/sync-agents/sync-apm-all/apm-install/setup-opencode 等の外部・既存運用入口は新規実装を複製せず対応する正規ターゲットに委譲する。Task 1 では実 caller の完全な一覧のみ確定し、互換契約を弱めない。新たな alias は実 caller がある場合だけ。

APM 前の bootstrap は既存 uv の公式固定版 0.11.19（現行値）と project の PyYAML を uv sync --locked で準備し、.venv/bin/python -B _scripts/generate-config.py --versions で apm.yml の値を取得する。uv の版自体も x-versions.uv に移し、uv が未導入の場合のみ Python 標準ライブラリで厳格な固定スカラー形式の x-versions ブロックを読む最小 bootstrap（単一入口の --bootstrap-version uv、PyYAML import 前に処理、重複/alias/別形式は拒否）とする。既存の公式 installer hash 検証を維持し、bootstrap が manifest 全体の妥当性を保証するとは扱わない。診断は既存 Python/venv が無ければ missing と非0を返し、導入しない。

APM は既存 CI と同じ公式 Python 配布 apm-cli==0.39.1 を uv tool install で管理する。既存 foreign executable を上書きせず、管理済み版のみ明示 update 時に置換し、実際の --version を検証する。OpenCode は npm の private versioned prefix に @opencode/cli@2.4.2 を stage install、既存 install.sh の pinned allowScripts / strict lifecycle 承認と version/symlink preflight を維持する。latest、brew の無固定 install、self-update、curl 無検証実行は禁止。CLI/package の実取得は NOT_VERIFIED。

順序は setup = bootstrap → install-apm → install-opencode → 他の既存 install → sync。update = bootstrap → 明示 update-apm → update-opencode → 他の承認済み更新 → sync。sync = preflight → frozen APM stage install/compile → config merge/validate → approved profile 配備。通常 sync は lockfile を変更せず、lock 更新は別入口 make update-lock（明示承認のある isolated checkout のみ、apm install --no-frozen で v1→v4、依存 refresh は明示承認時のみ apm update/--update）。通常 update も依存解決を暗黙 refresh しない。失敗時は後続を実行せず、部分成功を表示。Make recipe の直列 $(MAKE) 呼出と .NOTPARALLEL に加え、複数 invocation の同時書き込みは既存 path/receipt preflight と排他（同一 user の既存 runtime state 内で一時 lock、失敗時は停止）で防止。read-only check/doctor/status/help は lock 作成、bootstrap、install、sync、git pull、network auth を行わない。check-updates のみ公式 release の読取を許容し版の書き換えはしない。

OpenCode は公式 @opencode/cli 2.4.2、APM は公式配布の 0.39.1。Host と CI のバージョンを apm.yml から参照し、Sandbox の独立した固定版が必要なら同じ SSOT に明示する。APM Lockfile は正式 CLI で v4 に移行する。起動時の自動更新は行わない。既存版が違うとき sync で暗黙更新しない。

## 7. 既存環境の移行

### 7.1 データとコマンドの独立した切替（F-003）

D10 の実現はデータ移動ではなくコマンド名の切替を先に行う。既存 V2 の XDG root をそのまま利用し、標準データ root への物理移動は本計画の対象外（別 Owner 承認）。恒久 migration tool を作らない。

| 種別 | 移行元（既存 V2） | 移行先 |
| --- | --- | --- |
| Config | $HOME/.config/opencode-v2/opencode | 同じパス。opencode.json の管理キーだけ更新、cli.json 等は保持 |
| Data（認証・DB・セッション） | $HOME/.local/share/opencode-v2/opencode | 同じパス。コピー・移動・削除・直接 DB 編集なし |
| Cache | $HOME/.cache/opencode-v2/opencode（npm cache は sibling npm） | 同じパス。勝手に削除しない |
| State | $HOME/.local/state/opencode-v2/opencode | 同じパス。登録・状態を維持 |
| APM snapshot | $HOME/.local/share/opencode-v2/apm-host-snapshots | 同じパス。既存 receipt 参照の保全 |
| CLI | $HOME/.local/opt/opencode-v2-2.3.2/node_modules/.bin/opencode | 2.4.2 の別 private prefix、旧 prefix は保全 |
| launcher | $HOME/.local/bin/opencode2 | $HOME/.local/bin/opencode（薄い安全 launcher、旧名は成功まで保持） |
| V1 | 標準 XDG の opencode 各領域および既存実行ファイル | 管理対象外、全データ保全、上書きしない |

### 7.2 環境別手順

1. 新規構築: 既存 V1/V2 roots、PATH、launcher/CLI、managed destination が不存在または認証済み所有物であることを preflight。private roots を作成、固定版を新規 prefix に stage install、version/target/link 検証、frozen APM の生成を完了してから managed launcher を標準名で作成する。初回認証は利用者が行う。
2. 既存 V2: V2 の全 private root と receipt、旧 binary identity を確認。稼働プロセスを停止するのは Owner の明示適用時のみ。DB の版更新が起こり得るため、停止中の既存 Config/Data/State の保全・復旧手順（バックアップは Owner 管理の私的領域、秘密をログに出さない）を確認してから新 prefix を用意し、既存データ root のまま設定同期。旧 binary を残したまま、managed launcher の新名へ切替。
3. V1/V2 共存: 手順2 に加え、標準名が既存 V1 executable/symlink と衝突する場合は書き換えない。Owner が PATH の優先順位変更または既存 V1 command の退避を明示承認してから再 preflight。V1 データと V2 private root の overlap/alias を拒否。安全な新名が確保できるまで旧 opencode2 の使用を継続し、V1 を repo の管理から外す変更とは区別する。
4. 中断後: 新 prefix、launcher、config、receipt、adapter の identity を再検証する。stage だけ残った場合は未公開の自分の stage のみ再作成可。公開済みの不一致は書込み停止し、保全済みの一致する旧 config/receipt/adapter と旧 launcher に戻す場合も Owner が確認する。V2 が DB migration 済みなら旧版起動を安全と仮定せず、保全済みデータの復旧・再実行を Owner 判断とする。

全ケースで HOME と祖先の regular directory / non-symlink、dangling link 拒否、npm .bin の解決先が新 private prefix 内、managed launcher の同一性、PATH 上の実際の解決先、V1 root overlap、同時実行なしを確認する。非管理の実行ファイル・config・receipt・リンクに衝突したら変更前に停止。成功判定は固定版 --version、標準名の解決先と launcher 安全契約、既存 V2 Config/Data/Cache/State の同一 root、認証/セッション非消失、MCP/Plugin/receipt 整合、旧 V1 領域への書込なし。実機での認証・セッション継続と DB 互換性は NOT_VERIFIED。旧 opencode2 コマンドおよび旧 prefix の廃止は移行成功と明示 Owner 承認後のみ。旧 V1 データは廃止対象外。rollback のための旧 prefix・snapshot を自動消去しない。

既存 MCP の有効状態を保全し、新規 MCP は暗黙有効化しない。既存の未承認 Plugin/Hooks/MCP の承認境界を迂回しない。稼働中 Sandbox は自動変更しない。実機適用は別途 Human Owner の承認を得る。

## 8. 検証・ドキュメント

V1 専用テストを廃止し、SSOT、V2 設定生成、APM 依存解決・frozen・audit、Make、冪等性、データ保全、他エージェントの回帰、Sandbox 独立性を確認する。日本語ドキュメントを実装に合わせる。未実行・未知・実失敗は区別する。

## 9. 完了条件と評価

- V1 管理・配備・更新経路が存在しない。
- 固定版 OpenCode V2・APM で構築でき、Lockfile v4 が再現可能。
- apm.yml SSOT を維持し、公式機能と重複する独自実装を除去。
- Make とインストールが簡素化され、他エージェントと Sandbox の契約が維持される。
- 必要なテストと CI の結果が確認され、データ保全手順が確立し、日本語文書が実装と一致。
- 独自 Python/Shell の数・行数、Makefile 数・行数・ターゲット数、変換経路数、V1 経路数、バージョン定義箇所の Before/After を提示。行数削減率を機械的な合格条件にはしない。

## 10. 未検証事項と停止条件

APM 拡張項目の仕様と V2 adapter、XDG、--standalone は固定タグの静的確認済み。APM 実配備、frozen canonical/target replay、Lockfile v4 実移行、全 dotfiles-core caller の互換性、固定版 launcher の env 伝播・project/Claude 制約・自動更新抑止・server 公開防止、認証/セッション/DB の実機継続、削減数は NOT_VERIFIED。標準データパスへの移動は採択しない。安全契約を native に置換できない場合は現行 guard を維持し、緩和・新規外部接続・物理データ移動・衝突の解消・disabled 外部変更の再採択のみ必要時に Owner 判断。未検証を理由に安全契約を削除しない。基準コミットでの APM 0.31.0 CI と Host V2 の最低 APM 0.37.0 の差異を解消する必要がある。

重大なデータ消失、権限逸脱、認証露出、公式仕様との重大不整合がある操作は Fail-Closed。無関係な作業まで機械的に止めない。追加 Finding のみで自動的にレビューや是正工程を増殖させない。完了時に Human Owner Checkpoint を設ける。実装開始・マージ・実環境適用はそれぞれ明示承認に従う。
