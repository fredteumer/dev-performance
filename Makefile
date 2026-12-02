SHELL := /bin/bash
.DEFAULT_GOAL := help

CLI     := uv run --quiet devperf
SINCE  ?=
SOURCE ?= all
VERSION ?=

.PHONY: help deps setup install path-hint uninstall doctor db-init backfill sync completion completion-zsh completion-bash lint fmt test binary install-release

help: ## 💡 list make targets (use `devperf -h` for the CLI)
	@awk 'BEGIN{FS=":.*## "} /^[a-z-]+:.*## /{printf "  \033[36m%-15s\033[0m %s\n",$$1,$$2}' $(MAKEFILE_LIST)

# 🔧 deps.py is stdlib-only (Python 3.9+), so it runs from the source tree before devperf or uv is
# installed; -I keeps src/devperf/ (its http.py…) off sys.path. Without python3, uv brings one.
DEPS = $$(command -v python3 || echo uv run --quiet --no-project python) -I src/devperf/deps.py \
  --source --install-cmd "make deps INSTALL=1"

deps: ## 🔧 check gh, az (+ azure-devops), uv, sqlite3 (INSTALL=1 offers to install, asking first)
	@$(DEPS) $(if $(INSTALL),--install)

setup: ## 🔧 install deps into .venv
	@echo "🔧 syncing deps"
	@uv sync --quiet && echo "✅ deps ready"

# The user's login shell: make doesn't take SHELL from the environment, but recipes still get it.
LOGIN_SHELL = $$(basename "$${SHELL:-sh}")

install: ## 📦 install `devperf` into ~/.local/bin (editable, pinned to uv.lock) + tab completion
	@case "$$(uname -s)" in Darwin) os=macOS;; *) os=$$(uname -s);; esac; \
	  echo "🔧 $$os, shell $(LOGIN_SHELL)"
	-@$(DEPS) --warn
	@echo "📦 installing devperf"
	@uv export --quiet --frozen --no-dev --no-hashes --no-emit-project -o .tool-constraints.txt
	@uv tool install --quiet --force --editable . -c .tool-constraints.txt \
	  && rm -f .tool-constraints.txt && echo "✅ devperf → $$(uv tool dir --bin)/devperf"
	@$(MAKE) --no-print-directory path-hint
	@$(MAKE) --no-print-directory completion
	@case "$$(uname -s)" in Darwin) job=launchd;; Linux) job="a systemd user timer";; *) job=;; esac; \
	  if [ -n "$$job" ]; then echo "💡 🔁 for a daily sync ($$job), run: devperf setup schedule [--at 07:00]"; \
	  else echo "💡 🔁 no launchd or systemd here: run devperf data sync from cron for a daily sync"; fi
	@echo "🌱 new here? devperf onboard walks through the setup, step by step"

# 🔧 Where to put ~/.local/bin on PATH: the file the login shell reads. zsh: ~/.zshrc; bash:
# ~/.bash_profile on macOS (Terminal opens login shells), ~/.bashrc elsewhere. As install.sh.
path-hint:
	@case ":$$PATH:" in *":$$HOME/.local/bin:"*) ;; \
	  *) case "$(LOGIN_SHELL)-$$(uname -s)" in zsh-*) rc="~/.zshrc";; bash-Darwin) rc="~/.bash_profile";; \
	       bash-*) rc="~/.bashrc";; fish-*) rc=;; *) rc="your shell's startup file";; esac; \
	     if [ -z "$$rc" ]; then echo "⚠️  ~/.local/bin isn't on PATH — run once:"; \
	       echo '    fish_add_path ~/.local/bin'; \
	     else echo "⚠️  ~/.local/bin isn't on PATH — add to $$rc:"; \
	       echo '    export PATH="$$HOME/.local/bin:$$PATH"'; fi;; esac

install-release: ## 📦 install a prebuilt release binary instead (VERSION=vX.Y.Z, default: latest)
	@./install.sh $(VERSION)

completion: ## ⌨️ write tab completion for your login shell, zsh or bash (make install does this)
	@case "$(LOGIN_SHELL)" in zsh | bash) $(MAKE) --no-print-directory completion-$(LOGIN_SHELL);; \
	  *) echo "⚠️  ⌨️ tab completion is for zsh and bash, and your shell is $(LOGIN_SHELL): skipped";; esac

completion-zsh:
	@mkdir -p $(HOME)/.zfunc
	@$$(uv tool dir --bin)/devperf setup completion --shell zsh > $(HOME)/.zfunc/_devperf \
	  && echo "✅ ⌨️ zsh completion → ~/.zfunc/_devperf"
	@grep -qs '\.zfunc' $(HOME)/.zshrc || { echo "⚠️  add to ~/.zshrc, before compinit:"; \
	  echo '    fpath=(~/.zfunc $$fpath)'; }
	@# compinit -C trusts its cache, so drop a dump that predates _devperf (rebuilt on next shell).
	@for d in $(HOME)/.zcompdump*; do [ -f "$$d" ] && ! grep -qs "'devperf'" "$$d" && rm -f "$$d"; done; true

# bash-completion 2 (a Linux package, or Homebrew's bash-completion@2) loads this file lazily.
BASH_COMPLETIONS = $${XDG_DATA_HOME:-$(HOME)/.local/share}/bash-completion/completions
BASH_COMPLETION_LOADERS = /usr/share/bash-completion/bash_completion \
  /opt/homebrew/etc/profile.d/bash_completion.sh /usr/local/etc/profile.d/bash_completion.sh

completion-bash:
	@mkdir -p "$(BASH_COMPLETIONS)"
	@$$(uv tool dir --bin)/devperf setup completion --shell bash > "$(BASH_COMPLETIONS)/devperf" \
	  && echo "✅ ⌨️ bash completion → $(BASH_COMPLETIONS)/devperf"
	@# macOS Terminal opens login shells (~/.bash_profile), and bash-completion 2 needs bash 4.2+:
	@# macOS's /bin/bash is 3.2, so there the script is sourced instead.
	@case "$$(uname -s)" in Darwin) rc=.bash_profile;; *) rc=.bashrc;; esac; \
	  v=$$("$$SHELL" -c 'echo "$${BASH_VERSINFO[0]}.$${BASH_VERSINFO[1]}"' 2>/dev/null); \
	  case "$$v" in [0-3].* | 4.[01]) why="bash-completion needs bash 4.2+ (yours: $$v)";; \
	    *) why="bash-completion isn't installed"; \
	       for f in $(BASH_COMPLETION_LOADERS); do [ -r "$$f" ] && why=; done;; esac; \
	  if [ -n "$$why" ] && ! grep -qs 'bash-completion/completions/devperf' "$(HOME)/$$rc"; then \
	    echo "⚠️  $$why, so add to ~/$$rc:"; echo "    . $(BASH_COMPLETIONS)/devperf"; fi

uninstall: ## 🧹 remove `devperf` from ~/.local/bin
	@uv tool uninstall dev-performance && echo "✅ devperf uninstalled"

doctor: ## 🩺 check tools, auth, org access and the install
	@$(CLI) setup doctor

db-init: ## 🗄️ create the database and apply the schema
	@$(CLI) db init

backfill: ## 🔁 full pull (SOURCE=gh|ado|all; SINCE=YYYY-MM-DD, default: last backfill's date)
	@$(CLI) data backfill $(if $(SINCE),--since $(SINCE)) --source $(SOURCE)

sync: ## 🔁 incremental pull (SOURCE=gh|ado|all)
	@$(CLI) data sync --source $(SOURCE)


lint: ## 🧹 ruff check + format check
	@uv run --quiet ruff check . && uv run --quiet ruff format --check . && echo "✅ lint clean"

fmt: ## 🧹 auto-fix and format
	@uv run --quiet ruff check --fix . && uv run --quiet ruff format .

test: ## 🧪 run the test suite
	@echo "🧪 running tests"
	@uv run --quiet pytest -q

# 📦 One-file PyInstaller build; the SQL migrations and views ride along as package data.
binary: ## 📦 build the release binary dist/devperf for this OS and smoke-test it
	@echo "📦 building dist/devperf"
	@uv run --quiet --group release pyinstaller --onefile --name devperf --collect-data devperf \
	  --distpath dist --workpath dist/build --specpath dist/build --clean --noconfirm \
	  --log-level WARN src/devperf/__main__.py
	@scripts/smoke-binary.sh dist/devperf
