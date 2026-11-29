# dotfiles-ai v3.0 Implementation Plan R1

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (推奨) or superpowers:subagent-driven-development (Owner が選択した場合). Steps use checkbox (`- [ ]`) syntax for tracking. 本計画の実装開始は Human Owner の別途承認を要する。レビュー循環は自動開始しない。

**Goal:** V1 を廃止し V2 と APM の公式機能を中心とした薄い構成管理基盤に刷新する。

**Architecture:** apm.yml を SSOT とし、APM 標準配備と最小限の V2 設定変換器に責務を分離する。Make は薄いオーケストレーションに限定する。

**Tech Stack:** GNU Make, APM 0.39.1, OpenCode V2 2.4.2, Python, YAML, JSON/JSONC, GitHub Actions.

**Spec:** [設計 R1](../specs/2026-11-29-v3-native-simplification-design.md)（Human Owner 承認済み）。

- Repository: yohi/dotfiles-ai
- Base: master、調査時 HEAD `bfd3d741b9013725c7a1a813d459b2fddd68a412`。実装開始時に最新 HEAD と差分を確認。
- Feature branch 案: feature/v3-native-simplification（実装時に衝突のない名前を選択）。
- Plan: R1、実装開始未承認。6 Task は一つの実装作業内の論理的区分で、個別独立レビューは必須としない。

## Global Constraints

- OpenCode V1 の管理経路は廃止。V1/V2 データの自動削除・無断統合は禁止。
- apm.yml SSOT、OpenCode V2 2.4.2、APM 0.39.1、Lockfile v4、Host/CI 同一固定版。
- 既存のデフォルトモデル、Provider 選択、MCP 有効状態、既存他エージェント機能を維持。
- 新規 MCP/Plugin/Hook の暗黙有効化・承認迂回を禁止。秘密を Git、出力、証拠へ含めない。
- Sandbox の許可範囲と独立性維持、稼働中 Sandbox/実機への変更は別承認。
- 公式機能を優先し、複雑性を Make や巨大スクリプトに移さない。
- check/doctor は読み取り専用。テスト・実依存解決は隔離環境。
- 未実行と成功を区別し、重大な安全性の問題は該当操作のみ Fail-Closed。
- 指定範囲で停止。実装完了後は Human Owner Checkpoint、無断マージ・リリース・追加 Task 禁止。

## Review Focus

| 失敗条件 | 所有 Task | 期待結果 |
| --- | --- | --- |
| V1/V2 標準パスの衝突 | 3,4,6 | 上書きせず停止、データ保全 |
| APM が実行資産の新規承認を要求 | 2 | 無条件承認しない |
| Host の追加が Sandbox 許可へ伝播 | 3 | 明示許可のない追加を拒否 |
| make -j の順序競合 | 4 | 依存順序・失敗時停止を維持 |
| dotfiles-core 等の外部参照が残る | 1,5,6 | 必要な契約を維持、削除根拠を明示 |

## Task 1: 現状棚卸しと依存関係確定

**Files:** Makefile, _mk/*.mk, _scripts/, host/opencode2/, sandbox/, apm.yml, apm.lock.yaml, tests/, .github/workflows/, AGENTS.md、dotfiles-core の呼び出し元（読み取り）。

**Produces:** 削除・統合・維持分類、外部呼び出し契約、Before 指標。独立報告書は不要。

- [ ] 最新 HEAD、作業ツリー、既存 CI、AGENTS.md を確認し、隔離 worktree/branch を用意する。
- [ ] git ls-files と参照検索で Make ターゲット・スクリプト・設定・テストの呼び出しグラフを特定する。
- [ ] APM 0.39.1 の公式仕様と比較し REMOVE_V1 / REMOVE_NATIVE / CONSOLIDATE / KEEP_REQUIRED / KEEP_SAFETY に分類する。
- [ ] dotfiles-core の外部ターゲット呼び出し、Sandbox の共通設定依存、他ハーネス契約を確認する。
- [ ] 独自 Python/Shell の数・行数、Makefile 数・行数・ターゲット数、apm.yml 行数、変換経路・V1 経路、バージョン定義箇所を計測する。生成物・外部依存・テストは区別する。

完了: 削除候補ごとに代替と参照元が説明できる。調査だけで追加設計レビューを起こさない。

## Task 2: SSOT と APM 最新版対応

**Files:** apm.yml, apm.lock.yaml, .github/workflows/ci.yml, APM 関連テスト（既存テストを再利用）。

**Consumes:** Task 1 の分類と契約。
**Produces:** APM 標準項目と V2 拡張、固定版参照、CLI 生成の v4 lockfile。

- [ ] バージョン・Manifest の契約テストを先に作成し、旧版で失敗することを確認する。x-versions の APM=0.39.1、OpenCode=2.4.2、CI が同じ値を読むこと、既存依存関係を意図せず失わないことを検証する。
- [ ] 隔離環境で APM 0.39.1 の Manifest 拡張項目読み込みを確認する。承認要求・不正参照は別途判断し、自動承認しない。
- [ ] 設計 R1 の x-opencode.common/host/sandbox と x-versions を構成し、V1 固有表現から V2 ネイティブ表現へ移行する。正式キーの調整理由を記録する。
- [ ] 旧 Greptile・Claude plugin 等の参照を公式実体に照らし、既存機能の代替を確認して修正する。
- [ ] APM 0.39.1 の公式 CLI で Lockfile を再生成し、差分の依存関係・承認・配備先を検証する。手書きの lockfile version 変更は禁止。
- [ ] CI の固定版参照を SSOT に統一する。
- [ ] 隔離環境で apm --version / apm install / apm compile / apm install --frozen / apm audit --ci を実行する。期待: 0.39.1、v4、意図しない依存更新・承認なし、各コマンド成功。取得不能・承認待ちの場合は失敗を隠さず記録する。

完了: Manifest 解決・v4 の再現性を実測し、未確認事項を明記する。

## Task 3: V2 ネイティブ設定生成

**Files:** _scripts/generate-config.py（候補）、host/opencode2/sync_models.py, host/opencode2/sync_apm.py, _scripts/generate-opencode-jsonc.py, _scripts/normalize_opencode_mcp_env.py, sandbox/ の関連生成処理、tests/test_host_v2_models.py, tests/test_host_v2_apm.py ほか既存回帰テスト。

**Interface案:**
- load_manifest(path: Path) -> dict
- render_opencode_config(manifest: dict, target: Literal["host", "sandbox"]) -> dict
- validate_config(config: dict) -> None
- python _scripts/generate-config.py --target host|sandbox [--check]

既存実装再利用が合理的な場合は名称を調整し、呼び出し契約を一致させる。

- [ ] 次の回帰テストを作成して失敗を確認する。
  - test_host_preserves_existing_provider_set: 既存の有効 Provider と claude-agent 許可を維持。
  - test_default_model_is_preserved: 既存デフォルト openai/gpt-6-luna を維持。
  - test_sandbox_cannot_inherit_unapproved_provider / test_sandbox_cannot_inherit_unapproved_plugin: Host/common の追加だけでは Sandbox 許可が拡大しない。
  - test_existing_mcp_enablement_is_preserved / test_new_mcp_is_disabled_by_default: 既存状態維持、新規は disabled。
  - test_config_generation_is_deterministic / test_check_does_not_modify_files: 同一入力で同一出力、check は無変更。
  - 標準パスに異なる V1/V2 データがある fixture で上書きせず停止する。
- [ ] 最小限の設定変換器を実装し、APM 標準配備と接続する。APM 非対応項目以外を不必要に加工しない。
- [ ] 共通＋環境別差分を決定論的に処理し、Sandbox Allowlist/Policy は単純な再帰マージで緩和しない。
- [ ] V2 公式スキーマと固定版 CLI で設定を確認し、回帰テストを実行する。既存 V1 経由の変換を除去する。

完了: Host/Sandbox の V2 設定を V1 形式なしで生成でき、安全境界が維持される。

## Task 4: Make とインストール・更新刷新

**Files:** Makefile, _mk/*.mk, host/opencode2/install.sh, host/opencode2/opencode2, 関連テスト。

**Consumes:** SSOT 固定版、Task 3 の生成インターフェース、外部 Make 契約。
**Produces:** setup/sync/update/check/check-updates/doctor/test/help、個別 install/update、必要最小の既存エイリアス。

- [ ] テストを追加して旧契約との差を確認する: test_setup_installs_pinned_versions、test_setup_is_idempotent、test_sync_does_not_install_or_update、test_update_respects_pinned_versions、test_failed_install_stops_dependent_steps、test_parallel_make_preserves_required_order、test_doctor_is_read_only、test_dotfiles_core_target_compatibility。隔離 HOME と偽 CLI で実行履歴を検証し、実機に変更しない。
- [ ] APM インストール前でも apm.yml の版を読める最小手段を選択。公式 @opencode/cli 2.4.2 と APM 0.39.1 の配布経路を使う。GitHub releases/latest が V1 を返す場合も V1 を取得しない。
- [ ] Makefile を責務別に整理し、重複する APM install/compile を削減。並列 Make で順序を維持する。
- [ ] 既存 V2 データ保全の移行手順を確立し、衝突時は Fail-Closed。実機データへの適用はしない。
- [ ] 回帰テストを実行し、setup/sync/update の契約と外部エイリアスを確認する。

完了: 3 主要コマンドで日常運用が完結する。sync と診断で暗黙インストール・更新をしない。

## Task 5: 不要実装の削除

**Files:** Task 1 の REMOVE/CONSOLIDATE 分類、関連 Make/CI/tests/docs。

- [ ] Task 2–4 の代替成立を確認してから、V1 インストーラー・更新・生成・Plugin設定・共存専用処理を除去する。
- [ ] APM で代替可能な変換器、重複同期、不要な依存・テストを削除または統合する。
- [ ] git grep 等で残存参照を確認し、外部呼び出し契約が破損していないことをテストする。
- [ ] 必要な安全検証・データ保全・Sandbox 制約が残っていることを確認する。
- [ ] 残存独自コードの必要性を説明し、V1 の実行経路が 0 であることを示す。歴史文書の V1 言及を実行経路と混同しない。

完了: 代替可能な独自実装がなく、残存コードに具体的な理由がある。

## Task 6: 統合検証・ドキュメント・CI

**Files:** README.md, AGENTS.md の生成元, _docs/guides/opencode.md, MCP/各ハーネス/Sandbox ガイド、移行ガイド、Make help、tests/、.github/workflows/ci.yml。

- [ ] APM の実依存解決・compile・frozen・audit、V2 固定版 CLI の設定読み込みを隔離環境で確認する。
- [ ] 既存 Provider/MCP/Skills/Commands/Plugin 宣言、他ハーネスの配備、Sandbox 制約、Make 冪等性を回帰検証する。OAuth・推論・実 Plugin load の未実行を成功扱いしない。
- [ ] 既存のテスト実行入口を確認し、make test-integrity / make test または再編後の同等ターゲットで検証する。必要なチェックの結果と対象 HEAD を記録する。
- [ ] 日本語ドキュメントを実装に合わせ、古い手順と重複を整理する。生成された AGENTS.md は生成元から更新する。
- [ ] Before/After 指標を同じ定義で比較し、削減できなかった箇所の理由を記録する。
- [ ] 承認された範囲の一つの PR にまとめ、CI 状態を確認する。実装結果・残余リスク・未実施・未承認事項を提示し Human Owner Checkpoint で停止する。

完了: 設計 R1 の受け入れ条件を満たすことを証拠で説明できる。未知は未知として扱う。未解決の重大問題は該当操作を止め、無関係な作業まで自動停止しない。

## Git・実行方式・停止

コミット候補は SSOT/APM、V2 設定、Make、削除、検証/文書。依存する変更は無理に分割せず、テスト可能な単位でコミットする。原則一つの実装 PR。

Native execution (superpowers:executing-plans) を推奨。SSOT・設定生成・Make・削除が密接に関連するため、全体の参照関係を保った実装を優先する。独立レビューは必要性に応じ、機械的な追加レビュー・是正循環は禁止する。

設計承認済み、実装計画は提示済み。文書 PR 作成は実装開始の承認と同義ではない。マージ・ホスト適用・稼働 Sandbox 変更・リリースは本計画では実施しない。
