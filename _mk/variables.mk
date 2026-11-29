# Load environment variables from .env.make if it exists (safe for GNU Make)
ifneq (,$(wildcard .env.make))
    include .env.make
endif

# Global Variables
REQUIRE_NODEJS := 1
SHELL := /bin/bash
.SHELLFLAGS := -o pipefail -c
PYTHON := uv run --with-requirements requirements.txt

# Path Configuration
export PATH := $(HOME)/.npm-global/bin:$(HOME)/.bun/bin:$(HOME)/.local/bin:$(PATH)
export NPM_CONFIG_PREFIX := $(HOME)/.npm-global

# Verbosity control
QUIET ?= 0

# OS detection
OS_NAME := $(shell uname -s)

# APM Installation
APM_INSTALL_URL := https://aka.ms/apm-unix
APM_INSTALLER_HASH := 0e813353630c02a9eb961fbad82cf916967e855aa84a533940975c5d699c9caa

# Pinned versions — the single source of truth is apm.yml (x-versions).
# Resolved lazily at recipe-expansion time through the project venv that
# bootstrap creates, so parse-time behavior never spawns installs/network.
define v3_versions_cmd
.venv/bin/python -B _scripts/generate-config.py --versions
endef
APM_VERSION ?= $(shell $(v3_versions_cmd) 2>/dev/null | sed -n 's/.*"apm": "\([^"]*\)".*/\1/p')
OPENCODE_CLI_VERSION ?= $(shell $(v3_versions_cmd) 2>/dev/null | sed -n 's/.*"opencode": "\([^"]*\)".*/\1/p')
UV_VERSION ?= $(shell $(v3_versions_cmd) 2>/dev/null | sed -n 's/.*"uv": "\([^"]*\)".*/\1/p')

# Opcode (Claude Code GUI) — legacy standalone entry kept out of the v3
# setup/update chains; the version stays a static default (no network probe).
OPCODE_VERSION ?= 0.2.0

# --- Exclusive apply lock (setup / update / sync / update-lock / install) ---
V3_LOCK_DIR := $(if $(XDG_RUNTIME_DIR),$(XDG_RUNTIME_DIR),$(if $(TMPDIR),$(TMPDIR),/tmp))
V3_LOCK := $(V3_LOCK_DIR)/dotfiles-ai-v3-apply.$(shell id -u).lock

# Run one internal impl target while holding the per-user apply lock.
define v3_locked
bash -c 'set -e -o pipefail; mkdir -p "$(V3_LOCK_DIR)" || { echo "❌ 排他ロック用ディレクトリを作成できません: $(V3_LOCK_DIR)" >&2; exit 1; }; exec 9>>"$(V3_LOCK)"; if ! flock -n 9; then echo "❌ 排他ロックを拒否しました: 別の dotfiles-ai 適用処理 (setup/update/sync/update-lock) が実行中です ($(V3_LOCK))" >&2; exit 1; fi; $(MAKE) --no-print-directory $(1);'
endef

# Helper for conditional echo
ifeq ($(QUIET),1)
  Q_ECHO = @:
else
  Q_ECHO = @echo
endif

# Macro to show guide from Markdown file
# Usage: $(call show-guide,path,fallback_message)
define show-guide
	@if [ -f "$(1)" ]; then \
		cat "$(1)"; \
	else \
		msg="$(2)"; \
		echo "$${msg:-⚠️  ガイドファイルが見つかりません: $(1)}"; \
	fi
endef

# Common paths
HOME_DIR := $(HOME)
REPO_ROOT := $(CURDIR)
GLOBAL_RULES_DIR := $(REPO_ROOT)/global-rules
AGENT_SKILLS_DIR := $(REPO_ROOT)/agent-skills
AGENT_CUSTOM_SKILLS_DIR := $(AGENT_SKILLS_DIR)/custom
RUNTIME_SKILLS_DIR := $(REPO_ROOT)/.agents/skills
RUNTIME_CUSTOM_SKILLS_DIR := $(RUNTIME_SKILLS_DIR)/custom
