# ============================================================
# main.mk: V3 公開入口 (all/install/setup/sync/update/update-lock/
# check/check-updates/doctor/status) と直列 impl チェーン
# ============================================================

.PHONY: all install install-agents install-ides setup setup-agents setup-ides \
        link clean-internal lint init sync update update-lock check check-updates \
        secrets status clean configure-git-ignore doctor \
        setup-impl update-impl sync-impl update-lock-impl \
        sync-impl-body profile-plan-impl profile-stage-impl \
        profile-client-stage-impl profile-plan-body profile-stage-body \
        profile-client-stage-body update-lock-body \
        install-apm-impl install-opencode-impl update-apm-impl update-opencode-impl \
        sync-preflight sync-apm-stage sync-apm-stage-impl sync-profiles \
        sync-host-tui check-host-tui

# --- Standard Entry Points (V3) ---
all: setup ## [完全セットアップ] bootstrap、固定版インストール、SSOT 同期を一括実行する

install: install-apm install-opencode ## 固定版ツール (APM / OpenCode V2) のみをインストールする

init: setup ## [初回] 依存構築と初期設定

setup: ## [初回構築] bootstrap → 固定版 install → sync を排他実行する
	@$(call v3_locked,setup-impl)

# --- Internal steps: F-003 (profile judgment) and F-005 (sync delegation) --
# The sync chain is one serial recipe line: the read-only configured-profile
# judgment (sync_apm_all.py --print-profiles) validates the SSOT and the
# tracked generated files BEFORE the stage install, then the deployment gets
# its judgment as command-line variables. A judgment failure stops all
# follow-up steps.

setup-impl:
	@$(MAKE) --no-print-directory bootstrap
	@$(MAKE) --no-print-directory setup-apm-env
	@$(MAKE) --no-print-directory install-apm-impl
	@$(MAKE) --no-print-directory install-opencode-impl
	@$(MAKE) --no-print-directory sync-impl
	$(Q_ECHO) "✅ dotfiles-ai の全設定が適用されました"

update: ## [明示更新] SSOT 固定版へ更新し、sync する (依存解決の暗黙 refresh なし)
	@$(call v3_locked,update-impl)

update-impl:
	@$(MAKE) --no-print-directory bootstrap
	@$(MAKE) --no-print-directory update-apm-impl
	@$(MAKE) --no-print-directory update-opencode-impl
	@$(MAKE) --no-print-directory sync-impl
	$(Q_ECHO) "✅ dotfiles-ai の明示更新が完了しました"

sync: ## [同期] frozen lockfile リプレイと設定配備 (ツールの暗黙更新・git pull なし)
	@$(call v3_locked,sync-impl)

sync-impl:
	@$(call v3_apm_shared,sync-impl-body)

sync-impl-body: sync-preflight
	@mode=$$(.venv/bin/python -B _scripts/profile_deploy.py --mode) || exit 1; \
	if [ "$$mode" = profile ]; then \
		.venv/bin/python -B _scripts/profile_deploy.py && \
		touch "$(REPO_ROOT)/.last_sync" && \
		echo "✅ sync: Runtime Profile の同期が完了しました"; \
	elif [ "$$mode" = legacy ]; then \
		$(MAKE) --no-print-directory sync-legacy-impl; \
	else exit 1; fi

.PHONY: sync-legacy-impl
sync-legacy-impl:
	@test "$$(.venv/bin/python -B _scripts/profile_deploy.py --mode)" = legacy || { echo "Runtime Profile required" >&2; exit 1; }
	@v3_profiles=$$(.venv/bin/python -B _scripts/sync_apm_all.py --print-profiles) || exit 1; \
	eval "$$v3_profiles"; \
	{ $(MAKE) --no-print-directory sync-apm-stage && \
	$(MAKE) --no-print-directory sync-profiles \
		AGENT_TARGETS="$${V3_SYNC_AGENT_TARGETS:-}" \
		V3_SYNC_CLAUDE="$${V3_SYNC_CLAUDE:-0}" \
		V3_SYNC_ANTIGRAVITY="$${V3_SYNC_ANTIGRAVITY:-0}"; } && \
	touch "$(REPO_ROOT)/.last_sync" && \
	echo "✅ sync: SSOT からの同期が完了しました"

# Read-only candidate command; never invokes an installer or a live writer.
.PHONY: profile-plan profile-stage profile-client-stage profile-sync
profile-plan: ## [Runtime Profile] Personal / Work の実効候補を表示（配備なし）
	@$(MAKE) --no-print-directory profile-plan-impl

profile-plan-impl:
	@$(call v3_apm_shared,profile-plan-body)

profile-plan-body:
	@.venv/bin/python -B _scripts/profile_stage.py

profile-stage: ## [Runtime Profile] 隔離 Host frozen replay と候補検証（配備なし）
	@$(MAKE) --no-print-directory profile-stage-impl

profile-stage-impl:
	@$(call v3_apm_shared,profile-stage-body)

profile-stage-body:
	@.venv/bin/python -B _scripts/profile_stage.py --replay-host

profile-client-stage: ## [Runtime Profile] 全クライアントの隔離候補検証
	@$(MAKE) --no-print-directory profile-client-stage-impl

profile-client-stage-impl:
	@$(call v3_apm_shared,profile-client-stage-body)

profile-client-stage-body:
	@.venv/bin/python -B _scripts/profile_stage.py --replay-clients

profile-sync: sync ## [Runtime Profile] canonical sync の別名

check-host-tui: ## [Host V2] Native TUI Plugin の固定版設定を確認する (offline)
	@.venv/bin/python -B host/opencode2/sync_tui.py --check

sync-host-tui: ## [Host V2] Native TUI Plugin のみを cli.json に同期する
	@.venv/bin/python -B host/opencode2/sync_tui.py --apply

update-lock: ## [lock 更新] クリーンな作業木から隔離 worktree で lock を再生成する
	@$(MAKE) --no-print-directory update-lock-impl

check: doctor ## [整合確認] 読み取り専用の整合性確認・診断

check-updates: ## [更新確認] 固定版と最新リリースの比較のみ (書込みなし)
	@echo "🔍 固定版と最新リリースを確認中 (読み取り専用)..."
	@echo "  apm-cli (pinned): $(APM_VERSION)"
	@echo "  @opencode/cli (pinned): $(OPENCODE_CLI_VERSION)"
	@LATEST=$$(npm show @opencode/cli version 2>/dev/null || echo unknown); \
	echo "  @opencode/cli (latest): $$LATEST"; \
	if [ -n "$(OPENCODE_CLI_VERSION)" ] && [ "$$LATEST" = "$(OPENCODE_CLI_VERSION)" ]; then \
		echo "  ✅ OpenCode は固定版どおり最新です"; \
	else \
		echo "  ℹ️  更新が必要な場合は make update で明示適用してください (sync は更新しません)"; \
	fi

# --- Legacy component entries (setup/update の連鎖からは除外。単独実行用) ---
install-agents:
	$(Q_ECHO) "📦 dotfiles-ai エージェントバイナリをインストール中..."
	$(MAKE) install-packages-claude-code
	$(MAKE) install-packages-gemini-cli
	$(MAKE) install-packages-codex
	$(MAKE) install-packages-opencode
	$(MAKE) install-packages-opcode
	$(MAKE) install-codegraph

install-ides:
	$(Q_ECHO) "📦 dotfiles-ai IDE ツールをインストール中..."
	$(MAKE) install-packages-cursor

setup-agents:
	$(Q_ECHO) "🚀 dotfiles-ai エージェント設定をセットアップ中..."
	@if [ ! -d node_modules ]; then \
		if [ -f package-lock.json ]; then \
			npm ci; \
		else \
			npm install; \
		fi \
	fi
	$(MAKE) setup-claude
	#	$(MAKE) setup-gemini  # disabled: Gemini CLI integration disabled (see apm.yml targets:)
	$(MAKE) setup-codex
	$(MAKE) setup-opencode
	$(MAKE) setup-antigravity
	$(MAKE) setup-codegraph

setup-ides:
	$(Q_ECHO) "🚀 dotfiles-ai IDE 設定をセットアップ中..."
	#	$(MAKE) setup-cursor  # disabled: Cursor IDE integration disabled (see apm.yml targets:)
	#	$(MAKE) setup-vscode  # disabled: VSCode integration disabled (see apm.yml targets:)

link: setup
	@echo "🔗 dotfiles-ai をリンク中 (Handled in setup targets)"

clean-internal:
	@echo "🧹 dotfiles-ai をクリーンアップ中..."
	-$(MAKE) uninstall-claude
	-$(MAKE) uninstall-gemini
	-$(MAKE) uninstall-codex
	-$(MAKE) uninstall-antigravity
	-$(MAKE) uninstall-skillport
	-$(MAKE) uninstall-mcp
	-$(MAKE) uninstall-codegraph
	-$(MAKE) uninstall-cursor FORCE=true
	-$(MAKE) uninstall-vscode FORCE=true
	@# NOTE: uninstall-opencode は旧 V1 ~/.opencode / ~/.config/opencode を削除する
	@# ため、既存データ保全の契約上 clean 連鎖から除外した (V1 は管理対象外)。

lint: ## Run Ruff and Mypy on .
	@echo "🔍 . に対して Ruff と Mypy を実行中..."
	@if command -v uv >/dev/null 2>&1; then \
		$(PYTHON) ruff check . --exclude oss && $(PYTHON) mypy --exclude '(^|/)(oss/|opencode/skills/)' .; \
	else \
		ruff check . --exclude oss && mypy --exclude '(^|/)(oss/|opencode/skills/)' .; \
	fi

# --- Workflow Guide Targets (Help Integration & Parent Compatibility) ---

secrets: ## [機密] BitワードenからAPIキー等の機密情報を取得 (このリポジトリでは未実装)
	@echo "ℹ️  secrets: Bitwarden からの取得機能はこのリポジトリには実装されていません。"
	@echo "   手動で .env や API キーを確認してください。"

status: ## [確認] 全コンポーネントの状態を一括表示
	@echo "--- Repository Status ---"
	@git status -s
	@echo ""
	@echo "--- Agent Status ---"
	@$(MAKE) -s check-opencode
	@$(MAKE) -s check-claude
	@$(MAKE) -s check-gemini
	@$(MAKE) -s check-codex
	@$(MAKE) -s check-antigravity
	@# NOTE: check-skillport / check-cursor-version はネットワーク参照を含むため
	@# status (読み取り専用・オフライン契約) の連鎖からは除外した。単独実行は可。
	@echo ""
	@echo "--- Action Required Check ---"
	@$(MAKE) -s doctor

doctor: ## [診断] 設定の不備や同期が必要な箇所を特定し、解決策を提示する
	$(Q_ECHO) "🩺 システム診断を実行中..."
	@# 1. .env check
	@if [ ! -f .env ]; then \
		echo "❌ [ACTION REQUIRED] .env ファイルが見つかりません。'make init-env' を実行してください。"; \
	fi
	@# 2. Sync check (skills vs agents)
	@LATEST_SKILL=$$(find agent-skills -type f -name "*.md" -printf '%%T@ %%p\n' 2>/dev/null | sort -n | tail -1 | cut -d' ' -f2-); \
	LATEST_CMD=$$(find agent-commands -type f -name "*.md" -printf '%%T@ %%p\n' 2>/dev/null | sort -n | tail -1 | cut -d' ' -f2-); \
	LAST_SYNC_FILE="$(REPO_ROOT)/.last_sync"; \
	if [ -f "$$LAST_SYNC_FILE" ]; then \
		if [ -n "$$LATEST_SKILL" ] && [ "$$LATEST_SKILL" -nt "$$LAST_SYNC_FILE" ]; then \
			echo "⚠️  [ACTION REQUIRED] スキルが変更されています。'make sync' を実行してください。"; \
		elif [ -n "$$LATEST_CMD" ] && [ "$$LATEST_CMD" -nt "$$LAST_SYNC_FILE" ]; then \
			echo "⚠️  [ACTION REQUIRED] コマンドが変更されています。'make sync' を実行してください。"; \
		fi; \
	elif [ -n "$$LATEST_SKILL" ] || [ -n "$$LATEST_CMD" ]; then \
		echo "⚠️  [ACTION REQUIRED] 同期が一度も実行されていません。'make sync' を実行してください。"; \
	fi
	@# 4. Direct MCP runtime check
	@missing_runtime=""; \
	for cmd in uv npx; do \
		if ! command -v $$cmd >/dev/null 2>&1; then \
			missing_runtime="$$missing_runtime $$cmd"; \
		fi; \
	done; \
	if [ -n "$$missing_runtime" ]; then \
		echo "⚠️  [ACTION REQUIRED] Direct MCP runtime が見つかりません:$$missing_runtime。'make setup' を実行してください。"; \
	fi
	@# 5. GitHub MCP server binary check
	@if ! command -v github-mcp-server >/dev/null 2>&1; then \
		echo "⚠️  [ACTION REQUIRED] github-mcp-server バイナリが見つかりません。'go install github.com/github/github-mcp-server/cmd/github-mcp-server@latest' を実行してください。"; \
	fi
	@# 6. Pinned version report (read-only)
	@.venv/bin/python -B _scripts/generate-config.py --versions 2>/dev/null || true
	$(Q_ECHO) "✅ 診断完了"

clean: ## 生成されたアーティファクトとキャッシュを削除 (既存データ・V1 領域は削除しない)
	@echo "🧹 クリーンアップ中..."
	@$(MAKE) -s clean-legacy 2>/dev/null || true
	@$(MAKE) -s clean-sync-artifacts 2>/dev/null || true
	@# _mk/main.mk の clean-internal を呼び出し
	@$(MAKE) -s clean-internal 2>/dev/null || true
	@rm -rf build/ dist/ *.pyc __pycache__ .ruff_cache .mypy_cache
	@echo "[i] Preserved runtime skills directory: $(RUNTIME_SKILLS_DIR)"
	@# バグでできた特殊フォルダの削除（シングルクォートで変数展開を防ぐ）
	@rm -rf '$(REPO_ROOT)/$$' '$(REPO_ROOT)/$${HOME}' '$(REPO_ROOT)/$${env:HOME}'
	@echo "✅ クリーンアップが完了しました"

# --- Local Git Ignore Configuration ---
configure-git-ignore: ## [.git] .gitignore_template をグローバル設定に同期する
	@echo "🔄 グローバル gitignore を同期中..."
	@mkdir -p $(HOME)/.config/git
	@cp .gitignore_template $(HOME)/.config/git/ignore
	@git config --global core.excludesfile $(HOME)/.config/git/ignore
	@echo "✅ グローバル除外設定を同期しました: $(HOME)/.config/git/ignore"
