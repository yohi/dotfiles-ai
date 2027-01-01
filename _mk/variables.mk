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

# Pinned versions — the single source of truth is apm.yml (x-versions).
# Resolved lazily at recipe-expansion time through the project venv that
# bootstrap creates, so parse-time behavior never spawns installs/network.
define v3_versions_cmd
.venv/bin/python -B _scripts/generate-config.py --versions
endef
APM_PINNED_VERSION := $(shell $(v3_versions_cmd) 2>/dev/null | sed -n 's/.*"apm": "\([^"]*\)".*/\1/p')
APM_VERSION ?= $(APM_PINNED_VERSION)
OPENCODE_CLI_VERSION ?= $(shell $(v3_versions_cmd) 2>/dev/null | sed -n 's/.*"opencode": "\([^"]*\)".*/\1/p')
UV_VERSION ?= $(shell $(v3_versions_cmd) 2>/dev/null | sed -n 's/.*"uv": "\([^"]*\)".*/\1/p')

define v3_apm_detect_version
$$(apm --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1)
endef

# Opcode (Claude Code GUI) — legacy standalone entry kept out of the v3
# setup/update chains; the version stays a static default (no network probe).
OPCODE_VERSION ?= 0.2.0

# --- Exclusive apply lock (setup / update / sync / install) ---
V3_LOCK_DIR := $(HOME)/.local/state/dotfiles-ai-v3
V3_LOCK := $(V3_LOCK_DIR)/apply.$(shell id -u).lock
V3_APM_LOCK := $(V3_LOCK_DIR)/apm-lock.$(shell id -u).lock

# Run one internal impl target while holding both the per-user apply lock and
# the shared APM lockfile mutex. update-lock uses the exclusive APM side alone.
define v3_locked
bash -c 'set -e -o pipefail; mkdir -p "$(V3_LOCK_DIR)" || { echo "❌ 排他ロック用ディレクトリを作成できません: $(V3_LOCK_DIR)" >&2; exit 1; }; exec 9>>"$(V3_LOCK)"; if ! flock -n 9; then echo "❌ 排他ロックを拒否しました: 別の dotfiles-ai 適用処理 (setup/update/sync/install) が実行中です ($(V3_LOCK))" >&2; exit 1; fi; exec 8>>"$(V3_APM_LOCK)"; if ! flock -n -s 8; then echo "❌ APM lockfile operation is in progress ($(V3_APM_LOCK))" >&2; exit 1; fi; DOTFILES_V3_LOCK_FD=9 $(MAKE) --no-print-directory $(1);'
endef

# Run an internal target under the shared side of the APM lockfile mutex.
define v3_apm_shared
bash -c 'set -e -o pipefail; mkdir -p "$(V3_LOCK_DIR)" || { echo "❌ APM lockfile mutex directory cannot be created: $(V3_LOCK_DIR)" >&2; exit 1; }; exec 8>>"$(V3_APM_LOCK)"; if ! flock -n -s 8; then echo "❌ APM lockfile operation is in progress ($(V3_APM_LOCK))" >&2; exit 1; fi; $(MAKE) --no-print-directory $(1);'
endef

# Regenerate the lock only when no shared APM lock consumer is active.
define v3_apm_exclusive
bash -c 'set -e -o pipefail; mkdir -p "$(V3_LOCK_DIR)" || { echo "❌ APM lockfile mutex directory cannot be created: $(V3_LOCK_DIR)" >&2; exit 1; }; exec 8>>"$(V3_APM_LOCK)"; if ! flock -n -x 8; then echo "❌ APM lockfile operation is in progress ($(V3_APM_LOCK))" >&2; exit 1; fi; $(MAKE) --no-print-directory $(1);'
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
