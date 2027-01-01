# ============================================================
# Codex CLI セットアップ用Makefile
# ~/.codex ディレクトリの管理と設定ファイルの同期を担当
# ============================================================

HOME_DIR ?= $(HOME)
REPO_ROOT ?= $(CURDIR)
CODEX_DOT_DIR := $(HOME_DIR)/.codex
CODEX_REPO_DIR := $(REPO_ROOT)/codex
CODEX_APM_ROOT ?= $(REPO_ROOT)
CODEX_APM_CONFIG ?= $(CODEX_APM_ROOT)/.codex/config.toml
CODEX_GLOBAL_CONFIG ?= $(CODEX_DOT_DIR)/config.toml
CODEX_SEED_CONFIG ?= $(CODEX_REPO_DIR)/config.toml
APM_COMMAND ?= apm

.PHONY: setup-codex sync-codex sync-codex-apm-seed sync-codex-apm-seed-impl \
        sync-codex-impl sync-codex-apm-mcp sync-codex-apm-mcp-impl \
        sync-codex-apm-seed-body sync-codex-apm-mcp-body \
        uninstall-codex check-codex install-packages-codex

# Codex CLI のインストール
install-packages-codex: ## Codex CLI のインストール / アップデート
	@echo "🧠 Codex CLI のバージョンを確認中..."
	@if ! command -v npm >/dev/null 2>&1; then \
		echo "❌ npm が見つかりません。先に Node.js/npm をインストールしてください"; \
		exit 1; \
	fi
	@LATEST_VERSION=$$(npm show @openai/codex version 2>/dev/null || echo "error"); \
	CURRENT_VERSION=$$(codex --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1 || echo "none"); \
	if [ "$$LATEST_VERSION" != "error" ] && [ "$$CURRENT_VERSION" = "$$LATEST_VERSION" ]; then \
		echo "✅ Codex CLI は既に最新バージョン ($$CURRENT_VERSION) がインストールされています。"; \
		exit 0; \
	fi; \
	if [ "$$LATEST_VERSION" = "error" ]; then \
		echo "⚠️  最新バージョンの取得に失敗しました。インストールを試行します..."; \
		INSTALL_PKG="@openai/codex"; \
	else \
		if [ "$$CURRENT_VERSION" = "none" ]; then \
			echo "📦 Codex CLI を新規インストールします (バージョン: $$LATEST_VERSION)"; \
		else \
			echo "🔄 Codex CLI をアップデートします ($$CURRENT_VERSION -> $$LATEST_VERSION)"; \
		fi; \
		INSTALL_PKG="@openai/codex@$$LATEST_VERSION"; \
	fi; \
	if ! npm install -g "$$INSTALL_PKG"; then \
		echo "❌ Codex CLI のインストールに失敗しました"; \
		exit 1; \
	fi
# Codex CLI のセットアップ
setup-codex: ## ~/.codex を実体化し、APM生成設定をグローバルにリンクする
	@echo "🚀 Codex CLI のセットアップを開始..."
	@# F-003: 既存の生成済み project config があっても APM frozen replay を
	@# 実行し、SSOT の MCP 定義変更を反映する (--target codex は lockfile と
	@# 廃止済みの root opencode.json を書き換えない; 冪等, drift は fail-closed)。
	@$(MAKE) --no-print-directory sync-codex-apm-mcp
	@# 1. ~/.codex がシンボリックリンクなら、内容を待避して実体ディレクトリに置き換える
	@if [ -L "$(CODEX_DOT_DIR)" ]; then \
		echo "🔗 現在の ~/.codex はシンボリックリンクです。実体化を試みます..."; \
		(set -e; \
		 temp_dir=$$(mktemp -d); \
		 trap 'rm -rf "$$temp_dir"' EXIT; \
		 cp -a "$(CODEX_DOT_DIR)/." "$$temp_dir/"; \
		 rm -f "$(CODEX_DOT_DIR)"; \
		 mkdir -p "$(CODEX_DOT_DIR)"; \
		 cp -a "$$temp_dir/." "$(CODEX_DOT_DIR)/"; \
		 echo "✅ ~/.codex を実体ディレクトリに変換しました"); \
	else \
		mkdir -p "$(CODEX_DOT_DIR)"; \
		echo "✅ ~/.codex ディレクトリを確認しました"; \
	fi

	@# 2. 設定ファイルの同期（リンク作成）
	@$(MAKE) sync-codex

	@echo "🎉 Codex CLI のセットアップが完了しました"

# 設定ファイルの同期（個別リンク作成）
sync-codex: ## リポジトリ内の設定ファイルを ~/.codex へ個別にリンクする
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --link-run -- \
		$(MAKE) --no-print-directory sync-codex-impl

sync-codex-impl:
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --require-link-lock
	@echo "🔄 Codex 設定ファイルの同期中..."
	@mkdir -p "$(CODEX_DOT_DIR)"
	
	@# APM config.toml
	@if [ -f "$(CODEX_APM_CONFIG)" ]; then \
		if [ -L "$(CODEX_GLOBAL_CONFIG)" ]; then \
			if [ "$$(readlink "$(CODEX_GLOBAL_CONFIG)")" != "$(CODEX_APM_CONFIG)" ]; then \
				backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(CODEX_GLOBAL_CONFIG)") || exit $$?; \
				echo "  ⚠️  Existing config symlink backed up to $$backup"; \
			fi; \
		elif [ -e "$(CODEX_GLOBAL_CONFIG)" ]; then \
			backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(CODEX_GLOBAL_CONFIG)") || exit $$?; \
			echo "  ⚠️  Existing config backed up to $$backup"; \
		fi; \
		ln -sfn "$(CODEX_APM_CONFIG)" "$(CODEX_GLOBAL_CONFIG)"; \
		echo "  ✅ config.toml -> $(CODEX_APM_CONFIG)"; \
	fi

	@# AGENTS.md (SSOT)
	@if [ -f "$(CODEX_REPO_DIR)/AGENTS.md" ]; then \
		ln -sf "$(CODEX_REPO_DIR)/AGENTS.md" "$(CODEX_DOT_DIR)/AGENTS.md"; \
		echo "  ✅ AGENTS.md -> $(CODEX_REPO_DIR)/AGENTS.md"; \
	fi

	@# rules/ (ディレクトリごとリンク)
	@if [ -d "$(CODEX_REPO_DIR)/rules" ]; then \
		if [ -L "$(CODEX_DOT_DIR)/rules" ]; then \
			if [ "$$(readlink "$(CODEX_DOT_DIR)/rules")" != "$(CODEX_REPO_DIR)/rules" ]; then \
				backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(CODEX_DOT_DIR)/rules") || exit $$?; \
				echo "  ⚠️  Existing rules/ symlink backed up to $$backup"; \
			fi; \
		elif [ -e "$(CODEX_DOT_DIR)/rules" ]; then \
			backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(CODEX_DOT_DIR)/rules") || exit $$?; \
			echo "  ⚠️  Existing rules/ backed up to $$backup"; \
		fi; \
		ln -sfn "$(CODEX_REPO_DIR)/rules" "$(CODEX_DOT_DIR)/rules"; \
		echo "  ✅ rules/ -> $(CODEX_REPO_DIR)/rules"; \
	fi

	@# skills/ (ディレクトリごとリンク)
	@if [ -d "$(CODEX_REPO_DIR)/skills" ]; then \
		if [ -L "$(CODEX_DOT_DIR)/skills" ]; then \
			if [ "$$(readlink "$(CODEX_DOT_DIR)/skills")" != "$(CODEX_REPO_DIR)/skills" ]; then \
				backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(CODEX_DOT_DIR)/skills") || exit $$?; \
				echo "  ⚠️  Existing skills/ symlink backed up to $$backup"; \
			fi; \
		elif [ -e "$(CODEX_DOT_DIR)/skills" ]; then \
			backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(CODEX_DOT_DIR)/skills") || exit $$?; \
			echo "  ⚠️  Existing skills/ backed up to $$backup"; \
		fi; \
		ln -sfn "$(CODEX_REPO_DIR)/skills" "$(CODEX_DOT_DIR)/skills"; \
		echo "  ✅ skills/ -> $(CODEX_REPO_DIR)/skills"; \
	fi

	@# .personality_migration
	@if [ -f "$(CODEX_REPO_DIR)/.personality_migration" ]; then \
		ln -sf "$(CODEX_REPO_DIR)/.personality_migration" "$(CODEX_DOT_DIR)/.personality_migration"; \
		echo "  ✅ .personality_migration -> $(CODEX_REPO_DIR)/.personality_migration"; \
	fi

	@echo "✅ 同期が完了しました"

sync-codex-apm-seed: ## APM install 前に既存Codex設定をプロジェクト出力へ引き継ぐ
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --run -- \
		$(MAKE) --no-print-directory sync-codex-apm-seed-impl

sync-codex-apm-seed-impl:
	@$(call v3_apm_shared,sync-codex-apm-seed-body)

sync-codex-apm-seed-body:
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --require-legacy-lock
	@mkdir -p "$(dir $(CODEX_APM_CONFIG))"
	@if [ ! -f "$(CODEX_APM_CONFIG)" ]; then \
		if [ -f "$(CODEX_GLOBAL_CONFIG)" ]; then \
			cp -p "$(CODEX_GLOBAL_CONFIG)" "$(CODEX_APM_CONFIG)"; \
		elif [ -f "$(CODEX_SEED_CONFIG)" ]; then \
			cp -p "$(CODEX_SEED_CONFIG)" "$(CODEX_APM_CONFIG)"; \
		fi; \
	fi

# v3 (F-003): frozen 経路で Codex のみを再生成する。--target codex により
# APM は廃止済みの root opencode.json を書き換えず、lockfile も更新しない。
sync-codex-apm-mcp: ## APMからCodexプロジェクト設定を生成 (frozen: lockfile を書き換えない)
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --run -- \
		$(MAKE) --no-print-directory sync-codex-apm-mcp-impl

sync-codex-apm-mcp-impl:
	@$(call v3_apm_shared,sync-codex-apm-mcp-body)

sync-codex-apm-mcp-body:
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --require-legacy-lock
	@$(MAKE) --no-print-directory sync-codex-apm-seed
	@if [ -f ".env" ]; then \
		set -a; . ./.env; set +a; \
		$(APM_COMMAND) install --frozen --only mcp --target codex --root "$(CODEX_APM_ROOT)"; \
	else \
		$(APM_COMMAND) install --frozen --only mcp --target codex --root "$(CODEX_APM_ROOT)"; \
	fi

# アンインストール
uninstall-codex: ## 設定ファイルのリンクを解除する（実体ファイルは残す）
	@echo "🗑️  Codex 設定ファイルのリンクを解除中..."
	@if [ -L "$(CODEX_DOT_DIR)/config.toml" ]; then rm -f "$(CODEX_DOT_DIR)/config.toml"; fi
	@if [ -L "$(CODEX_DOT_DIR)/AGENTS.md" ]; then rm -f "$(CODEX_DOT_DIR)/AGENTS.md"; fi
	@if [ -L "$(CODEX_DOT_DIR)/rules" ]; then rm -rf "$(CODEX_DOT_DIR)/rules"; fi
	@if [ -L "$(CODEX_DOT_DIR)/skills" ]; then rm -rf "$(CODEX_DOT_DIR)/skills"; fi
	@if [ -L "$(CODEX_DOT_DIR)/.personality_migration" ]; then rm -f "$(CODEX_DOT_DIR)/.personality_migration"; fi
	@echo "✅ リンクを解除しました。実体データは保持されています"

# Codex CLI の起動
.PHONY: run-codex
run-codex: ## Codex CLI を起動
	@if [ -f .env ]; then \
		set -a; \
		. ./.env; \
		set +a; \
	fi; \
	echo "🚀 Starting Codex CLI..."; \
	codex

# 状態確認
check-codex: ## Codex の設定状態を確認
	@echo "🔍 Codex 設定状態の確認..."
	@if [ -d "$(CODEX_DOT_DIR)" ]; then \
		ls -ld "$(CODEX_DOT_DIR)"; \
	else \
		echo "⚠️  Codex 設定ディレクトリが見つかりません: $(CODEX_DOT_DIR) ('make setup-codex' で作成)"; \
	fi
	@ls -l "$(CODEX_DOT_DIR)/config.toml" "$(CODEX_DOT_DIR)/AGENTS.md" "$(CODEX_DOT_DIR)/rules" "$(CODEX_DOT_DIR)/.personality_migration" 2>/dev/null || true
