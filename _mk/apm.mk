# ============================================================
# APM (Agent Package Manager): 固定版導入・frozen リプレイ・明示 lock 更新
# 版の唯一の値は apm.yml (x-versions)。self-update / latest 導入は禁止。
# ============================================================

.PHONY: install-apm update-apm apm-install install-apm-impl update-apm-impl \
        apm-frozen-replay apm-frozen-replay-run-impl \
        apm-frozen-replay-impl update-lock-impl
.PHONY: apm-frozen-replay-body update-lock-body

install-apm: ## APM 固定版 (apm-cli==$(APM_VERSION)) を uv tool で導入する
	@$(call v3_locked,install-apm-impl)

install-apm-impl:
	@if [ -z "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM 固定版を apm.yml (x-versions) から解決できません。先に 'make setup' (bootstrap) を実行してください"; \
		exit 1; \
	elif [ "$(APM_VERSION)" != "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM_VERSION の上書きは apm.yml の固定版 ($(APM_PINNED_VERSION)) と一致しません"; \
		exit 1; \
	elif command -v apm >/dev/null 2>&1 && [ "$(call v3_apm_detect_version)" = "$(APM_PINNED_VERSION)" ]; then \
		echo "✅ APM $(APM_VERSION) は既に利用可能です"; \
	else \
		echo "📦 APM 固定版 apm-cli==$(APM_VERSION) を uv tool で導入中..."; \
		uv tool install "apm-cli==$(APM_VERSION)"; \
		if ! command -v apm >/dev/null 2>&1; then \
			echo "❌ apm が PATH 上に見つかりません (uv tool の bin ディレクトリ設定を確認してください)"; \
			exit 1; \
		fi; \
		actual=$(call v3_apm_detect_version); \
		if [ "$$actual" != "$(APM_PINNED_VERSION)" ]; then \
			echo "❌ APM 版の実検証に失敗しました (期待: $(APM_VERSION) / 実際: $$actual)"; \
			echo "   既存の非管理 apm 実行ファイルが PATH で優先されていないか確認してください"; \
			exit 1; \
		fi; \
		echo "✅ APM $(APM_VERSION) を検証しました"; \
	fi

update-apm: ## APM を SSOT 固定版へ明示更新する (管理済み版のみ置換)
	@$(call v3_locked,update-apm-impl)

update-apm-impl:
	@if [ -z "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM 固定版を apm.yml (x-versions) から解決できません。先に 'make setup' (bootstrap) を実行してください"; \
		exit 1; \
	fi
	@if [ "$(APM_VERSION)" != "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM_VERSION の上書きは apm.yml の固定版 ($(APM_PINNED_VERSION)) と一致しません"; \
		exit 1; \
	fi
	@echo "🔄 APM を固定版 apm-cli==$(APM_VERSION) に明示更新中..."
	@uv tool install "apm-cli==$(APM_VERSION)"
	@actual=$(call v3_apm_detect_version); \
	if [ "$$actual" != "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM 版の実検証に失敗しました (期待: $(APM_VERSION) / 実際: $$actual)"; \
		echo "   既存の非管理 apm 実行ファイルが PATH で優先されていないか確認してください"; \
		exit 1; \
	fi; \
	echo "✅ APM $(APM_VERSION) への明示更新が完了しました"

# sync の内部ステップ: 既存版が違うときも暗黙更新せず停止する。
apm-frozen-replay: ## frozen lockfile をリプレイし compile する (sync 内部ステップ)
	@$(call v3_apm_shared,apm-frozen-replay-run-impl)

apm-frozen-replay-run-impl:
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --run -- \
		$(MAKE) --no-print-directory apm-frozen-replay-impl

apm-frozen-replay-impl:
	@$(call v3_apm_shared,apm-frozen-replay-body)

apm-frozen-replay-body:
	@python3 -B "$(REPO_ROOT)/_scripts/profile_legacy_guard.py" --require-legacy-lock
	@if [ "$(APM_VERSION)" != "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM_VERSION の上書きは apm.yml の固定版 ($(APM_PINNED_VERSION)) と一致しません"; \
		exit 1; \
	fi
	@if ! command -v apm >/dev/null 2>&1; then \
		echo "❌ APM が見つかりません。先に 'make install-apm' を実行してください"; \
		exit 1; \
	fi
	@if [ "$(call v3_apm_detect_version)" != "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM 版が固定版 ($(APM_VERSION)) と一致しません ($$(apm --version 2>/dev/null))。sync は暗黙更新しません。'make update-apm' を実行してください"; \
		exit 1; \
	fi
	@echo "🔁 APM install --frozen (lockfile リプレイ)..."
	@apm install --frozen
	@echo "🔁 APM compile..."
	@apm compile

update-lock-impl: ## (内部) apm install --no-frozen で apm.lock.yaml を更新する
	@$(call v3_apm_exclusive,update-lock-body)

update-lock-body:
	@if [ -z "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM 固定版を apm.yml (x-versions) から解決できません。lockfile は更新しません"; \
		exit 1; \
	fi
	@if [ "$(APM_VERSION)" != "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM_VERSION ($(APM_VERSION)) が apm.yml の固定版 ($(APM_PINNED_VERSION)) と一致しません。lockfile は更新しません"; \
		exit 1; \
	fi
	@if ! command -v apm >/dev/null 2>&1; then \
		echo "❌ APM が見つかりません。先に 'make install-apm' を実行してください"; \
		exit 1; \
	fi
	@# A-2: update-lock は lock を書き換える唯一の入口のため、runtime 版が SSOT
	@# 固定版からずれていれば暗黙更新せず書込み前に停止する。
	@actual="$(call v3_apm_detect_version)"; \
	if [ -z "$$actual" ] || [ "$$actual" != "$(APM_PINNED_VERSION)" ]; then \
		echo "❌ APM 版が固定版 ($(APM_PINNED_VERSION)) と一致しません (検出: $${actual:-不明})。update-lock は lock を書き換える唯一の入口のため暗黙更新しません。'make update-apm' を実行してください"; \
		exit 1; \
	fi
	@if [ -n "$$(git status --porcelain)" ]; then \
		echo "❌ update-lock は isolated checkout (未コミット変更のない作業木) でのみ実行できます:"; \
		git status --porcelain | head -10; \
		echo "   変更をコミットまたは退避してから再実行してください"; \
		exit 1; \
	fi
	@echo "📝 隔離 worktree で APM lockfile を更新・検証中..."
	@python3 -B _scripts/update_apm_lock.py
	@echo "✅ apm.lock.yaml を更新しました。コミット後に 'make sync' を実行してください"

# [互換] 旧 apm-install 入口 → v3 sync への薄い委譲
apm-install: sync ## [互換] 旧入口 → v3 sync への薄い委譲
	@echo "ℹ️  apm-install は make sync に統合されました"
