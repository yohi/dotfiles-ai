# dotfiles-ai v3.0 設計書 R1

- 日付: 2026-11-29 (JST)
- 状態: Human Owner 設計承認済み（チャットで承認）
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

APM 標準項目と独自拡張を区別する。拡張項目が APM の実仕様と両立しない場合、SSOT を維持できる最小限の投影方式を採用し、理由を記録する。APM 生成物の手作業編集はしない。

## 5. 独自実装の整理

| 対象 | 方針 |
| --- | --- |
| _scripts/generate-opencode-jsonc.py | V1 生成を廃止 |
| _scripts/normalize_opencode_mcp_env.py | 標準機能で代替可能なら削除 |
| host/opencode2/install.sh | 公式配布と Make へ移管 |
| host/opencode2/opencode2 | 共存専用ランチャーを代替確認後に廃止 |
| host/opencode2/path_safety.py | 共存専用部分を廃止、必要な安全契約は維持 |
| host/opencode2/sync_apm.py | APM へ移管可能な処理を削除 |
| host/opencode2/sync_models.py | 最小限の変換器へ統合 |
| _scripts/sync_apm_all.py | 重複するオーケストレーションを簡素化 |
| その他 | 呼び出し元と代替機能を確認し全件分類 |

公式機能で代替できるもの、V1 専用のもの、責務重複するものを削除・統合する。必要な独自機能、安全性・データ保全は維持。削除した複雑性を Makefile や巨大なスクリプトへ移すことは禁止する。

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

Make の実ファイル構成は責務と依存関係に従い決める。dotfiles-core の外部呼び出し契約は維持し、必要な場合のみ薄いエイリアスを残す。重複 APM 呼び出しを削減し、並列 Make でも順序と失敗時停止を保証する。

OpenCode は公式 @opencode/cli 2.4.2、APM は公式配布の 0.39.1。Host と CI のバージョンを apm.yml から参照し、Sandbox の独立した固定版が必要なら同じ SSOT に明示する。APM Lockfile は正式 CLI で v4 に移行する。起動時の自動更新は行わない。既存版が違うとき sync で暗黙更新しない。

## 7. 既存環境の移行

最終的に Host の標準コマンドを opencode（V2）とし、opencode2 の共存専用経路は不要になった段階で廃止する。既存 V2 の認証・セッションを維持する。V1 設定・認証・セッションは保全し、自動削除・統合・上書きしない。標準パスと衝突する場合は操作を停止する。公式移行手段を優先し、恒久的な独自マイグレーターは原則作らない。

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

APM 拡張項目の適合性、V2 ネイティブ配備、Lockfile v4 実移行、dotfiles-core 互換性、V2 標準パスへのデータ保全移行、正確な削減数は未検証。基準コミットでの APM 0.31.0 CI と Host V2 の最低 APM 0.37.0 の差異を解消する必要がある。

重大なデータ消失、権限逸脱、認証露出、公式仕様との重大不整合がある操作は Fail-Closed。無関係な作業まで機械的に止めない。追加 Finding のみで自動的にレビューや是正工程を増殖させない。完了時に Human Owner Checkpoint を設ける。実装開始・マージ・実環境適用はそれぞれ明示承認に従う。
