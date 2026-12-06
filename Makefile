SHELL := /bin/bash

# 1. Base Rules (injected by dotfiles-core / common-mk; tolerated missing in
#    isolated checkouts such as worktrees and CI). $(realpath) stays empty for
#    dangling symlinks, which $(wildcard) would wrongly report as present.
ifneq ($(realpath _mk/core.mk),)
-include _mk/core.mk
endif
ifneq ($(realpath _mk/help.mk),)
-include _mk/help.mk
endif

# 2. Variables & Setup
-include _mk/variables.mk
-include _mk/setup.mk

# 3. Idempotency (injected, or minimal fallback for isolated checkouts)
ifneq ($(realpath _mk/idempotency.mk),)
-include _mk/idempotency.mk
else
MARKER_DIR := $(HOME)/.make_markers
define create_marker
mkdir -p "$(MARKER_DIR)" && echo "$(2)" > "$(MARKER_DIR)/$(1).version" && touch "$(MARKER_DIR)/$(1)"
endef
define check_marker
[ -f "$(MARKER_DIR)/$(1)" ] && [ -f "$(MARKER_DIR)/$(1).version" ] && [ "$$(cat "$(MARKER_DIR)/$(1).version")" = "$(2)" ]
endef
define check_command
command -v $(1) >/dev/null 2>&1
endef
define IDEMPOTENCY_SKIP_MSG
echo "✅ $(1) は既に完了しているためスキップします。"
endef
.PHONY: check-nodejs
check-nodejs:
	@command -v node >/dev/null 2>&1 || { echo "❌ Node.js がインストールされていません"; exit 1; }
endif

# 4. Orchestrator (Main Workflow)
include _mk/main.mk

# 5. Component Modules
-include _mk/apm.mk
-include _mk/claude.mk
-include _mk/gemini.mk
-include _mk/codex.mk
-include _mk/opencode.mk
-include _mk/antigravity.mk
-include _mk/skillport.mk
-include _mk/skills-adapters.mk
-include _mk/sync-agents.mk
-include _mk/mcp.mk
-include _mk/ide-cursor.mk
-include _mk/ide-vscode.mk
-include _mk/test.mk

# 6. Serialization contract: mutating entry points (setup/update/sync/
#    update-lock/install) chain each step with serial $(MAKE) calls under one
#    exclusive lock. Parallel job slots never reorder them.
.NOTPARALLEL:

.PHONY: test sync-agents sync-agents-run
test: lint test-all ## Run all tests

sync-agents: ## [互換] 旧 SSOT 同期入口 (Atlassian 認証生成 + v3 sync)
	@python3 _scripts/generate_atlassian_auth.py
	@$(MAKE) --no-print-directory sync

sync-agents-run: sync ## [互換] 旧 sync-agents 内部入口 → v3 sync への薄い委譲

# apm.yml -> 全環境の同期計画 / 実施
.PHONY: check-apm-all sync-apm-all
check-apm-all: ## apm.yml -> 全環境の同期計画と安全チェック（書込みなし）
	@uv run --no-project --with PyYAML python _scripts/sync_apm_all.py --check

# v3 (F-005): 明示同期入口は canonical sync に一本化する。旧 --apply による
# 非 frozen install は make 入口から到達不能 (スクリプト自体は残置し、plan
# 契約テストの対象。読取専用の --check は check-apm-all で存続)。
sync-apm-all: sync ## [互換] V3 canonical sync への委譲 (Gemini 設定は別途 sync-gemini-codex)

# 7. Fallback help and default goal for isolated checkouts where the injected
#    common-mk help is unavailable.
ifeq ($(realpath _mk/help.mk),)
.PHONY: help
help: ## [フォールバック] 主要ターゲットの一覧 (common-mk の help が無い場合)
	@echo "dotfiles-ai v3 - 主要ターゲット"
	@echo "  make setup       : 初回構築 (bootstrap → 固定版 install → sync)"
	@echo "  make update      : 固定版への明示更新 + sync"
	@echo "  make sync        : SSOT 同期 (frozen lockfile リプレイ、ツール更新なし)"
	@echo "  make update-lock : isolated checkout でのみ apm.lock.yaml を明示更新"
	@echo "  make install     : 固定版ツールのインストール (install-apm + install-opencode)"
	@echo "  make status / check : 読み取り専用の状態確認"
	@echo "  make check-updates : 固定版と最新リリースの比較 (読み取りのみ)"
	@echo "  make doctor      : 設定の不備診断"
	@echo "  make test        : テスト実行"
	@echo "  make clean       : 生成アーティファクトの削除 (既存データは削除しない)"
endif

ifeq ($(.DEFAULT_GOAL),)
.DEFAULT_GOAL := help
endif
