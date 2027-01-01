# ============================================================
# Antigravity: インストール・設定 (New Version)
# ============================================================

# URLs
ANTIGRAVITY_IDE_URL := https://edgedl.me.gvt1.com/edgedl/release2/j0qc3/antigravity/stable/2.0.1-4861014005645312/linux-x64/Antigravity%20IDE.tar.gz
ANTIGRAVITY_HUB_URL := https://storage.googleapis.com/antigravity-public/antigravity-hub/2.0.1-6566078776737792/linux-x64/Antigravity.tar.gz
ANTIGRAVITY_CLI_CMD := curl -fsSL https://antigravity.google/cli/install.sh | bash

# Paths
ANTIGRAVITY_OPT_DIR := $(HOME)/.local/opt/antigravity
ANTIGRAVITY_BIN_DIR := $(HOME)/.local/bin
ANTIGRAVITY_TMP_DIR := $(REPO_ROOT)/.tmp/antigravity

ANTIGRAVITY_CONFIG_DIR := $(HOME)/.gemini/antigravity-cli
ANTIGRAVITY_MCP_PATH := $(ANTIGRAVITY_CONFIG_DIR)/mcp_config.json
ANTIGRAVITY_SETTINGS_PATH := $(ANTIGRAVITY_CONFIG_DIR)/settings.json
ANTIGRAVITY_APM_ROOT ?= $(REPO_ROOT)
ANTIGRAVITY_PROJECT_MCP_CONFIG ?= $(ANTIGRAVITY_APM_ROOT)/.agents/mcp_config.json
APM_COMMAND ?= apm

# プロジェクト内で管理されるマスター設定
PROJECT_SETTINGS_CONFIG := $(REPO_ROOT)/antigravity/settings.json

.PHONY: install-antigravity install-antigravity-ide install-antigravity-hub install-antigravity-cli
.PHONY: setup-antigravity setup-antigravity-mcp setup-antigravity-mcp-impl \
        sync-antigravity sync-antigravity-mcp uninstall-antigravity check-antigravity \
        sync-antigravity-mcp-body \
        clean-antigravity-install

# Antigravity一式をインストール
install-antigravity: install-antigravity-ide install-antigravity-hub install-antigravity-cli sync-antigravity ## Antigravity一式をインストールして設定を同期

install-antigravity-ide: ## Antigravity IDE をインストール
	@echo "🎨 Installing Antigravity IDE..."
	@mkdir -p "$(ANTIGRAVITY_OPT_DIR)/ide" "$(ANTIGRAVITY_TMP_DIR)" "$(ANTIGRAVITY_BIN_DIR)"
	@curl -fSL --retry 3 --retry-delay 2 --max-time 60 "$(ANTIGRAVITY_IDE_URL)" -o "$(ANTIGRAVITY_TMP_DIR)/ide.tar.gz"
	@tar -xzf "$(ANTIGRAVITY_TMP_DIR)/ide.tar.gz" -C "$(ANTIGRAVITY_OPT_DIR)/ide" --strip-components=1
	@ln -sfn "$(ANTIGRAVITY_OPT_DIR)/ide/antigravity-ide" "$(ANTIGRAVITY_BIN_DIR)/antigravity-ide"
	@echo "✅ Antigravity IDE installed to $(ANTIGRAVITY_OPT_DIR)/ide"

install-antigravity-hub: ## Antigravity Hub をインストール
	@echo "🔗 Installing Antigravity Hub..."
	@mkdir -p "$(ANTIGRAVITY_OPT_DIR)/hub" "$(ANTIGRAVITY_TMP_DIR)" "$(ANTIGRAVITY_BIN_DIR)"
	@curl -fSL --retry 3 --retry-delay 2 --max-time 60 "$(ANTIGRAVITY_HUB_URL)" -o "$(ANTIGRAVITY_TMP_DIR)/hub.tar.gz"
	@tar -xzf "$(ANTIGRAVITY_TMP_DIR)/hub.tar.gz" -C "$(ANTIGRAVITY_OPT_DIR)/hub" --strip-components=1
	@ln -sfn "$(ANTIGRAVITY_OPT_DIR)/hub/antigravity-hub" "$(ANTIGRAVITY_BIN_DIR)/antigravity-hub"
	@echo "✅ Antigravity Hub installed to $(ANTIGRAVITY_OPT_DIR)/hub"

install-antigravity-cli: ## Antigravity CLI をインストール
	@echo "💻 Installing Antigravity CLI..."
	@$(ANTIGRAVITY_CLI_CMD)
	@echo "✅ Antigravity CLI installed"

# F-002: 非 frozen の full install (lock を書き換え、解決を再実行する) を
# 廃止し、MCP 再生成は frozen stage replay (sync-antigravity-mcp) に一本化。
# skills は SSOT exports (canonical install) と setup-skill-adapters の配備、
# instructions は explicit-only compile が引き続き担う。
sync-antigravity: sync-codex-apm-seed ## Antigravity用の設定を生成して同期 (MCP: frozen stage replay)
	@echo "🔄 Generating Antigravity MCP config using the frozen SSOT replay..."
	@$(MAKE) --no-print-directory sync-antigravity-mcp
	@$(MAKE) --no-print-directory seed-runtime-skills
	@$(MAKE) setup-skill-adapters
	@$(APM_COMMAND) compile --target antigravity --root "$(ANTIGRAVITY_APM_ROOT)"
	@$(MAKE) setup-antigravity

# A-1: MCP 生成 runner は compile と同じ APM 呼び出し ($APM_COMMAND) と同一の
# APM root ($ANTIGRAVITY_APM_ROOT) を使用する。ただし make 変数 APM_COMMAND の
# 既定値 ("apm") を runner に押し付けない: Makefile の既定値だけ空で渡し、runner
# 側の HOST_V2_APM_BIN フォールバック (オフライン契約テストの harness 差し込み)
# を維持する。値ではなく origin を見て、明示指定された "apm" は保持する。
ANTIGRAVITY_RUNNER_APM_COMMAND = $(if $(filter file,$(origin APM_COMMAND)),,$(APM_COMMAND))

# F-002: Antigravity の MCP は apm.yml SSOT の frozen stage replay のみから
# 再生成する (lock 不変・--force なし・検証済み成果物のみ配備)。
sync-antigravity-mcp: ## Antigravity 向けMCPをSSOTから frozen stage replay で生成
	@$(call v3_apm_shared,sync-antigravity-mcp-body)

sync-antigravity-mcp-body:
	@$(MAKE) --no-print-directory sync-codex-apm-seed
	@if [ -f ".env" ]; then \
		set -a; . ./.env; set +a; \
		APM_COMMAND="$(ANTIGRAVITY_RUNNER_APM_COMMAND)" ANTIGRAVITY_APM_ROOT="$(ANTIGRAVITY_APM_ROOT)" \
		python3 -B "$(REPO_ROOT)/_scripts/sync_antigravity_mcp.py"; \
	else \
		APM_COMMAND="$(ANTIGRAVITY_RUNNER_APM_COMMAND)" ANTIGRAVITY_APM_ROOT="$(ANTIGRAVITY_APM_ROOT)" \
		python3 -B "$(REPO_ROOT)/_scripts/sync_antigravity_mcp.py"; \
	fi

# Antigravityの設定を同期
setup-antigravity: ## 生成された設定をAntigravityのグローバル設定にリンク
	@echo "🔧 Synchronizing Antigravity config..."
	@mkdir -p "$(ANTIGRAVITY_CONFIG_DIR)/skills"
	@# Remove old agent-skills link if exists
	@rm -f "$(ANTIGRAVITY_CONFIG_DIR)/skills/agent-skills"
	@# Remove stale skill links before recreating current links
	@if [ -d "$(ANTIGRAVITY_CONFIG_DIR)/skills" ]; then \
		for link in "$(ANTIGRAVITY_CONFIG_DIR)/skills"/*; do \
			[ -L "$$link" ] || continue; \
			target=$$(readlink "$$link"); \
			if [ ! -e "$$link" ] || { \
				[ "$$target" != "$${target#$(REPO_ROOT)/agent-skills/custom/}" ] && \
				[ ! -d "$(REPO_ROOT)/agent-skills/custom/$$(basename "$$link")" ]; \
			} || { \
				[ "$$target" != "$${target#$(REPO_ROOT)/.agents/skills/}" ] && \
				[ ! -d "$(REPO_ROOT)/.agents/skills/$$(basename "$$link")" ]; \
			}; then \
				rm -f "$$link"; \
			fi; \
		done; \
	fi
	@# グローバルスキルのリンク作成 (custom/ と .agents/skills/ 内のスキルをフラットに配置)
	@if [ -d "$(REPO_ROOT)/agent-skills/custom" ]; then \
		for dir in "$(REPO_ROOT)/agent-skills/custom"/*; do \
			[ -d "$$dir" ] || continue; \
			name=$$(basename "$$dir"); \
			ln -sfn "$$dir" "$(ANTIGRAVITY_CONFIG_DIR)/skills/$$name"; \
		done; \
	fi
	@if [ -d "$(REPO_ROOT)/.agents/skills" ]; then \
		for dir in "$(REPO_ROOT)/.agents/skills"/*; do \
			[ -d "$$dir" ] || continue; \
			name=$$(basename "$$dir"); \
			ln -sfn "$$dir" "$(ANTIGRAVITY_CONFIG_DIR)/skills/$$name"; \
		done; \
	fi
	@echo "✅ Linked all skills to $(ANTIGRAVITY_CONFIG_DIR)/skills/"
	@# settings.jsonのリンク作成
	@if [ -f "$(PROJECT_SETTINGS_CONFIG)" ]; then \
		if [ -L "$(ANTIGRAVITY_SETTINGS_PATH)" ]; then \
			if [ "$$(readlink "$(ANTIGRAVITY_SETTINGS_PATH)")" != "$(PROJECT_SETTINGS_CONFIG)" ]; then \
				backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(ANTIGRAVITY_SETTINGS_PATH)") || exit $$?; \
				echo "⚠️  Existing settings symlink backed up to: $$backup"; \
			fi; \
		elif [ -e "$(ANTIGRAVITY_SETTINGS_PATH)" ]; then \
			backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(ANTIGRAVITY_SETTINGS_PATH)") || exit $$?; \
			echo "⚠️  Existing settings backed up to: $$backup"; \
		fi; \
		ln -sfn "$(PROJECT_SETTINGS_CONFIG)" "$(ANTIGRAVITY_SETTINGS_PATH)"; \
		echo "✅ Linked: $(ANTIGRAVITY_SETTINGS_PATH) -> $(PROJECT_SETTINGS_CONFIG)"; \
	fi
	@$(MAKE) --no-print-directory setup-antigravity-mcp

setup-antigravity-mcp: ## APM生成MCP設定をAntigravity CLIへリンク
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --link-run -- \
		$(MAKE) --no-print-directory setup-antigravity-mcp-impl

setup-antigravity-mcp-impl:
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --require-link-lock
	@mkdir -p "$(ANTIGRAVITY_CONFIG_DIR)"
	@if [ -f "$(ANTIGRAVITY_PROJECT_MCP_CONFIG)" ]; then \
		if [ -L "$(ANTIGRAVITY_MCP_PATH)" ]; then \
			if [ "$$(readlink "$(ANTIGRAVITY_MCP_PATH)")" != "$(ANTIGRAVITY_PROJECT_MCP_CONFIG)" ]; then \
				backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(ANTIGRAVITY_MCP_PATH)") || exit $$?; \
				echo "⚠️  Existing symlink backed up to: $$backup"; \
			fi; \
		elif [ -e "$(ANTIGRAVITY_MCP_PATH)" ]; then \
			backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(ANTIGRAVITY_MCP_PATH)") || exit $$?; \
			echo "⚠️  Existing config backed up to: $$backup"; \
		fi; \
		ln -sfn "$(ANTIGRAVITY_PROJECT_MCP_CONFIG)" "$(ANTIGRAVITY_MCP_PATH)"; \
		echo "✅ Linked: $(ANTIGRAVITY_MCP_PATH) -> $(ANTIGRAVITY_PROJECT_MCP_CONFIG)"; \
	else \
		echo "⚠️  Project MCP config not found: $(ANTIGRAVITY_PROJECT_MCP_CONFIG)"; \
		echo "ℹ️  Run the SSOT frozen replay instead: make sync-antigravity-mcp."; \
	fi

# Antigravityの状態確認
check-antigravity: ## Antigravityの状態確認
	@echo "🔍 Antigravityの状態確認..."
	@for bin in antigravity antigravity-ide antigravity-hub; do \
		if command -v $$bin >/dev/null 2>&1; then \
			echo "✅ $$bin: $$(command -v $$bin)"; \
		else \
			echo "❌ $$bin: Not found in PATH"; \
		fi; \
	done
	@echo "🔗 Config Sync Status:"
	@if [ -L "$(ANTIGRAVITY_MCP_PATH)" ]; then \
		target=$$(readlink -f "$(ANTIGRAVITY_MCP_PATH)"); \
		if [ "$$target" = "$$(readlink -f $(ANTIGRAVITY_PROJECT_MCP_CONFIG))" ]; then \
			echo "✅ Sync MCP: OK ($(ANTIGRAVITY_MCP_PATH) -> PROJECT)"; \
		else \
			echo "⚠️  Sync MCP: Misaligned ($$target)"; \
		fi; \
	elif [ -e "$(ANTIGRAVITY_MCP_PATH)" ]; then \
		echo "⚠️  Sync MCP: Not a symbolic link (manual config exists)"; \
	else \
		echo "❌ Sync MCP: Not configured"; \
	fi
	@if [ -L "$(ANTIGRAVITY_SETTINGS_PATH)" ]; then \
		target=$$(readlink -f "$(ANTIGRAVITY_SETTINGS_PATH)"); \
		if [ "$$target" = "$$(readlink -f $(PROJECT_SETTINGS_CONFIG))" ]; then \
			echo "✅ Sync Settings: OK ($(ANTIGRAVITY_SETTINGS_PATH) -> PROJECT)"; \
		else \
			echo "⚠️  Sync Settings: Misaligned ($$target)"; \
		fi; \
	elif [ -e "$(ANTIGRAVITY_SETTINGS_PATH)" ]; then \
		echo "⚠️  Sync Settings: Not a symbolic link (manual config exists)"; \
	else \
		echo "❌ Sync Settings: Not configured"; \
	fi

# Antigravityのアンインストール
uninstall-antigravity: ## Antigravity一式をアンインストール
	@echo "🗑️  Uninstalling Antigravity..."
	@rm -rf "$(ANTIGRAVITY_OPT_DIR)"
	@rm -f "$(ANTIGRAVITY_BIN_DIR)/antigravity-ide"
	@rm -f "$(ANTIGRAVITY_BIN_DIR)/antigravity-hub"
	@rm -f "$(ANTIGRAVITY_MCP_PATH)"
	@rm -f "$(ANTIGRAVITY_SETTINGS_PATH)"
	@echo "⚠️  CLI (antigravity) は個別に削除してください"
	@echo "✅ Uninstalled Antigravity binaries and links"

.PHONY: clean-antigravity-install
clean-antigravity-install: ## Antigravityのインストール用一時ファイルを削除
	@echo "🧹 Cleaning Antigravity installation temporary files..."
	@rm -rf "$(ANTIGRAVITY_TMP_DIR)"
	@echo "✅ Cleaned"
