# ============================================================
# sync-agents.mk: SSOT → 各エージェントへの同期・配備
# SPEC.md Features #1-#4 の実装
# ============================================================

REPO_ROOT       ?= $(CURDIR)
GLOBAL_RULES_DIR := $(REPO_ROOT)/global-rules
AGENT_SKILLS_DIR := $(REPO_ROOT)/agent-skills
META_PROMPT_SRC  := $(GLOBAL_RULES_DIR)/META_PROMPT.md
AGENT_CMDS_DIR   := $(REPO_ROOT)/agent-commands
AGENT_TARGETS    ?= opencode claude cursor gemini codex

# --- ターゲットファイル ---
GLOBAL_AGENTS_MD := $(GLOBAL_RULES_DIR)/AGENTS.global.md
OPENCODE_DOCS    := $(REPO_ROOT)/opencode/docs
CODEX_CONFIG     := $(REPO_ROOT)/codex/config.toml

.PHONY: sync-agents-core clean-sync-artifacts ai-setup \
        inject-meta-prompt-opencode inject-meta-prompt-codex \
        sync-skillport-doc sync-agents-rules link-user-agents link-agent-commands \
        clean-legacy clean-legacy-skills \
        sync-preflight sync-apm-stage sync-profiles

# ============================================================
# V3 sync 内部ステップ (main.mk の sync-impl から直列実行される)
# ============================================================

sync-preflight: ## (sync 内部) SSOT と作業木の整合を確認する (書込みなし)
	@echo "🔎 sync preflight: SSOT と作業木を検証中..."
	@if [ ! -f "$(REPO_ROOT)/apm.yml" ]; then \
		echo "❌ apm.yml が見つかりません"; \
		exit 1; \
	fi
	@if [ ! -f "$(REPO_ROOT)/apm.lock.yaml" ]; then \
		echo "❌ apm.lock.yaml が見つかりません。'make update-lock' で lockfile を更新してください"; \
		exit 1; \
	fi
	@echo "✅ sync preflight 完了"

sync-apm-stage: ## (sync 内部) frozen APM stage install/compile → V2 live config への取り込み
	@echo "🔁 APM frozen stage replay を実行中..."
	@if [ -z "$(APM_VERSION)" ]; then \
		echo "❌ APM 固定版を apm.yml (x-versions) から解決できません。先に 'make setup' (bootstrap) を実行してください"; \
		exit 1; \
	fi
	@if ! command -v apm >/dev/null 2>&1; then \
		echo "❌ APM が見つかりません。先に 'make install-apm' を実行してください"; \
		exit 1; \
	fi
	@if [ "$(APM_VERSION)" != "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM_VERSION の上書きは apm.yml の固定版 ($(APM_PINNED_VERSION)) と一致しません"; \
		exit 1; \
	fi
	@if [ "$(call v3_apm_detect_version)" != "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM 版が固定版 ($(APM_PINNED_VERSION)) と一致しません ($$(apm --version 2>/dev/null))。sync は暗黙更新しません。'make update-apm' を実行してください"; \
		exit 1; \
	fi
	@# V2 private area / config seed の作成は path validation 通過後の
	@# sync_apm.py --apply 内に一本化 (検証前の Make 層書込みは廃止)。
	@.venv/bin/python -B host/opencode2/sync_apm.py --apply

sync-profiles: ## (sync 内部) 承認済み Host profile (OpenCode V2 / Codex) と設定済み optional profile、共通 Commands/SkillPort カタログへの配備
	@echo "🚚 sync profiles: 承認済み profile を配備中..."
	@$(MAKE) --no-print-directory setup-opencode
	@# SkillPort's standard default is shared by Codex and other non-V2 hosts.
	@$(MAKE) --no-print-directory setup-skillport
	@$(MAKE) --no-print-directory setup-codex
	@# F-003: 設定済みの optional profile は既存の canonical ターゲットに委譲して
	@# 配備する。判定 (sync_apm_all.py --print-profiles) が 0 を返した profile は
	@# 有効化しない (install も新規作成もしない)。Claude は AGENTS.md 公認の
	@# APM user-scope install を伴う setup-claude、Antigravity は V3-R2-F002 の
	@# SSOT frozen stage replay (sync-antigravity-mcp) 成功後の link-only
	@# setup-antigravity。replay 失敗時は && で後続配備へ進まない。
	@if [ "$(V3_SYNC_CLAUDE)" = "1" ]; then \
		$(MAKE) --no-print-directory setup-claude; \
	else \
		echo "  [SKIP] Claude: 未設定のため有効化しません"; \
	fi
	@if [ "$(V3_SYNC_ANTIGRAVITY)" = "1" ]; then \
		$(MAKE) --no-print-directory sync-antigravity-mcp \
			&& $(MAKE) --no-print-directory setup-antigravity; \
	else \
		echo "  [SKIP] Antigravity: 未設定のため有効化しません"; \
	fi
	@# F-003: 共通 Commands (agent-commands) と SkillPort カタログ
	@# (sync-agents-rules) を canonical 経路に復元する。
	@$(MAKE) --no-print-directory link-agent-commands AGENT_TARGETS="$(AGENT_TARGETS)"
	@$(MAKE) --no-print-directory sync-agents-rules
	@echo "✅ sync profiles 完了"

# ============================================================
# sync-agents-core: メインの同期ターゲット (SPEC Feature #1, #2, #3)
sync-agents-core: ## SSOTのスキル群を各エージェントの設定ファイルへ同期する
	@echo "🔄 sync-agents: SSOT → 各エージェントへの同期を開始..."
	@$(MAKE) clean-sync-artifacts
	@$(MAKE) sync-skillport-doc
	@$(MAKE) link-user-agents
	@$(MAKE) link-agent-commands
	@$(MAKE) inject-meta-prompt-opencode
	@$(MAKE) inject-meta-prompt-codex
	@touch "$(REPO_ROOT)/.last_sync"
	@echo "✅ sync-agents: 全エージェントへの同期が完了しました"

# ============================================================
# clean-sync-artifacts: 同期状態のリセット
# ============================================================
clean-sync-artifacts: ## 同期マーカーおよび生成されたリンク・コマンドファイルを削除する
	@echo "🧹 clean-sync-artifacts: 同期状態をリセット中..."
	@rm -f "$(REPO_ROOT)/.last_sync"
	@# OpenCode/Claude/Cursor 等のシンボリックリンクをクリーンアップ
	@rm -rf "$(REPO_ROOT)/opencode/commands"
	@rm -rf "$(REPO_ROOT)/claude/commands"
	@rm -rf "$(REPO_ROOT)/ide/cursor/commands/agent"
	@find "$(REPO_ROOT)/.cursor/rules" -maxdepth 1 -type l -name "*.md" -delete 2>/dev/null || true
	@rm -rf "$(REPO_ROOT)/gemini/commands"
	@rm -rf "$(REPO_ROOT)/codex/skills"
	@# NOTE: Legacy directories (agent-skills/anthropics, agent-skills/superpowers) can be cleaned up manually via `make clean-legacy-skills`.
	@echo "✅ clean-sync-artifacts: 同期状態がリセットされました"

# ============================================================
# sync-agents-rules: skillport doc の実行と各 AGENTS への直接反映
# ============================================================
sync-skillport-doc: sync-agents-rules

sync-agents-rules: ## _scripts/sync_agents.sh を実行し、agent-skills/ から AGENTS 群のスキル一覧を更新する
	@echo "📝 skillport doc: agent-skills/ から AGENTS 群のスキル一覧を更新中..."
	@bash "$(REPO_ROOT)/_scripts/sync_agents.sh"

# ============================================================
# link-user-agents: ユーザーレベル AGENTS.global.md の存在確認
# NOTE: 各エージェントの setup ターゲット (e.g. setup-opencode) が
#       ~/.config/<agent>/AGENTS.md → global-rules/AGENTS.global.md を直接リンクする
# ============================================================
link-user-agents: ## global-rules/AGENTS.global.md の存在確認
	@if [ -f "$(GLOBAL_AGENTS_MD)" ]; then \
		echo "✅ ユーザーレベル AGENTS.global.md: $(GLOBAL_AGENTS_MD)"; \
	else \
		echo "⚠️  $(GLOBAL_AGENTS_MD) が見つかりません"; \
	fi

# ============================================================
# link-agent-commands: 共通コマンドを各エージェントへ配備
# - OpenCode: .md シンボリックリンク
# - Claude Code: .md シンボリックリンク
# - Gemini CLI: .md → .toml 変換
# ============================================================
link-agent-commands: ## agent-commands/ のコマンドを各エージェントへ配備
	@echo "🔗 共通コマンドの配備中..."
	@if [ ! -d "$(AGENT_CMDS_DIR)" ]; then \
		echo "⚠️  $(AGENT_CMDS_DIR) が見つかりません。スキップします"; \
		exit 0; \
	fi
	@# --- OpenCode: .md シンボリックリンク ---
ifneq ($(filter opencode,$(AGENT_TARGETS)),)
	@mkdir -p "$(REPO_ROOT)/opencode/commands"
	@for cmd in "$(AGENT_CMDS_DIR)"/*.md; do \
		[ -f "$$cmd" ] || continue; \
		base=$$(basename "$$cmd"); \
		target="$(REPO_ROOT)/opencode/commands/$$base"; \
		if [ -L "$$target" ] && [ "$$(readlink "$$target" 2>/dev/null || true)" = "../../agent-commands/$$base" ]; then \
			echo "  [SKIP] opencode/commands/$$base"; \
		else \
			rm -f "$$target"; \
			ln -sfn "../../agent-commands/$$base" "$$target"; \
			echo "  ✅ opencode/commands/$$base"; \
		fi; \
	done
endif
	@# --- Claude Code: .md シンボリックリンク ---
ifneq ($(filter claude,$(AGENT_TARGETS)),)
	@mkdir -p "$(REPO_ROOT)/claude/commands"
	@for cmd in "$(AGENT_CMDS_DIR)"/*.md; do \
		[ -f "$$cmd" ] || continue; \
		base=$$(basename "$$cmd"); \
		target="$(REPO_ROOT)/claude/commands/$$base"; \
		if [ -L "$$target" ] && [ "$$(readlink "$$target" 2>/dev/null || true)" = "../../agent-commands/$$base" ]; then \
			echo "  [SKIP] claude/commands/$$base"; \
		else \
			rm -f "$$target"; \
			ln -sfn "../../agent-commands/$$base" "$$target"; \
			echo "  ✅ claude/commands/$$base"; \
		fi; \
	done
endif
	@# --- Cursor IDE: .md シンボリックリンク ---
ifneq ($(filter cursor,$(AGENT_TARGETS)),)
	@mkdir -p "$(REPO_ROOT)/ide/cursor/commands/agent"
	@mkdir -p "$(REPO_ROOT)/.cursor/rules"
	@for cmd in "$(AGENT_CMDS_DIR)"/*.md; do \
		[ -f "$$cmd" ] || continue; \
		base=$$(basename "$$cmd"); \
		target="$(REPO_ROOT)/ide/cursor/commands/agent/$$base"; \
		if [ -L "$$target" ] && [ "$$(readlink "$$target" 2>/dev/null || true)" = "../../../../agent-commands/$$base" ]; then \
			echo "  [SKIP] ide/cursor/commands/agent/$$base"; \
		else \
			rm -f "$$target"; \
			ln -sfn "../../../../agent-commands/$$base" "$$target"; \
			echo "  ✅ ide/cursor/commands/agent/$$base"; \
		fi; \
		rule_target="$(REPO_ROOT)/.cursor/rules/$$base"; \
		if [ -L "$$rule_target" ] && [ "$$(readlink "$$rule_target" 2>/dev/null || true)" = "../../agent-commands/$$base" ]; then \
			echo "  [SKIP] .cursor/rules/$$base"; \
		else \
			rm -f "$$rule_target"; \
			ln -sfn "../../agent-commands/$$base" "$$rule_target"; \
			echo "  ✅ .cursor/rules/$$base"; \
		fi; \
	done
	@# --- Cursor IDE: coderabbit コマンドのルール同期 ---
	@for cmd in "$(REPO_ROOT)"/ide/cursor/commands/coderabbit/*.md; do \
		[ -f "$$cmd" ] || continue; \
		base=$$(basename "$$cmd"); \
		[ "$$base" = "README.md" ] && continue; \
		rule_target="$(REPO_ROOT)/.cursor/rules/$$base"; \
		if [ -L "$$rule_target" ] && [ "$$(readlink "$$rule_target" 2>/dev/null || true)" = "../../ide/cursor/commands/coderabbit/$$base" ]; then \
			echo "  [SKIP] .cursor/rules/$$base (coderabbit)"; \
		else \
			rm -f "$$rule_target"; \
			ln -sfn "../../ide/cursor/commands/coderabbit/$$base" "$$rule_target"; \
			echo "  ✅ .cursor/rules/$$base (coderabbit)"; \
		fi; \
	done
endif
	@# --- Gemini CLI: .md → .toml 変換 ---
ifneq ($(filter gemini,$(AGENT_TARGETS)),)
	@mkdir -p "$(REPO_ROOT)/gemini/commands"
	@for cmd in "$(AGENT_CMDS_DIR)"/*.md; do \
		[ -f "$$cmd" ] || continue; \
		base=$$(basename "$$cmd" .md); \
		target="$(REPO_ROOT)/gemini/commands/$$base.toml"; \
		if [ -f "$$target" ] && [ "$$target" -nt "$$cmd" ]; then \
			echo "  [SKIP] gemini/commands/$$base.toml (up-to-date)"; \
		else \
			desc=$$(awk '/^---$$/{n++; next} n==1 && /^description:/{sub(/^description: */, ""); print; exit}' "$$cmd" | sed 's/"/\\"/g'); \
			body=$$(awk 'BEGIN{n=0} /^---$$/{n++; next} n>=2{print}' "$$cmd" | sed 's/\\/\\\\/g; s/"""/\\"\\"\\"/g'); \
			printf 'description = "%s"\n\nprompt = """\n%s\n"""\n' "$$desc" "$$body" > "$$target"; \
			echo "  ✅ gemini/commands/$$base.toml (generated from .md)"; \
		fi; \
	done
endif
	@# --- Codex CLI: .md → SKILL.md 変換 ---
ifneq ($(filter codex,$(AGENT_TARGETS)),)
	@mkdir -p "$(REPO_ROOT)/codex/skills"
	@for cmd in "$(AGENT_CMDS_DIR)"/*.md; do \
		[ -f "$$cmd" ] || continue; \
		base=$$(basename "$$cmd" .md); \
		target="$(REPO_ROOT)/codex/skills/$$base.md"; \
		if [ -f "$$target" ] && [ "$$target" -nt "$$cmd" ]; then \
			echo "  [SKIP] codex/skills/$$base.md (up-to-date)"; \
		else \
			name=$$(echo "$$base" | sed 's/-/ /g; s/\b\(.\)/\u\1/g'); \
			desc=$$(awk '/^---$$/{n++; next} n==1 && /^description:/{sub(/^description: */, ""); print; exit}' "$$cmd" | sed "s/\\\\/\\\\\\\\/g; s/\"/\\\\\"/g"); \
			body=$$(awk 'BEGIN{n=0} /^---$$/{n++; next} n>=2{print}' "$$cmd"); \
			printf -- "---\nname: %s\ndescription: \"%s\"\n---\n\n# %s\n\n%s\n" "$$base" "$$desc" "$$name" "$$body" > "$$target"; \
			echo "  ✅ codex/skills/$$base.md (generated from .md)"; \
		fi; \
	done
endif

# ============================================================
# inject-meta-prompt-opencode: OpenCode docs への参照リンク作成
# ============================================================
inject-meta-prompt-opencode: ## OpenCode の docs/ に global-rules/ と agent-skills/ へのシンボリックリンクを作成
	@echo "📌 OpenCode: global-rules への参照リンクを作成中..."
	@mkdir -p "$(OPENCODE_DOCS)"
	@if [ -L "$(OPENCODE_DOCS)/global-rules" ]; then \
		actual=$$(readlink -f "$(OPENCODE_DOCS)/global-rules" 2>/dev/null || readlink "$(OPENCODE_DOCS)/global-rules" 2>/dev/null || true); \
		expected=$$(readlink -f "$(GLOBAL_RULES_DIR)" 2>/dev/null || readlink "$(GLOBAL_RULES_DIR)" 2>/dev/null || true); \
		if [ -n "$$actual" ] && [ "$$actual" = "$$expected" ]; then \
			echo "  [SKIP] 既にリンク済み: $(OPENCODE_DOCS)/global-rules -> $(GLOBAL_RULES_DIR)"; \
			exit 0; \
		fi; \
	fi
	@ln -sfn "../../global-rules" "$(OPENCODE_DOCS)/global-rules"
	@echo "✅ OpenCode: $(OPENCODE_DOCS)/global-rules -> ../../global-rules"
	@# global-rules 内の相対参照を論理ミラーからも解決できるようにする
	@if [ -L "$(OPENCODE_DOCS)/agent-skills" ] && \
		[ "$$(readlink -f "$(OPENCODE_DOCS)/agent-skills" 2>/dev/null || true)" = \
		  "$$(readlink -f "$(AGENT_SKILLS_DIR)" 2>/dev/null || true)" ]; then \
		echo "  [SKIP] 既にリンク済み: $(OPENCODE_DOCS)/agent-skills -> $(AGENT_SKILLS_DIR)"; \
	else \
		ln -sfn "../../agent-skills" "$(OPENCODE_DOCS)/agent-skills"; \
		echo "✅ OpenCode: $(OPENCODE_DOCS)/agent-skills -> ../../agent-skills"; \
	fi

# ============================================================
# inject-meta-prompt-codex: Codex config.toml へのコメント注入
# ============================================================
inject-meta-prompt-codex: ## Codex の config.toml にメタプロンプト参照コメントを追記
	@echo "📌 Codex: メタプロンプト参照を注入中..."
	@if [ ! -f "$(CODEX_CONFIG)" ]; then \
		echo "⚠️  $(CODEX_CONFIG) が見つかりません。スキップします"; \
		exit 0; \
	fi
	@if grep -q "UAACS:META-PROMPT" "$(CODEX_CONFIG)" 2>/dev/null; then \
		echo "  [SKIP] 既にメタプロンプト参照が存在します"; \
	else \
		printf '\n# UAACS:META-PROMPT\n# 拡張スキル: ../agent-skills/ (各 SKILL.md を参照)\n# コーディングルール: ../global-rules/ (MARKDOWN.md, SHELL.md, DOCS_STYLE.md, GIT_STANDARDS.md)\n' >> "$(CODEX_CONFIG)"; \
		echo "✅ Codex: メタプロンプト参照を追記しました"; \
	fi

# ============================================================
# clean-legacy: レガシー設定ファイルのクリーンアップ (SPEC Feature #4)
# ============================================================
clean-legacy: ## 統合後に不要となった古いルールファイルを削除する
	@echo "🧹 clean-legacy: レガシーファイルのクリーンアップを開始..."
	@# opencode/docs/rules/ の重複ファイル
	@for f in MARKDOWN.md SHELL.md; do \
		src="$(OPENCODE_DOCS)/rules/$$f"; \
		ssot="$(GLOBAL_RULES_DIR)/$$f"; \
		if [ -f "$$src" ] && [ -f "$$ssot" ]; then \
			if diff -q "$$src" "$$ssot" >/dev/null 2>&1; then \
				echo "  🗑  削除: $$src (SSOTと同一)"; \
				rm -f "$$src"; \
			else \
				echo "  ⚠️  スキップ: $$src (SSOTと差異あり — 手動確認してください)"; \
			fi; \
		fi; \
	done
	@# opencode/docs/global/ の重複ファイル
	@for f in DOCS_STYLE.md GIT_STANDARDS.md; do \
		src="$(OPENCODE_DOCS)/global/$$f"; \
		ssot="$(GLOBAL_RULES_DIR)/$$f"; \
		if [ -f "$$src" ] && [ -f "$$ssot" ]; then \
			if diff -q "$$src" "$$ssot" >/dev/null 2>&1; then \
				echo "  🗑  削除: $$src (SSOTと同一)"; \
				rm -f "$$src"; \
			else \
				echo "  ⚠️  スキップ: $$src (SSOTと差異あり — 手動確認してください)"; \
			fi; \
		fi; \
	done
	@# 空になったディレクトリを削除
	@for d in "$(OPENCODE_DOCS)/rules" "$(OPENCODE_DOCS)/global"; do \
		if [ -d "$$d" ] && [ -z "$$(ls -A "$$d" 2>/dev/null)" ]; then \
			echo "  🗑  空ディレクトリを削除: $$d"; \
			rmdir "$$d"; \
		fi; \
	done
	@echo "✅ clean-legacy: クリーンアップが完了しました"

clean-legacy-skills: ## 古い外部スキル用ディレクトリ(agent-skills/anthropics, superpowers)を手動でクリーンアップする
	@echo "🧹 clean-legacy-skills: 古い外部スキルディレクトリを削除中..."
	@rm -rf "$(AGENT_SKILLS_DIR)/anthropics"
	@rm -rf "$(AGENT_SKILLS_DIR)/superpowers"
	@echo "✅ clean-legacy-skills: 完了しました"

# ============================================================
# ai-setup: 一括実行 (SPEC API Definition)
# ============================================================
ai-setup: ## クリーンアップ・同期を一括実行し、全エージェントの開発環境を最新にする
	@echo "🚀 ai-setup: 全エージェント環境の一括セットアップを開始..."
	@$(MAKE) clean-legacy
	@$(MAKE) sync-agents-core
	@echo ""
	@echo "🎉 ai-setup: 全エージェントの開発環境が最新になりました"
	@echo ""
	@echo "📋 実行された処理:"
	@echo "  1. clean-legacy  — レガシーファイルのクリーンアップ"
	@echo "  2. sync-agents-core — SSOT → 各エージェントへの同期"
	@echo ""
	@echo "📝 次のステップ:"
	@echo "  - make check-skillport  で skillport の状態を確認"
	@echo "  - skillport list        で登録スキルを確認"
	@echo "  - skillport lint        でスキルを検証"
