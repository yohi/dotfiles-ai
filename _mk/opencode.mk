# ============================================================
# OpenCode V2 (host/opencode2): 固定版導入・private launch/config preflight・配備
# 版の唯一の値は apm.yml (x-versions) → OPENCODE_CLI_VERSION。
# Make は解決した版を OPENCODE_V2_VERSION として install.sh へ渡す
# (整合性の目撃者: install.sh 自身も SSOT から解決し、不一致なら fail-closed)。
# ============================================================

CONFIG_DIR ?= $(HOME_DIR)/.config
OPENCODE_CONFIG_DIR ?= $(CONFIG_DIR)/opencode-v2/opencode
OPENCODE_CONFIG_PATH ?= $(OPENCODE_CONFIG_DIR)/opencode.jsonc
OPENCODE_MCP_CONFIG_PATH ?= $(OPENCODE_CONFIG_DIR)/opencode.json
OPENCODE_TUI_CONFIG_PATH ?= $(OPENCODE_CONFIG_DIR)/tui.json
OPENCODE_TUI_DOTFILES_CONFIG ?= $(REPO_ROOT)/opencode/tui.jsonc
OPENCODE_DOTFILES_CONFIG ?= $(REPO_ROOT)/opencode/opencode.jsonc
OPENCODE_ANTIGRAVITY_PATH ?= $(OPENCODE_CONFIG_DIR)/antigravity.json
OPENCODE_DOTFILES_ANTIGRAVITY ?= $(REPO_ROOT)/opencode/antigravity.json
OPENCODE_COMMANDS_PATH ?= $(OPENCODE_HOME)/commands
OPENCODE_DOTFILES_COMMANDS ?= $(REPO_ROOT)/opencode/commands
OPENCODE_SKILLS_PATH ?= $(OPENCODE_HOME)/skills
OPENCODE_DOTFILES_SKILLS ?= $(RUNTIME_SKILLS_DIR)
OPENCODE_DOCS_PATH ?= $(OPENCODE_CONFIG_DIR)/docs
OPENCODE_DOTFILES_DOCS ?= $(REPO_ROOT)/opencode/docs
OPENCODE_HOME ?= $(HOME_DIR)/.opencode
OMO_CONFIG_DIR ?= $(HOME_DIR)/.omo
OMO_CONFIG_PATH ?= $(OMO_CONFIG_DIR)/omo.jsonc
OMO_DOTFILES_CONFIG ?= $(REPO_ROOT)/opencode/omo.jsonc

# Host V2 固定版の入口 (install.sh が pinned allowScripts / strict lifecycle /
# version preflight を担当する)
OPENCODE_V2_DIR := $(REPO_ROOT)/host/opencode2

define link_config
	if [ -e "$(1)" ]; then \
		if [ -L "$(2)" ]; then \
			if [ "$$(readlink "$(2)")" != "$(1)" ]; then \
				backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(2)") || exit $$?; \
				echo "⚠️  既存の $(3) シンボリックリンクを退避します: $$backup"; \
			fi; \
		elif [ -e "$(2)" ]; then \
			backup=$$(sh "$(REPO_ROOT)/_scripts/backup-config-path.sh" "$(2)") || exit $$?; \
			if [ -d "$$backup" ]; then \
				echo "⚠️  既存の $(3) ディレクトリを退避します: $$backup"; \
			else \
				if [ "$(3)" = "opencode" ]; then \
					echo "⚠️  既存の設定ファイルを退避します: $$backup"; \
				elif [ "$(3)" = "AGENTS.md" ]; then \
					echo "⚠️  既存の $(3) ファイルを退避します: $$backup"; \
				elif [ "$(3)" = "commands" ] || [ "$(3)" = "skills" ] || [ "$(3)" = "docs" ]; then \
					echo "⚠️  既存の $(3) ファイルを退避します: $$backup"; \
				else \
					echo "⚠️  既存の $(3) 設定ファイルを退避します: $$backup"; \
				fi; \
			fi; \
		fi; \
		ln -sfn "$(1)" "$(2)"; \
		echo "✅ 設定を適用しました: $(2)"; \
	else \
		if [ "$(3)" = "opencode" ]; then \
			echo "⚠️  設定ファイルが見つかりません: $(1)"; \
			echo "    先に dotfiles に設定ファイルを用意してください"; \
			exit 1; \
		elif [ "$(3)" = "commands" ] || [ "$(3)" = "skills" ] || [ "$(3)" = "docs" ]; then \
			echo "ℹ️  $(3) ディレクトリはスキップされました（見つかりません）"; \
		elif [ "$(3)" = "AGENTS.md" ]; then \
			echo "ℹ️  $(3) ファイルはスキップされました（見つかりません）"; \
		else \
			echo "ℹ️  $(3) 設定ファイルはスキップされました（見つかりません）"; \
		fi; \
	fi
endef

# OpenCode (opencode) をインストール & 設定
opencode: ## OpenCode V2 固定版のインストールと設定適用
	@$(call v3_locked,opencode-impl)

opencode-impl:
	@$(MAKE) --no-print-directory install-opencode-impl
	@$(MAKE) --no-print-directory setup-opencode

# --- 固定版導入 (公式 @opencode/cli を private prefix に stage install) ---

install-opencode: ## OpenCode V2 固定版 (@opencode/cli@$(OPENCODE_CLI_VERSION)) を導入する
	@$(call v3_locked,install-opencode-impl)

install-opencode-impl:
	@echo "📦 OpenCode V2 固定版 (@opencode/cli@$(OPENCODE_CLI_VERSION)) をインストール中..."
	@OPENCODE_V2_VERSION="$(OPENCODE_CLI_VERSION)" bash "$(OPENCODE_V2_DIR)/install.sh" --install
	@echo "✅ OpenCode V2 固定版のインストールが完了しました"

opencode-install-check: ## OpenCode V2 導入先と fixed 版の読み取り専用チェック
	@OPENCODE_V2_VERSION="$(OPENCODE_CLI_VERSION)" bash "$(OPENCODE_V2_DIR)/install.sh" --check

update-opencode: ## OpenCode V2 を SSOT 固定版へ明示更新する (舊 prefix は保全)
	@$(call v3_locked,update-opencode-impl)

update-opencode-impl:
	@echo "🔄 OpenCode V2 を固定版 (@opencode/cli@$(OPENCODE_CLI_VERSION)) へ明示更新中..."
	@OPENCODE_V2_VERSION="$(OPENCODE_CLI_VERSION)" bash "$(OPENCODE_V2_DIR)/install.sh" --install
	@echo "✅ OpenCode V2 固定版への明示更新が完了しました"

# [互換] 旧入口 → 固定版ターゲットへの薄い委譲
install-packages-opencode: install-opencode ## [互換] → install-opencode

# OpenCode の設定を適用（XDG config へシンボリックリンク）
# NOTE: opencode/opencode.jsonc は dotfiles が所有する tracked の利用者設定
# 資産であり、ここでは生成せずリンクのみ行う (V1 generator は削除済み)。
setup-opencode: ## OpenCode（opencode）の設定ファイルを適用
	@echo "🔧 OpenCode（opencode）の設定を適用中..."
	@# A-8/M-20: V2 ランチャーは固定 config root (XDG_CONFIG_HOME=$$HOME/.config/
	@# opencode-v2) のみを読む。OPENCODE_CONFIG_DIR を既定以外へ上書きした値は
	@# launcher から読めないため、書込み前に fail-closed で拒否する。
	@if [ "$(OPENCODE_CONFIG_DIR)" != "$(HOME_DIR)/.config/opencode-v2/opencode" ]; then \
		echo "❌ OPENCODE_CONFIG_DIR の上書き ($(OPENCODE_CONFIG_DIR)) はサポートされていません: V2 launcher は固定 config root ($(HOME_DIR)/.config/opencode-v2/opencode) のみを読み込みます"; \
		echo "   OPENCODE_CONFIG_DIR を上書きせず、既定の固定 root を使用してください"; \
		exit 1; \
	fi
	@python3 "$(OPENCODE_V2_DIR)/path_safety.py" --home "$(HOME)"
	@mkdir -p "$(OPENCODE_CONFIG_DIR)"
	@mkdir -p "$(OPENCODE_HOME)"
	@# opencode.jsonc の設定 (dotfiles が所有する利用者設定ファイル)
	@$(call link_config,$(OPENCODE_DOTFILES_CONFIG),$(OPENCODE_CONFIG_PATH),opencode)
	@# NOTE: V2 private config dir 内の opencode.json / AGENTS.md / skills /
	@# commands は host/opencode2/sync_apm.py (APM stage adapter) が単一 writer
	@# として管理するため、setup-opencode はこれらを書かない (単一 writer 契約)。
	@# antigravity.json の設定
	@$(call link_config,$(OPENCODE_DOTFILES_ANTIGRAVITY),$(OPENCODE_ANTIGRAVITY_PATH),antigravity)
	@# commands/ の設定
	@$(call link_config,$(OPENCODE_DOTFILES_COMMANDS),$(OPENCODE_COMMANDS_PATH),commands)
	@# skills/ の設定
	@$(call link_config,$(OPENCODE_DOTFILES_SKILLS),$(OPENCODE_SKILLS_PATH),skills)
	@# _docs/ の設定
	@$(call link_config,$(OPENCODE_DOTFILES_DOCS),$(OPENCODE_DOCS_PATH),docs)
	@# tui.jsonc の設定
	@$(call link_config,$(OPENCODE_TUI_DOTFILES_CONFIG),$(OPENCODE_TUI_CONFIG_PATH),tui)
	@# omo.jsonc の設定 (~/.omo/omo.jsonc)
	@mkdir -p "$(OMO_CONFIG_DIR)"
	@$(call link_config,$(OMO_DOTFILES_CONFIG),$(OMO_CONFIG_PATH),omo)
	@$(call create_marker,setup-opencode,1)
	$(Q_ECHO) "✅ OpenCode（opencode）の設定を適用しました"
	$(Q_ECHO) "💡 使い方を確認するには 'make help-opencode' を実行してください。"

.PHONY: opencode opencode-impl install-packages-opencode install-opencode install-opencode-impl opencode-install-check update-opencode update-opencode-impl setup-opencode check-opencode uninstall-opencode help-opencode install-opencode-desktop uninstall-opencode-desktop
help-opencode: ## OpenCode の使い方を表示
	$(call show-guide,$(REPO_ROOT)/_docs/guides/opencode.md)

# User-friendly alias (install-packages-* の逆参照のみ; install-opencode の
# 二重定義は circular dependency を招くため避ける)

# OpenCode の状態確認
check-opencode: ## OpenCode V2（固定版）の状態を確認
	@echo "🔍 OpenCode V2 の状態確認..."
	@bash "$(OPENCODE_V2_DIR)/install.sh" --check || true
	@if [ -L "$(OPENCODE_CONFIG_PATH)" ]; then \
		actual=$$(readlink -f "$(OPENCODE_CONFIG_PATH)" 2>/dev/null || readlink "$(OPENCODE_CONFIG_PATH)" 2>/dev/null || true); \
		expected=$$(readlink -f "$(OPENCODE_DOTFILES_CONFIG)" 2>/dev/null || readlink "$(OPENCODE_DOTFILES_CONFIG)" 2>/dev/null || true); \
		if [ -n "$$actual" ] && [ "$$actual" = "$$expected" ]; then \
			echo "✅ config: $(OPENCODE_CONFIG_PATH) -> $(OPENCODE_DOTFILES_CONFIG)"; \
		else \
			echo "⚠️  config: $(OPENCODE_CONFIG_PATH) points to $$actual (expected $$expected)"; \
		fi; \
	elif [ -e "$(OPENCODE_CONFIG_PATH)" ]; then \
		echo "⚠️  config: $(OPENCODE_CONFIG_PATH) exists but is not a symlink"; \
	else \
		echo "⚠️  config: $(OPENCODE_CONFIG_PATH) is not configured"; \
	fi
	@if [ -f "$(OMO_DOTFILES_CONFIG)" ]; then \
		if [ -L "$(OMO_CONFIG_PATH)" ]; then \
			actual=$$(readlink -f "$(OMO_CONFIG_PATH)" 2>/dev/null || readlink "$(OMO_CONFIG_PATH)" 2>/dev/null || true); \
			expected=$$(readlink -f "$(OMO_DOTFILES_CONFIG)" 2>/dev/null || readlink "$(OMO_DOTFILES_CONFIG)" 2>/dev/null || true); \
			if [ -n "$$actual" ] && [ "$$actual" = "$$expected" ]; then \
				echo "✅ omo: $(OMO_CONFIG_PATH) -> $(OMO_DOTFILES_CONFIG)"; \
			else \
				echo "⚠️  omo: $(OMO_CONFIG_PATH) points to $$actual (expected $$expected)"; \
			fi; \
		elif [ -e "$(OMO_CONFIG_PATH)" ]; then \
			echo "⚠️  omo: $(OMO_CONFIG_PATH) exists but is not a symlink"; \
		else \
			echo "⚠️  omo: $(OMO_CONFIG_PATH) is not configured"; \
		fi; \
	fi
	@if [ -f "$(OPENCODE_DOTFILES_ANTIGRAVITY)" ]; then \
		if [ -L "$(OPENCODE_ANTIGRAVITY_PATH)" ]; then \
			actual=$$(readlink -f "$(OPENCODE_ANTIGRAVITY_PATH)" 2>/dev/null || readlink "$(OPENCODE_ANTIGRAVITY_PATH)" 2>/dev/null || true); \
			expected=$$(readlink -f "$(OPENCODE_DOTFILES_ANTIGRAVITY)" 2>/dev/null || readlink "$(OPENCODE_DOTFILES_ANTIGRAVITY)" 2>/dev/null || true); \
			if [ -n "$$actual" ] && [ "$$actual" = "$$expected" ]; then \
				echo "✅ antigravity: $(OPENCODE_ANTIGRAVITY_PATH) -> $(OPENCODE_DOTFILES_ANTIGRAVITY)"; \
			else \
				echo "⚠️  antigravity: $(OPENCODE_ANTIGRAVITY_PATH) points to $$actual (expected $$expected)"; \
			fi; \
		elif [ -e "$(OPENCODE_ANTIGRAVITY_PATH)" ]; then \
			echo "⚠️  antigravity: $(OPENCODE_ANTIGRAVITY_PATH) exists but is not a symlink"; \
		else \
			echo "⚠️  antigravity: $(OPENCODE_ANTIGRAVITY_PATH) is not configured"; \
		fi; \
	fi
	@if [ -d "$(OPENCODE_DOTFILES_COMMANDS)" ]; then \
		if [ -L "$(OPENCODE_COMMANDS_PATH)" ]; then \
			actual=$$(readlink -f "$(OPENCODE_COMMANDS_PATH)" 2>/dev/null || readlink "$(OPENCODE_COMMANDS_PATH)" 2>/dev/null || true); \
			expected=$$(readlink -f "$(OPENCODE_DOTFILES_COMMANDS)" 2>/dev/null || readlink "$(OPENCODE_DOTFILES_COMMANDS)" 2>/dev/null || true); \
			if [ -n "$$actual" ] && [ "$$actual" = "$$expected" ]; then \
				echo "✅ commands: $(OPENCODE_COMMANDS_PATH) -> $(OPENCODE_DOTFILES_COMMANDS)"; \
			else \
				echo "⚠️  commands: $(OPENCODE_COMMANDS_PATH) points to $$actual (expected $$expected)"; \
			fi; \
		elif [ -e "$(OPENCODE_COMMANDS_PATH)" ]; then \
			echo "⚠️  commands: $(OPENCODE_COMMANDS_PATH) exists but is not a symlink"; \
		else \
			echo "⚠️  commands: $(OPENCODE_COMMANDS_PATH) is not configured"; \
		fi; \
	fi
	@if [ -d "$(OPENCODE_DOTFILES_SKILLS)" ]; then \
		if [ -L "$(OPENCODE_SKILLS_PATH)" ]; then \
			actual=$$(readlink -f "$(OPENCODE_SKILLS_PATH)" 2>/dev/null || readlink "$(OPENCODE_SKILLS_PATH)" 2>/dev/null || true); \
			expected=$$(readlink -f "$(OPENCODE_DOTFILES_SKILLS)" 2>/dev/null || readlink "$(OPENCODE_DOTFILES_SKILLS)" 2>/dev/null || true); \
			if [ -n "$$actual" ] && [ "$$actual" = "$$expected" ]; then \
				echo "✅ skills: $(OPENCODE_SKILLS_PATH) -> $(OPENCODE_DOTFILES_SKILLS)"; \
			else \
				echo "⚠️  skills: $(OPENCODE_SKILLS_PATH) points to $$actual (expected $$expected)"; \
			fi; \
		elif [ -e "$(OPENCODE_SKILLS_PATH)" ]; then \
			echo "⚠️  skills: $(OPENCODE_SKILLS_PATH) exists but is not a symlink"; \
		else \
			echo "⚠️  skills: $(OPENCODE_SKILLS_PATH) is not configured"; \
		fi; \
	fi
	@if [ -d "$(OPENCODE_DOTFILES_DOCS)" ]; then \
		if [ -L "$(OPENCODE_DOCS_PATH)" ]; then \
			actual=$$(readlink -f "$(OPENCODE_DOCS_PATH)" 2>/dev/null || readlink "$(OPENCODE_DOCS_PATH)" 2>/dev/null || true); \
			expected=$$(readlink -f "$(OPENCODE_DOTFILES_DOCS)" 2>/dev/null || readlink "$(OPENCODE_DOTFILES_DOCS)" 2>/dev/null || true); \
			if [ -n "$$actual" ] && [ "$$actual" = "$$expected" ]; then \
				echo "✅ docs: $(OPENCODE_DOCS_PATH) -> $(OPENCODE_DOTFILES_DOCS)"; \
			else \
				echo "⚠️  docs: $(OPENCODE_DOCS_PATH) points to $$actual (expected $$expected)"; \
			fi; \
		elif [ -e "$(OPENCODE_DOCS_PATH)" ]; then \
			echo "⚠️  docs: $(OPENCODE_DOCS_PATH) exists but is not a symlink"; \
		else \
			echo "⚠️  docs: $(OPENCODE_DOCS_PATH) is not configured"; \
		fi; \
	fi
	@if [ -f "$(OPENCODE_TUI_DOTFILES_CONFIG)" ]; then \
		if [ -L "$(OPENCODE_TUI_CONFIG_PATH)" ]; then \
			actual=$$(readlink -f "$(OPENCODE_TUI_CONFIG_PATH)" 2>/dev/null || readlink "$(OPENCODE_TUI_CONFIG_PATH)" 2>/dev/null || true); \
			expected=$$(readlink -f "$(OPENCODE_TUI_DOTFILES_CONFIG)" 2>/dev/null || readlink "$(OPENCODE_TUI_DOTFILES_CONFIG)" 2>/dev/null || true); \
			if [ -n "$$actual" ] && [ "$$actual" = "$$expected" ]; then \
				echo "✅ tui: $(OPENCODE_TUI_CONFIG_PATH) -> $(OPENCODE_TUI_DOTFILES_CONFIG)"; \
			else \
				echo "⚠️  tui: $(OPENCODE_TUI_CONFIG_PATH) points to $$actual (expected $$expected)"; \
			fi; \
		elif [ -e "$(OPENCODE_TUI_CONFIG_PATH)" ]; then \
			echo "⚠️  tui: $(OPENCODE_TUI_CONFIG_PATH) exists but is not a symlink"; \
		else \
			echo "⚠️  tui: $(OPENCODE_TUI_CONFIG_PATH) is not configured"; \
		fi; \
	fi

# OpenCode の起動
uninstall-opencode: ## [V1 互換] 旧 ~/.opencode 配下の成果物を削除 (V2 private config/data は保持)
	@echo "🗑️  OpenCode（V1 互換領域）をアンインストール中..."
	@# 防護策: 変数が空、または危険なパス（/ や HOME）を指している場合は中断する
	@if [ -z "$(OPENCODE_HOME)" ] || [ "$(OPENCODE_HOME)" = "/" ] || [ "$(OPENCODE_HOME)" = "$(HOME)" ]; then \
		echo "❌ エラー: OPENCODE_HOME ($(OPENCODE_HOME)) が設定されていないか、削除するには危険なパスです。中断します。"; \
		exit 1; \
	fi
	@python3 -c 'from pathlib import Path; import runpy,sys; home=Path(sys.argv[1]).resolve(); target=Path(sys.argv[2]).resolve(); v1=Path(sys.argv[4]).resolve(); roots=runpy.run_path(sys.argv[3])["PRIVATE_ROOTS"]; protected=[home / rel for rel in roots]+list((home / ".local/opt").glob("opencode-v2-*")); conflicts=[root for root in protected if root.resolve() == target or root.resolve() in target.parents or target in root.resolve().parents]; sys.exit("❌ エラー: OPENCODE_HOME が V1 の許可パスではないか、V2 private path と重複するため削除を拒否します") if target != v1 or conflicts else None' \
		"$(HOME)" "$(OPENCODE_HOME)" "$(OPENCODE_V2_DIR)/path_safety.py" "$(HOME_DIR)/.opencode"
	@rm -rf "$(OPENCODE_HOME)"
	@rm -f "$(MARKER_DIR)/install-packages-opencode"*
	@rm -f "$(MARKER_DIR)/opencode-update"*
	@rm -f "$(MARKER_DIR)/setup-opencode"*
	@echo "✅ V1 互換領域 ($(OPENCODE_HOME)) を削除しました"
	@echo "ℹ️  V2 private config/data ($(OPENCODE_CONFIG_DIR), ~/.local/share/opencode-v2) は保持されます"

.PHONY: install-opencode-desktop
install-opencode-desktop: ## Install OpenCode Desktop GUI on Linux
	@echo "[*] Starting installation of OpenCode Desktop..."
	@if dpkg-query -W -f='$${Status}' opencode-desktop 2>/dev/null | grep -q "ok installed"; then \
		echo "[+] opencode-desktop is already installed."; \
	elif dpkg-query -W -f='$${Status}' opencode 2>/dev/null | grep -q "ok installed"; then \
		echo "[+] opencode package is already installed."; \
	else \
		if [ -n "$$CI" ] || [ -n "$$AGENT_MODE" ] || ! [ -t 0 ]; then \
			echo "[!] Non-interactive or agent execution environment detected. Skipping installation with sudo."; \
			echo "[i] Please run the following commands manually:"; \
			echo '    TEMP_DIR=$$(mktemp -d)'; \
			echo '    curl -fL -o "$$TEMP_DIR/opencode.deb" "https://opencode.ai/ja/download/stable/linux-x64-deb"'; \
			echo '    sudo apt-get update && sudo apt-get install -y "$$TEMP_DIR/opencode.deb"'; \
			echo '    rm -rf "$$TEMP_DIR"'; \
			exit 1; \
		else \
			echo "[*] Downloading OpenCode Desktop deb package..."; \
			TEMP_DIR=$$(mktemp -d); \
			trap 'rm -rf "$$TEMP_DIR"' EXIT; \
			if curl -fL --retry 3 --connect-timeout 10 --max-time 180 -o "$$TEMP_DIR/opencode.deb" "https://opencode.ai/ja/download/stable/linux-x64-deb"; then \
				echo "[*] Installing OpenCode Desktop using sudo..."; \
				if sudo apt-get update -q && sudo apt-get install -y "$$TEMP_DIR/opencode.deb"; then \
					echo "[+] Installation complete."; \
				else \
					echo "[x] Installation failed."; \
					exit 1; \
				fi; \
			else \
				echo "[x] Failed to download OpenCode Desktop package."; \
				exit 1; \
			fi; \
		fi; \
	fi

.PHONY: uninstall-opencode-desktop
uninstall-opencode-desktop: ## Uninstall OpenCode Desktop GUI on Linux
	@echo "[*] Starting uninstallation of OpenCode Desktop..."
	@if [ -n "$$CI" ] || [ -n "$$AGENT_MODE" ] || ! [ -t 0 ]; then \
		echo "[!] Non-interactive or agent execution environment detected. Skipping uninstallation with sudo."; \
		echo "[i] Please run the following commands manually:"; \
		echo "    sudo apt-get remove -y opencode-desktop || sudo apt-get remove -y opencode"; \
		exit 1; \
	else \
		echo "[*] Uninstalling OpenCode Desktop using sudo..."; \
		if dpkg-query -W -f='$${Status}' opencode-desktop 2>/dev/null | grep -q "ok installed"; then \
			sudo apt-get remove -y opencode-desktop || true; \
			echo "[+] Uninstallation complete."; \
		elif dpkg-query -W -f='$${Status}' opencode 2>/dev/null | grep -q "ok installed"; then \
			sudo apt-get remove -y opencode || true; \
			echo "[+] Uninstallation complete."; \
		else \
			echo "[i] opencode-desktop / opencode is not installed. Nothing to do."; \
		fi; \
	fi
