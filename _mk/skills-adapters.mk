# ============================================================
# Skill directory adapters
# ============================================================

SKILL_ADAPTERS ?= opencode claude skillport

.PHONY: seed-runtime-skills seed-runtime-skills-run-impl seed-runtime-skills-impl \
        setup-skill-adapters check-skill-adapters sync-skills-to-agents

define link_skill_adapter
	@if [ -e "$(1)" ] && [ ! -L "$(1)" ]; then \
		backup="$(1).bak.$$(date +%Y%m%d%H%M%S)"; \
		echo "[!] Existing skill directory is not a symlink; moving it to $$backup"; \
		mv "$(1)" "$$backup"; \
	fi; \
	mkdir -p "$$(dirname "$(1)")"; \
	ln -sfn "$(RUNTIME_SKILLS_DIR)" "$(1)"; \
	echo "[+] Linked $(1) -> $(RUNTIME_SKILLS_DIR)"
endef

# Seed the gitignored shared runtime once on a fresh checkout. Canonical Host
# sync refreshes only APM-emitted skill directories from its frozen stage,
# preserving custom/unmatched runtime entries; this target remains a
# seed-only path for fresh checkouts. The root install is pin-guarded/frozen.
seed-runtime-skills: ## Seed the shared skill runtime only when it is absent
	@$(call v3_apm_shared,seed-runtime-skills-run-impl)

seed-runtime-skills-run-impl:
	@$(call v3_apm_shared,seed-runtime-skills-run-body)

seed-runtime-skills-run-body:
	@if [ -d "$(RUNTIME_SKILLS_DIR)" ]; then \
		echo "[SKIP] Shared runtime skills already exist"; \
	else \
		python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --run -- \
			$(MAKE) --no-print-directory seed-runtime-skills-impl; \
	fi

seed-runtime-skills-impl:
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --require-legacy-lock
	@if [ -d "$(RUNTIME_SKILLS_DIR)" ]; then \
		echo "[SKIP] Shared runtime skills already exist"; \
	else \
		if [ -e "$(RUNTIME_SKILLS_DIR)" ] || [ -L "$(RUNTIME_SKILLS_DIR)" ]; then \
			echo "❌ Runtime skills path exists but is not a directory: $(RUNTIME_SKILLS_DIR)"; \
			exit 1; \
		fi; \
		if [ -z "$(APM_PINNED_VERSION)" ] || [ "$(APM_VERSION)" != "$(APM_PINNED_VERSION)" ]; then \
			echo "❌ APM_VERSION must match the apm.yml pin ($(APM_PINNED_VERSION)) before seeding runtime skills"; \
			exit 1; \
		fi; \
		if ! command -v apm >/dev/null 2>&1; then \
			echo "❌ APM が見つかりません。先に 'make install-apm' を実行してください"; \
			exit 1; \
		fi; \
		if [ "$(call v3_apm_detect_version)" != "$(APM_PINNED_VERSION)" ]; then \
			echo "❌ APM 版が固定版 ($(APM_PINNED_VERSION)) と一致しません。runtime skills を seed しません"; \
			exit 1; \
		fi; \
		echo "🌱 共有 skills runtime を pinned frozen install で初回 seed 中..."; \
		apm install --frozen; \
		if [ ! -d "$(RUNTIME_SKILLS_DIR)" ]; then \
			echo "❌ frozen APM install 後も runtime skills が見つかりません: $(RUNTIME_SKILLS_DIR)"; \
			exit 1; \
		fi; \
	fi

setup-skill-adapters: ## Link native skill directories to .agents/skills
	@if [ ! -d "$(RUNTIME_SKILLS_DIR)" ]; then \
		echo "[x] Runtime skills directory not found: $(RUNTIME_SKILLS_DIR)"; \
		echo "[i] Run 'apm install' before setting up skill adapters."; \
		exit 1; \
	fi
ifneq ($(filter opencode,$(SKILL_ADAPTERS)),)
	$(call link_skill_adapter,$(HOME_DIR)/.opencode/skills)
endif
ifneq ($(filter claude,$(SKILL_ADAPTERS)),)
	$(call link_skill_adapter,$(HOME_DIR)/.claude/skills)
endif
ifneq ($(filter skillport,$(SKILL_ADAPTERS)),)
	$(call link_skill_adapter,$(HOME_DIR)/.skillport/skills)
endif

sync-skills-to-agents: setup-skill-adapters ## Backward-compatible alias for native skill adapters

check-skill-adapters: ## Verify native skill directories point at .agents/skills
	@bash _scripts/test-skill-adapters.sh
