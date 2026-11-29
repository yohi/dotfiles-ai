# dotfiles-ai v3.0 Implementation Plan R1 — 限定是正版（R1.1）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (推奨) or superpowers:subagent-driven-development (Owner が選択した場合). Steps use checkbox (`- [ ]`) syntax for tracking. 本計画の実装開始は Human Owner の別途承認を要する。レビュー循環は自動開始しない。

**Goal:** V1 を廃止し V2 と APM の公式機能を中心とした薄い構成管理基盤に刷新する。

**Architecture:** apm.yml を SSOT とし、APM 標準配備と最小限の V2 設定変換器に責務を分離する。Make は薄いオーケストレーションに限定する。

**Tech Stack:** GNU Make, APM 0.39.1, OpenCode V2 2.4.2, Python, YAML, JSON/JSONC, GitHub Actions.

**Spec:** [設計 R1](../specs/2026-11-29-v3-native-simplification-design.md)（Human Owner 承認済み）。

- Repository: yohi/dotfiles-ai
- Base: master、調査時 HEAD `bfd3d741b9013725c7a1a813d459b2fddd68a412`。実装開始時に最新 HEAD と差分を確認。
- Feature branch 案: feature/v3-native-simplification（実装時に衝突のない名前を選択）。
- Plan: R1.1（F-001〜F-004 の文書是正）、実装開始未承認。6 Task は一つの実装作業内の論理的区分で、個別独立レビューは必須としない。
- 固定レビュー HEAD: `9ef62ed32a2aef98464535c0a7242a7d54e737fd`。設計 §4.1〜4.4、§5.1、§6、§7.1〜7.2 が規範。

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

**Produces:** 削除・統合・維持分類、外部呼び出し契約、Before 指標。独立報告書は不要。Task 1 が決定してよいのは既存 caller/削除候補の確定と不要な分割の特定のみ。安全契約・所有権・path/移行・API・Make 順序・lock 更新境界は設計で確定しており変更不可。未確認の契約変更は Owner 判断。

- [ ] 最新 HEAD、作業ツリー、既存 CI、AGENTS.md を確認し、隔離 worktree/branch を用意する。
- [ ] git ls-files と参照検索で Make ターゲット・スクリプト・設定・テストの呼び出しグラフを特定する。
- [ ] APM 0.39.1 の公式仕様と比較し REMOVE_V1 / REMOVE_NATIVE / CONSOLIDATE / KEEP_REQUIRED / KEEP_SAFETY に分類する。
- [ ] dotfiles-core の外部ターゲット呼び出し、Sandbox の共通設定依存、他ハーネス契約を確認する。
- [ ] 独自 Python/Shell の数・行数、Makefile 数・行数・ターゲット数、apm.yml 行数、変換経路・V1 経路、バージョン定義箇所を計測する。生成物・外部依存・テストは区別する。

完了: 削除候補ごとに代替と参照元が説明できる。調査だけで追加設計レビューを起こさない。

## Task 2: SSOT と APM 最新版対応

**Consumes:** Task 1 の分類、設計 §4.1/4.2/6。
**Produces:** alias-free apm.yml、x-versions と x-opencode、canonical v4 lockfile、単一 CLI の manifest/versions 部分。Task 3/4 は同一 interface を消費。

| ファイル | 操作・責務 |
| --- | --- |
| apm.yml | Modify: APM 標準項目、承認、全既存依存と x-versions.apm/opencode/uv、x-opencode.common/host/sandbox。旧 V1 表現は Task 3/5 の代替成立まで参照を段階的に置換 |
| apm.lock.yaml | Modify: APM 0.39.1 CLI で v4 を生成 |
| _scripts/generate-config.py | Create: load_manifest(path: Path) -> dict、read_versions(manifest: dict) -> dict[str,str]、--versions、--bootstrap-version uv |
| .github/workflows/ci.yml | Modify: bootstrap と同じ固定版参照、--force 廃止、frozen replay |
| tests/test_v3_config_contract.py | Create: strict SSOT/版/APM stage 契約 |

- [ ] RED: 上記 tests に test_manifest_rejects_duplicate_anchor_and_bad_version（重複・anchor・不正版は非0、書込みなし）、test_versions_contract（apm=0.39.1, opencode=2.4.2, uv=0.11.19、CLI JSON）、test_bootstrap_uv_no_pyyaml（PyYAML 無しでも厳格な uv 値を読める）、test_frozen_stage_never_falls_back（fake APM 非0 後に non-frozen 呼出なし）、test_apm_approval_not_bypassed（--force/--trust-transitive-mcp 等なし、新規承認要求は停止）を追加する。
- [ ] Run RED: PYTHONPATH=. uv run pytest tests/test_v3_config_contract.py -k 'manifest or versions or bootstrap or frozen or approval' -q 。期待: 新規 CLI 未実装または旧版/旧契約の assertion failure。既に通るケースは既存回帰証拠として維持し、意図的に壊さない。
- [ ] GREEN: 設計 §4.2/4.3/6 の strict loader と版 CLI を実装。canonical SSOT を alias-free 化し、APM standard fields/approvals/target semantics を保持する。現行依存参照の修正は実体と同等機能が確認されたもののみ。V2 seed、stage の cwd/--root、lockfile の scope を明示し、APM が x-* を扱えない場合だけ標準キー投影を使う。
- [ ] 隔離作業領域の承認済み APM 0.39.1 で apm --version、apm install --no-frozen、apm compile、apm install --frozen、apm audit --ci（各対象 scope/同一 stage）を実行し、v4 を CLI 生成する。既存 lock の pins/approval と照合。必要な dependency refresh は別 Owner 承認。依存取得・実行資産承認が不足なら停止し NOT_VERIFIED。CI の通常経路は frozen、--force なし。
- [ ] Run GREEN: RED と同じ pytest コマンド、期待すべて PASS。APM 実コマンドの exit 0・v4・frozen の lock 不変を別証拠にする。
- [ ] Refactor: 重複する版定数/旧 manifest 読取を共通入口へ。コミット候補: git add apm.yml apm.lock.yaml _scripts/generate-config.py tests/test_v3_config_contract.py .github/workflows/ci.yml && git commit -m "refactor: pin APM and define v3 SSOT"。Task 3 と参照が不可分なら同じ testable commit にまとめる。

## Task 3: V2 ネイティブ設定生成

**Consumes:** Task 2 の load_manifest/read_versions、APM stage 出力、既存 receipt と safe path helper。
**Produces:** 単一生成入口、Host private config と Sandbox の隔離生成物。設計 §4.1〜4.4 の優先順位・I/O・エラーが規範。

| ファイル | 操作・責務 |
| --- | --- |
| _scripts/generate-config.py | Modify: render_opencode_config(manifest: dict, target: Literal["host","sandbox"]) -> dict、merge_host_config(current: dict, rendered: dict, staged_servers: dict, prior_model: dict \| None, prior_apm: dict \| None) -> dict、validate_config(config: dict) -> None |
| host/opencode2/sync_models.py | Modify: 現行 managed_sha256 と純粋モデル生成の必要部分を単一入口から再利用。旧 V1 変換を廃止 |
| host/opencode2/sync_apm.py | Modify: stage、receipt、snapshot/adapter、CodeGraph 限定修復の必要な既存契約を保持し、APM native 定義生成との重複を除去 |
| host/opencode2/path_safety.py | Modify: 固定版と新旧 launcher の安全検証。Task 4 と共用 |
| sandbox/scripts/oc2_phase4_selection.py, oc2_phase4_assets.py, oc2_native.py | Modify only if needed: 共通カタログの明示選択を接続。独立 runtime と許可制約は維持 |
| tests/test_v3_config_contract.py, tests/test_host_v2_models.py, tests/test_host_v2_apm.py, sandbox/tests/test_v2_provider_security.py, sandbox/tests/test_oc2_plugin_mcp.py | Modify: 新規・既存回帰 |

- [ ] RED: test_host_preserves_existing_provider_set（9 Provider と claude-agent 許可）、test_default_model_is_preserved（openai/gpt-6-luna）、test_sandbox_cannot_inherit_unapproved_provider / test_sandbox_cannot_inherit_unapproved_plugin / test_sandbox_cannot_inherit_unapproved_mcp（common/Host の追加拒否）、test_existing_mcp_enablement_is_preserved（receipt 一致の false/true を保持）、test_new_mcp_is_disabled_by_default（true）、test_cf_portal_forced_disabled、test_external_managed_edit_stops（disabled 変更も hash mismatch で stop）、test_unmanaged_config_preserved_or_conflict_stops、test_config_generation_is_deterministic、test_check_does_not_modify_files、test_partial_promotion_blocks_retry（receipt 不一致で止まる）、test_no_secret_materialized を追加。temp HOME、mock APM、symlink fixture のみ。URL は tests/AGENTS.md に従い parse して比較。
- [ ] Run RED: PYTHONPATH=. uv run pytest tests/test_v3_config_contract.py tests/test_host_v2_apm.py tests/test_host_v2_models.py -q 。期待: 新規 API/制約の assertion failure。既存 PASS は維持。
- [ ] GREEN: 純粋 render/merge/validate と --target host|sandbox --check、--target host --apply --stage PATH、--target sandbox --render --output PATH を実装。APM の staged_servers を入力とし、モデル生成で MCP を再構築しない。Host は単一 writer、managed keys と非管理キーを区別。既存 receipt の source/hash/snapshot/adapter が一致しない場合は非0、強制無効・明示許可を優先。秘密を解決しない。§4.4 の再確認・排他・per-file atomic replace と不一致時停止を実装する。Sandbox は isolated output のみ。
- [ ] Run GREEN: RED と同じ pytest と PYTHONPATH=. uv run pytest sandbox/tests/test_v2_provider_security.py sandbox/tests/test_oc2_plugin_mcp.py -q 。期待 PASS、stage 以外の fixture write なし（明示 apply fixture 以外）。固定版 V2 の schema/native CLI 読込みの実証は実装時の別証拠で、今回未実施。
- [ ] Refactor: legacy provider/variant/env 変換を native 形式へ移管し重複実装を削減。コミット: Task 3 の変更ファイルとテストだけを stage し "refactor: render native V2 config safely"。Task 2/3 の不可分な変更は一つにまとめる。

## Task 4: Make とインストール・更新刷新

**Consumes:** Task 2 の version CLI / canonical lock、Task 3 の CLI / path safety、Task 1 の caller 一覧。
**Produces:** 設計 §6 の全公開 target と file map、既存 V2 private roots を使用する安全な標準名 launcher。実機移行は別承認。

| ファイル | 操作・責務 |
| --- | --- |
| Makefile | Modify: include/default goal のみ、既存 core/help 注入 |
| _mk/variables.mk, _mk/main.mk, _mk/setup.mk | Modify: paths、公開順序、uv bootstrap |
| _mk/apm.mk, _mk/opencode.mk, _mk/sync-agents.mk, _mk/mcp.mk, _mk/skills-adapters.mk | Modify: 固定版 install、stage replay、各配備 |
| _mk/claude.mk, _mk/codex.mk, _mk/antigravity.mk, _mk/gemini.mk, _mk/skillport.mk, _mk/ide-cursor.mk, _mk/ide-vscode.mk, _mk/idempotency.mk, _mk/help.mk, _mk/test.mk | Modify only for integration: 他 component と既存 public contract を保持 |
| host/opencode2/install.sh, host/opencode2/opencode2, host/opencode2/path_safety.py | Modify/reuse: installer の不可欠な guard、private launch、safe paths。source path 名変更は不要。旧実行名の削除は Task 5 の条件付き |
| tests/test_v3_make_contract.py | Create: fake CLI の履歴と移行 fixture |
| tests/test_host_opencode2.py | Modify: 既存 guard 回帰 |

- [ ] RED: test_setup_installs_pinned_versions（uv/APM/npm の指定版と順序）、test_setup_is_idempotent（同一版再実行で install なし）、test_sync_does_not_install_or_update（frozen のみ）、test_update_respects_pinned_versions、test_update_lock_explicit_only、test_failed_install_stops_dependent_steps、test_parallel_make_preserves_required_order（make -j8）、test_concurrent_apply_refused、test_doctor_is_read_only（HOME/checkout 不変、依存取得なし）、test_dotfiles_core_target_compatibility（all/setup/status/test/clean と実 caller）、test_migration_new_and_existing_v2_preserve_roots、test_migration_v1_collision_stops、test_migration_interrupted_identity_mismatch_stops、test_launcher_preserves_guards（XDG/env scrub/standalone/project/Claude/upgrade・uninstall・service・server 拒否）、test_launcher_rejects_unmanaged_symlink を追加。
- [ ] Run RED: PYTHONPATH=. uv run pytest tests/test_v3_make_contract.py tests/test_host_opencode2.py -q 。期待: 新規 v3 target/guard/標準名の assertion failure。既存 guard は PASS 維持。
- [ ] GREEN: §6 の file map と直列順序、--bootstrap-version uv と uv sync --locked、uv tool install apm-cli==0.39.1、npm private prefix @opencode/cli@2.4.2 を実装。npm の pinned allowScripts 以外を承認しない。既存 foreign binary を置換しない。通常 sync は frozen、update-lock のみ明示 non-frozen。APM stage は既存 lock と承認契約を守る。read-only target は一切 bootstrap しない。相互 invocation は一時排他と失敗時停止。旧 alias は新しい正規入口へ薄く委譲。
- [ ] GREEN: §5.1 と §7 の移行契約を fixture で実装。既存 XDG roots を維持し、標準 command 名切替だけを行う。衝突・未検証 native guard・DB 互換性リスクがある場合は該当起動/切替を閉じたまま旧環境保全。現行 env flags を消さず、追加 override と外部公開経路も拒否。実機への適用・認証・session migration は未承認。
- [ ] Run GREEN: RED と同じ pytest。期待 PASS、fake CLI trace が順序を満たす。make help と fixture 内 make -j8 setup/sync を実行し成功。実機 HOME で setup/update を実行しない。
- [ ] Refactor: 重複 APM 呼出・複雑な Make recipe の移植を除去。コミット: 上記 Make/host/tests の変更対象のみ stage し "refactor: simplify pinned V2 installation and Make workflows"。

## Task 5: 不要実装の削除

**Consumes:** Task 1 分類、Task 2〜4 の代替成功と安全契約。
**Produces:** V1 実行経路なし、既存安全 guard 保持、必要性のある独自実装のみ。

| ファイル | 操作・責務 |
| --- | --- |
| _scripts/generate-opencode-jsonc.py, _scripts/opencode-wrapper.sh | Delete if exclusively V1 and references replaced |
| _scripts/normalize_opencode_mcp_env.py | Delete if APM native env conversion regression passes |
| _scripts/sync_apm_all.py | Modify or delete after equivalent configured-profile orchestration and tracked-edit guard |
| host/opencode2/sync_models.py, sync_apm.py | Consolidate only after single entrypoint and all receipt/adapter/disabled/CodeGraph behavior pass |
| host/opencode2/opencode2, path_safety.py, install.sh | Retain required safety; remove only redundant coexistence naming/path code after §7 success. Real old binary/launcher retirement not authorized |
| tests/test_generate_opencode_jsonc.py, tests/test_normalize_opencode_mcp_env.py, _scripts/test-opencode-wrapper.sh | Delete only obsolete V1-only tests; transfer retained behavior to v3 tests before deleting |
| _mk/*.mk, tests/test_sync_apm_all.py, _scripts/test_configs_integrity.py | Modify: remove stale references, retain all other contract tests |

- [ ] RED: add test_no_v1_managed_execution_path and test_retained_safety_and_external_aliases in tests/test_v3_make_contract.py. Assert actual reachable Make/CLI routes, not mere historical V1 string absence. Expect old route assertion failure.
- [ ] Run RED: PYTHONPATH=. uv run pytest tests/test_v3_make_contract.py -k 'no_v1 or retained_safety' -q 。
- [ ] GREEN: remove classified obsolete files/paths only after callers and replacement confirmed. Use git grep with exact removed paths and entrypoints; remaining doc history is not execution. Preserve existing sync-apm-all tracked edit protection, configured profiles, stopped-on-first-error semantics and live Sandbox exclusion. Do not delete private roots, guard or backup mechanisms.
- [ ] Run GREEN: same pytest plus PYTHONPATH=. uv run pytest tests/test_sync_apm_all.py tests/test_v3_config_contract.py tests/test_v3_make_contract.py -q (if an obsolete test file is deleted, invoke its retained tests in v3 file instead). Expected PASS, zero V1 execution paths, no unmanaged overwrite.
- [ ] Refactor and commit: stage only justified deletions and reference/coverage changes; "refactor: remove obsolete V1 and duplicate adapters"。残存 safety 実装を件数削減のために消さない。

## Task 6: 統合検証・ドキュメント・CI

**Consumes:** Task 2〜5 の integrated branch。**Produces:** 統合証拠、日本語運用・移行文書、Before/After、Owner Checkpoint。

| ファイル | 操作・責務 |
| --- | --- |
| README.md, host/opencode2/README.md, sandbox/README.md, _docs/guides/opencode.md | Modify existing paths if present: V2/Make/移行の実契約 |
| .apm/instructions/ の該当生成元、AGENTS.md | Modify source then compile: SSOT・MCP 配備説明 |
| 既存 MCP/各 harness/Sandbox ガイド、_mk/help.mk | Modify: 既存 target と未検証状態 |
| tests/test_v3_config_contract.py, tests/test_v3_make_contract.py, .github/workflows/ci.yml | Modify: integration contract と固定版 frozen CI |

- [ ] RED: test_v3_end_to_end_fake_setup in tests/test_v3_make_contract.py。隔離 HOME/checkout、fake installer/APM、既存 V2/共存/中断 fixture で全順序・state 保持・他 harness 配備・Sandbox 非変更を assert。未接続の経路があれば RED failure、既に通る場合は統合証拠として維持。
- [ ] Run: PYTHONPATH=. uv run pytest tests/test_v3_make_contract.py -k end_to_end -q 。期待: 不足した wiring のみ失敗、または既存 PASS。
- [ ] GREEN: Task 2〜5 の wiring 不足のみ修正し、README/既存ガイド/AGENTS 生成元を日本語で実装と一致させる。新規設計判断や機能を追加しない。
- [ ] Run GREEN: PYTHONPATH=. uv run pytest tests/test_v3_make_contract.py -k end_to_end -q、make test-integrity、make test、PYTHONPATH=. uv run pytest sandbox/tests/test_v2_provider_security.py sandbox/tests/test_oc2_plugin_mcp.py -q 。期待全 PASS。隔離環境で固定版 V2 の --version/--standalone と config discovery、APM install --frozen/compile/audit --ci を検証し、通常同期の lock 不変を確認。認証/推論/実 Plugin load/DB migration の未実行を PASS としない。実機操作は別承認。
- [ ] Before/After を同一定義で比較。Python/Shell/Make の数・行数、Make target、変換/V1 経路、版定義箇所。生成物・外部依存・テストは区別。Refactor は必要な wiring と docs に限定。
- [ ] Commit: 上記 docs/CI/test の変更だけを stage し "docs: align v3 operation and verify integration"。承認済み実装作業内の一つの PR にまとめ、CI の対象 HEAD と結果を記録する。実装終了時の残余リスク、未実行事項、未承認事項を提示し停止する。

## Git・実行方式・停止

コミット候補は SSOT/APM、V2 設定、Make、削除、検証/文書。依存する変更は無理に分割せず、テスト可能な単位でコミットする。原則一つの実装 PR。

Native execution (superpowers:executing-plans) を推奨。SSOT・設定生成・Make・削除が密接に関連するため、全体の参照関係を保った実装を優先する。独立レビューは必要性に応じ、機械的な追加レビュー・是正循環は禁止する。

D01〜D10 は承認済み。R1.1 の安全契約・具体計画は限定是正の成果で、実装開始は未承認。fixed-version env guard、実配備、canonical/target lock replay、DB/認証継続は NOT_VERIFIED。必要に応じて Owner が既存 guard 維持・制限付き前進・該当操作停止を選択する。実装 HOLD、マージ・ホスト適用・稼働 Sandbox 変更・リリース HOLD を維持し、Human Owner Checkpoint で停止する。自動再レビューは行わない。
