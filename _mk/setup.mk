.PHONY: init-env setup-apm-env bootstrap install-ollama install-requirements

# ============================================================
# bootstrap: uv 固定版 (SSOT) と project venv の準備
# 認証値を出力せず、PyYAML に依存しない最小の版の取り出しを使用する。
# ============================================================
bootstrap: ## uv が未導入の場合のみ固定版を導入し、uv sync --locked で venv を整備する
	@echo "🚀 bootstrap: uv と project venv を確認中..."
	@if ! command -v uv >/dev/null 2>&1; then \
		UV_VERSION=$$(python3 _scripts/generate-config.py --bootstrap-version uv) || { \
			echo "❌ uv の固定版を apm.yml (x-versions) から取得できませんでした (python3 必須)"; \
			exit 1; \
		}; \
		if ! command -v sha256sum >/dev/null 2>&1 && ! command -v shasum >/dev/null 2>&1; then \
			echo "❌ ハッシュ検証ユーティリティ (sha256sum または shasum) が見つかりません。"; \
			exit 1; \
		fi; \
		echo "📦 uv 未導入のため公式固定版 uv $$UV_VERSION をインストール中..."; \
		installer=$$(mktemp /tmp/uv-installer.XXXXXX.sh); \
		checksums=$$(mktemp /tmp/uv-sha256.XXXXXX.sum); \
		base_url="https://releases.astral.sh/github/uv/releases/download/$$UV_VERSION"; \
		if curl -fSL --retry 3 --retry-delay 2 --max-time 60 "$$base_url/uv-installer.sh" -o "$$installer" && \
			curl -fSL --retry 3 --retry-delay 2 --max-time 60 "$$base_url/sha256.sum" -o "$$checksums" && \
			expected=$$(grep ' uv-installer.sh$$' "$$checksums" | awk '{print $$1}') && \
			actual=$$( (command -v sha256sum >/dev/null 2>&1 && sha256sum "$$installer" | cut -d" " -f1) || shasum -a 256 "$$installer" | cut -d" " -f1 ) && \
			[ "$$actual" = "$$expected" ]; then \
			sh "$$installer"; \
			rm -f "$$installer" "$$checksums"; \
		else \
			rm -f "$$installer" "$$checksums"; \
			echo "❌ uv $$UV_VERSION のダウンロードまたはハッシュ検証に失敗しました。"; \
			echo "   手動でインストールしてから再度お試しください。"; \
			exit 1; \
		fi; \
	fi
	@echo "🔁 uv sync --locked (pyproject/uv.lock を再現)..."
	@export PATH="$(HOME)/.local/bin:$$PATH"; uv sync --locked
	@if [ ! -x .venv/bin/python ]; then \
		echo "❌ .venv/bin/python が作成されませんでした"; exit 1; \
	fi
	@.venv/bin/python -B _scripts/generate-config.py --versions
	@echo "✅ bootstrap 完了 (uv sync --locked)"

# [互換] 旧 install-requirements → bootstrap への薄い委譲
install-requirements:
	@echo "ℹ️  install-requirements は bootstrap に統合されました"
	@$(MAKE) --no-print-directory bootstrap

setup-apm-env: ## .env ファイルの雛形作成（初回のみ、認証値出力なし）
	@if [ ! -f .env ]; then \
		cp .env.example .env && \
		chmod 600 .env && \
		echo "✓ Created .env from .env.example"; \
	else \
		echo "✓ .env already exists"; \
	fi

init-env: ## Interactive setup for .env file based on .env.example
	@python3 _scripts/setup_env.py

.PHONY: install-ollama
install-ollama: ## Install Ollama using official script
	@echo "🦙 Installing Ollama..."
	@tmpfile=$$(mktemp); \
	curl -fsSL https://ollama.com/install.sh -o "$$tmpfile"; \
	sh "$$tmpfile"; \
	rm -f "$$tmpfile"
